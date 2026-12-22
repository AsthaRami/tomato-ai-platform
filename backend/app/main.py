"""FastAPI entrypoint for the Tomato AI Platform (Data Plane + Control Plane)."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import select

from app.config import get_settings
from app.database import AsyncSessionLocal, check_db_health, close_db, init_db
from app.models import ApiKey, RoutingPolicy, Team
from app.providers import SUPPORTED_PROVIDERS, build_provider_registry
from app.routes import admin, agent, eval_hooks, gateway, prompts
from app.schemas import HealthResponse
from app.security import hash_api_key, slugify
from app.services.limits import LimitsService
from app.services.router import SmartRouter
from app.services.seed import seed_initial_data
from app.services.semantic_cache import SemanticCacheService
from app.services.shadow_mode import ShadowModeService
from app.services.tracer import TraceWorker
from app.state import state_store

settings = get_settings()

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)


async def _ensure_bootstrap_team() -> None:
    """Optionally seed a dev team + API key when BOOTSTRAP_API_KEY is explicitly set."""
    raw_key = (settings.bootstrap_api_key or "").strip()
    if not raw_key:
        return

    key_hash = hash_api_key(raw_key)
    async with AsyncSessionLocal() as db:
        existing_key = (
            await db.execute(select(ApiKey).where(ApiKey.key_hash == key_hash))
        ).scalar_one_or_none()
        if existing_key is not None:
            return

        team_slug = slugify(settings.bootstrap_team_name)
        team = (
            await db.execute(select(Team).where(Team.slug == team_slug))
        ).scalar_one_or_none()

        if team is None:
            team = Team(
                name=settings.bootstrap_team_name,
                slug=team_slug,
                description="Bootstrap team seeded from BOOTSTRAP_API_KEY env var",
                rpm_limit=settings.default_rpm_limit,
                budget_inr=settings.default_budget_inr,
                is_active=True,
            )
            db.add(team)
            await db.flush()
            db.add(
                RoutingPolicy(
                    team_id=team.id,
                    strategy=settings.default_routing_strategy,
                )
            )

        db.add(
            ApiKey(
                team_id=team.id,
                label="bootstrap",
                key_prefix=raw_key[:12],
                key_hash=key_hash,
                is_active=True,
            )
        )
        await db.commit()
        logger.info("Seeded bootstrap API key for team '%s'.", team.slug)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage DB schema, seed data, Redis, TraceWorker, httpx pool, and M2–M8 services."""
    logger.info(
        "Starting %s v%s (%s) | eval_hooks=%s",
        settings.app_name,
        settings.app_version,
        settings.app_env,
        settings.enable_eval_hooks,
    )

    await init_db()
    await _ensure_bootstrap_team()
    refund_agent_api_key = await seed_initial_data()
    app.state.refund_agent_api_key = refund_agent_api_key

    await state_store.connect()

    http_client = httpx.AsyncClient(
        limits=httpx.Limits(max_connections=200, max_keepalive_connections=50),
        follow_redirects=True,
    )
    app.state.http_client = http_client
    app.state.providers = build_provider_registry(settings, http_client)

    # M2–M5 data-plane intelligence services
    app.state.router = SmartRouter(settings=settings, store=state_store)
    app.state.limits = LimitsService(settings=settings, store=state_store)
    semantic_cache = SemanticCacheService(settings=settings)
    semantic_cache.set_http_client(http_client)
    await semantic_cache.initialize()
    app.state.semantic_cache = semantic_cache

    # Live A/B Shadow Mode service
    app.state.shadow_mode = ShadowModeService(settings=settings)

    # M7 non-blocking async trace pipeline worker
    trace_worker = TraceWorker(store=state_store)
    app.state.trace_worker = trace_worker
    trace_worker.start()

    try:
        yield
    finally:
        logger.info("Shutting down %s...", settings.app_name)
        await trace_worker.stop()
        await http_client.aclose()
        await state_store.close()
        await close_db()


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description=(
        "Production-grade, OpenAI-compatible internal LLM Gateway with routing, "
        "fallbacks, circuit breaker, budgets, rate limits, semantic cache, guardrails, "
        "async traces, prompt registry, eval runner, and refund-resolution agent."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[
        "X-Tomato-Request-Id",
        "X-Tomato-Provider",
        "X-Tomato-Model",
        "X-Tomato-Cache",
        "X-Tomato-Fallback",
        "X-Tomato-Fallback-Used",
        "X-Tomato-Chaos-Triggered",
        "X-Tomato-Routing-Strategy",
        "X-Tomato-Latency-Ms",
        "X-Tomato-PII-Redacted",
        "X-Tomato-JSON-Repaired",
        "X-Tomato-Cost-INR",
    ],
)


