import json
import re
import urllib.request
from pathlib import Path

RAG_SEARCH_URL = "http://localhost:8080/api/rag/search"


def fetch_milvus_import_rules(symbols: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    preferred: dict[str, str] = {}
    static_imports: dict[str, str] = {}
    if not symbols:
        return preferred, static_imports

    payload = json.dumps({
        "query": "Canonical Java imports for: " + ", ".join(symbols),
        "collectionName": "codebase_chunks",
        "topK": 15
    }).encode("utf-8")
    req = urllib.request.Request(
        RAG_SEARCH_URL,
        data=payload,
        headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            hits = json.loads(resp.read().decode("utf-8"))
            for h in hits:
                text = h.get("chunk_text", "")
                for key, fqn in re.findall(r"`([A-Za-z0-9_]+)`:\s*`import\s+([\w.]+);`", text):
                    preferred[key] = fqn
                for call_prefix, stmt in re.findall(r"`([A-Za-z0-9_]+\()`:\s*`(import\s+static\s+[\w.*]+;)`", text):
                    static_imports[call_prefix] = stmt
    except Exception:
        pass
    return preferred, static_imports


def auto_fix_imports(src_root: str = "src"):
    root = Path(src_root)
    # 1. Discover all intra-project public types dynamically
    local_types: dict[str, str] = {}
    for java_file in root.rglob("*.java"):
        text = java_file.read_text(encoding="utf-8-sig")
        pkg_m = re.search(r"^\s*package\s+([\w.]+)\s*;", text, re.MULTILINE)
        type_m = re.search(r"\bpublic\s+(?:final\s+|abstract\s+)?(?:class|interface|record|enum)\s+(\w+)", text)
        if pkg_m and type_m:
            local_types[type_m.group(1)] = f"{pkg_m.group(1)}.{type_m.group(1)}"

    # 2. Scan files for referenced symbols and query Milvus once for matching rules
    all_files = list(root.rglob("*.java"))
    candidate_symbols = set()
    for jf in all_files:
        if "ArchitectureGuardrailTest" in jf.name:
            continue
        body = jf.read_text(encoding="utf-8-sig")
        candidate_symbols.update(re.findall(r"\b([A-Z][A-Za-z0-9_]*)\b", body))
        candidate_symbols.update(re.findall(r"\b([a-z][A-Za-z0-9_]*)\(", body))

    preferred, static_imports = fetch_milvus_import_rules(sorted(candidate_symbols)[:60])

    # 3. Normalize imports per file
    for jf in all_files:
        if "ArchitectureGuardrailTest" in jf.name:
            continue
        content = jf.read_text(encoding="utf-8-sig")
        if "import net.sf.saxon." in content:
            content = "\n".join(l for l in content.splitlines() if not l.strip().startswith("import net.sf.saxon.")) + "\n"
            jf.write_text(content, encoding="utf-8")
        if "DriverManager" in content:
            continue
        lines = content.splitlines()
        pkg_idx = next((i for i, l in enumerate(lines) if l.strip().startswith("package ")), -1)
        if pkg_idx == -1:
            continue

        # Strip hallucinated wrong-subpackage imports for intra-project types (e.g. com.example.demo.OrderRepository)
        raw_imports = [l.strip() for l in lines if l.strip().startswith("import ")]
        valid_local_stmts = {f"import {fqn};" for fqn in local_types.values()}
        existing_imports = {
            imp for imp in raw_imports
            if not any(
                imp.endswith(f".{sym};") and imp not in valid_local_stmts
                for sym in local_types
            )
        }
        stripped_bad = len(existing_imports) < len(raw_imports)

        cleaned_lines = list(lines)
        body_text = "\n".join(l for l in cleaned_lines if not l.strip().startswith(("package ", "import ")))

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
            while insert_pos < len(cleaned_lines) and (
                cleaned_lines[insert_pos].strip() == "" or cleaned_lines[insert_pos].strip().startswith("import ")
            ):
                insert_pos += 1
            merged = (
                cleaned_lines[:pkg_idx + 1]
                + [""]
                + sorted(existing_imports | new_imports)
                + [""]
                + cleaned_lines[insert_pos:]
            )
            jf.write_text("\n".join(merged) + "\n", encoding="utf-8")
            print(f"[IMPORT-FIX] Normalized {jf}")

if __name__ == "__main__":
    auto_fix_imports()
