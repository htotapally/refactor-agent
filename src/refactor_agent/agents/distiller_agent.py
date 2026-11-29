from ..llm_router import TieredLLMRouter
from ..models import RefactorPolicy, RefactorResult
from .contracts import ExecutionReport, LearningArtifact, RescueEpisode
from .curator_agent import KnowledgeCuratorAgent


class RuleDistillerAgent:
    name = "rule-distiller-agent"

    def __init__(
        self,
        policy: RefactorPolicy,
        router: TieredLLMRouter,
        curator: KnowledgeCuratorAgent,
    ):
        self.policy = policy
        self.router = router
        self.curator = curator

    async def run(self, execution: ExecutionReport, use_rag: bool = True) -> RefactorResult:
        if use_rag and execution.rescue_episodes:
            for ep in execution.rescue_episodes:
                lesson = (
                    f"When {ep.gate} fails on {ep.targets} ({ep.failed_tier} -> {ep.rescued_by_tier}) "
                    f"with: {ep.first_error[:400]} -> Fix by ensuring: {ep.final_instructions[:400]}"
                )
                await self.curator.commit_learning(
                    LearningArtifact(
                        domain_pack=self.policy.language,
                        repo_dir=execution.repo_dir,
                        category="episodic_fix",
                        source_tier=ep.rescued_by_tier,
                        trigger_signature=ep.first_error[:400],
                        rule_or_lesson=lesson,
                        targets=ep.targets,
                    )
                )

                # When Frontier rescues a local failure, distill a reusable guardrail rule via KnowledgeCuratorAgent
                if ep.rescued_by_tier == "frontier":
                    await self._distill_frontier_guardrail(execution.repo_dir, ep)

        if not execution.success:
            return RefactorResult(
                success=False,
                steps_completed=execution.steps_completed,
                total_steps=execution.total_steps,
                modified_files=execution.modified_files,
                summary=f"Stopped at Step {execution.steps_completed + 1} after max attempts.",
                last_error=execution.last_error,
            )

        print(f"\n[SUCCESS] Completed all {execution.total_steps} refactoring steps cleanly!", flush=True)
        return RefactorResult(
            success=True,
            steps_completed=execution.steps_completed,
            total_steps=execution.total_steps,
            modified_files=execution.modified_files,
            summary=f"Completed all {execution.total_steps} refactoring steps cleanly.",
        )

    async def _distill_frontier_guardrail(self, repo_dir: str, ep: RescueEpisode) -> None:
        prompt = (
            f"You are a principal {self.policy.language} static-analysis rule author.\n"
            f"A local model failed gate '{ep.gate}' on {ep.targets} with error:\n{ep.first_error[:800]}\n\n"
            f"It succeeded after applying:\n{ep.final_instructions[:800]}\n\n"
            "Write ONE concise bullet-point architectural guardrail rule (max 2 sentences) that prevents this error on future files."
        )
        rule_line = (await self.router.chat([{"role": "user", "content": prompt}], tier="frontier")).strip()
        await self.curator.commit_learning(
            LearningArtifact(
                domain_pack=self.policy.language,
                repo_dir=repo_dir,
                category="promoted_guardrail",
                source_tier="frontier",
                trigger_signature=ep.first_error[:400],
                rule_or_lesson=rule_line,
                targets=ep.targets,
            )
        )
