import hashlib
import json
import re
from pathlib import Path
from pydantic import BaseModel, Field
from .memory_client import MemoryClient
from .models import RefactorPolicy, RegexRule, TestReplacement


class DynamicPolicyEntry(BaseModel):
    rule_id: str
    domain_pack: str = "java"
    target_scope: str  # "main_rules" | "test_rules" | "test_replacements" | "prompt_guideline"
    source: str = "static"  # "static" | "frontier_learned"
    active: bool = True
    rule_payload: dict = Field(default_factory=dict)
    description: str = ""
    content_hash: str = ""


class DynamicPolicyStore:
    """Milvus-backed ('policy_rules' collection) + locally mirrored dynamic policy store."""

    def __init__(self, memory: MemoryClient, store_dir: Path | None = None):
        self.memory = memory
        self.store_dir = store_dir or (Path(__file__).resolve().parents[2] / "policies")
        self.store_dir.mkdir(parents=True, exist_ok=True)
        self.mirror_file = self.store_dir / "dynamic_policies.json"

    def _load_mirror(self) -> dict[str, DynamicPolicyEntry]:
        if not self.mirror_file.exists():
            return {}
        raw = json.loads(self.mirror_file.read_text(encoding="utf-8"))
        return {k: DynamicPolicyEntry(**v) for k, v in raw.items()}

    def _save_mirror(self, entries: dict[str, DynamicPolicyEntry]) -> None:
        serialized = {k: v.model_dump() for k, v in sorted(entries.items())}
        self.mirror_file.write_text(json.dumps(serialized, indent=2), encoding="utf-8")

    @staticmethod
    def _compute_hash(domain_pack: str, target_scope: str, payload: dict) -> str:
        canonical = json.dumps({"d": domain_pack, "s": target_scope, "p": payload}, sort_keys=True)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

    async def seed_from_yaml_policy(self, policy: RefactorPolicy, domain_pack: str | None = None) -> int:
        """Migrates static YAML rules into Milvus ('policy_rules') + local mirror (idempotent)."""
        pack = domain_pack or policy.language
        entries = self._load_mirror()
        added = 0

        for rule in policy.guardrails.main_rules:
            payload = rule.model_dump()
            h = self._compute_hash(pack, "main_rules", payload)
            key = f"{pack}:main_rules:{rule.id}"
            if key not in entries or entries[key].content_hash != h:
                entries[key] = DynamicPolicyEntry(
                    rule_id=rule.id,
                    domain_pack=pack,
                    target_scope="main_rules",
                    source="static",
                    rule_payload=payload,
                    description=rule.message,
                    content_hash=h,
                )
                await self._sync_to_milvus(key, entries[key])
                added += 1

        for rule in policy.guardrails.test_rules:
            payload = rule.model_dump()
            h = self._compute_hash(pack, "test_rules", payload)
            key = f"{pack}:test_rules:{rule.id}"
            if key not in entries or entries[key].content_hash != h:
                entries[key] = DynamicPolicyEntry(
                    rule_id=rule.id,
                    domain_pack=pack,
                    target_scope="test_rules",
                    source="static",
                    rule_payload=payload,
                    description=rule.message,
                    content_hash=h,
                )
                await self._sync_to_milvus(key, entries[key])
                added += 1

        for idx, rep in enumerate(policy.java_post_processors.test_replacements):
            payload = rep.model_dump()
            h = self._compute_hash(pack, "test_replacements", payload)
            rid = f"test-replacement-{idx}"
            key = f"{pack}:test_replacements:{rid}"
            if key not in entries or entries[key].content_hash != h:
                entries[key] = DynamicPolicyEntry(
                    rule_id=rid,
                    domain_pack=pack,
                    target_scope="test_replacements",
                    source="static",
                    rule_payload=payload,
                    description=f"Auto-replace {rep.pattern} -> {rep.replacement}",
                    content_hash=h,
                )
                await self._sync_to_milvus(key, entries[key])
                added += 1

        if added:
            self._save_mirror(entries)
            print(f"[POLICY-STORE] Seeded/synced {added} policy rule(s) into Milvus 'policy_rules' ({pack}).", flush=True)
        return added

    async def promote_learned_rule(self, entry: DynamicPolicyEntry) -> bool:
        """Persists a Frontier-distilled rule into Milvus 'policy_rules' + local mirror."""
        pat = entry.rule_payload.get("pattern")
        if pat:
            try:
                re.compile(pat)
            except re.error as exc:
                print(f"[POLICY-STORE][WARN] Rejected invalid regex '{pat}': {exc}", flush=True)
                return False

        entries = self._load_mirror()
        entry.content_hash = self._compute_hash(entry.domain_pack, entry.target_scope, entry.rule_payload)
        if any(e.content_hash == entry.content_hash for e in entries.values()):
            return False

        key = f"{entry.domain_pack}:{entry.target_scope}:{entry.rule_id}"
        entries[key] = entry
        self._save_mirror(entries)
        await self._sync_to_milvus(key, entry)
        print(f"[POLICY-STORE][PROMOTED] Activated '{entry.rule_id}' ({entry.target_scope}) in Milvus.", flush=True)
        return True

    def hydrate_policy(self, base_policy: RefactorPolicy, domain_pack: str | None = None) -> RefactorPolicy:
        """Returns a live RefactorPolicy merged with all active rules in the Dynamic Policy Store."""
        pack = domain_pack or base_policy.language
        entries = self._load_mirror()
        if not entries:
            return base_policy

        hydrated = base_policy.model_copy(deep=True)
        existing_main_ids = {r.id for r in hydrated.guardrails.main_rules}
        existing_test_ids = {r.id for r in hydrated.guardrails.test_rules}
        existing_rep_patterns = {r.pattern for r in hydrated.java_post_processors.test_replacements}

        for entry in entries.values():
            if not entry.active or entry.domain_pack != pack:
                continue
            if entry.target_scope == "main_rules":
                rule = RegexRule(**entry.rule_payload)
                if rule.id not in existing_main_ids:
                    hydrated.guardrails.main_rules.append(rule)
                    existing_main_ids.add(rule.id)
            elif entry.target_scope == "test_rules":
                rule = RegexRule(**entry.rule_payload)
                if rule.id not in existing_test_ids:
                    hydrated.guardrails.test_rules.append(rule)
                    existing_test_ids.add(rule.id)
            elif entry.target_scope == "test_replacements":
                rep = TestReplacement(**entry.rule_payload)
                if rep.pattern not in existing_rep_patterns:
                    hydrated.java_post_processors.test_replacements.append(rep)
                    existing_rep_patterns.add(rep.pattern)

        return hydrated

    def get_prompt_guidelines(self, domain_pack: str = "java") -> list[str]:
        entries = self._load_mirror()
        return [
            f"- [{e.rule_id}] {e.description}"
            for e in entries.values()
            if e.active and e.domain_pack == domain_pack and e.target_scope == "prompt_guideline"
        ]

    async def _sync_to_milvus(self, key: str, entry: DynamicPolicyEntry) -> None:
        doc = (
            f"POLICY_RULE_JSON: {entry.model_dump_json()}\n"
            f"Domain: {entry.domain_pack} | Scope: {entry.target_scope} | Rule: {entry.rule_id}\n"
            f"Description: {entry.description}"
        )
        await self.memory.upsert_policy_rule(key, doc)
