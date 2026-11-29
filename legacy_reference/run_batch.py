import argparse
import hashlib
import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path
from fix_imports import auto_fix_imports

BIFROST_URL = "http://localhost:18080/v1/chat/completions"
MCP_BASE_URL = "http://localhost:8080/api"
RAG_INDEX_URL = f"{MCP_BASE_URL}/rag/ingest-text"
RAG_SEARCH_URL = f"{MCP_BASE_URL}/rag/search"
MEMORY_SEARCH_URL = f"{MCP_BASE_URL}/memory/search"
MEMORY_SAVE_URL = f"{MCP_BASE_URL}/memory/commit"

EDGE_MODEL = "ollama/qwen2.5-coder3b-8k:latest"
HEAVY_MODEL = "ollama/qwen2.5-coder:7b"

OLLAMA_NODES = [
    ("http://192.168.1.171:11434", "qwen2.5-coder3b-8k:latest"),
    ("http://192.168.1.172:11434", "qwen2.5-coder:7b"),
]

INDEX_STATE_FILE = Path(".milvus_index_state.json")
PLAN_FILE = Path("refactor_plan.json")

INDEX_TARGETS = [
    "CONVENTIONS.md",
    "JAVA_IMPORTS.md",
    "src/test/java/com/example/demo/architecture/ArchitectureGuardrailTest.java",
]

def upload_multipart_rag(filename: str, content: str):
    boundary = "----Boundary7MA4YWxkTrZu0gW"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{Path(filename).name}"\r\n'
        f"Content-Type: text/plain\r\n\r\n"
        f"{content}\r\n"
        f"--{boundary}--\r\n"
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{MCP_BASE_URL}/rag/ingest?collectionName=codebase_chunks&sourceFile={urllib.parse.quote(filename)}",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8")


def unload_models():
    for base_url, model_name in OLLAMA_NODES:
        try:
            payload = json.dumps({"model": model_name, "keep_alive": 0}).encode("utf-8")
            req = urllib.request.Request(
                f"{base_url}/api/generate",
                data=payload,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=10):
                print(f"[UNLOAD] Unloaded {model_name} from {base_url}")
        except Exception:
            pass


def post_json(url: str, body: dict, timeout: int = 30):
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        if not raw.strip():
            return {}
        try:
            return json.loads(raw)
        except Exception:
            return {"result": raw.strip()}


def ensure_workspace_indexed():
    print("[MILVUS-RAG] Indexing workspace files into mcp-demo...")
    state = json.loads(INDEX_STATE_FILE.read_text(encoding="utf-8")) if INDEX_STATE_FILE.exists() else {}
    updated = False

    for rel in INDEX_TARGETS:
        p = Path(rel)
        if not p.exists():
            continue
        content = p.read_text(encoding="utf-8-sig")
        sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
        if state.get(rel) == sha:
            print(f"[MILVUS-RAG] Unchanged: {rel} (skipped)")
            continue
        try:
            res = post_json(RAG_INDEX_URL, {
                "collectionName": "codebase_chunks",
                "sourceFile": rel,
                "content": content,
            })
            chunks = res.get("chunksIndexed", "?")
            print(f"[MILVUS-RAG] Ingested '{rel}' into {chunks} chunks in codebase_chunks")
            state[rel] = sha
            updated = True
        except Exception as exc:
            try:
                msg = upload_multipart_rag(rel, content)
                print(f"[MILVUS-RAG] Ingested '{rel}' via multipart fallback: {msg}")
                state[rel] = sha
                updated = True
            except Exception as exc2:
                print(f"[MILVUS-RAG] Warn: could not index {rel}: {exc2}")

    if updated:
        INDEX_STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def rag_search(query: str, exclude_file: str = "", top_k: int = 12) -> list[str]:
    try:
        hits = post_json(RAG_SEARCH_URL, {
            "query": query,
            "collectionName": "codebase_chunks",
            "topK": top_k,
        })
        if not isinstance(hits, list):
            return []
        blocks = []
        for h in hits:
            src = h.get("source_file", "")
            if exclude_file and src == exclude_file:
                continue
            txt = h.get("chunk_text", "").strip()
            if txt:
                blocks.append(f"--- {src} ---\n{txt}")
        return blocks
    except Exception:
        return []


def search_memory(error_signature: str) -> str:
    try:
        res = post_json(MEMORY_SEARCH_URL, {
            "query": error_signature,
            "collectionName": "agent_memories",
            "topK": 3,
        })
        txt = res.get("result", "") if isinstance(res, dict) else str(res)
        return txt.strip()
    except Exception:
        return ""


