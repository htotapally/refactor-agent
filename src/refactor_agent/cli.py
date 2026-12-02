# src/refactor_agent/cli.py
import asyncio
from contextlib import asynccontextmanager
import typer
import uvicorn
from .a2a_server import create_a2a_routes
from mcp.server.mcpserver import MCPServer
from .agent import RefactorAgent
from .agents.contracts import KnowledgeQuery, VerificationRequest
from .config import load_policy, settings
from .llm_router import TieredLLMRouter
from .memory_client import MemoryClient
from .registry import publish_to_registry
from mcp.server.transport_security import TransportSecuritySettings


app = typer.Typer(help="Standalone Phased Refactoring CLI & Multi-Agent MCP SSE Server")

mcp = MCPServer(
    "refactor-agent",
    version="0.2.0",
)


async def _run_pipeline(
    repo: str,
    goal: str,
    policy_path: str,
    max_attempts: int,
    start_step: int,
    replan: bool,
    use_rag: bool,
    bootstrap_frontier: bool,
) -> dict:
    policy = load_policy(policy_path)
    router = TieredLLMRouter()
    memory = MemoryClient()
    try:
        agent = RefactorAgent(policy=policy, router=router, memory=memory)
        result = await agent.run(
            repo_dir=repo,
            goal=goal,
            max_attempts=max_attempts,
            start_step=start_step,
            replan=replan,
            use_rag=use_rag,
            bootstrap_frontier=bootstrap_frontier,
        )
        return result.model_dump()
    finally:
        await router.close()
        await memory.close()


@asynccontextmanager
async def mcp_lifespan(server: MCPServer):
    try:
        await publish_to_registry()
        typer.echo(f"[REGISTRY] Published refactor-agent to {settings.registry_url}/v0/publish")
    except Exception as exc:
        typer.echo(f"[REGISTRY] Warning: failed to register at {settings.registry_url}: {exc}", err=True)
    yield



@mcp.tool(name="refactor_repository")
async def refactor_repository(
    repo_path: str,
    goal: str,
    policy_path: str = settings.default_policy_path,
    max_attempts: int = 3,
    start_step: int = 1,
    replan: bool = False,
    use_rag: bool = True,
    bootstrap_frontier: bool = False,
) -> str:
    """
    Executes the full 7-agent sequential refactoring pipeline on a target repository
    using tiered LLMs (Bifrost Edge/Heavy/Frontier), DynamicPolicyStore, and Milvus RAG/Memory.
    """
    result = await _run_pipeline(
        repo=repo_path,
        goal=goal,
        policy_path=policy_path,
        max_attempts=max_attempts,
        start_step=start_step,
        replan=replan,
        use_rag=use_rag,
        bootstrap_frontier=bootstrap_frontier,
    )
    return str(result)


@mcp.tool(name="scout_repository")
async def scout_repository(
    repo_path: str,
    goal: str,
    policy_path: str = settings.default_policy_path,
    bootstrap_frontier: bool = False,
    use_rag: bool = True,
) -> str:
    """Runs RepoScoutAgent + KnowledgeCuratorAgent to discover conventions, base package, and index workspace."""
    policy = load_policy(policy_path)
    router = TieredLLMRouter()
    memory = MemoryClient()
    try:
        agent = RefactorAgent(policy=policy, router=router, memory=memory)
        if use_rag:
            await agent.coordinator.curator.bootstrap_policy_store()
        report = await agent.coordinator.scout.run(
            repo_dir=repo_path,
            goal=goal,
            bootstrap_frontier=bootstrap_frontier,
            use_rag=use_rag,
        )
        return report.model_dump_json(indent=2)
    finally:
        await router.close()
        await memory.close()


@mcp.tool(name="verify_repository")
async def verify_repository(
    repo_path: str,
    targets: list[str],
    gate: str = "test",
    policy_path: str = settings.default_policy_path,
    use_rag: bool = True,
) -> str:
    """Runs BuildVerificationAgent standalone (auto-healing, dynamic policy guardrails, and build/test gates)."""
    policy = load_policy(policy_path)
    router = TieredLLMRouter()
    memory = MemoryClient()
    try:
        agent = RefactorAgent(policy=policy, router=router, memory=memory)
        report = await agent.coordinator.verifier_agent.run(
            VerificationRequest(
                domain_pack=policy.language,
                repo_dir=repo_path,
                targets=targets,
                gate=gate,
                use_rag=use_rag,
            )
        )
        return report.model_dump_json(indent=2)
    finally:
        await router.close()
        await memory.close()


@mcp.tool(name="query_knowledge_base")
async def query_knowledge_base(
    repo_path: str,
    query: str,
    error_context: str = "",
    policy_path: str = settings.default_policy_path,
) -> str:
    """Runs KnowledgeRetrieverAgent across projects to fetch active dynamic policy rules, RAG chunks, and fix hints."""
    policy = load_policy(policy_path)
    router = TieredLLMRouter()
    memory = MemoryClient()
    try:
        agent = RefactorAgent(policy=policy, router=router, memory=memory)
        res = await agent.coordinator.retriever.retrieve(
            KnowledgeQuery(
                domain_pack=policy.language,
                repo_dir=repo_path,
                query=query,
                include_episodic_hints=bool(error_context),
                error_context=error_context,
            )
        )
        return res.model_dump_json(indent=2)
    finally:
        await router.close()
        await memory.close()


@app.command("run")
def cli_run(
    repo: str = typer.Option(..., "--repo", "-r", help="Target repository path"),
    goal: str = typer.Option(..., "--goal", "-g", help="Refactoring goal"),
    policy: str = typer.Option(settings.default_policy_path, "--policy", "-p"),
    max_attempts: int = typer.Option(3, "--max-attempts", "-m"),
    start_step: int = typer.Option(1, "--start-step"),
    replan: bool = typer.Option(False, "--replan"),
    no_rag: bool = typer.Option(False, "--no-rag"),
    bootstrap_frontier: bool = typer.Option(
        False,
        "--bootstrap-frontier",
        help="Use Frontier once to extract repo rules/imports into Milvus and build the plan, then run local-first.",
    ),
):
    """Run the phased refactoring pipeline directly via CLI."""
    result = asyncio.run(
        _run_pipeline(
            repo=repo,
            goal=goal,
            policy_path=policy,
            max_attempts=max_attempts,
            start_step=start_step,
            replan=replan,
            use_rag=not no_rag,
            bootstrap_frontier=bootstrap_frontier,
        )
    )
    typer.echo(result)
    if not result["success"]:
        raise typer.Exit(code=1)


@app.command("serve")
def cli_serve(
    host: str = typer.Option(settings.mcp_host, "--host"),
    port: int = typer.Option(settings.mcp_port, "--port"),
):
    """Start unified MCP SSE (:8095/sse) + A2A (/.well-known/agent.json & /a2a) server."""
    starlette_app = mcp.sse_app(
        sse_path="/sse",
        host=host,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[
                "localhost:*",
                "127.0.0.1:*",
                "refactor-agent:*",
                f"refactor-agent:{port}",
            ],
            allowed_origins=[
                "http://localhost:*",
                "http://127.0.0.1:*",
                "http://refactor-agent:*",
                "http://mcp-bifrost-gateway:*",
            ],
        ),
    )
    starlette_app.routes.extend(create_a2a_routes(host=host, port=port))
    uvicorn.run(starlette_app, host=host, port=port)


if __name__ == "__main__":
    app()
