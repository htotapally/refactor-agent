from .agents import SequentialRefactorCoordinator
from .llm_router import TieredLLMRouter
from .memory_client import MemoryClient
from .models import RefactorPolicy, RefactorResult
from .verification import VerificationFacade


class RefactorAgent:
    """Backwards-compatible facade delegating to the 4-stage sequential agent pipeline."""

    def __init__(
        self,
        policy: RefactorPolicy,
        verifier: VerificationFacade,
        router: TieredLLMRouter,
        memory: MemoryClient,
    ):
        self.coordinator = SequentialRefactorCoordinator(
            policy=policy,
            verifier=verifier,
            router=router,
            memory=memory,
        )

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
        return await self.coordinator.run(
            repo_dir=repo_dir,
            goal=goal,
            max_attempts=max_attempts,
            start_step=start_step,
            replan=replan,
            use_rag=use_rag,
            bootstrap_frontier=bootstrap_frontier,
        )
