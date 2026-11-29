import re
from pathlib import Path
from ..llm_router import TieredLLMRouter
from ..models import RefactorPolicy
from .contracts import LearningArtifact, ScoutReport
from .curator_agent import KnowledgeCuratorAgent


class RepoScoutAgent:
    name = "repo-scout-agent"

    def __init__(
        self,
        policy: RefactorPolicy,
        router: TieredLLMRouter,
        curator: KnowledgeCuratorAgent,
    ):
        self.policy = policy
        self.router = router
        self.curator = curator

    def discover_source_files(self, repo_path: Path) -> list[Path]:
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

    def detect_base_package_path(self, repo_path: Path) -> str:
        main_java = repo_path / "src/main/java"
        if main_java.exists():
            for jf in sorted(main_java.rglob("*.java")):
                txt = jf.read_text(encoding="utf-8-sig")
                m = re.search(r"^\s*package\s+([\w.]+)\s*;", txt, re.MULTILINE)
                if m:
                    return m.group(1).replace(".", "/")
        return self.policy.default_base_package.replace(".", "/")

    async def run(
        self,
        repo_dir: str,
        goal: str,
        bootstrap_frontier: bool = False,
        use_rag: bool = True,
    ) -> ScoutReport:
        repo_path = Path(repo_dir).resolve()
        policy_dir = Path(__file__).resolve().parents[3] / "policies"
        discovered_file = policy_dir / "DISCOVERED_RULES.md"

        if bootstrap_frontier:
            print("[SCOUT][BOOTSTRAP] Analyzing repository with Frontier tier to extract rules...", flush=True)
            inspection_blocks: list[str] = []

            for manifest_rel in getattr(self.policy, "context_manifests", []):
                mp = repo_path / manifest_rel
                if mp.exists():
                    inspection_blocks.append(f"=== {manifest_rel} ===\n{mp.read_text(encoding='utf-8-sig')[:2500]}")

            arch_test = repo_path / "src/test/java/com/example/demo/architecture/ArchitectureGuardrailTest.java"
            if arch_test.exists():
                inspection_blocks.append(f"=== ArchitectureGuardrailTest.java ===\n{arch_test.read_text(encoding='utf-8-sig')[:3000]}")

            main_sources = [
                s for s in self.discover_source_files(repo_path)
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
            await self.curator.commit_learning(
                LearningArtifact(
                    domain_pack=self.policy.language,
                    repo_dir=str(repo_path),
                    category="discovered_rule",
                    source_tier="bootstrap",
                    trigger_signature=f"bootstrap:{repo_path.name}",
                    rule_or_lesson=discovered_md.strip(),
                )
            )

        if use_rag:
            print("[SCOUT][CURATOR] Ensuring workspace conventions & rules are indexed...", flush=True)
            await self.curator.index_workspace(str(repo_path))

        candidates = [
            p.relative_to(repo_path).as_posix()
            for p in self.discover_source_files(repo_path)
            if p.relative_to(repo_path).as_posix().startswith("src/main/")
        ]
        return ScoutReport(
            repo_dir=str(repo_path),
            goal=goal,
            base_package_path=self.detect_base_package_path(repo_path),
            candidate_sources=candidates,
            discovered_rules_path=str(discovered_file) if discovered_file.exists() else None,
        )
