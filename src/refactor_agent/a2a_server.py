from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any
import uuid

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from .agent import RefactorAgent
from .agents.contracts import KnowledgeQuery, VerificationRequest
from .config import load_policy, settings
from .llm_router import TieredLLMRouter
from .memory_client import MemoryClient

# In-memory A2A Task store for tasks/get polling
_A2A_TASKS: dict[str, dict[str, Any]] = {}

_AGENT_CARD_PATH = Path(__file__).resolve().parent / "config" / "agent-card.json"


def _resolve_base_url(host: str, port: int, request: Request | None = None) -> str:
    # 1. Prefer explicit PUBLIC_BASE_URL if configured (and not placeholder docker.internal)
    configured = getattr(settings, "public_base_url", "").rstrip("/")
    if configured and "docker.internal" not in configured:
        return configured
    # 2. Derive dynamically from the Host header Bifrost used to fetch the card (e.g. http://refactor-agent:8095)
    if request is not None:
        return str(request.base_url).rstrip("/")
    public_host = "localhost" if host in ("0.0.0.0", "127.0.0.1") else host
    return f"http://{public_host}:{port}"


def build_agent_card(host: str, port: int, request: Request | None = None) -> dict[str, Any]:
    card = json.loads(_AGENT_CARD_PATH.read_text(encoding="utf-8"))
    base_url = _resolve_base_url(host, port, request)
    a2a_url = f"{base_url}/a2a"

    for iface in card.get("supportedInterfaces", []):
        iface["url"] = a2a_url
    return card
    
def create_a2a_routes(host: str, port: int) -> list[Route]:
    async def well_known_agent_card(request: Request) -> JSONResponse:
        return JSONResponse(build_agent_card(host, port, request=request))

    async def a2a_jsonrpc_endpoint(request: Request) -> JSONResponse:
        body = await request.json()
        rpc_id = body.get("id")
        method = body.get("method", "")
        params = body.get("params", {}) or {}

        # Support both A2A v1 ("GetTask") and v0.2/v0.3 ("tasks/get")
        if method in ("GetTask", "tasks/get"):
            task_id = params.get("id", "")
            task = _A2A_TASKS.get(task_id)
            if not task:
                return JSONResponse(
                    {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32001, "message": f"Task not found: {task_id}"}},
                    status_code=404,
                )
            return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "result": task})

        # Support A2A v1 ("SendMessage") and v0.2/v0.3 ("message/send", "tasks/send")
        # Support both A2A v1 ("GetTask") and v0.2/v0.3 ("tasks/get")
        if method in ("GetTask", "tasks/get"):
            task_id = params.get("id", "")
            task = _A2A_TASKS.get(task_id)
            if not task:
                return JSONResponse(
                    {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32001, "message": f"Task not found: {task_id}"}},
                    status_code=404,
                )
            return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "result": {"task": task}})

        # Support A2A v1 ("SendMessage") and v0.2/v0.3 ("message/send", "tasks/send")
        if method not in ("SendMessage", "message/send", "tasks/send"):
            return JSONResponse(
                {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32601, "message": f"Unsupported method: {method}"}},
                status_code=400,
            )

        task_id = params.get("id") or f"task-{uuid.uuid4().hex[:12]}"
        context_id = params.get("contextId") or f"ctx-{uuid.uuid4().hex[:10]}"
        now = datetime.now(timezone.utc).isoformat()

        task_record: dict[str, Any] = {
            "id": task_id,
            "contextId": context_id,
            "status": {"state": "TASK_STATE_WORKING", "timestamp": now},
            "artifacts": [],
        }
        _A2A_TASKS[task_id] = task_record

        try:
            payload = _extract_a2a_payload(params)
            result_data = await _dispatch_skill(payload)
            finished_at = datetime.now(timezone.utc).isoformat()

            task_record["status"] = {
                "state": "TASK_STATE_COMPLETED",
                "timestamp": finished_at,
                "message": {
                    "messageId": f"msg-{uuid.uuid4().hex[:8]}",
                    "role": "ROLE_AGENT",
                    "parts": [{"text": f"Completed skill '{payload.get('skill', 'phased-refactoring')}'."}],
                },
            }
            task_record["artifacts"] = [
                {
                    "artifactId": f"art-{uuid.uuid4().hex[:8]}",
                    "name": "refactoring-result",
                    "parts": [{"data": result_data}],
                }
            ]
            return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "result": {"task": task_record}})
        except Exception as exc:
            failed_at = datetime.now(timezone.utc).isoformat()
            task_record["status"] = {
                "state": "TASK_STATE_FAILED",
                "timestamp": failed_at,
                "message": {
                    "messageId": f"msg-{uuid.uuid4().hex[:8]}",
                    "role": "ROLE_AGENT",
                    "parts": [{"text": str(exc)}],
                },
            }
            return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "result": {"task": task_record}})

    return [
        Route("/.well-known/agent.json", well_known_agent_card, methods=["GET"]),
        Route("/.well-known/agent-card.json", well_known_agent_card, methods=["GET"]),
        Route("/a2a", a2a_jsonrpc_endpoint, methods=["POST"]),
    ]




