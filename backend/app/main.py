"""FastAPI entrypoint for the Tomato AI Platform (Data Plane Gateway)."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import select

from app.config import get_settings
from app.database import AsyncSessionLocal, check_db_health, close_db, init_db
from app.models import ApiKey, RoutingPolicy, Team
from app.providers import build_provider_registry
from app.routes import eval_hooks, gateway
from app.schemas import HealthResponse
from app.security import hash_api_key, slugify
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
    """Manage DB schema init, Redis connection, and shared httpx client pool."""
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
        "fallbacks, chaos testing hooks, streaming, and tool-call pass-through."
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
async def health_check() -> HealthResponse:
    """Return gateway health, DB/Redis status, and configured LLM providers."""
    db_ok, db_error = await check_db_health()
    redis_status = await state_store.health()
    providers = settings.configured_providers
    any_provider = any(providers.values())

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
        eval_hooks_enabled=settings.enable_eval_hooks,
    )
