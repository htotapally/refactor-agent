from pathlib import Path
from ..models import RefactorPolicy
from ..verification import VerificationFacade
from .contracts import VerificationReport, VerificationRequest
from .retriever_agent import KnowledgeRetrieverAgent


class BuildVerificationAgent:
    """Autonomous deterministic gatekeeper agent for auto-healing, policy guardrails, and build gates."""

    name = "build-verification-agent"

    def __init__(
        self,
        policy: RefactorPolicy,
        verifier: VerificationFacade,
        retriever: KnowledgeRetrieverAgent | None = None,
    ):
        self.policy = policy
        self.verifier = verifier
        self.retriever = retriever

    async def run(self, request: VerificationRequest) -> VerificationReport:
        repo_path = Path(request.repo_dir).resolve()

        # 1. Zero-token deterministic auto-healing & canonical import resolution
        await self.verifier.pre_build_heal(
            repo_path,
            request.targets,
            use_rag=request.use_rag,
        )

        # 2. Deterministic policy & architectural regex/AST guardrails
        ok_guard, guard_err = self.verifier.verify_guardrails(repo_path, request.targets)
        if not ok_guard:
            return VerificationReport(
                passed=False,
                stage="guardrails",
                error_summary=guard_err,
            )

        # 3. Compiler / Test / ArchUnit / PMD deterministic build gate
        print(f"[VERIFIER][BUILD] Running verification gate '{request.gate}'...", flush=True)
        ok_build, build_err = self.verifier.verify_build(repo_path, gate=request.gate)
        if not ok_build:
            return VerificationReport(
                passed=False,
                stage="build",
                error_summary=build_err,
            )

        return VerificationReport(
            passed=True,
            stage="passed",
            error_summary="",
        )
