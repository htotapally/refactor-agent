from pathlib import Path
from ..memory_client import MemoryClient
from ..models import RefactorPolicy
from .contracts import KnowledgeQuery, RetrievedKnowledge


class KnowledgeRetrieverAgent:
    """Reusable cross-project read specialist for policies, repo conventions, and episodic fix hints."""

    name = "knowledge-retriever-agent"

    def __init__(self, policy: RefactorPolicy, memory: MemoryClient):
        self.policy = policy
        self.memory = memory

    def load_active_policy_rules(self, domain_pack: str = "java-spring") -> list[str]:
        """Reads active discovered/promoted rules (ready to swap to dynamic Policy Store in Goal 2)."""
        policy_dir = Path(__file__).resolve().parents[3] / "policies"
        discovered_file = policy_dir / "DISCOVERED_RULES.md"
        if not discovered_file.exists():
            return []
        lines = [
            ln.strip()
            for ln in discovered_file.read_text(encoding="utf-8").splitlines()
            if ln.strip().startswith("- ")
        ]
        return lines

    async def retrieve(self, request: KnowledgeQuery) -> RetrievedKnowledge:
        repo_path = Path(request.repo_dir).resolve()
        blocks = await self.memory.rag_search_blocks(
            request.query,
            exclude_file=request.exclude_file,
            top_k=request.top_k,
        )
        if not blocks and (repo_path / "CONVENTIONS.md").exists():
            blocks.append(f"--- CONVENTIONS.md ---\n{(repo_path / 'CONVENTIONS.md').read_text(encoding='utf-8-sig')}")

        hint = ""
        if request.include_episodic_hints and request.error_context:
            hint = await self.memory.search_memory(request.error_context)

        return RetrievedKnowledge(
            domain_pack=request.domain_pack,
            convention_blocks=blocks,
            episodic_hint=hint,
            active_policy_rules=self.load_active_policy_rules(request.domain_pack),
        )
