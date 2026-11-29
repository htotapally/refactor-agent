# src/refactor_agent/llm_router.py
import asyncio
import httpx
from .config import settings

class TieredLLMRouter:
    def __init__(self):
        self.client = httpx.AsyncClient(timeout=600.0)

    async def chat(self, messages: list[dict], tier: str = "edge", json_mode: bool = False) -> str:
        """
        tier='edge'     -> Attempt 1 fast local execution (qwen2.5-coder3b-8k)
        tier='heavy'    -> Local planning & Attempt 2 retry (qwen2.5-coder:7b)
        tier='frontier' -> Bootstrap rule discovery & Attempt 3 cloud fallback (Groq -> Local Heavy)
        """
        candidates = {
            "edge": [settings.edge_model],
            "heavy": [settings.heavy_model],
            "frontier": [
                settings.frontier_model,          # groq/openai/gpt-oss-120b
                "groq/openai/gpt-oss-20b",        # Higher free-tier TPM fallback on Groq
                settings.heavy_model,             # Local safety net
            ],
        }.get(tier, [settings.heavy_model])

        for model in candidates:
            payload: dict = {
                "model": model,
                "messages": messages,
                "temperature": 0.1,
                "max_tokens": 4096,
            }
            if json_mode:
                payload["response_format"] = {"type": "json_object"}

            for attempt in range(3):
                resp = await self.client.post(settings.bifrost_url, json=payload)
                if resp.status_code in (429, 502, 503, 504):
                    wait_s = 3 * (attempt + 1)
                    print(
                        f"[LLM-ROUTER] Bifrost {resp.status_code} on {model} (try {attempt + 1}/3); waiting {wait_s}s...",
                        flush=True,
                    )
                    await asyncio.sleep(wait_s)
                    continue
                if resp.status_code in (404, 413):
                    print(
                        f"[LLM-ROUTER] Model {model} returned {resp.status_code}; trying next fallback...",
                        flush=True,
                    )
                    break
                resp.raise_for_status()
                return resp.json()["choices"][0]["message"]["content"]

        raise RuntimeError(f"All candidate models exhausted for tier '{tier}': {candidates}")

    async def unload_all_models(self) -> None:
        """Explicitly evicts local models from both Ollama nodes on exit (keep_alive: 0)."""
        targets = [
            (settings.edge_ollama_host, settings.edge_model.removeprefix("ollama/")),
            (settings.heavy_ollama_host, settings.heavy_model.removeprefix("ollama/")),
        ]
        for host, model_name in targets:
            try:
                await self.client.post(
                    f"{host}/api/generate",
                    json={"model": model_name, "keep_alive": 0},
                    timeout=10.0,
                )
            except Exception:
                pass

    async def close(self) -> None:
        await self.unload_all_models()
        await self.client.aclose()
