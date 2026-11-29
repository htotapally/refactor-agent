import asyncio
import re
from pathlib import Path
from ..llm_router import TieredLLMRouter
from ..models import RefactorPolicy
from .contracts import (
    ArchitecturePlan,
    ExecutionReport,
    KnowledgeQuery,
    RescueEpisode,
    VerificationRequest,
)
from .retriever_agent import KnowledgeRetrieverAgent
from .verifier_agent import BuildVerificationAgent


class CodeTransformerAgent:
    name = "code-transformer-agent"

    def __init__(
        self,
        policy: RefactorPolicy,
        verifier_agent: BuildVerificationAgent,
        router: TieredLLMRouter,
        retriever: KnowledgeRetrieverAgent,
    ):
        self.policy = policy
        self.verifier_agent = verifier_agent
        self.router = router
        self.retriever = retriever

    def _discover_source_files(self, repo_path: Path) -> list[Path]:
        found: list[Path] = []
        for root_rel in self.policy.source_roots:
            root = repo_path / root_rel
            if not root.exists():
                continue
            for p in sorted(root.rglob("*")):
                if any(part in self.policy.ignore_dirs for part in p.parts):
                    continue
                if p.is_file() and p.name not in self.policy.ignore_files:
                    found.append(p)
        return found

    def _extract_code_block(self, raw: str) -> str:
        lang = re.escape(self.policy.language)
        m = re.search(rf"```{lang}\s*(.*?)```", raw, flags=re.DOTALL | re.IGNORECASE)
        if m:
            return m.group(1).strip() + "\n"
        m = re.search(r"```\s*(.*?)```", raw, flags=re.DOTALL)
        return (m.group(1).strip() + "\n") if m else ""

    async def _generate_target_file(
        self,
        repo_path: Path,
        target_rel: str,
        task_instructions: str,
        tier: str,
        use_rag: bool,
    ) -> None:
        target_path = repo_path / target_rel
        target_path.parent.mkdir(parents=True, exist_ok=True)

        ctx_blocks: list[str] = []
        if use_rag:
            knowledge = await self.retriever.retrieve(
                KnowledgeQuery(
                    domain_pack=self.policy.language,
                    repo_dir=str(repo_path),
                    query=f"{target_rel}\n{task_instructions}",
                    exclude_file=target_rel,
                    top_k=6 if tier == "frontier" else 12,
                )
            )
            ctx_blocks.extend(knowledge.convention_blocks)
        elif (repo_path / "CONVENTIONS.md").exists():
            ctx_blocks.append(f"--- CONVENTIONS.md ---\n{(repo_path / 'CONVENTIONS.md').read_text(encoding='utf-8-sig')}")

        for manifest_rel in getattr(self.policy, "context_manifests", []):
            manifest_path = repo_path / manifest_rel
            if manifest_path.exists():
                ctx_blocks.append(f"--- {manifest_rel} ---\n{manifest_path.read_text(encoding='utf-8-sig')}")

        for existing in self._discover_source_files(repo_path):
            rel_posix = existing.relative_to(repo_path).as_posix()
            if rel_posix != target_rel and rel_posix.startswith("src/main/"):
                ctx_blocks.append(f"--- {rel_posix} ---\n{existing.read_text(encoding='utf-8-sig')}")

        current_code = target_path.read_text(encoding="utf-8-sig") if target_path.exists() else ""
        current_section = f"Current content of {target_rel}:\n{current_code}\n\n" if current_code else ""

        prompt = (
            f"You are a principal {self.policy.language} software architect.\n"
            f"Target file: {target_rel} (top-level public type MUST match filename '{target_path.stem}')\n\n"
            f"Context files:\n" + "\n\n".join(ctx_blocks) + "\n\n"
            f"{current_section}"
            f"Task:\n{task_instructions}\n\n"
            f"CRITICAL: Output ONLY a single fenced ```{self.policy.language} code block containing the complete, compilable file for {target_rel} "
            f"(replacing its previous contents entirely—never duplicate declarations). No explanations."
        )
        raw = await self.router.chat([{"role": "user", "content": prompt}], tier=tier)
        code = self._extract_code_block(raw)
        if code:
            target_path.write_text(code, encoding="utf-8")
            print(f"[TRANSFORMER][WROTE] {target_rel} ({len(code.splitlines())} lines) via {tier}", flush=True)
        else:
            print(f"[TRANSFORMER][WARN] No ```{self.policy.language} block returned for {target_rel} via {tier}", flush=True)

    async def run(
        self,
        plan: ArchitecturePlan,
        max_attempts: int = 3,
        start_step: int = 1,
        use_rag: bool = True,
    ) -> ExecutionReport:
        repo_path = Path(plan.repo_dir)
        all_modified: list[str] = []
        rescue_episodes: list[RescueEpisode] = []
        steps_completed = 0
        last_errs = ""

        for step in plan.steps:
            if step.step < start_step:
                steps_completed += 1
                continue

            print(f"\n=== STEP {step.step}/{len(plan.steps)}: {step.name} (gate: {step.gate}) ===", flush=True)
            last_errs = ""
            first_err = ""
            first_failed_tier = ""
            passed = False

            for attempt in range(1, max_attempts + 1):
                tier = "edge" if attempt == 1 else ("heavy" if attempt == 2 else "frontier")
                print(f"[TRANSFORMER][ATTEMPT {attempt}/{max_attempts}] Tier={tier} | Targets={step.targets}", flush=True)

                for idx, tf in enumerate(step.targets):
                    if idx > 0 and tier == "frontier":
                        await asyncio.sleep(2.0)

                    base_instr = step.instructions.get(tf, "")
                    if last_errs:
                        hint = ""
                        if use_rag:
                            k = await self.retriever.retrieve(
                                KnowledgeQuery(
                                    domain_pack=self.policy.language,
                                    repo_dir=str(repo_path),
                                    query=tf,
                                    top_k=4,
                                    include_episodic_hints=True,
                                    error_context=last_errs,
                                )
                            )
                            hint = k.episodic_hint
                        if hint:
                            print(f"[RETRIEVER][MEMORY] Found relevant fix hint:\n{hint}", flush=True)
                        instr = (
                            f"{base_instr}\n\n"
                            f"Previous attempt failed verification with:\n{last_errs}\n"
                            f"{f'Historical fix hint:\n{hint}\n' if hint else ''}"
                            f"Fix every issue above cleanly."
                        )
                    else:
                        instr = base_instr

                    await self._generate_target_file(repo_path, tf, instr, tier=tier, use_rag=use_rag)

                ver_report = await self.verifier_agent.run(
                    VerificationRequest(
                        domain_pack=self.policy.language,
                        repo_dir=str(repo_path),
                        targets=step.targets,
                        gate=step.gate,
                        use_rag=use_rag,
                    )
                )
                if ver_report.passed:
                    print(f"[PASS] Step {step.step} ({step.name}) passed '{step.gate}' on attempt {attempt}!", flush=True)
                    if attempt > 1 and first_err:
                        rescue_episodes.append(
                            RescueEpisode(
                                step_num=step.step,
                                step_name=step.name,
                                gate=step.gate,
                                targets=list(step.targets),
                                failed_tier=first_failed_tier or "edge",
                                rescued_by_tier=tier,
                                first_error=first_err,
                                final_instructions=" ".join(step.instructions.values()),
                            )
                        )
                    all_modified.extend(step.targets)
                    steps_completed += 1
                    passed = True
                    break

                if attempt == 1:
                    first_err = ver_report.error_summary
                    first_failed_tier = tier
                last_errs = ver_report.error_summary
                print(
                    f"[RETRY] Step {step.step} attempt {attempt} failed {ver_report.stage}:\n{ver_report.error_summary}",
                    flush=True,
                )

            if not passed:
                print(f"[STOPPED] Step {step.step} ({step.name}) failed after {max_attempts} attempts.", flush=True)
                return ExecutionReport(
                    repo_dir=plan.repo_dir,
                    goal=plan.goal,
                    success=False,
                    steps_completed=steps_completed,
                    total_steps=len(plan.steps),
                    modified_files=sorted(set(all_modified)),
                    rescue_episodes=rescue_episodes,
                    last_error=last_errs,
                )

        return ExecutionReport(
            repo_dir=plan.repo_dir,
            goal=plan.goal,
            success=True,
            steps_completed=steps_completed,
            total_steps=len(plan.steps),
            modified_files=sorted(set(all_modified)),
            rescue_episodes=rescue_episodes,
        )
