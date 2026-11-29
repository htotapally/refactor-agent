import hashlib
import json
from pathlib import Path
from ..memory_client import MemoryClient
from ..models import RefactorPolicy
from ..policy_store import DynamicPolicyEntry, DynamicPolicyStore
from .contracts import CurationResult, LearningArtifact


class KnowledgeCuratorAgent:
    """Reusable cross-project write specialist for deduplicating, persisting, and indexing learnings."""

    name = "knowledge-curator-agent"

    def __init__(self, policy: RefactorPolicy, memory: MemoryClient, policy_store: DynamicPolicyStore):
        self.policy = policy
        self.memory = memory
        self.policy_store = policy_store

    async def bootstrap_policy_store(self) -> int:
        return await self.policy_store.seed_from_yaml_policy(self.policy, domain_pack=self.policy.language)

    async def index_workspace(self, repo_dir: str, extra_targets: list[str] | None = None) -> list[str]:
        repo_path = Path(repo_dir).resolve()
        targets = list(self.policy.index_targets)
        policy_dir = Path(__file__).resolve().parents[3] / "policies"
        if (policy_dir / "DISCOVERED_RULES.md").exists() and "DISCOVERED_RULES.md" not in targets:
            targets.append("DISCOVERED_RULES.md")
        for t in extra_targets or []:
            if t not in targets:
                targets.append(t)
        await self.memory.ensure_workspace_indexed(repo_path, targets)
        return targets

    async def commit_learning(self, artifact: LearningArtifact) -> CurationResult:
        repo_path = Path(artifact.repo_dir).resolve()
        fingerprint = hashlib.sha256(
            f"{artifact.domain_pack}:{artifact.category}:{artifact.rule_or_lesson.strip()}".encode("utf-8")
        ).hexdigest()[:12]

        if artifact.category == "episodic_fix":
            existing_hint = await self.memory.search_memory(artifact.trigger_signature)
            if existing_hint and artifact.rule_or_lesson[:120] in existing_hint:
                return CurationResult(
                    accepted=False,
                    reason="Duplicate episodic fix already present in Milvus.",
                    artifact_id=fingerprint,
                )
            await self.memory.save_memory(artifact.rule_or_lesson)
            print(f"[CURATOR][EPISODIC] Committed lesson {fingerprint} ({artifact.domain_pack})", flush=True)
            return CurationResult(accepted=True, reason="Committed episodic fix to Milvus.", artifact_id=fingerprint)

        if artifact.category == "promoted_guardrail":
            entry = DynamicPolicyEntry(**json.loads(artifact.rule_or_lesson))
            promoted = await self.policy_store.promote_learned_rule(entry)
            if not promoted:
                return CurationResult(
                    accepted=False,
                    reason="Guardrail already exists or failed validation.",
                    artifact_id=fingerprint,
                )
            return CurationResult(
                accepted=True,
                reason=f"Promoted rule '{entry.rule_id}' into Dynamic Policy Store + Milvus.",
                artifact_id=entry.rule_id,
            )

        if artifact.category == "discovered_rule":
            policy_dir = Path(__file__).resolve().parents[3] / "policies"
            policy_dir.mkdir(parents=True, exist_ok=True)
            learned_file = policy_dir / "DISCOVERED_RULES.md"
            clean_rule = artifact.rule_or_lesson.strip()
            learned_file.write_text(clean_rule + "\n", encoding="utf-8")
            await self.memory.ensure_workspace_indexed(repo_path, ["DISCOVERED_RULES.md"])
            return CurationResult(accepted=True, reason="Saved discovered rules and indexed Milvus.", artifact_id=fingerprint)

        return CurationResult(accepted=False, reason=f"Unknown learning category: {artifact.category}")
