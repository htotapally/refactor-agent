from pathlib import Path
from ..memory_client import MemoryClient
from ..models import RefactorPolicy
from ..policy_store import DynamicPolicyStore
from .contracts import KnowledgeQuery, RetrievedKnowledge


class KnowledgeRetrieverAgent:
    """Reusable cross-project read specialist for dynamic policies, conventions, and episodic fix hints."""

    name = "knowledge-retriever-agent"

    def __init__(self, policy: RefactorPolicy, memory: MemoryClient, policy_store: DynamicPolicyStore):
        self.policy = policy
        self.memory = memory
        self.policy_store = policy_store

    def get_live_policy(self, domain_pack: str | None = None) -> RefactorPolicy:
        return self.policy_store.hydrate_policy(self.policy, domain_pack=domain_pack)

    def load_active_policy_rules(self, domain_pack: str = "java") -> list[str]:
        rules = self.policy_store.get_prompt_guidelines(domain_pack=domain_pack)
        policy_dir = Path(__file__).resolve().parents[3] / "policies"
        discovered_file = policy_dir / "DISCOVERED_RULES.md"
        if discovered_file.exists():
            for ln in discovered_file.read_text(encoding="utf-8").splitlines():
                if ln.strip().startswith("- ") and ln.strip() not in rules:
                    rules.append(ln.strip())
        return rules

    async def retrieve(self, request: KnowledgeQuery) -> RetrievedKnowledge:
        repo_path = Path(request.repo_dir).resolve()
        blocks = await self.memory.rag_search_blocks(
            request.query,
            exclude_file=request.exclude_file or "",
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
