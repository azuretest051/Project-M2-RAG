"""Runtime settings for the Phase 2 FastAPI backend."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]


def _load_env() -> None:
    env_path = ROOT / ".env"
    if env_path.is_file():
        load_dotenv(env_path)
    else:
        load_dotenv(ROOT / ".env.example")


class Settings(BaseSettings):
    """Environment-backed settings for API + retrieval."""

    model_config = SettingsConfigDict(
        env_file=str(ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Groq OpenAI-compatible API (also accepts GROQ_API_KEY — see resolve_llm_api_key)
    openai_api_key: str | None = None
    openai_base_url: str = "https://api.groq.com/openai/v1"
    llm_model: str = "openai/gpt-oss-120b"
    # Keep per-call usage low for Groq free-tier style caps (~8K TPM / 200K TPD)
    llm_max_tokens: int = Field(default=120, ge=32, le=512)
    llm_context_chunks: int = Field(default=1, ge=1, le=3)
    llm_context_chars: int = Field(default=400, ge=100, le=2000)

    embedding_backend: str | None = None
    embedding_model: str = "BAAI/bge-small-en-v1.5"

    vector_store_path: str = "data/vector_store"
    processed_data_path: str = "data/processed"
    sources_path: str = "ingestion/sources.yaml"
    sqlite_path: str = "data/threads.db"

    retrieval_top_k: int = Field(default=3, ge=1, le=10)
    # Dense-search acceptance thresholds (tuned on the 32-chunk bge-small index)
    retrieval_min_score: float = Field(default=0.60, ge=0.0, le=1.0)
    retrieval_min_margin: float = Field(default=0.05, ge=0.0, le=1.0)
    retrieval_out_of_scope_score: float = Field(default=0.55, ge=0.0, le=1.0)

    # Phase 4 reliability
    llm_timeout_seconds: float = Field(default=8.0, ge=1.0, le=60.0)
    vector_timeout_seconds: float = Field(default=5.0, ge=0.5, le=60.0)
    latency_warn_ms: float = Field(default=5000.0, ge=100.0)

    api_host: str = "127.0.0.1"
    api_port: int = 8000

    @property
    def root(self) -> Path:
        return ROOT

    def resolve_path(self, path: str | Path) -> Path:
        p = Path(path)
        if not p.is_absolute():
            p = ROOT / p
        return p

    @property
    def vector_dir(self) -> Path:
        return self.resolve_path(self.vector_store_path)

    @property
    def processed_dir(self) -> Path:
        return self.resolve_path(self.processed_data_path)

    @property
    def db_path(self) -> Path:
        return self.resolve_path(self.sqlite_path)

    @property
    def sources_file(self) -> Path:
        return self.resolve_path(self.sources_path)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    _load_env()
    return Settings()


def resolve_llm_api_key(settings: Settings | None = None) -> str:
    """Prefer OPENAI_API_KEY, then GROQ_API_KEY (Groq console key)."""
    settings = settings or get_settings()
    return (
        (settings.openai_api_key or "").strip()
        or (os.getenv("OPENAI_API_KEY") or "").strip()
        or (os.getenv("GROQ_API_KEY") or "").strip()
    )


def reset_settings_cache() -> None:
    """Clear settings cache (tests)."""
    get_settings.cache_clear()
