import os
import re
import json
import shutil
import subprocess
import urllib.request
from pathlib import Path
from fix_imports import auto_fix_imports

os.environ["OLLAMA_API_BASE"] = "http://192.168.1.171:11434"
os.environ["JAVA_HOME"] = r"C:\Users\htota\.p2\pool\plugins\org.eclipse.justj.openjdk.hotspot.jre.full.win32.x86_64_21.0.10.v20260205-0638\jre"

OLLAMA_URL = "http://192.168.1.171:11434/api/generate"
PLANNER_MODEL = "qwen2.5-coder3b-8k:latest"
AIDER_MODEL = "ollama/qwen2.5-coder3b-8k"
MAX_ATTEMPTS = 3

def plan_and_seed_files():
    """Dynamically asks the Jetson which Maven files to create based on logs + conventions."""
    log_text = Path("captured-runtime.log").read_text(encoding="utf-8", errors="ignore")[-2000:]
    conventions = Path(".aider.conventions.md").read_text(encoding="utf-8")

    prompt = (
        "Based on the Spring Boot error log and conventions below, output ONLY a JSON array of relative Maven file paths "
        "(using forward slashes under src/main/java/ or src/test/java/) that must be created to refactor the failing class.\n"
        f"Conventions:\n{conventions}\n\nLog:\n{log_text}\n\n"
        "Output ONLY valid JSON array, e.g. [\"src/main/java/...\", \"src/test/java/...\"]"
    )

    req = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps({"model": PLANNER_MODEL, "prompt": prompt, "stream": False}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        raw = json.loads(resp.read().decode("utf-8"))["response"]

    match = re.search(r"\[.*?\]", raw, re.DOTALL)
    paths = json.loads(match.group(0)) if match else []
    created = []
    for rel in paths:
        clean = rel.replace("\\", "/").strip()
        if clean.startswith(("src/main/java/", "src/test/java/")) and clean.endswith(".java"):
            p = Path(clean)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.touch(exist_ok=True)
            created.append(clean)
    print(f"[PLANNER] Dynamically seeded {len(created)} target files: {created}")

def sanitize_workspace():
    # Move any accidental path/to/ files into real src/
    stray = Path("path/to")
    if stray.exists():
        for f in stray.rglob("*.java"):
            dest = Path(".") / f.relative_to(stray)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dest)
        shutil.rmtree("path", ignore_errors=True)

def get_project_java_files() -> list[str]:
    return [
        p.as_posix()
        for p in Path("src").rglob("*.java")
        if p.name not in ("DemoApplication.java", "ArchitectureGuardrailTest.java")
    ]

def run_maven_test() -> tuple[bool, str]:
    sanitize_workspace()
    auto_fix_imports("src")
    res = subprocess.run(["cmd", "/c", "mvnw.cmd", "test"], capture_output=True, text=True)
    if res.returncode == 0:
        return True, res.stdout

    error_lines = [
        line for line in (res.stdout + "\n" + res.stderr).splitlines()
        if line.startswith("[ERROR]") or "cannot find symbol" in line or "AssertionFailedError" in line
    ]
    return False, "\n".join(error_lines[:25])

def autonomous_refactor():
    plan_and_seed_files()

    prompt = (
        "Diagnose the BeanCreationException and PlaceholderResolutionException in logs/app.log. "
        "Refactor LegacyOrderReportService strictly following .aider.conventions.md to eliminate field injection and raw JDBC, "
        "implementing all seeded classes under com.example.demo.report and Mockito unit tests in src/test/java/. "
        "Always use forward slashes (/) in file paths and never use path/to/."
    )

    for attempt in range(1, MAX_ATTEMPTS + 1):
        java_files = get_project_java_files()
        print(f"\n==========================================")
        print(f"[PASS {attempt}/{MAX_ATTEMPTS}] Invoking Aider ({AIDER_MODEL}) across {len(java_files)} files...")

        subprocess.run([
            "aider",
            "--model", AIDER_MODEL,
            "--edit-format", "whole",
            "--map-tokens", "0",
            "--no-suggest-shell-commands",
            "--no-detect-urls",
            "--read", ".aider.conventions.md",
            "--read", "captured-runtime.log",
            "--message", prompt,
            "--yes",
            "--no-auto-commits",
            *java_files,
        ])

        passed, errors = run_maven_test()
        if passed:
            print(f"\n[SUCCESS] Build, Mockito unit tests, ArchUnit, and PMD 7 all passed on Pass {attempt}!")
            return

        print(f"[RETRY] Pass {attempt} failed. Feeding compiler/test errors into Pass {attempt + 1}...")
        prompt = f"Fix these Maven compilation or test failures across the project files:\n\n{errors}"

    print("\n[FAILED] Max attempts reached.")

if __name__ == "__main__":
    autonomous_refactor()