@app.exception_handler(HTTPException)
async def openai_compatible_http_exception_handler(
    request: Request, exc: HTTPException
) -> JSONResponse:
    """Return top-level OpenAI `{"error": ...}` shape for `/v1/*` routes."""
    if request.url.path.startswith("/v1/") and isinstance(exc.detail, dict) and "error" in exc.detail:
        return JSONResponse(
            status_code=exc.status_code,
            content=exc.detail,
            headers=exc.headers or {},
        )
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
        headers=exc.headers or {},
    )


# Data Plane (OpenAI-compatible gateway)
app.include_router(gateway.router)

# Control Plane Admin APIs (M6 & M7)
app.include_router(admin.router)
app.include_router(prompts.router)

# Reference App: Refund-Resolution Agent (M8)
app.include_router(agent.router)

# Evaluation hooks (mounted only when explicitly enabled)
if settings.enable_eval_hooks:
    app.include_router(eval_hooks.router)
    logger.info("Eval hook endpoints enabled: POST /api/eval/team, GET /api/eval/providers")


class ProviderOutageRequest(BaseModel):
    """Toggle body for `POST /admin/providers/{provider}/outage`."""

    enabled: bool


@app.post("/admin/providers/{provider}/outage", tags=["admin"])
async def toggle_provider_outage(
    provider: str,
    body: ProviderOutageRequest,
    request: Request,
) -> dict[str, Any]:
    """Force a provider's circuit breaker OPEN (simulated outage) or reset it CLOSED."""
    canonical = provider.strip().lower()
    if canonical not in SUPPORTED_PROVIDERS:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown provider '{provider}'. Supported providers: {list(SUPPORTED_PROVIDERS)}",
        )

    status_snapshot = await request.app.state.router.circuit_breaker.force_outage(
        canonical, enabled=body.enabled
    )
    return {
        "provider": canonical,
        "enabled": body.enabled,
        "circuit_breaker": status_snapshot,
    }


class ShadowModeConfigRequest(BaseModel):
    """Toggle & target provider body for `POST /admin/shadow-mode`."""

    enabled: bool
    shadow_provider: str | None = None


@app.post("/admin/shadow-mode", tags=["admin"])
async def configure_shadow_mode(
    body: ShadowModeConfigRequest,
    request: Request,
) -> dict[str, Any]:
    """Enable/disable live A/B Shadow Mode and select shadow provider (`groq` | `gemini`)."""
    try:
        return request.app.state.shadow_mode.configure(
            enabled=body.enabled,
            shadow_provider=body.shadow_provider,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/admin/shadow-mode", tags=["admin"])
async def get_shadow_mode(request: Request) -> dict[str, Any]:
    """Return current Shadow Mode configuration and latest comparison records."""
    return request.app.state.shadow_mode.get_state()


@app.get("/health", response_model=HealthResponse, tags=["health"])
async def health_check(request: Request) -> HealthResponse:
    """Return gateway health, DB/Redis status, providers, circuit breakers, and cache stats."""
    db_ok, db_error = await check_db_health()
    redis_status = await state_store.health()
    providers = settings.configured_providers
    any_provider = any(providers.values())

    cb_status: dict[str, Any] = {}
    if hasattr(request.app.state, "router"):
        cb_status = await request.app.state.router.circuit_breaker.get_status()

    cache_metrics: dict[str, Any] = {}
    if hasattr(request.app.state, "semantic_cache"):
        cache_metrics = request.app.state.semantic_cache.metrics()

    overall = "ok" if (db_ok and any_provider) else "degraded"
    return HealthResponse(
        status=overall,
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
        database={
            "status": "ok" if db_ok else "error",
            "dialect": "sqlite" if settings.is_sqlite else "postgresql",
            **({"error": db_error} if db_error else {}),
        },
        redis=redis_status,
        providers=providers,
        circuit_breakers=cb_status,
        cache=cache_metrics,
        eval_hooks_enabled=settings.enable_eval_hooks,
    )
