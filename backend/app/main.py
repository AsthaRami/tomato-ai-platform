"""FastAPI entrypoint for the Tomato AI Platform (Data Plane Gateway)."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import AsyncSessionLocal, check_db_health, close_db, get_db, init_db
from app.models import ApiKey, RoutingPolicy, Team, Trace
from app.providers import build_provider_registry
from app.routes import eval_hooks, gateway
from app.schemas import HealthResponse
from app.security import hash_api_key, slugify
from app.services.limits import LimitsService, get_full_pricing_table_inr
from app.services.router import SmartRouter
from app.services.semantic_cache import SemanticCacheService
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
    """Manage DB schema init, Redis connection, httpx pool, and M2–M5 services."""
    logger.info(
        "Starting %s v%s (%s) | eval_hooks=%s",
        settings.app_name,
        settings.app_version,
        settings.app_env,
        settings.enable_eval_hooks,
    )

    await init_db()
    await _ensure_bootstrap_team()
    await state_store.connect()

    http_client = httpx.AsyncClient(
        limits=httpx.Limits(max_connections=200, max_keepalive_connections=50),
        follow_redirects=True,
    )
    app.state.http_client = http_client
    app.state.providers = build_provider_registry(settings, http_client)

    # Instantiate M2–M5 data-plane services
    app.state.router = SmartRouter(settings=settings, store=state_store)
    app.state.limits = LimitsService(settings=settings, store=state_store)
    semantic_cache = SemanticCacheService(settings=settings)
    semantic_cache.set_http_client(http_client)
    await semantic_cache.initialize()
    app.state.semantic_cache = semantic_cache

    try:
        yield
    finally:
        logger.info("Shutting down %s...", settings.app_name)
        await http_client.aclose()
        await state_store.close()
        await close_db()


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description=(
        "Production-grade, OpenAI-compatible internal LLM Gateway with routing, "
        "fallbacks, circuit breaker, budgets, rate limits, semantic cache, and guardrails."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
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


# Always mount OpenAI-compatible gateway routes
app.include_router(gateway.router)

# Mount evaluation hooks only when explicitly enabled
if settings.enable_eval_hooks:
    app.include_router(eval_hooks.router)
    logger.info("Eval hook endpoints enabled: POST /api/eval/team, GET /api/eval/providers")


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


@app.get("/api/admin/metrics", tags=["admin"])
async def admin_metrics(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Return live gateway operational metrics (circuit breakers, cache, spend, queue depth)."""
    cb_status = await request.app.state.router.circuit_breaker.get_status()
    cache_metrics = request.app.state.semantic_cache.metrics()
    redis_status = await state_store.health()
    queue_depth = await state_store.queue_depth()

    team_row = (
        await db.execute(
            select(
                func.count(Team.id),
                func.coalesce(func.sum(Team.spent_inr), 0.0),
                func.coalesce(func.sum(Team.budget_inr), 0.0),
            )
        )
    ).first()
    trace_count = (await db.execute(select(func.count(Trace.id)))).scalar_one()

    return {
        "service": settings.app_name,
        "version": settings.app_version,
        "providers_configured": settings.configured_providers,
        "circuit_breakers": cb_status,
        "semantic_cache": cache_metrics,
        "redis": redis_status,
        "trace_queue_depth": queue_depth,
        "totals": {
            "teams": int(team_row[0] if team_row else 0),
            "spent_inr": round(float(team_row[1] if team_row else 0.0), 6),
            "budget_inr": round(float(team_row[2] if team_row else 0.0), 2),
            "persisted_traces": int(trace_count or 0),
        },
        "pricing_inr_per_1k": get_full_pricing_table_inr(settings.usd_to_inr_rate),
    }
