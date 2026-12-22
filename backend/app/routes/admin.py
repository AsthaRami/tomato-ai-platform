"""M7: Control Plane Admin APIs — metrics, traces, teams, keys, and mock orders.

Endpoints:
- `GET /api/admin/metrics`
- `GET /api/admin/traces`
- `GET /api/admin/teams`
- `POST /api/admin/teams`
- `PATCH /api/admin/teams/{team_id}`
- `POST /api/admin/teams/{team_id}/keys`
- `GET /api/admin/orders`
"""

from __future__ import annotations

import math
import secrets
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.database import get_db
from app.models import ApiKey, MockOrder, RoutingPolicy, Team, Trace
from app.security import generate_api_key, slugify
from app.services.limits import calculate_cost_inr, get_full_pricing_table_inr
from app.state import state_store

router = APIRouter(prefix="/api/admin", tags=["admin"])

# Baseline premium model used to estimate savings vs. smart routing + semantic caching
SAVINGS_BASELINE_MODEL = "gemini-2.5-pro"


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------

class TeamCreateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(..., min_length=2, max_length=120)
    description: str | None = None
    rpm_limit: int | None = Field(default=None, ge=1, le=100_000)
    rpm: int | None = Field(default=None, ge=1, le=100_000)
    budget_inr: float = Field(default=500.0, gt=0.0)
    routing_strategy: Literal["cheapest", "fastest", "best_quality"] | None = None
    routing_policy: Literal["cheapest", "fastest", "best_quality"] | None = None
    blocked_topics: list[str] = Field(default_factory=list)


class TeamPatchBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = None
    rpm_limit: int | None = Field(default=None, ge=1, le=100_000)
    rpm: int | None = Field(default=None, ge=1, le=100_000)
    budget_inr: float | None = Field(default=None, gt=0.0)
    spent_inr: float | None = Field(default=None, ge=0.0)
    routing_strategy: Literal["cheapest", "fastest", "best_quality"] | None = None
    routing_policy: Literal["cheapest", "fastest", "best_quality"] | None = None
    blocked_topics: list[str] | None = None
    is_active: bool | None = None


class ApiKeyCreateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    label: str = Field(default="dashboard-key", min_length=1, max_length=120)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    sorted_vals = sorted(values)
    idx = max(0, min(len(sorted_vals) - 1, math.ceil((pct / 100.0) * len(sorted_vals)) - 1))
    return round(float(sorted_vals[idx]), 2)


def _serialize_team(team: Team, request_count: int = 0) -> dict[str, Any]:
    policy = team.routing_policy
    active_keys = [
        {
            "id": k.id,
            "label": k.label,
            "key_prefix": k.key_prefix,
            "is_active": k.is_active,
            "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
            "created_at": k.created_at.isoformat() if k.created_at else None,
        }
        for k in (team.api_keys or [])
        if k.label != "internal-refund-agent-runtime"
    ]
    return {
        "id": team.id,
        "name": team.name,
        "slug": team.slug,
        "description": team.description,
        "rpm_limit": int(team.rpm_limit),
        "budget_inr": round(float(team.budget_inr), 2),
        "spent_inr": round(float(team.spent_inr), 6),
        "remaining_inr": round(max(0.0, float(team.budget_inr) - float(team.spent_inr)), 6),
        "blocked_topics": list(team.blocked_topics or []),
        "routing_policy": policy.strategy if policy else "fastest",
        "routing_strategy": policy.strategy if policy else "fastest",
        "is_active": team.is_active,
        "is_eval_team": team.is_eval_team,
        "request_count": request_count,
        "api_keys": active_keys,
        "key_count": len([k for k in active_keys if k["is_active"]]),
        "created_at": team.created_at.isoformat() if team.created_at else None,
        "updated_at": team.updated_at.isoformat() if team.updated_at else None,
    }


def _extract_prompt_preview(preview: dict[str, Any] | None) -> Any:
    if not preview:
        return None
    if "data" in preview:
        return preview["data"]
    if "truncated" in preview:
        return preview["truncated"]
    return preview


