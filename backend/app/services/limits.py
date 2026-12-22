"""M3: Per-Key Sliding-Window Rate Limiting & Per-Team ₹ (INR) / Token Budgets.

Features:
- Per-API-key RPM limit via Redis sliding-window sorted set (with in-memory fallback)
- Accurate per-1K-token pricing table in ₹ (INR) for Gemini & Groq models
- Pre-flight INR budget & optional token budget enforcement returning HTTP `429`
  with OpenAI-style `error.code`: `rate_limit_exceeded` or `budget_exceeded`
- Atomic post-completion INR cost deduction in SQLAlchemy DB (`spent_inr = spent_inr + cost`)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import ApiKey, Team, Trace
from app.providers import MODEL_PRICING_USD_PER_1M
from app.state import StateStore

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LimitCheckResult:
    """Result of pre-flight rate limit and budget verification."""

    allowed: bool
    error_code: str | None = None
    message: str | None = None
    retry_after_seconds: int = 0
    current_rpm: int = 0
    rpm_limit: int = 0
    spent_inr: float = 0.0
    budget_inr: float = 0.0


def get_model_pricing_inr_per_1k(model: str, usd_to_inr_rate: float) -> tuple[float, float]:
    """Return `(input_inr_per_1k_tokens, output_inr_per_1k_tokens)` for a model."""
    in_usd_1m, out_usd_1m = MODEL_PRICING_USD_PER_1M.get(model, (0.20, 0.60))
    # USD per 1M -> USD per 1K (/ 1000) -> INR per 1K (* usd_to_inr_rate)
    in_inr_1k = (in_usd_1m / 1000.0) * usd_to_inr_rate
    out_inr_1k = (out_usd_1m / 1000.0) * usd_to_inr_rate
    return round(in_inr_1k, 6), round(out_inr_1k, 6)


def get_full_pricing_table_inr(usd_to_inr_rate: float) -> dict[str, dict[str, float]]:
    """Return full pricing catalog in INR per 1K tokens for transparency/metrics."""
    table: dict[str, dict[str, float]] = {}
    for model in MODEL_PRICING_USD_PER_1M:
        in_inr_1k, out_inr_1k = get_model_pricing_inr_per_1k(model, usd_to_inr_rate)
        table[model] = {
            "input_inr_per_1k": in_inr_1k,
            "output_inr_per_1k": out_inr_1k,
        }
    return table


def calculate_cost_inr(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    usd_to_inr_rate: float,
) -> float:
    """Calculate exact cost in ₹ (INR) from provider token counts."""
    in_inr_1k, out_inr_1k = get_model_pricing_inr_per_1k(model, usd_to_inr_rate)
    cost = (
        (max(prompt_tokens, 0) / 1000.0) * in_inr_1k
        + (max(completion_tokens, 0) / 1000.0) * out_inr_1k
    )
    return round(cost, 6)


class LimitsService:
    """Enforces per-key RPM limits and per-team INR/token budgets."""

    def __init__(self, settings: Settings, store: StateStore) -> None:
        self.settings = settings
        self.store = store
        self._in_memory_tokens: dict[str, int] = {}

    async def check_request_allowed(
        self,
        *,
        team: Team,
        api_key: ApiKey,
        db: AsyncSession,
    ) -> LimitCheckResult:
        """Run pre-flight checks: (1) per-key RPM, (2) team INR budget, (3) optional token budget."""
        # 1. Per-key sliding-window RPM rate limit
        rpm_limit = max(1, int(team.rpm_limit or self.settings.default_rpm_limit))
        rpm_key = f"tomato:rpm:key:{api_key.id}"
        allowed, current_rpm, retry_after = await self.store.sliding_window_rate_limit(
            key=rpm_key, limit=rpm_limit, window_seconds=60
        )
        if not allowed:
            return LimitCheckResult(
                allowed=False,
                error_code="rate_limit_exceeded",
                message=(
                    f"Rate limit exceeded for API key '{api_key.key_prefix}': "
                    f"{current_rpm}/{rpm_limit} requests per minute. "
                    f"Retry after {retry_after}s."
                ),
                retry_after_seconds=retry_after,
                current_rpm=current_rpm,
                rpm_limit=rpm_limit,
                spent_inr=float(team.spent_inr or 0.0),
                budget_inr=float(team.budget_inr or 0.0),
            )

        # 2. Per-team INR budget check (refresh fresh value from DB for multi-worker accuracy)
        fresh_row = (
            await db.execute(
                select(Team.spent_inr, Team.budget_inr).where(Team.id == team.id)
            )
        ).first()
        spent_inr = float(fresh_row[0] if fresh_row else (team.spent_inr or 0.0))
        budget_inr = float(fresh_row[1] if fresh_row else (team.budget_inr or 0.0))

        if budget_inr > 0 and spent_inr >= budget_inr:
            return LimitCheckResult(
                allowed=False,
                error_code="budget_exceeded",
                message=(
                    f"Team budget exceeded: spent ₹{spent_inr:.4f} of ₹{budget_inr:.2f} INR limit."
                ),
                retry_after_seconds=0,
                current_rpm=current_rpm,
                rpm_limit=rpm_limit,
                spent_inr=spent_inr,
                budget_inr=budget_inr,
            )

        # 3. Optional token budget check (configured via RoutingPolicy.extra_config["token_budget"])
        policy = team.routing_policy
        token_budget = None
        if policy and isinstance(policy.extra_config, dict):
            raw_tb = policy.extra_config.get("token_budget")
            if isinstance(raw_tb, (int, float)) and raw_tb > 0:
                token_budget = int(raw_tb)

        if token_budget is not None:
            db_tokens = (
                await db.execute(
                    select(func.coalesce(func.sum(Trace.total_tokens), 0)).where(
                        Trace.team_id == team.id
                    )
                )
            ).scalar_one()
            used_tokens = max(int(db_tokens or 0), self._in_memory_tokens.get(team.id, 0))
            if used_tokens >= token_budget:
                return LimitCheckResult(
                    allowed=False,
                    error_code="budget_exceeded",
                    message=(
                        f"Team token budget exceeded: used {used_tokens} of {token_budget} tokens."
                    ),
                    retry_after_seconds=0,
                    current_rpm=current_rpm,
                    rpm_limit=rpm_limit,
                    spent_inr=spent_inr,
                    budget_inr=budget_inr,
                )

        return LimitCheckResult(
            allowed=True,
            current_rpm=current_rpm,
            rpm_limit=rpm_limit,
            spent_inr=spent_inr,
            budget_inr=budget_inr,
        )

    async def record_usage_and_cost(
        self,
        *,
        db: AsyncSession,
        team_id: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        cost_override_inr: float | None = None,
    ) -> float:
        """Atomically deduct INR cost from the team's balance and track token usage."""
        cost_inr = (
            round(cost_override_inr, 6)
            if cost_override_inr is not None
            else calculate_cost_inr(
                model=model,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                usd_to_inr_rate=self.settings.usd_to_inr_rate,
            )
        )
        total_tokens = max(0, prompt_tokens) + max(0, completion_tokens)
        if total_tokens > 0:
            self._in_memory_tokens[team_id] = self._in_memory_tokens.get(team_id, 0) + total_tokens

        if cost_inr > 0:
            try:
                await db.execute(
                    update(Team)
                    .where(Team.id == team_id)
                    .values(spent_inr=Team.spent_inr + cost_inr)
                )
                await db.commit()
            except Exception as exc:
                await db.rollback()
                logger.warning("Failed to persist cost deduction for team %s: %s", team_id, exc)

        return cost_inr

    async def get_team_usage(self, db: AsyncSession, team_id: str) -> dict[str, Any]:
        row = (
            await db.execute(
                select(Team.spent_inr, Team.budget_inr, Team.rpm_limit).where(Team.id == team_id)
            )
        ).first()
        if not row:
            return {}
        spent, budget, rpm = float(row[0] or 0.0), float(row[1] or 0.0), int(row[2] or 0)
        return {
            "spent_inr": round(spent, 6),
            "budget_inr": round(budget, 2),
            "remaining_inr": round(max(0.0, budget - spent), 6),
            "rpm_limit": rpm,
        }
