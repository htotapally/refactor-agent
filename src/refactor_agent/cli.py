# src/refactor_agent/cli.py
import asyncio
from contextlib import asynccontextmanager
import typer
from mcp.server.mcpserver import MCPServer
from .agent import RefactorAgent
from .config import load_policy, settings
from .llm_router import TieredLLMRouter
from .memory_client import MemoryClient
from .registry import publish_to_registry
from .verification import PolicyVerificationFacade

app = typer.Typer(help="Standalone Phased Refactoring CLI & MCP SSE Server")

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
    verifier = PolicyVerificationFacade(policy=policy, memory=memory)
    try:
        agent = RefactorAgent(policy=policy, verifier=verifier, router=router, memory=memory)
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

mcp = MCPServer(
    "refactor-agent",
    version="0.1.0",
    lifespan=mcp_lifespan,
)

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
    Executes a multi-step, gate-verified architectural refactoring on a target repository
    using tiered LLMs (Bifrost Edge/Heavy/Frontier) and Milvus RAG/Episodic Memory.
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
        help="Use Gemini Frontier once to extract repo rules/imports into Milvus and build the plan, then run local-first.",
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
    """Start the MCP SSE server on :8095/sse and publish to the Official MCP Registry."""
    mcp.run(transport="sse", host=host, port=port, sse_path="/sse")

if __name__ == "__main__":
    app()