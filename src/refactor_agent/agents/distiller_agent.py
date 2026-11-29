import json
import re
from pathlib import Path
from ..llm_router import TieredLLMRouter
from ..models import RefactorPolicy, RefactorResult
from ..policy_store import DynamicPolicyEntry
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

                # Goal 3: Automatically distill & promote a dynamic policy rule whenever Frontier rescues a local failure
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
        is_test = any("src/test/" in t for t in ep.targets)
        default_scope = "test_rules" if is_test else "main_rules"

        prompt = (
            f"You are a principal {self.policy.language} static-analysis rule author.\n"
            f"A local model failed gate '{ep.gate}' on {ep.targets} with error:\n{ep.first_error[:800]}\n\n"
            f"It succeeded after Frontier intervention with instructions:\n{ep.final_instructions[:800]}\n\n"
            "Distill ONE generalizable guardrail rule to prevent this error in future steps and repositories.\n"
            "Output ONLY a single JSON object with keys:\n"
            '- "rule_id": kebab-case string (e.g. "no-mocking-domain-exceptions")\n'
            f'- "target_scope": "{default_scope}" (if enforceable by regex) OR "prompt_guideline" (if semantic)\n'
            '- "description": concise 1-2 sentence explanation for developers and LLMs\n'
            '- "rule_payload": if regex rule, {"id": "<same rule_id>", "pattern": "<python-regex>", "must_match": false, "message": "<description>"}; if prompt_guideline, {}'
        )
        raw = await self.router.chat([{"role": "user", "content": prompt}], tier="frontier")
        m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        if not m:
            return
        try:
            data = json.loads(m.group(0))
            entry = DynamicPolicyEntry(
                rule_id=data["rule_id"],
                domain_pack=self.policy.language,
                target_scope=data.get("target_scope", "prompt_guideline"),
                source="frontier_learned",
                active=True,
                rule_payload=data.get("rule_payload", {}),
                description=data.get("description", ""),
            )
            # Safety check: if regex rule, ensure it does NOT trigger a false positive on the rescued file
            pat = entry.rule_payload.get("pattern")
            if pat and entry.target_scope in ("main_rules", "test_rules"):
                compiled = re.compile(pat)
                must_match = bool(entry.rule_payload.get("must_match", False))
                for rel in ep.targets:
                    p = Path(repo_dir) / rel
                    if p.exists() and bool(compiled.search(p.read_text(encoding="utf-8-sig"))) != must_match:
                        # Downgrade to prompt_guideline if regex would reject the valid rescued code
                        entry.target_scope = "prompt_guideline"
                        entry.rule_payload = {}
                        break

            await self.curator.commit_learning(
                LearningArtifact(
                    domain_pack=self.policy.language,
                    repo_dir=repo_dir,
                    category="promoted_guardrail",
                    source_tier="frontier",
                    trigger_signature=ep.first_error[:400],
                    rule_or_lesson=entry.model_dump_json(),
                    targets=ep.targets,
                )
            )
        except Exception as exc:
            print(f"[DISTILLER][WARN] Could not parse learned guardrail JSON: {exc}", flush=True)
