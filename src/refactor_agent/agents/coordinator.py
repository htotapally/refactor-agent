from ..llm_router import TieredLLMRouter
from ..memory_client import MemoryClient
from ..models import RefactorPolicy, RefactorResult
from ..policy_store import DynamicPolicyStore
from .curator_agent import KnowledgeCuratorAgent
from .distiller_agent import RuleDistillerAgent
from .planner_agent import ArchitectPlannerAgent
from .retriever_agent import KnowledgeRetrieverAgent
from .scout_agent import RepoScoutAgent
from .transformer_agent import CodeTransformerAgent
from .verifier_agent import BuildVerificationAgent


class SequentialRefactorCoordinator:
    """Chains KnowledgeRetriever + KnowledgeCurator + BuildVerification with Scout -> Planner -> Transformer -> Distiller."""

    def __init__(
        self,
        policy: RefactorPolicy,
        router: TieredLLMRouter,
        memory: MemoryClient,
    ):
        self.policy_store = DynamicPolicyStore(memory=memory)
        self.retriever = KnowledgeRetrieverAgent(
            policy=policy,
            memory=memory,
            policy_store=self.policy_store,
        )
        self.curator = KnowledgeCuratorAgent(
            policy=policy,
            memory=memory,
            policy_store=self.policy_store,
        )
        self.verifier_agent = BuildVerificationAgent(
            policy=policy,
            retriever=self.retriever,
        )
        self.scout = RepoScoutAgent(policy=policy, router=router, curator=self.curator)
        self.planner = ArchitectPlannerAgent(policy=policy, router=router, retriever=self.retriever)
        self.transformer = CodeTransformerAgent(
            policy=policy,
            verifier_agent=self.verifier_agent,
            router=router,
            retriever=self.retriever,
        )
        self.distiller = RuleDistillerAgent(policy=policy, router=router, curator=self.curator)

    async def run(
        self,
        repo_dir: str,
        goal: str,
        max_attempts: int = 3,
        start_step: int = 1,
        replan: bool = False,
        use_rag: bool = True,
        bootstrap_frontier: bool = False,
    ) -> RefactorResult:
        if use_rag:
            await self.curator.bootstrap_policy_store()

        scout_report = await self.scout.run(
            repo_dir=repo_dir,
            goal=goal,
            bootstrap_frontier=bootstrap_frontier,
            use_rag=use_rag,
        )
        plan = await self.planner.run(
            scout=scout_report,
            replan=(replan or bootstrap_frontier),
            planner_tier="frontier",
        )
        execution = await self.transformer.run(
            plan=plan,
            max_attempts=max_attempts,
            start_step=start_step,
            use_rag=use_rag,
        )
        return await self.distiller.run(execution=execution, use_rag=use_rag)
