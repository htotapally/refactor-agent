import json
import re
from pathlib import Path
from ..llm_router import TieredLLMRouter
from ..models import PlanStep, RefactorPolicy
from .contracts import ArchitecturePlan, KnowledgeQuery, ScoutReport
from .retriever_agent import KnowledgeRetrieverAgent


class ArchitectPlannerAgent:
    name = "architect-planner-agent"

    def __init__(
        self,
        policy: RefactorPolicy,
        router: TieredLLMRouter,
        retriever: KnowledgeRetrieverAgent,
    ):
        self.policy = policy
        self.router = router
        self.retriever = retriever

    async def run(
        self,
        scout: ScoutReport,
        replan: bool = False,
        planner_tier: str = "frontier",
    ) -> ArchitecturePlan:
        repo_path = Path(scout.repo_dir)
        plan_file = repo_path / "refactor_plan.json"
        if plan_file.exists() and not replan:
            raw_steps = json.loads(plan_file.read_text(encoding="utf-8"))
            print(f"[PLANNER] Loaded existing {len(raw_steps)}-step plan from {plan_file}", flush=True)
            return ArchitecturePlan(
                repo_dir=scout.repo_dir,
                goal=scout.goal,
                steps=[PlanStep(**s) for s in raw_steps],
            )

        print(f"[PLANNER] Generating architecture plan via {planner_tier} tier...", flush=True)
        knowledge = await self.retriever.retrieve(
            KnowledgeQuery(
                domain_pack=self.policy.language,
                repo_dir=scout.repo_dir,
                query=f"{self.policy.language} architecture conventions",
                top_k=12,
            )
        )
        conventions_blocks = list(knowledge.convention_blocks)
        if knowledge.active_policy_rules:
            conventions_blocks.append(
                "--- Active Guardrail Rules ---\n" + "\n".join(knowledge.active_policy_rules)
            )

        candidate_dump = "\n\n".join(
            f"=== {rel} ===\n{(repo_path / rel).read_text(encoding='utf-8-sig')[:4000]}"
            for rel in scout.candidate_sources[:8]
        )

        prompt = self.policy.planner_prompt_template.format(
            goal=scout.goal,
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
        steps: list[PlanStep] = []
        for st in raw_steps:
            fixed_targets: list[str] = []
            fixed_instr: dict[str, str] = {}
            for t in st.get("targets", []):
                norm = t.replace("\\", "/")
                if not norm.startswith("src/"):
                    if norm.startswith("test/"):
                        norm = f"src/test/java/{scout.base_package_path}/" + norm[5:]
                    else:
                        norm = f"src/main/java/{scout.base_package_path}/" + norm
                fixed_targets.append(norm)
                fixed_instr[norm] = st.get("instructions", {}).get(t, "")
            st["targets"] = fixed_targets
            st["instructions"] = fixed_instr
            steps.append(PlanStep(**st))

        plan_file.write_text(json.dumps([s.model_dump() for s in steps], indent=2), encoding="utf-8")
        print(f"[PLANNER] Saved {len(steps)}-step plan to {plan_file}", flush=True)
        return ArchitecturePlan(repo_dir=scout.repo_dir, goal=scout.goal, steps=steps)
