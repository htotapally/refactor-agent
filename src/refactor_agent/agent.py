# src/refactor_agent/agent.py
import json
import re
from pathlib import Path
from .llm_router import TieredLLMRouter
from .memory_client import MemoryClient
from .models import PlanStep, RefactorPolicy, RefactorResult
from .verification import VerificationFacade

class RefactorAgent:
    def __init__(
        self,
        policy: RefactorPolicy,
        verifier: VerificationFacade,
        router: TieredLLMRouter,
        memory: MemoryClient,
    ):
        self.policy = policy
        self.verifier = verifier
        self.router = router
        self.memory = memory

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

    def _detect_base_package_path(self, repo_path: Path) -> str:
        main_java = repo_path / "src/main/java"
        if main_java.exists():
            for jf in sorted(main_java.rglob("*.java")):
                txt = jf.read_text(encoding="utf-8-sig")
                m = re.search(r"^\s*package\s+([\w.]+)\s*;", txt, re.MULTILINE)
                if m:
                    return m.group(1).replace(".", "/")
        return self.policy.default_base_package.replace(".", "/")

    async def bootstrap_frontier_rules(self, repo_path: Path, goal: str, use_rag: bool = True) -> None:
        """Uses Frontier model (Groq) once to extract repo conventions & canonical imports into Milvus."""
        print("[BOOTSTRAP] Analyzing repository with Frontier tier to extract rules & canonical imports...", flush=True)
        inspection_blocks: list[str] = []

        for manifest_rel in getattr(self.policy, "context_manifests", []):
            mp = repo_path / manifest_rel
            if mp.exists():
                inspection_blocks.append(f"=== {manifest_rel} ===\n{mp.read_text(encoding='utf-8-sig')[:2500]}")

        arch_test = repo_path / "src/test/java/com/example/demo/architecture/ArchitectureGuardrailTest.java"
        if arch_test.exists():
            inspection_blocks.append(f"=== ArchitectureGuardrailTest.java ===\n{arch_test.read_text(encoding='utf-8-sig')[:3000]}")

        main_sources = [
            s for s in self._discover_source_files(repo_path)
            if s.relative_to(repo_path).as_posix().startswith("src/main/")
        ]
        for src in main_sources[:5]:
            rel_posix = src.relative_to(repo_path).as_posix()
            inspection_blocks.append(f"=== {rel_posix} ===\n{src.read_text(encoding='utf-8-sig')[:2500]}")

        prompt = (
            f"You are a principal {self.policy.language} architect.\n"
            f"Goal: {goal}\n"
            "Inspect the build manifest, guardrail tests, and source files below. Extract a concise Markdown reference sheet of:\n"
            "1. Architectural & package boundary rules (including any ArchUnit/PMD constraints).\n"
            "2. Exact canonical imports formatted strictly as:\n"
            "   - `SimpleName`: `import full.package.SimpleName;`\n"
            "   - `staticMethod(`: `import static full.package.Class.staticMethod;`\n"
            "3. Required annotations, constructor injection, and exception handling patterns.\n\n"
            + "\n\n".join(inspection_blocks)
        )
        discovered_md = await self.router.chat([{"role": "user", "content": prompt}], tier="frontier")

        policy_dir = Path(__file__).resolve().parents[2] / "policies"        
        policy_dir.mkdir(parents=True, exist_ok=True)
        discovered_file = policy_dir / "DISCOVERED_RULES.md"
        discovered_file.write_text(discovered_md.strip() + "\n", encoding="utf-8")
        print(f"[BOOTSTRAP] Saved discovered rules to {discovered_file}", flush=True)

        if use_rag:
            await self.memory.ensure_workspace_indexed(repo_path, ["DISCOVERED_RULES.md"])
            print("[BOOTSTRAP] Uploaded DISCOVERED_RULES.md into Milvus RAG cache.", flush=True)

            
    async def generate_plan(
        self,
        repo_path: Path,
        goal: str,
        replan: bool = False,
        planner_tier: str = "heavy",
    ) -> list[PlanStep]:
        plan_file = repo_path / "refactor_plan.json"
        if plan_file.exists() and not replan:
            raw_steps = json.loads(plan_file.read_text(encoding="utf-8"))
            print(f"[PLANNER] Loaded existing {len(raw_steps)}-step plan from {plan_file}", flush=True)
            return [PlanStep(**s) for s in raw_steps]

        print(f"[PLANNER] Generating architecture plan via {planner_tier} tier...", flush=True)
        conventions_blocks = await self.memory.rag_search_blocks(
            f"{self.policy.language} architecture conventions", top_k=12
        )
        if not conventions_blocks and (repo_path / "CONVENTIONS.md").exists():
            conventions_blocks.append((repo_path / "CONVENTIONS.md").read_text(encoding="utf-8-sig"))

        candidate_files = [
            p for p in self._discover_source_files(repo_path)
            if p.relative_to(repo_path).as_posix().startswith("src/main/")
        ]
        candidate_dump = "\n\n".join(
            f"=== {p.relative_to(repo_path).as_posix()} ===\n{p.read_text(encoding='utf-8-sig')[:4000]}"
            for p in candidate_files[:8]
        )

        prompt = self.policy.planner_prompt_template.format(
            goal=goal,
            conventions="\n\n".join(conventions_blocks),
            candidate_sources=candidate_dump,
        )
        raw = await self.router.chat([{"role": "user", "content": prompt}], tier=planner_tier)
        fence = re.search(r"```(?:json)?\s*(\[\s*\{.*?\}\s*\])\s*```", raw, flags=re.DOTALL | re.IGNORECASE)
        if fence:
            json_blob = fence.group(1)
        else:
            m = re.search(r"\[\s*\{.*\}\s*\]", raw, flags=re.DOTALL)
            if not m:
                raise ValueError(f"Planner failed to return a JSON array:\n{raw[:500]}")
            json_blob = m.group(0)

        raw_steps = json.loads(json_blob)
        base_pkg_path = self._detect_base_package_path(repo_path)

        steps: list[PlanStep] = []
        for st in raw_steps:
            fixed_targets: list[str] = []
            fixed_instr: dict[str, str] = {}
            for t in st.get("targets", []):
                norm = t.replace("\\", "/")
                if not norm.startswith("src/"):
                    if norm.startswith("test/"):
                        norm = f"src/test/java/{base_pkg_path}/" + norm[5:]
                    else:
                        norm = f"src/main/java/{base_pkg_path}/" + norm
                fixed_targets.append(norm)
                fixed_instr[norm] = st.get("instructions", {}).get(t, "")
            st["targets"] = fixed_targets
            st["instructions"] = fixed_instr
            steps.append(PlanStep(**st))

        plan_file.write_text(json.dumps([s.model_dump() for s in steps], indent=2), encoding="utf-8")
        print(f"[PLANNER] Saved {len(steps)}-step plan to {plan_file}", flush=True)
        return steps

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

        ctx_blocks = (
            await self.memory.rag_search_blocks(
                f"{target_rel}\n{task_instructions}", exclude_file=target_rel, top_k=12
            )
            if use_rag
            else []
        )
        if not ctx_blocks and (repo_path / "CONVENTIONS.md").exists():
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
            print(f"[WROTE] {target_rel} ({len(code.splitlines())} lines) via {tier}", flush=True)
        else:
            print(f"[WARN] No ```{self.policy.language} block returned for {target_rel} via {tier}", flush=True)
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
        repo_path = Path(repo_dir).resolve()
        if bootstrap_frontier:
            await self.bootstrap_frontier_rules(repo_path, goal=goal, use_rag=use_rag)

        if use_rag:
            print("[MILVUS-RAG] Ensuring workspace conventions & rules are indexed...", flush=True)
            targets = list(self.policy.index_targets)
            if (Path(__file__).resolve().parents[2] / "policies" / "DISCOVERED_RULES.md").exists():
                targets.append("DISCOVERED_RULES.md")
            await self.memory.ensure_workspace_indexed(repo_path, targets)

        planner_tier = "frontier"
        steps = await self.generate_plan(
            repo_path,
            goal=goal,
            replan=(replan or bootstrap_frontier),
            planner_tier=planner_tier,
        )
        all_modified: list[str] = []
        steps_completed = 0
        last_errs = ""

        for step in steps:
            if step.step < start_step:
                steps_completed += 1
                continue

            print(f"\n=== STEP {step.step}/{len(steps)}: {step.name} (gate: {step.gate}) ===", flush=True)
            last_errs = ""
            first_err = ""
            passed = False

            for attempt in range(1, max_attempts + 1):
                tier = "edge" if attempt == 1 else ("heavy" if attempt == 2 else "frontier")
                print(f"[ATTEMPT {attempt}/{max_attempts}] Tier={tier} | Targets={step.targets}", flush=True)

                for tf in step.targets:
                    base_instr = step.instructions.get(tf, "")
                    if last_errs:
                        hint = await self.memory.search_memory(last_errs) if use_rag else ""
                        if hint:
                            print(f"[MILVUS-MEMORY] Found relevant fix hint:\n{hint}", flush=True)
                        instr = (
                            f"{base_instr}\n\n"
                            f"Previous attempt failed verification with:\n{last_errs}\n"
                            f"{f'Historical fix hint:\n{hint}\n' if hint else ''}"
                            f"Fix every issue above cleanly."
                        )
                    else:
                        instr = base_instr

                    await self._generate_target_file(repo_path, tf, instr, tier=tier, use_rag=use_rag)

                await self.verifier.pre_build_heal(repo_path, step.targets, use_rag=use_rag)

                ok_guard, guard_err = self.verifier.verify_guardrails(repo_path, step.targets)
                if not ok_guard:
                    if attempt == 1:
                        first_err = guard_err
                    last_errs = guard_err
                    print(f"[RETRY] Step {step.step} attempt {attempt} failed guardrails:\n{guard_err}", flush=True)
                    continue

                print(f"[BUILD] Running verification gate '{step.gate}'...", flush=True)
                ok_build, build_err = self.verifier.verify_build(repo_path, gate=step.gate)
                if ok_build:
                    print(f"[PASS] Step {step.step} ({step.name}) passed '{step.gate}' on attempt {attempt}!", flush=True)
                    if attempt > 1 and first_err and use_rag:
                        summary_instr = " ".join(step.instructions.values())
                        await self.memory.save_memory(
                            f"When {step.gate} fails on {step.targets} with: {first_err[:400]} "
                            f"-> Fix by ensuring: {summary_instr[:400]}"
                        )
                        print("[MILVUS-MEMORY] Committed verified fix lesson to episodic memory.", flush=True)
                    all_modified.extend(step.targets)
                    steps_completed += 1
                    passed = True
                    break

                if attempt == 1:
                    first_err = build_err
                last_errs = build_err
                print(f"[RETRY] Step {step.step} attempt {attempt} failed '{step.gate}':\n{build_err}", flush=True)

            if not passed:
                print(f"[STOPPED] Step {step.step} ({step.name}) failed after {max_attempts} attempts.", flush=True)
                return RefactorResult(
                    success=False,
                    steps_completed=steps_completed,
                    total_steps=len(steps),
                    modified_files=sorted(set(all_modified)),
                    summary=f"Stopped at Step {step.step} ({step.name}) after {max_attempts} attempts.",
                    last_error=last_errs,
                )

        print(f"\n[SUCCESS] Completed all {len(steps)} refactoring steps cleanly!", flush=True)
        return RefactorResult(
            success=True,
            steps_completed=steps_completed,
            total_steps=len(steps),
            modified_files=sorted(set(all_modified)),
            summary=f"Completed all {len(steps)} refactoring steps cleanly.",
        )