def save_memory(lesson: str):
    try:
        post_json(MEMORY_SAVE_URL, {"fact": lesson})
        preview = lesson[:260].replace("\n", " ")
        print(f"[MILVUS-MEMORY] Committed verified fix lesson: '{preview}...'")
    except Exception as exc:
        print(f"[MILVUS-MEMORY] Warn: could not save memory: {exc}")


def call_bifrost(model: str, prompt: str) -> str:
    body = {
        "model": model,
        "temperature": 0.1,
        "messages": [{"role": "user", "content": prompt}],
    }
    res = post_json(BIFROST_URL, body, timeout=600)
    return res["choices"][0]["message"]["content"]

def extract_java(raw: str) -> str:
    m = re.search(r"```java\s*(.*?)```", raw, flags=re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1).strip() + "\n"
    m = re.search(r"```\s*(package\s+[\w.]+;.*?)```", raw, flags=re.DOTALL)
    return (m.group(1).strip() + "\n") if m else ""


def generate_plan(replan: bool = False) -> list[dict]:
    if PLAN_FILE.exists() and not replan:
        print(f"[PLANNER] Loaded existing plan from {PLAN_FILE}")
        return json.loads(PLAN_FILE.read_text(encoding="utf-8"))

    print(f"[PLANNER] Generating architecture plan via {HEAVY_MODEL}...")
    legacy_code = Path("src/main/java/com/example/demo/legacy/LegacyOrderReportService.java").read_text(encoding="utf-8-sig")
    conventions = "\n\n".join(rag_search("Java Spring Boot architecture conventions", top_k=12))
    if not conventions and Path("CONVENTIONS.md").exists():
        conventions = Path("CONVENTIONS.md").read_text(encoding="utf-8-sig")

    prompt = (
        "You are a principal Java 21 / Spring Boot 3.5 architect.\n"
        "Create a 5-step refactoring plan in pure JSON array format to decompose LegacyOrderReportService into clean layered architecture:\n"
        "Step 1 (gate: compile): targets=[domain/OrderSummary.java, domain/OrderPersistenceException.java].\n"
        "Step 2 (gate: compile): targets=[repository/OrderRepository.java, repository/JdbcOrderRepository.java].\n"
        "Step 3 (gate: compile): targets=[service/OrderService.java].\n"
        "Step 4 (gate: compile): targets=[legacy/LegacyOrderReportService.java] ONLY.\n"
        "Step 5 (gate: test): targets=[test/service/OrderServiceTest.java].\n"
        f"Conventions:\n{conventions}\n\n"
        f"Legacy class:\n{legacy_code}\n\n"
        "Output ONLY a valid JSON array of 5 objects with keys: step, name, gate, targets (list of file paths), instructions (dict mapping each target path to exact implementation instructions)."
    )
    raw = call_bifrost(HEAVY_MODEL, prompt)
    m = re.search(r"\[.*\]", raw, flags=re.DOTALL)
    steps = json.loads(m.group(0))

    for st in steps:
        fixed_targets = []
        fixed_instr = {}
        for t in st.get("targets", []):
            norm = t.replace("\\", "/")
            if not norm.startswith("src/"):
                if norm.startswith("test/"):
                    norm = "src/test/java/com/example/demo/" + norm[5:]
                else:
                    norm = "src/main/java/com/example/demo/" + norm
            fixed_targets.append(norm)
            fixed_instr[norm] = st.get("instructions", {}).get(t, "")
        st["targets"] = fixed_targets
        st["instructions"] = fixed_instr

    PLAN_FILE.write_text(json.dumps(steps, indent=2), encoding="utf-8")
    print(f"[PLANNER] Saved {len(steps)}-step plan to {PLAN_FILE}")
    unload_models()
    return steps

