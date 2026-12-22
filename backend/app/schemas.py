"""Pydantic v2 request and response schemas for the Tomato AI Gateway."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# OpenAI-compatible Chat Completions request schema
# ---------------------------------------------------------------------------

class ChatCompletionRequest(BaseModel):
    """OpenAI-compatible `POST /v1/chat/completions` payload.

    Uses `extra="allow"` so standard optional fields (`max_tokens`, `top_p`,
    `stop`, `presence_penalty`, `frequency_penalty`, `seed`, `user`, etc.)
    pass straight through to upstream providers without validation failures.
    """

    model_config = ConfigDict(extra="allow")

    messages: list[dict[str, Any]] = Field(..., min_length=1)
    model: str = Field(default="auto")
    stream: bool = Field(default=False)
    tools: list[dict[str, Any]] | None = None
    tool_choice: str | dict[str, Any] | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    response_format: dict[str, Any] | None = None
    max_tokens: int | None = Field(default=None, ge=1)


# ---------------------------------------------------------------------------
# Eval Hook schemas (enabled when ENABLE_EVAL_HOOKS=true)
# ---------------------------------------------------------------------------

class EvalTeamCreateRequest(BaseModel):
    """Optional JSON payload for `POST /api/eval/team`."""

    model_config = ConfigDict(extra="ignore")

    name: str | None = None
    rpm: int = Field(default=60, ge=1, le=100_000)
    budget_inr: float = Field(default=500.0, gt=0.0)
    blocked_topics: list[str] = Field(default_factory=list)
    routing_strategy: Literal["cheapest", "fastest", "best_quality"] = "fastest"


class EvalTeamCreateResponse(BaseModel):
    """Required response shape for `POST /api/eval/team`."""

    api_key: str
    team_id: str


class EvalProvidersResponse(BaseModel):
    """Required response shape for `GET /api/eval/providers`."""

    providers: list[str]


# ---------------------------------------------------------------------------
# Health check schema
# ---------------------------------------------------------------------------

class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    service: str
    version: str
    environment: str
    database: dict[str, Any]
    redis: dict[str, Any]
    providers: dict[str, bool]
    circuit_breakers: dict[str, Any] = Field(default_factory=dict)
    cache: dict[str, Any] = Field(default_factory=dict)
    eval_hooks_enabled: bool