# ---------------------------------------------------------------------------
# Observability Metrics
# ---------------------------------------------------------------------------

@router.get("/metrics")
async def get_admin_metrics(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Return aggregated gateway observability metrics, spend by team, and circuit breakers."""
    settings = get_settings()
    cb_status = await request.app.state.router.circuit_breaker.get_status()
    cache_metrics = request.app.state.semantic_cache.metrics()
    redis_status = await state_store.health()
    queue_depth = await state_store.queue_depth()
    worker_stats = request.app.state.trace_worker.stats if hasattr(request.app.state, "trace_worker") else {}

    # Aggregate trace metrics (including token counts for savings calculation)
    trace_rows = (
        await db.execute(
            select(
                Trace.latency_ms,
                Trace.status_code,
                Trace.cache_hit,
                Trace.cost_inr,
                Trace.provider,
                Trace.team_id,
                Trace.prompt_tokens,
                Trace.completion_tokens,
            )
        )
    ).all()

    total_requests = len(trace_rows)
    latencies = [float(r[0] or 0.0) for r in trace_rows]
    error_count = sum(1 for r in trace_rows if int(r[1] or 200) >= 400)
    cache_hits = sum(1 for r in trace_rows if bool(r[2]))
    trace_spend = sum(float(r[3] or 0.0) for r in trace_rows)

    p50_ms = _percentile(latencies, 50)
    p95_ms = _percentile(latencies, 95)
    error_rate = round(error_count / total_requests, 4) if total_requests > 0 else 0.0
    trace_cache_hit_rate = round(cache_hits / total_requests, 4) if total_requests > 0 else 0.0
    # Prefer live semantic cache hit rate when lookups occurred, else persisted trace ratio
    cache_hit_rate = (
        cache_metrics.get("hit_rate", trace_cache_hit_rate)
        if (cache_metrics.get("hits", 0) + cache_metrics.get("misses", 0)) > 0
        else trace_cache_hit_rate
    )

    # Real savings calculator: actual spend vs. baseline premium model with zero caching
    non_cached_ok = [
        (int(r[6] or 0), int(r[7] or 0), float(r[3] or 0.0))
        for r in trace_rows
        if int(r[1] or 200) < 400 and not bool(r[2])
    ]
    avg_prompt_tok = (
        sum(t[0] for t in non_cached_ok) / len(non_cached_ok)
        if non_cached_ok
        else 120.0
    )
    avg_completion_tok = (
        sum(t[1] for t in non_cached_ok) / len(non_cached_ok)
        if non_cached_ok
        else 150.0
    )

    savings_from_cache_inr = 0.0
    savings_from_routing_inr = 0.0
    actual_ok_spend = 0.0

    for _, status_code, is_hit, cost_val, _, _, p_tok, c_tok in trace_rows:
        if int(status_code or 200) >= 400:
            continue
        p_t = int(p_tok or 0)
        c_t = int(c_tok or 0)
        cost_f = float(cost_val or 0.0)
        if bool(is_hit):
            est_p = p_t if p_t > 0 else int(round(avg_prompt_tok))
            est_c = c_t if c_t > 0 else int(round(avg_completion_tok))
            savings_from_cache_inr += calculate_cost_inr(
                model=SAVINGS_BASELINE_MODEL,
                prompt_tokens=est_p,
                completion_tokens=est_c,
                usd_to_inr_rate=settings.usd_to_inr_rate,
            )
        else:
            actual_ok_spend += cost_f
            baseline_cost = calculate_cost_inr(
                model=SAVINGS_BASELINE_MODEL,
                prompt_tokens=p_t,
                completion_tokens=c_t,
                usd_to_inr_rate=settings.usd_to_inr_rate,
            )
            savings_from_routing_inr += max(0.0, baseline_cost - cost_f)

    savings_from_cache_inr = round(savings_from_cache_inr, 6)
    savings_from_routing_inr = round(savings_from_routing_inr, 6)
    total_saved_inr = round(savings_from_cache_inr + savings_from_routing_inr, 6)
    baseline_total_inr = round(actual_ok_spend + total_saved_inr, 6)
    savings_percent = (
        round((total_saved_inr / baseline_total_inr) * 100.0, 1)
        if baseline_total_inr > 0
        else 0.0
    )

    provider_breakdown: dict[str, int] = {}
    team_req_counts: dict[str, int] = {}
    for _, _, _, _, prov, tid, _, _ in trace_rows:
        if prov:
            provider_breakdown[str(prov)] = provider_breakdown.get(str(prov), 0) + 1
        if tid:
            team_req_counts[str(tid)] = team_req_counts.get(str(tid), 0) + 1

    # Spend breakdown by team
    teams = (
        await db.execute(
            select(Team).options(selectinload(Team.routing_policy)).order_by(Team.spent_inr.desc())
        )
    ).scalars().all()

    total_team_spend = sum(float(t.spent_inr or 0.0) for t in teams)
    total_budget = sum(float(t.budget_inr or 0.0) for t in teams)
    spend_by_team = [
        {
            "team_id": t.id,
            "team_name": t.name,
            "slug": t.slug,
            "spent_inr": round(float(t.spent_inr or 0.0), 6),
            "budget_inr": round(float(t.budget_inr or 0.0), 2),
            "utilization_pct": round(
                (float(t.spent_inr or 0.0) / float(t.budget_inr)) * 100.0, 2
            ) if float(t.budget_inr or 0.0) > 0 else 0.0,
            "routing_policy": t.routing_policy.strategy if t.routing_policy else "fastest",
            "requests": team_req_counts.get(t.id, 0),
        }
        for t in teams
    ]

    return {
        "service": settings.app_name,
        "version": settings.app_version,
        "total_requests": total_requests,
        "p50_latency_ms": p50_ms,
        "p95_latency_ms": p95_ms,
        "error_rate": error_rate,
        "error_count": error_count,
        "cache_hit_rate": round(float(cache_hit_rate), 4),
        "total_spend_inr": round(max(total_team_spend, trace_spend), 6),
        "total_budget_inr": round(total_budget, 2),
        "savings_from_cache_inr": savings_from_cache_inr,
        "savings_from_routing_inr": savings_from_routing_inr,
        "total_saved_inr": total_saved_inr,
        "savings_percent": savings_percent,
        "baseline_model": SAVINGS_BASELINE_MODEL,
        "baseline_total_inr": baseline_total_inr,
        "savings": {
            "baseline_model": SAVINGS_BASELINE_MODEL,
            "baseline_total_inr": baseline_total_inr,
            "savings_from_cache_inr": savings_from_cache_inr,
            "savings_from_routing_inr": savings_from_routing_inr,
            "total_saved_inr": total_saved_inr,
            "savings_percent": savings_percent,
        },
        "spend_by_team": spend_by_team,
        "requests_by_provider": provider_breakdown,
        "providers_configured": settings.configured_providers,
        "circuit_breakers": cb_status,
        "semantic_cache": cache_metrics,
        "redis": redis_status,
        "trace_queue_depth": queue_depth,
        "trace_worker": worker_stats,
        "totals": {
            "teams": len(teams),
            "spent_inr": round(max(total_team_spend, trace_spend), 6),
            "budget_inr": round(total_budget, 2),
            "persisted_traces": total_requests,
        },
        "pricing_inr_per_1k": get_full_pricing_table_inr(settings.usd_to_inr_rate),
    }


# ---------------------------------------------------------------------------
# Paginated Traces Explorer
# ---------------------------------------------------------------------------

@router.get("/traces")
async def list_traces(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    team_id: str | None = Query(default=None),
    provider: str | None = Query(default=None),
    request_id: str | None = Query(default=None),
    cache_hit: bool | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Return paginated list of recent traces with optional filters."""
    conditions = []
    if team_id:
        conditions.append(Trace.team_id == team_id)
    if provider:
        conditions.append(Trace.provider == provider)
    if request_id:
        conditions.append(Trace.request_id == request_id)
    if cache_hit is not None:
        conditions.append(Trace.cache_hit == cache_hit)

    count_stmt = select(func.count(Trace.id))
    list_stmt = (
        select(Trace, Team.name)
        .outerjoin(Team, Trace.team_id == Team.id)
        .order_by(Trace.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    if conditions:
        count_stmt = count_stmt.where(*conditions)
        list_stmt = list_stmt.where(*conditions)

    total = int((await db.execute(count_stmt)).scalar_one() or 0)
    rows = (await db.execute(list_stmt)).all()

    items = [
        {
            "id": t.id,
            "request_id": t.request_id,
            "team_id": t.team_id,
            "team_name": team_name or "unknown",
            "api_key_prefix": t.api_key_prefix,
            "model_requested": t.requested_model,
            "provider": t.provider,
            "model_used": t.resolved_model,
            "routing_strategy": t.routing_strategy,
            "tokens_in": int(t.prompt_tokens or 0),
            "tokens_out": int(t.completion_tokens or 0),
            "total_tokens": int(t.total_tokens or 0),
            "cost_inr": round(float(t.cost_inr or 0.0), 6),
            "latency_ms": round(float(t.latency_ms or 0.0), 2),
            "cache_hit": bool(t.cache_hit),
            "fallback_used": bool(t.fallback_used),
            "fallback_from": t.fallback_from,
            "chaos_header": t.chaos_header,
            "is_streaming": bool(t.is_streaming),
            "has_tools": bool(t.has_tools),
            "pii_redacted_count": int(t.pii_redacted_count or 0),
            "guardrail_blocked": bool(t.guardrail_blocked),
            "guardrail_reason": t.guardrail_reason,
            "prompt_version": t.prompt_version,
            "status_code": int(t.status_code or 200),
            "error_message": t.error_message,
            "redacted_prompt_preview": _extract_prompt_preview(t.request_preview),
            "response_preview": _extract_prompt_preview(t.response_preview),
            "created_at": t.created_at.isoformat() if t.created_at else None,
        }
        for t, team_name in rows
    ]

    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": items,
    }


# ---------------------------------------------------------------------------
# Teams & API Keys Management
# ---------------------------------------------------------------------------

@router.get("/teams")
async def list_teams(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    teams = (
        await db.execute(
            select(Team)
            .options(selectinload(Team.routing_policy), selectinload(Team.api_keys))
            .order_by(Team.created_at.desc())
        )
    ).scalars().all()

    count_rows = (
        await db.execute(
            select(Trace.team_id, func.count(Trace.id)).group_by(Trace.team_id)
        )
    ).all()
    counts = {str(tid): int(cnt) for tid, cnt in count_rows if tid}

    return {"items": [_serialize_team(t, counts.get(t.id, 0)) for t in teams]}


@router.post("/teams", status_code=status.HTTP_201_CREATED)
async def create_team(
    body: TeamCreateBody,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    base_slug = slugify(body.name)
    slug = base_slug
    existing = (await db.execute(select(Team).where(Team.slug == slug))).scalar_one_or_none()
    if existing is not None:
        slug = f"{base_slug}-{secrets.token_hex(2)}"

    rpm_limit = body.rpm_limit or body.rpm or 60
    strategy = body.routing_policy or body.routing_strategy or "fastest"

    team = Team(
        name=body.name.strip(),
        slug=slug,
        description=body.description,
        rpm_limit=rpm_limit,
        budget_inr=body.budget_inr,
        spent_inr=0.0,
        blocked_topics=body.blocked_topics,
        is_active=True,
        is_eval_team=False,
    )
    db.add(team)
    await db.flush()

    db.add(RoutingPolicy(team_id=team.id, strategy=strategy))

    raw_key, key_prefix, key_hash = generate_api_key()
    db.add(
        ApiKey(
            team_id=team.id,
            label="initial-key",
            key_prefix=key_prefix,
            key_hash=key_hash,
            is_active=True,
        )
    )
    await db.commit()

    refreshed = (
        await db.execute(
            select(Team)
            .options(selectinload(Team.routing_policy), selectinload(Team.api_keys))
            .where(Team.id == team.id)
        )
    ).scalar_one()

    return {
        "team": _serialize_team(refreshed, 0),
        "api_key": raw_key,
    }


@router.patch("/teams/{team_id}")
async def update_team(
    team_id: str,
    body: TeamPatchBody,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    team = (
        await db.execute(
            select(Team)
            .options(selectinload(Team.routing_policy), selectinload(Team.api_keys))
            .where(Team.id == team_id)
        )
    ).scalar_one_or_none()
    if team is None:
        raise HTTPException(status_code=404, detail="Team not found.")

    if body.name is not None:
        team.name = body.name.strip()
    if body.description is not None:
        team.description = body.description
    if body.rpm_limit is not None or body.rpm is not None:
        team.rpm_limit = int(body.rpm_limit or body.rpm)
    if body.budget_inr is not None:
        team.budget_inr = float(body.budget_inr)
    if body.spent_inr is not None:
        team.spent_inr = float(body.spent_inr)
    if body.blocked_topics is not None:
        team.blocked_topics = [t.strip() for t in body.blocked_topics if t and t.strip()]
    if body.is_active is not None:
        team.is_active = body.is_active

    strategy = body.routing_policy or body.routing_strategy
    if strategy is not None:
        if team.routing_policy is None:
            policy = RoutingPolicy(team_id=team.id, strategy=strategy)
            db.add(policy)
        else:
            team.routing_policy.strategy = strategy

    await db.commit()
    await db.refresh(team)
    refreshed = (
        await db.execute(
            select(Team)
            .options(selectinload(Team.routing_policy), selectinload(Team.api_keys))
            .where(Team.id == team_id)
        )
    ).scalar_one()
    return {"team": _serialize_team(refreshed)}


@router.post("/teams/{team_id}/keys", status_code=status.HTTP_201_CREATED)
async def create_team_api_key(
    team_id: str,
    body: ApiKeyCreateBody | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    team = (await db.execute(select(Team).where(Team.id == team_id))).scalar_one_or_none()
    if team is None:
        raise HTTPException(status_code=404, detail="Team not found.")

    label = (body.label if body else "dashboard-key").strip() or "dashboard-key"
    raw_key, key_prefix, key_hash = generate_api_key()
    key = ApiKey(
        team_id=team.id,
        label=label,
        key_prefix=key_prefix,
        key_hash=key_hash,
        is_active=True,
    )
    db.add(key)
    await db.commit()

    return {
        "api_key": raw_key,
        "id": key.id,
        "team_id": team.id,
        "label": key.label,
        "key_prefix": key_prefix,
        "created_at": key.created_at.isoformat() if key.created_at else None,
    }


# ---------------------------------------------------------------------------
# Mock Orders (helpful for Refund Agent UI live side panel)
# ---------------------------------------------------------------------------

@router.get("/orders")
async def list_mock_orders(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    orders = (
        await db.execute(select(MockOrder).order_by(MockOrder.order_number.asc()))
    ).scalars().all()
    return {
        "items": [
            {
                "id": o.id,
                "order_number": o.order_number,
                "customer_name": o.customer_name,
                "restaurant_name": o.restaurant_name,
                "items": o.items,
                "total_amount_inr": round(float(o.total_amount_inr), 2),
                "status": o.status,
                "payment_method": o.payment_method,
                "refund_eligible": bool(o.refund_eligible),
                "refund_status": o.refund_status,
                "refund_amount_inr": round(float(o.refund_amount_inr), 2),
                "refund_reason": o.refund_reason,
                "notes": o.notes,
                "ordered_at": o.ordered_at.isoformat() if o.ordered_at else None,
            }
            for o in orders
        ]
    }