def generate_file(target_file: str, task_instructions: str, model: str, use_rag: bool = True, is_retry: bool = False):
    p = Path(target_file)
    p.parent.mkdir(parents=True, exist_ok=True)
    parts = p.parent.as_posix().split("/java/", 1)
    pkg = parts[1].replace("/", ".") if len(parts) > 1 else "com.example.demo"
    
    ctx_blocks = rag_search(f"{target_file}\n{task_instructions}", exclude_file=target_file, top_k=12) if use_rag else []
    if not ctx_blocks and Path("CONVENTIONS.md").exists():
        ctx_blocks.append(f"--- CONVENTIONS.md ---\n{Path('CONVENTIONS.md').read_text(encoding='utf-8-sig')}")

    for rf in sorted(Path("src/main/java").rglob("*.java")):
        rf_posix = rf.as_posix()
        if rf.name != "DemoApplication.java" and rf_posix != target_file:
            ctx_blocks.append(f"--- {rf_posix} ---\n{rf.read_text(encoding='utf-8-sig')}")
    current_code = p.read_text(encoding="utf-8-sig") if p.exists() else ""    
    current_section = f"Current content of {target_file}:\n{current_code}\n\n" if current_code else ""

    prompt = (
        f"You are a senior Java 21 / Spring Boot 3.5 architect.\n"
        f"Target file: {target_file} (package {pkg}, top-level public type MUST be named '{p.stem}')\n\n"
        f"Context files:\n" + "\n\n".join(ctx_blocks) + "\n\n"
        f"{current_section}"
        f"Task:\n{task_instructions}\n\n"
        f"CRITICAL: Output ONLY a single fenced ```java code block containing the complete, compilable Java file for {target_file} "
        f"(replacing its previous contents entirely—never duplicate class declarations). No explanations."
    )
    raw = call_bifrost(model, prompt)
    code = extract_java(raw)
    if code:
        p.write_text(code, encoding="utf-8")
        print(f"[WROTE] {target_file} ({len(code.splitlines())} lines) via {model}")
    else:
        print(f"[WARN] No ```java block returned for {target_file}")
def run_maven(goal: str, expected_files: list[str] = ()) -> tuple[bool, str]:
    for f in expected_files:
        p = Path(f)
        if p.exists() and p.suffix == ".java":
            s = p.read_text(encoding="utf-8-sig")
            m_type = re.search(r"\bpublic\s+(?:final\s+|abstract\s+)?(?:class|interface|record|enum)\s+(\w+)", s)
            if m_type and m_type.group(1) != p.stem:
                wrong = m_type.group(1)
                s = re.sub(rf"\b{re.escape(wrong)}\b", p.stem, s)
                p.write_text(s, encoding="utf-8")
                print(f"[TYPE-FIX] Renamed top-level type '{wrong}' -> '{p.stem}' in {p.as_posix()}")
            if "src/test/java" in p.as_posix():
                s2 = re.sub(r"\bnew\s+TransientDataAccessException\s*\(", "new QueryTimeoutException(", s)
                s2 = re.sub(r"\bnew\s+DataAccessException\s*\(", "new DataRetrievalFailureException(", s2)
                if s2 != s:
                    p.write_text(s2, encoding="utf-8")

    auto_fix_imports("src")
    missing_targets = [f for f in expected_files if not Path(f).exists()]
    if missing_targets:
        return False, "Model did not generate expected files: " + ", ".join(missing_targets)

    empty_files = [
        p.as_posix() for p in Path("src/main/java").rglob("*.java")
        if not re.search(r"\bpublic\s+(?:final\s+|abstract\s+)?(?:class|interface|record|enum)\s+\w+", p.read_text(encoding="utf-8-sig"))
    ]
    if empty_files:
        return False, "Missing public class/interface/record in: " + ", ".join(empty_files)

    for f in expected_files:
        p = Path(f)
        if p.exists() and "src/main/java" in p.as_posix():
            src = p.read_text(encoding="utf-8-sig")
            if re.search(r"@(?:Autowired|Value|Inject)\b\s+(?:private|protected|public)?\s*(?:final\s+)?[\w<>.,\s]+\s+\w+\s*;", src):
                return False, f"Field injection forbidden in {p.as_posix()}: remove @Autowired/@Value/@Inject from fields and use constructor injection with 'private final' fields!"
            if "extends RuntimeException" in src and "Throwable" not in src:
                return False, f"Domain exception {p.as_posix()} must define BOTH (String message) and (String message, Throwable cause) constructors!"
            if "@Service" in src and re.search(r"\b\w+Repository\b", src):
                if "DataAccessException" not in src or "TransientDataAccessException" not in src or "@Retryable" not in src:
                    exc_names = [
                        ep.stem for ep in Path("src/main/java").rglob("*.java")
                        if "extends RuntimeException" in ep.read_text(encoding="utf-8-sig")
                    ]
                    exc_hint = exc_names[0] if exc_names else "your custom domain RuntimeException"
                    return False, f"Missing resilience/exception translation in {p.as_posix()}: annotate method with @Retryable(retryFor = TransientDataAccessException.class), rethrow TransientDataAccessException, and catch non-transient DataAccessException wrapping it into {exc_hint}!"
                idx_transient = src.find("catch (TransientDataAccessException")
                idx_general = src.find("catch (DataAccessException")
                if idx_transient == -1 or idx_general == -1 or idx_transient > idx_general:
                    return False, f"Catch-block order bug in {p.as_posix()}: 'catch (TransientDataAccessException e)' MUST appear BEFORE 'catch (DataAccessException e)' so transient exceptions are rethrown instead of wrapped!"
        elif p.exists() and "src/test/java" in p.as_posix():
            src = p.read_text(encoding="utf-8-sig")
            if "@Mock" in src and "MockitoExtension.class" not in src:
                return False, f"Missing JUnit 5 Mockito extension in {p.as_posix()}: annotate the test class with @ExtendWith(MockitoExtension.class) so @Mock and @InjectMocks are initialized!"
            if "MockitoAnnotations.openMocks" in src:
                return False, f"Double-mock bug in {p.as_posix()}: remove MockitoAnnotations.openMocks(this) and @BeforeEach when using @ExtendWith(MockitoExtension.class)!"
            if re.search(r"\w+\.\w+\([^)]*\)\.(?:getMessage|getCause)\(\)", src):
                return False, f"Invalid assertion in {p.as_posix()}: do NOT call .getMessage() or .getCause() on the service method return value! Capture 'PersistenceException ex = assertThrows(PersistenceException.class, () -> ...);' first, then call ex.getMessage() or ex.getCause()."
            if re.search(r"@Mock\s+private\s+Jdbc\w+Repository\b", src):
                return False, f"Concrete repository mock in {p.as_posix()}: mock the repository interface, NOT the concrete Jdbc*Repository class, so @InjectMocks injects it into the service!"

    res = subprocess.run(["cmd", "/c", "mvnw.cmd", goal], capture_output=True, encoding="utf-8", errors="replace")
    if res.returncode == 0:
        return True, ""
    combined = (res.stdout + "\n" + res.stderr).splitlines()
    errs = [ln for ln in combined if "[ERROR]" in ln or "Violation" in ln or "ERROR" in ln]
    if not errs:
        errs = [ln for ln in combined if ln.strip()][-25:]
    return False, "\n".join(errs[:25])

