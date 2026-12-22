"""SQLAlchemy 2.0 ORM models for the Tomato AI Platform.

Designed to run cleanly on PostgreSQL (Docker / Supabase / Neon with pgvector)
and on local SQLite (aiosqlite) for zero-dependency development.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

# Use JSONB on PostgreSQL and standard JSON on SQLite.
JSONColumn = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_uuid() -> str:
    return str(uuid.uuid4())


class Team(Base):
    """A product team calling LLMs through the Tomato AI Gateway."""

    __tablename__ = "teams"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    slug: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Quotas & guardrails
    rpm_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    budget_inr: Mapped[float] = mapped_column(Float, nullable=False, default=500.0)
    spent_inr: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    blocked_topics: Mapped[list[str]] = mapped_column(JSONColumn, nullable=False, default=list)

    # Optional flags
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_eval_team: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    # Relationships
    api_keys: Mapped[list["ApiKey"]] = relationship(
        back_populates="team", cascade="all, delete-orphan"
    )
    routing_policy: Mapped["RoutingPolicy | None"] = relationship(
        back_populates="team", uselist=False, cascade="all, delete-orphan"
    )
    traces: Mapped[list["Trace"]] = relationship(back_populates="team")
    prompt_versions: Mapped[list["PromptVersion"]] = relationship(back_populates="team")


class ApiKey(Base):
    """Hashed API key (`tmt_...`) scoped to a specific Team."""

    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    team_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("teams.id", ondelete="CASCADE"), nullable=False, index=True
    )
    label: Mapped[str] = mapped_column(String(120), nullable=False, default="default")
    key_prefix: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)

    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    team: Mapped["Team"] = relationship(back_populates="api_keys")


class RoutingPolicy(Base):
    """Per-team routing policy used when `model="auto"` or unknown."""

    __tablename__ = "routing_policies"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    team_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("teams.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
        index=True,
    )
    # Strategy: "cheapest" | "fastest" | "best_quality"
    strategy: Mapped[str] = mapped_column(String(32), nullable=False, default="fastest")

    # Optional explicit overrides (null = use gateway defaults for strategy)
    primary_provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    fallback_provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    primary_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    fallback_model: Mapped[str | None] = mapped_column(String(120), nullable=True)

    enable_semantic_cache: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enable_pii_redaction: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    extra_config: Mapped[dict[str, Any]] = mapped_column(JSONColumn, nullable=False, default=dict)

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    team: Mapped["Team"] = relationship(back_populates="routing_policy")


class PromptVersion(Base):
    """Versioned prompt registry supporting v1 vs v2 evaluations and rollbacks."""

    __tablename__ = "prompt_versions"
    __table_args__ = (
        UniqueConstraint("name", "version", name="uq_prompt_name_version"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    team_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    user_template: Mapped[str | None] = mapped_column(Text, nullable=True)
    default_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    temperature: Mapped[float | None] = mapped_column(Float, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONColumn, nullable=False, default=dict)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    team: Mapped["Team | None"] = relationship(back_populates="prompt_versions")


class Trace(Base):
    """Async observability trace persisted by the background worker (Redis -> Postgres)."""

    __tablename__ = "traces"
    __table_args__ = (
        Index("ix_traces_team_created", "team_id", "created_at"),
        Index("ix_traces_provider_status", "provider", "status_code"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    team_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True, index=True
    )
    api_key_prefix: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # Routing metadata
    requested_model: Mapped[str] = mapped_column(String(120), nullable=False)
    resolved_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    routing_strategy: Mapped[str | None] = mapped_column(String(32), nullable=True)
    fallback_used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    fallback_from: Mapped[str | None] = mapped_column(String(32), nullable=True)
    chaos_header: Mapped[str | None] = mapped_column(String(120), nullable=True)
    cache_hit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_streaming: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    has_tools: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Guardrails
    pii_redacted_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    guardrail_blocked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    guardrail_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Performance & cost
    status_code: Mapped[int] = mapped_column(Integer, nullable=False, default=200)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_inr: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)

    # Redacted payload snapshots (NEVER raw customer PII in production)
    prompt_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_preview: Mapped[dict[str, Any] | None] = mapped_column(JSONColumn, nullable=True)
    response_preview: Mapped[dict[str, Any] | None] = mapped_column(JSONColumn, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    team: Mapped["Team | None"] = relationship(back_populates="traces")


class EvalRun(Base):
    """Stores results comparing prompt v1 vs v2 across models on accuracy, latency, and cost."""

    __tablename__ = "eval_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")

    prompt_v1_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("prompt_versions.id", ondelete="SET NULL"), nullable=True
    )
    prompt_v2_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("prompt_versions.id", ondelete="SET NULL"), nullable=True
    )
    models_compared: Mapped[list[str]] = mapped_column(JSONColumn, nullable=False, default=list)
    dataset_name: Mapped[str] = mapped_column(String(120), nullable=False, default="tomato-refunds-v1")
    total_cases: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    summary_metrics: Mapped[dict[str, Any]] = mapped_column(JSONColumn, nullable=False, default=dict)
    case_results: Mapped[list[dict[str, Any]]] = mapped_column(JSONColumn, nullable=False, default=list)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MockOrder(Base):
    """Mock Tomato food-delivery orders used by the reference refund-resolution agent."""

    __tablename__ = "mock_orders"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    order_number: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    customer_name: Mapped[str] = mapped_column(String(120), nullable=False)
    customer_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    restaurant_name: Mapped[str] = mapped_column(String(160), nullable=False)
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSONColumn, nullable=False, default=list)
    total_amount_inr: Mapped[float] = mapped_column(Float, nullable=False)
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="delivered")
    payment_method: Mapped[str] = mapped_column(String(40), nullable=False, default="upi")
    refund_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    refund_status: Mapped[str] = mapped_column(String(40), nullable=False, default="none")
    refund_amount_inr: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    refund_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    ordered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )
