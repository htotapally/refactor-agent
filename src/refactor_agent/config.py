# src/refactor_agent/config.py
from pathlib import Path
import yaml
from pydantic_settings import BaseSettings
from .models import RefactorPolicy

class Settings(BaseSettings):
    bifrost_url: str = "http://localhost:18080/v1/chat/completions"
    edge_model: str = "ollama/qwen2.5-coder3b-8k:latest"
    edge_ollama_host: str = "http://192.168.1.171:11434"
    heavy_model: str = "ollama/qwen2.5-coder:7b"
    heavy_ollama_host: str = "http://192.168.1.172:11434"
    frontier_model: str = "groq/openai/gpt-oss-120b"

    memory_api_base: str = "http://localhost:8080/api"
    registry_url: str = "http://localhost:8090"

    mcp_host: str = "0.0.0.0"
    mcp_port: int = 8095
    mcp_advertise_url: str = "http://localhost:8095/sse"
    default_policy_path: str = str(Path(__file__).resolve().parents[2] / "policies" / "java_rules.yaml")

settings = Settings()

def load_policy(path: str | Path) -> RefactorPolicy:
    with open(path, "r", encoding="utf-8") as f:
        return RefactorPolicy(**yaml.safe_load(f))