def _extract_a2a_payload(params: dict[str, Any]) -> dict[str, Any]:
    """Extracts structured JSON or text from standard A2A Message.parts."""
    message = params.get("message", {})
    parts = message.get("parts", [])
    merged: dict[str, Any] = {}
    text_chunks: list[str] = []

    for part in parts:
        if isinstance(part, dict):
            if "data" in part and isinstance(part["data"], dict):
                merged.update(part["data"])
            elif "text" in part and isinstance(part["text"], str):
                raw = part["text"].strip()
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict):
                        merged.update(parsed)
                    else:
                        text_chunks.append(raw)
                except Exception:
                    text_chunks.append(raw)

    if text_chunks and "goal" not in merged:
        merged["goal"] = "\n".join(text_chunks)
    if isinstance(params.get("metadata"), dict):
        for k, v in params["metadata"].items():
            merged.setdefault(k, v)
    return merged


async def _dispatch_skill(payload: dict[str, Any]) -> dict[str, Any]:
    skill = payload.get("skill", "phased-refactoring")
    policy_path = payload.get("policy_path", settings.default_policy_path)
    policy = load_policy(policy_path)
    router = TieredLLMRouter()
    memory = MemoryClient()

    try:
        agent = RefactorAgent(policy=policy, router=router, memory=memory)

        if skill == "repository-scouting":
            if payload.get("use_rag", True):
                await agent.coordinator.curator.bootstrap_policy_store()
            report = await agent.coordinator.scout.run(
                repo_dir=payload["repo_path"],
                goal=payload.get("goal", "Discover repository conventions"),
                bootstrap_frontier=bool(payload.get("bootstrap_frontier", False)),
                use_rag=bool(payload.get("use_rag", True)),
            )
            return report.model_dump()

        if skill == "build-verification":
            report = await agent.coordinator.verifier_agent.run(
                VerificationRequest(
                    domain_pack=policy.language,
                    repo_dir=payload["repo_path"],
                    targets=payload["targets"],
                    gate=payload.get("gate", "test"),
                    use_rag=bool(payload.get("use_rag", True)),
                )
            )
            return report.model_dump()

        if skill == "knowledge-retrieval":
            err_ctx = payload.get("error_context", "")
            res = await agent.coordinator.retriever.retrieve(
                KnowledgeQuery(
                    domain_pack=policy.language,
                    repo_dir=payload["repo_path"],
                    query=payload.get("query", payload.get("goal", "")),
                    include_episodic_hints=bool(err_ctx),
                    error_context=err_ctx,
                )
            )
            return res.model_dump()

        # Default: phased-refactoring (full 7-agent sequential pipeline)
        res = await agent.run(
            repo_dir=payload["repo_path"],
            goal=payload["goal"],
            max_attempts=int(payload.get("max_attempts", 3)),
            start_step=int(payload.get("start_step", 1)),
            replan=bool(payload.get("replan", False)),
            use_rag=bool(payload.get("use_rag", True)),
            bootstrap_frontier=bool(payload.get("bootstrap_frontier", False)),
        )
        return res.model_dump()
    finally:
        await router.close()
        await memory.close()

