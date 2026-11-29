import os
import re
import subprocess
from pathlib import Path
from ..models import RefactorPolicy, RegexRule
from .contracts import KnowledgeQuery, VerificationReport, VerificationRequest
from .retriever_agent import KnowledgeRetrieverAgent


class BuildVerificationAgent:
    """Autonomous deterministic gatekeeper agent for auto-healing, policy guardrails, and build gates."""

    name = "build-verification-agent"

    def __init__(
        self,
        policy: RefactorPolicy,
        retriever: KnowledgeRetrieverAgent | None = None,
    ):
        self.policy = policy
        self.retriever = retriever

    async def pre_build_heal(self, repo_path: Path, expected_files: list[str], use_rag: bool = True) -> None:
        # Ensure EVERY main Java file has a valid package declaration matching its path
        main_java = repo_path / "src/main/java"
        if main_java.exists():
            for jf in main_java.rglob("*.java"):
                rel_p = jf.relative_to(repo_path).as_posix()
                pkg_dir = Path(rel_p[len("src/main/java/"):]).parent.as_posix()
                expected_pkg = pkg_dir.replace("/", ".")
                txt = jf.read_text(encoding="utf-8-sig")
                if expected_pkg and expected_pkg != "." and not re.search(r"^\s*package\s+[\w.]+\s*;", txt, re.MULTILINE):
                    jf.write_text(f"package {expected_pkg};\n\n" + txt.lstrip(), encoding="utf-8")
    
        pp = self.policy.java_post_processors
        for rel in expected_files:
            p = repo_path / rel
            if not p.exists() or p.suffix != ".java":
                continue
            s = p.read_text(encoding="utf-8-sig")
            rel_posix = rel.replace("\\", "/")

            # 1. Deterministically ensure package declaration matches directory path
            for root_prefix in ("src/main/java/", "src/test/java/"):
                if rel_posix.startswith(root_prefix):
                    pkg_dir = Path(rel_posix[len(root_prefix):]).parent.as_posix()
                    expected_pkg = pkg_dir.replace("/", ".")
                    if expected_pkg and expected_pkg != "." and not re.search(r"^\s*package\s+[\w.]+\s*;", s, re.MULTILINE):
                        s = f"package {expected_pkg};\n\n" + s.lstrip()
                        p.write_text(s, encoding="utf-8")
                    break

            if pp.normalize_top_level_type:
                m_type = re.search(r"\bpublic\s+(?:final\s+|abstract\s+)?(?:class|interface|record|enum)\s+(\w+)", s)
                if m_type and m_type.group(1) != p.stem:
                    wrong = m_type.group(1)
                    s = re.sub(rf"\b{re.escape(wrong)}\b", p.stem, s)
                    p.write_text(s, encoding="utf-8")

            if "repository/" in rel_posix:
                cleaned = re.sub(r"\s+throws\s+SQLException\b", "", s)
                cleaned = "\n".join(
                    ln for ln in cleaned.splitlines()
                    if ln.strip() != "import java.sql.SQLException;"
                ) + "\n"
                if cleaned != s:
                    s = cleaned
                    p.write_text(s, encoding="utf-8")

            if "src/test/java" in rel_posix:
                updated = s
                for rep in pp.test_replacements:
                    updated = re.sub(rep.pattern, rep.replacement, updated)
                if updated != s:
                    p.write_text(updated, encoding="utf-8")

        if pp.fix_imports_via_rag:
            await self._auto_fix_imports(repo_path, use_rag=use_rag)

    async def _auto_fix_imports(self, repo_path: Path, use_rag: bool) -> None:
        src_root = repo_path / "src"
        if not src_root.exists():
            return

        local_types: dict[str, str] = {}
        base_pkg = self.policy.default_base_package
        all_files = list(src_root.rglob("*.java"))
        for jf in all_files:
            text = jf.read_text(encoding="utf-8-sig")
            pkg_m = re.search(r"^\s*package\s+([\w.]+)\s*;", text, re.MULTILINE)
            type_m = re.search(
                rf"\bpublic\s+(?:final\s+|abstract\s+)?(?:class|interface|record|enum)\s+({re.escape(jf.stem)})\b",
                text,
            )
            
            if pkg_m and type_m:
                local_types[type_m.group(1)] = f"{pkg_m.group(1)}.{type_m.group(1)}"

        candidate_symbols: set[str] = set()
        for jf in all_files:
            if jf.name in self.policy.ignore_files:
                continue
            body = jf.read_text(encoding="utf-8-sig")
            candidate_symbols.update(re.findall(r"\b([A-Z][A-Za-z0-9_]*)\b", body))
            candidate_symbols.update(re.findall(r"\b([a-z][A-Za-z0-9_]*)\(", body))

        preferred: dict[str, str] = {}
        static_imports: dict[str, str] = {}
        if use_rag and self.retriever is not None and candidate_symbols:
            knowledge = await self.retriever.retrieve(
                KnowledgeQuery(
                    domain_pack=self.policy.language,
                    repo_dir=str(repo_path),
                    query="Canonical Java imports for: " + ", ".join(sorted(candidate_symbols)[:60]),
                    top_k=15,
                )
            )
            for block in knowledge.convention_blocks:
                for key, fqn in re.findall(r"`([A-Za-z0-9_]+)`:\s*`import\s+([\w.]+);`", block):
                    if not fqn.startswith(f"{base_pkg}."):
                        preferred[key] = fqn
                for call_prefix, stmt in re.findall(r"`([A-Za-z0-9_]+\()`:\s*`(import\s+static\s+[\w.*]+;)`", block):
                    static_imports[call_prefix] = stmt

        pp = self.policy.java_post_processors
        for jf in all_files:
            if jf.name in self.policy.ignore_files:
                continue
            content = jf.read_text(encoding="utf-8-sig")
            for prefix in pp.strip_import_prefixes:
                if f"import {prefix}" in content:
                    content = "\n".join(
                        l for l in content.splitlines() if not l.strip().startswith(f"import {prefix}")
                    ) + "\n"
                    jf.write_text(content, encoding="utf-8")

            if any(token in content for token in pp.skip_import_fix_if_contains):
                continue

            lines = content.splitlines()
            pkg_idx = next((i for i, l in enumerate(lines) if l.strip().startswith("package ")), -1)
            if pkg_idx == -1:
                continue

            raw_imports = [l.strip() for l in lines if l.strip().startswith("import ")]
            valid_local_stmts = {f"import {fqn};" for fqn in local_types.values()}
            existing_imports = {
                imp for imp in raw_imports
                if not (imp.startswith(f"import {base_pkg}.") and imp not in valid_local_stmts)
            }
            stripped_bad = len(existing_imports) < len(raw_imports)

            body_text = "\n".join(l for l in lines if not l.strip().startswith(("package ", "import ")))
            new_imports = set()
            for sym, fqn in {**preferred, **local_types}.items():
                stmt = f"import {fqn};"
                if re.search(rf"\b{re.escape(sym)}\b", body_text) and stmt not in existing_imports:
                    new_imports.add(stmt)

            for call_prefix, stmt in static_imports.items():
                if call_prefix in body_text and stmt not in existing_imports:
                    new_imports.add(stmt)

            if new_imports or stripped_bad:
                insert_pos = pkg_idx + 1
                while insert_pos < len(lines) and (
                    lines[insert_pos].strip() == "" or lines[insert_pos].strip().startswith("import ")
                ):
                    insert_pos += 1
                merged = (
                    lines[:pkg_idx + 1]
                    + [""]
                    + sorted(existing_imports | new_imports)
                    + [""]
                    + lines[insert_pos:]
                )
                jf.write_text("\n".join(merged) + "\n", encoding="utf-8")

    def _eval_rules(self, path_posix: str, src: str, rules: list[RegexRule]) -> str | None:
        for rule in rules:
            if rule.when_contains and rule.when_contains not in src:
                continue
            if rule.when_regex and not re.search(rule.when_regex, src):
                continue
            if rule.pattern:
                matched = bool(re.search(rule.pattern, src))
                if matched != rule.must_match:
                    return f"[{path_posix}] {rule.message}"
            for req_sub in rule.must_also_contain:
                if req_sub not in src:
                    return f"[{path_posix}] {rule.message}"
            if rule.ordered_substrings:
                positions = [src.find(sub) for sub in rule.ordered_substrings]
                if any(pos == -1 for pos in positions) or positions != sorted(positions):
                    return f"[{path_posix}] {rule.message}"
        return None

    def verify_guardrails(self, repo_path: Path, expected_files: list[str]) -> tuple[bool, str]:
        missing = [f for f in expected_files if not (repo_path / f).exists()]
        if missing:
            return False, "Model did not generate expected files: " + ", ".join(missing)

        if self.policy.guardrails.require_public_top_level_type:
            main_root = repo_path / "src/main/java"
            if main_root.exists():
                empty_files = [
                    p.relative_to(repo_path).as_posix()
                    for p in main_root.rglob("*.java")
                    if not re.search(
                        r"\bpublic\s+(?:final\s+|abstract\s+)?(?:class|interface|record|enum)\s+\w+",
                        p.read_text(encoding="utf-8-sig"),
                    )
                ]
                if empty_files:
                    return False, "Missing public class/interface/record in: " + ", ".join(empty_files)

        for rel in expected_files:
            p = repo_path / rel
            if not p.exists():
                continue
            src = p.read_text(encoding="utf-8-sig")
            posix_rel = p.relative_to(repo_path).as_posix()
            rules = (
                self.policy.guardrails.test_rules
                if "src/test/java" in posix_rel
                else self.policy.guardrails.main_rules
            )
            err = self._eval_rules(posix_rel, src, rules)
            if err:
                return False, err

        return True, "All policy guardrails passed."

    def verify_build(self, repo_path: Path, gate: str) -> tuple[bool, str]:
        base_cmd = self.policy.build.windows_cmd if os.name == "nt" else self.policy.build.unix_cmd
        gate_args = self.policy.build.gates.get(gate, [gate])
        cmd = [*base_cmd, *gate_args]

        res = subprocess.run(
            cmd,
            cwd=repo_path,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=self.policy.build.timeout_seconds,
        )
        if res.returncode == 0:
            return True, ""

        combined = (res.stdout + "\n" + res.stderr).splitlines()
        markers = self.policy.build.error_markers
        errs = [ln for ln in combined if any(m in ln for m in markers)]
        if not errs:
            errs = [ln for ln in combined if ln.strip()][-25:]
        return False, "\n".join(errs[:25])

    async def run(self, request: VerificationRequest) -> VerificationReport:
        repo_path = Path(request.repo_dir).resolve()

        if self.retriever is not None:
            self.policy = self.retriever.get_live_policy(request.domain_pack)

        await self.pre_build_heal(repo_path, request.targets, use_rag=request.use_rag)

        ok_guard, guard_err = self.verify_guardrails(repo_path, request.targets)
        if not ok_guard:
            return VerificationReport(passed=False, stage="guardrails", error_summary=guard_err)

        print(f"[VERIFIER][BUILD] Running verification gate '{request.gate}'...", flush=True)
        ok_build, build_err = self.verify_build(repo_path, gate=request.gate)
        if not ok_build:
            return VerificationReport(passed=False, stage="build", error_summary=build_err)

        return VerificationReport(passed=True, stage="passed", error_summary="")
