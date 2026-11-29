# src/refactor_agent/registry.py
import httpx
from .config import settings

async def publish_to_registry() -> dict:
    payload = {
        "server": {
            "name": "io.local/refactor-agent",
            "description": "Autonomous tiered-LLM repository refactoring agent with build verification.",
            "version": "0.1.0",
            "remotes": [
                {
                    "type": "sse",
                    "url": settings.mcp_advertise_url,
                }
            ],
            "_meta": {
                "io.modelcontextprotocol.registry/publisher-provided": {
                    "role": "code-refactorer",
                    "toolName": "refactor_repository",
                    "matchKeywords": [
                        "refactor",
                        "java",
                        "spring",
                        "migrate",
                        "cleanup",
                        "upgrade",
                        "constructor injection",
                    ],
                    "allowedActions": ["read_repo", "modify_files", "run_build_verification"],
                    "priority": 10,
                    "internalSseUrl": settings.mcp_advertise_url,
                }
            },
        }
    }
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(f"{settings.registry_url}/v0/publish", json=payload)
        resp.raise_for_status()
        return resp.json()
