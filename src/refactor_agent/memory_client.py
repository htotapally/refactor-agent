# src/refactor_agent/memory_client.py
import hashlib
import json
import urllib.parse
from pathlib import Path
import httpx
from .config import settings

class MemoryClient:
    def __init__(self):
        self.base = settings.memory_api_base.rstrip("/")
        self.client = httpx.AsyncClient(timeout=30.0)

    async def ensure_workspace_indexed(self, repo_path: Path, index_targets: list[str]) -> None:
        state_file = repo_path / ".milvus_index_state.json"
        state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
        updated = False

        policy_dir = Path(__file__).resolve().parents[2] / "policies"
        for rel in index_targets:
            agent_asset = policy_dir / Path(rel).name
            p = agent_asset if agent_asset.exists() else (repo_path / rel)
            if not p.exists():
                continue
            content = p.read_text(encoding="utf-8-sig")
            sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
            if state.get(rel) == sha:
                continue
            try:
                resp = await self.client.post(
                    f"{self.base}/rag/ingest-text",
                    json={
                        "collectionName": "codebase_chunks",
                        "sourceFile": rel,
                        "content": content,
                    },
                )
                resp.raise_for_status()
                state[rel] = sha
                updated = True
            except Exception:
                try:
                    files = {"file": (p.name, content.encode("utf-8"), "text/plain")}
                    url = f"{self.base}/rag/ingest?collectionName=codebase_chunks&sourceFile={urllib.parse.quote(rel)}"
                    resp = await self.client.post(url, files=files)
                    resp.raise_for_status()
                    state[rel] = sha
                    updated = True
                except Exception:
                    pass

        if updated:
            state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")

    async def rag_search_hits(self, query: str, top_k: int = 12) -> list[dict]:
        try:
            resp = await self.client.post(
                f"{self.base}/rag/search",
                json={
                    "query": query,
                    "collectionName": "codebase_chunks",
                    "topK": top_k,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            return data if isinstance(data, list) else []
        except Exception:
            return []

    async def rag_search_blocks(self, query: str, exclude_file: str = "", top_k: int = 12) -> list[str]:
        hits = await self.rag_search_hits(query, top_k=top_k)
        blocks = []
        for h in hits:
            src = h.get("source_file", "")
            if exclude_file and src == exclude_file:
                continue
            txt = h.get("chunk_text", "").strip()
            if txt:
                blocks.append(f"--- {src} ---\n{txt}")
        return blocks

    async def search_memory(self, error_signature: str, top_k: int = 3) -> str:
        try:
            resp = await self.client.post(
                f"{self.base}/memory/search",
                json={
                    "query": error_signature,
                    "collectionName": "agent_memories",
                    "topK": top_k,
                },
            )
            resp.raise_for_status()
            res = resp.json()
            return (res.get("result", "") if isinstance(res, dict) else str(res)).strip()
        except Exception:
            return ""

    async def save_memory(self, lesson: str) -> None:
        try:
            await self.client.post(f"{self.base}/memory/commit", json={"fact": lesson})
        except Exception:
            pass

    async def close(self) -> None:
        await self.client.aclose()

    async def upsert_policy_rule(self, rule_key: str, rule_doc: str) -> bool:
        try:
            resp = await self.client.post(
                f"{self.base}/rag/ingest-text",
                json={
                    "collectionName": "policy_rules",
                    "sourceFile": rule_key,
                    "content": rule_doc,
                },
            )
            resp.raise_for_status()
            return True
        except Exception:
            return False

    async def search_policy_rules(self, query: str, top_k: int = 15) -> list[dict]:
        try:
            resp = await self.client.post(
                f"{self.base}/rag/search",
                json={
                    "query": query,
                    "collectionName": "policy_rules",
                    "topK": top_k,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            return data if isinstance(data, list) else []
        except Exception:
            return []
