"""Runtime settings from environment variables / .env (never hard-coded secrets)."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", env_file_encoding="utf-8",
                                      extra="ignore")

    llm_base_url: str = "https://api.tokenfactory.nebius.com/v1/"
    llm_api_key: str = ""
    # "-fast": same model on Nebius' low-latency tier. Measured first token 0.25-0.45 s vs
    # 0.7-11.8 s on the standard tier (the model reasons before answering).
    llm_model: str = "deepseek-ai/DeepSeek-V4.1-Flash-1017-fast"
    llm_timeout_s: float = 60.0

    policy_path: Path = ROOT / "config" / "policy.yaml"
    company_terms_path: Path = ROOT / "config" / "company_terms.yaml"

    langfuse_host: str = "http://localhost:3000"
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_enabled: bool = True
    langfuse_project_id: str = "privacy-llm-gateway"  # for links from the web UI

    # RAG (milestone 2)
    rag_app_dsn: str = ""    # restricted role, used by the gateway (RLS applies)
    rag_owner_dsn: str = ""  # owner role, used only for schema setup and ingestion
    rag_app_password: str = ""
    rag_top_k: int = 6
    embedding_model: str = "Qwen/Qwen3-Embedding-8B"  # via the same Nebius endpoint
    embedding_dims: int = 1024
    embedding_timeout_s: float = 3.0  # then full-text search only
    users_path: Path = ROOT / "config" / "users.yaml"
    documents_dir: Path = ROOT / "data" / "documents"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
