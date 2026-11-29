import sys
import os
import re
import json
import shutil
import subprocess
import urllib.request
from pathlib import Path
from fix_imports import auto_fix_imports

os.environ["JAVA_HOME"] = r"C:\Users\htota\.p2\pool\plugins\org.eclipse.justj.openjdk.hotspot.jre.full.win32.x86_64_21.0.10.v20260205-0638\jre"

AIDER_BIN = r"C:\Users\htota\.local\bin\aider.exe"
assert Path(AIDER_BIN).exists(), f"Missing Aider binary: {AIDER_BIN}"
LOCAL_OLLAMA = "http://localhost:11434"
JETSON_OLLAMA = "http://192.168.1.171:11434"

PLANNER_MODEL = "qwen2.5-coder:14b"                    # Phase 0 on 64GB Workstation
EDGE_CODER_MODEL = "ollama/qwen2.5-coder:7b"  # Attempt 1 on Jetson GPU
HEAVY_CODER_MODEL = "ollama/qwen2.5-coder:14b"         # Attempt 2+ Escalation on 64GB Workstation

def sanitize():
    for f in Path(".").iterdir():
        if f.is_file() and f.suffix == "" and f.name not in ("mvnw", "LICENSE", "Dockerfile"):
            f.unlink(missing_ok=True)
    stray = Path("path/to")
    if stray.exists():
        for f in stray.rglob("*.java"):
            dest = Path(".") / f.relative_to(stray)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dest)
        shutil.rmtree("path", ignore_errors=True)

def run_maven(goal: str) -> tuple[bool, str]:
    sanitize()
    auto_fix_imports("src")
    empty_files = [
        p.as_posix() for p in Path("src/main/java").rglob("*.java")
        if not re.search(r"\bpublic\s+(?:final\s+|abstract\s+)?(?:class|interface|record|enum)\s+\w+", p.read_text(encoding="utf-8-sig"))
    ]
    if empty_files:
        return False, "Empty Java files missing public type declaration: " + ", ".join(empty_files)
    res = subprocess.run(["cmd", "/c", "mvnw.cmd", goal], capture_output=True, encoding="utf-8", errors="replace")
    if res.returncode == 0:
        return True, res.stdout
    errors = [
        line for line in (res.stdout + "\n" + res.stderr).splitlines()
        if line.startswith("[ERROR]") or "cannot find symbol" in line or "AssertionFailedError" in line or "violated" in line
    ]
    return False, "\n".join(errors[:25])

def generate_dynamic_plan() -> list[dict]:
    conventions = Path(".aider.conventions.md").read_text(encoding="utf-8")
    if Path(".aider-blueprint.md").exists():
        conventions += "\n\n" + Path(".aider-blueprint.md").read_text(encoding="utf-8")
    log_text = Path("captured-runtime.log").read_text(encoding="utf-8", errors="ignore")[-1500:]
    sources = "\n\n".join(
        f"// {p.as_posix()}\n" + p.read_text(encoding="utf-8")
        for p in Path("src/main/java").rglob("*.java")
        if p.name != "DemoApplication.java"
    )

    prompt = (
        "Decompose this Spring Boot refactoring into 4 sequential bottom-up phases:\n"
        "Phase 1: Domain models/exceptions (MUST specify Java `record` types—never POJOs with // Getters and setters).\n"
        "Phase 2: Repository interface & @Repository NamedParameterJdbcTemplate implementation.\n"
        "Phase 3: @Service orchestration class + refactoring the existing legacy @Service file (MUST include the legacy file path in `files`!) to delegate via constructor injection with zero java.sql or @Value.\n"
        "Phase 4: Pure Mockito JUnit 5 unit tests under src/test/java/.\n\n"
        f"Conventions & Blueprint:\n{conventions}\n\nLog:\n{log_text}\n\nSource:\n{sources}\n\n"
        "Return ONLY a JSON object with key `phases` containing an array of objects, each with keys: "
        "`phase` (string), `files` (list of forward-slash Maven paths starting with src/main/java/ or src/test/java/), and `instructions` (concise 2-3 sentence string)."
    )

    print(f"[PHASE 0] Planning on 64GB Workstation ({LOCAL_OLLAMA} -> {PLANNER_MODEL})...")
    req = urllib.request.Request(
        f"{LOCAL_OLLAMA}/api/generate",
        data=json.dumps({
            "model": PLANNER_MODEL,
            "prompt": prompt,
            "format": "json",
            "stream": False,
            "options": {"temperature": 0.1, "num_ctx": 8192, "num_predict": 1024},
        }).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=600) as resp:
        data = json.loads(json.loads(resp.read().decode("utf-8"))["response"])
    return data.get("phases", [])

