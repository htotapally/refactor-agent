import hashlib
from pathlib import Path
from ..memory_client import MemoryClient
from ..models import RefactorPolicy
from .contracts import CurationResult, LearningArtifact


class KnowledgeCuratorAgent:
    """Reusable cross-project write specialist for deduplicating, persisting, and indexing learnings."""

    name = "knowledge-curator-agent"

    def __init__(self, policy: RefactorPolicy, memory: MemoryClient):
        self.policy = policy
        self.memory = memory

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
            # Check if an identical/near-identical hint already exists before writing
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

        if artifact.category in ("promoted_guardrail", "discovered_rule"):
            policy_dir = Path(__file__).resolve().parents[3] / "policies"
            policy_dir.mkdir(parents=True, exist_ok=True)
            learned_file = policy_dir / "DISCOVERED_RULES.md"
            existing = learned_file.read_text(encoding="utf-8") if learned_file.exists() else "# Discovered Rules\n"

            clean_rule = artifact.rule_or_lesson.lstrip("- ").strip()
            if clean_rule in existing:
                return CurationResult(
                    accepted=False,
                    reason="Guardrail already exists in policy store.",
                    artifact_id=fingerprint,
                )

            if artifact.category == "discovered_rule":
                learned_file.write_text(clean_rule + "\n", encoding="utf-8")
            else:
                learned_file.write_text(existing.rstrip() + f"\n- {clean_rule}\n", encoding="utf-8")

            await self.memory.ensure_workspace_indexed(repo_path, ["DISCOVERED_RULES.md"])
            print(f"[CURATOR][RULE-PROMOTED] Persisted & indexed rule {fingerprint}: {clean_rule[:100]}", flush=True)
            return CurationResult(accepted=True, reason="Persisted rule and re-indexed Milvus.", artifact_id=fingerprint)

        return CurationResult(accepted=False, reason=f"Unknown learning category: {artifact.category}")