def run_pipeline(steps: list[dict], start_step: int = 1, use_rag: bool = True):
    for step in steps:
        num = step["step"]
        if num < start_step:
            continue
        name = step["name"]
        gate = step["gate"]
        targets = step["targets"]
        instructions_map = step["instructions"]

        print(f"\n=== STEP {num}/{len(steps)}: {name} (gate: {gate}) ===")
        last_errs = ""
        first_err = ""
        passed = False

        for attempt in range(1, 4):
            model = EDGE_MODEL if attempt == 1 else HEAVY_MODEL
            for tf in targets:
                base_instr = instructions_map.get(tf, "")
                if last_errs:
                    hint = search_memory(last_errs) if use_rag else ""
                    if hint:
                        print(f"[MILVUS-MEMORY] Found relevant fix hint:\n{hint}")
                    instr = (
                        f"{base_instr}\n\n"
                        f"Previous attempt failed verification with:\n{last_errs}\n"
                        f"{f'Historical fix hint:\n{hint}\n' if hint else ''}"
                        f"Fix every issue above cleanly."
                    )
                else:
                    instr = base_instr

                generate_file(tf, instr, model, use_rag=use_rag, is_retry=(attempt > 1))

            ok, errs = run_maven(gate, expected_files=targets)
            if ok:
                print(f"[PASS] Step {num} ({name}) passed {gate} on attempt {attempt}!")
                if attempt > 1 and first_err and use_rag:
                    summary_instr = " ".join(instructions_map.values())
                    save_memory(f"When Maven {gate} fails on {targets} with: {first_err[:400]} -> Fix by ensuring: {summary_instr[:400]}")
                passed = True
                break

            if attempt == 1:
                first_err = errs
            last_errs = errs
            print(f"[RETRY] Attempt {attempt} failed:\n{errs}")

        if not passed:
            print(f"[STOPPED] Step {num} ({name}) failed after 3 attempts. Resume later with --start-step {num}")
            return


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--start-step", type=int, default=1)
    parser.add_argument("--replan", action="store_true")
    parser.add_argument("--no-rag", action="store_true")
    args = parser.parse_args()

    try:
        if not args.no_rag:
            ensure_workspace_indexed()
        plan = generate_plan(replan=args.replan)
        run_pipeline(plan, start_step=args.start_step, use_rag=not args.no_rag)
    finally:
        unload_models()