def invoke_aider_single_file(target_file: str, read_files: list[str], instructions: str, model: str, api_base: str):
    env = os.environ.copy()
    env["OLLAMA_API_BASE"] = api_base
    read_flags = [item for r in read_files if Path(r).exists() and r != target_file for item in ("--read", r)]
    prompt = (
        f"Edit ONLY the file `{target_file}`. Declare ONLY the single public type `{Path(target_file).stem}` in this file (do NOT put other classes in this file).\n"
        f"Requirements:\n{instructions}\n\n"
        f"FORMAT RULE: Output `{target_file}` on the exact line immediately before ```java"
    )
    Path("target").mkdir(exist_ok=True); Path("target/aider-prompt.txt").write_text(prompt, encoding="utf-8")
    subprocess.run([
        AIDER_BIN,
        "--model", model,
        "--edit-format", "whole",
        "--map-tokens", "0",
        "--no-suggest-shell-commands",
        "--no-detect-urls",
        "--no-show-model-warnings",
        *read_flags,
        "--message-file", str(Path("target/aider-prompt.txt")),
        "--yes",
        "--no-auto-commits",
        target_file,
    ], env=env)

def execute_phased_refactoring():
    phases = generate_dynamic_plan()
    if not phases:
        print("[ERROR] Planner returned empty phases.")
        return

    print(f"[PLAN READY] {len(phases)} phases planned by {PLANNER_MODEL}.")

    for idx, step in enumerate(phases, start=1):
        is_last = idx == len(phases)
        mvn_goal = "test" if is_last else "test-compile"

        raw_files = [f.replace("\\", "/").strip() for f in step.get("files", []) if f.endswith(".java")]
        target_files = [
            f if f.startswith(("src/main/java/", "src/test/java/"))
            else (f"src/test/java/{f}" if f.endswith("Test.java") else f"src/main/java/{f}")
            for f in raw_files
        ]

        print(f"\n==========================================")
        print(f"[PHASE {idx}/{len(phases)}] {step.get('phase')} -> {target_files}")

        for rel in target_files:
            p = Path(rel)
            p.parent.mkdir(parents=True, exist_ok=True)
            if not p.exists() or p.stat().st_size == 0:
                pkg = p.parent.as_posix().split("/java/", 1)[1].replace("/", ".")
                p.write_text(f"package {pkg};\n\npublic class {p.stem} {{\n    // TODO: implement\n}}\n", encoding="utf-8")

        base_instructions = step.get("instructions", "")

        for attempt in range(1, 4):
            active_model = EDGE_CODER_MODEL if attempt == 1 else HEAVY_CODER_MODEL
            active_host = JETSON_OLLAMA if attempt == 1 else LOCAL_OLLAMA

            all_main = [p.as_posix() for p in Path("src/main/java").rglob("*.java") if p.name != "DemoApplication.java"]
            if is_last and attempt > 1:
                failing = sorted(set(re.findall(r"src/(?:main|test)/java/[\w/]+\.java", base_instructions)))
                files_to_edit = failing if failing else sorted(set(all_main) | set(target_files))
            else:
                files_to_edit = target_files

            print(f"[ATTEMPT {attempt}] Routing {files_to_edit} -> {active_model} @ {active_host}")
            for tf in files_to_edit:
                read_ctx = [".aider.conventions.md"] + [m for m in all_main if m != tf]
                invoke_aider_single_file(tf, read_ctx, base_instructions, active_model, active_host)

            passed, errors = run_maven(mvn_goal)
            if passed:
                print(f"[PASS] Phase {idx} verified via `mvnw.cmd {mvn_goal}`!")
                break

            print(f"[RETRY] Phase {idx} attempt {attempt} failed:\n{errors}\n")
            base_instructions = f"{step.get('instructions')}\n\nFix these exact Maven / ArchUnit / PMD errors:\n{errors}"
        else:
            print(f"[STOPPED] Phase {idx} failed after 3 attempts.")
            return

    print("\n[ALL PHASES GREEN] Hybrid Edge + Workstation refactoring passed JUnit, ArchUnit, and PMD 7!")

if __name__ == "__main__":
    execute_phased_refactoring()