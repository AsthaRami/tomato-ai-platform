"""Application configuration loaded from environment variables."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed runtime settings for the Tomato AI Gateway backend."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- App metadata ---
    app_name: str = "Tomato AI Platform"
    app_env: Literal["development", "staging", "production"] = "development"
    app_version: str = "0.1.0"
    debug: bool = False
    log_level: str = "INFO"

    # --- CORS ---
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # --- Eval / benchmark hooks ---
    enable_eval_hooks: bool = False

    # --- Database ---
    # Supports postgresql+asyncpg://..., postgresql://... (auto-normalized),
    # or sqlite+aiosqlite:///./tomato_dev.db for zero-dependency local dev.
    database_url: str = "sqlite+aiosqlite:///./tomato_dev.db"
    db_echo: bool = False
    db_pool_size: int = 10
    db_max_overflow: int = 20
    auto_create_tables: bool = True

    # --- Redis (optional; falls back to in-memory store automatically) ---
    redis_url: str | None = None
    redis_connect_timeout_s: float = 1.5
    trace_queue_key: str = "tomato:traces:queue"

    # --- LLM Provider 1: Google Gemini (OpenAI-compatible endpoint) ---
    gemini_api_key: str | None = None
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_quality_model: str = "gemini-3.5-flash-lite"

    # --- LLM Provider 2: Groq (OpenAI-compatible endpoint) ---
    groq_api_key: str | None = None
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_model: str = "llama-3.3-70b-versatile"
    groq_fast_model: str = "llama-3.3-70b-versatile"

    # --- Gateway HTTP & resilience settings ---
    upstream_timeout_s: float = 60.0
    upstream_connect_timeout_s: float = 10.0
    default_routing_strategy: Literal["cheapest", "fastest", "best_quality"] = "fastest"
    default_rpm_limit: int = 60
    default_budget_inr: float = 500.0
    usd_to_inr_rate: float = 84.0

    # --- Circuit breaker & retry settings (M2) ---
    router_max_retries_per_provider: int = 2
    router_retry_base_delay_s: float = 0.25
    router_retry_max_delay_s: float = 2.0
    circuit_breaker_failure_threshold: int = 5
    circuit_breaker_window_seconds: int = 30
    circuit_breaker_recovery_seconds: int = 20

    # --- Semantic cache settings (M4) ---
    semantic_cache_enabled: bool = True
    semantic_cache_similarity_threshold: float = 0.92
    semantic_cache_ttl_seconds: int = 3600
    semantic_cache_max_entries_per_team: int = 500
    gemini_embedding_model: str = "text-embedding-004"
    semantic_cache_use_remote_embeddings: bool = True

    # --- Guardrails settings (M5) ---
    guardrails_pii_redaction_enabled: bool = True
    guardrails_json_repair_enabled: bool = True

    # --- Optional dev bootstrap key (leave empty in production) ---
    bootstrap_team_name: str = "default-team"
    bootstrap_api_key: str | None = None

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def normalized_database_url(self) -> str:
        """Normalize Postgres URLs for asyncpg compatibility (Supabase/Neon/Docker)."""
        url = self.database_url.strip()
        if url.startswith("postgres://"):
            url = "postgresql+asyncpg://" + url[len("postgres://") :]
        elif url.startswith("postgresql://"):
            url = "postgresql+asyncpg://" + url[len("postgresql://") :]
        # asyncpg does not accept libpq's sslmode/channel_binding query params verbatim
        if "asyncpg" in url and "sslmode=" in url:
            url = url.replace("sslmode=require", "ssl=require")
        return url

    @property
    def is_sqlite(self) -> bool:
        return self.normalized_database_url.startswith("sqlite")

    @property
    def configured_providers(self) -> dict[str, bool]:
        """Map canonical provider names to whether an API key is configured."""
        return {
            "gemini": bool(self.gemini_api_key and self.gemini_api_key.strip()),
            "groq": bool(self.groq_api_key and self.groq_api_key.strip()),
        }


@lru_cache
def get_settings() -> Settings:
    """Return cached singleton Settings instance."""
    return Settings()
