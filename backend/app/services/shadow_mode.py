"""Shadow Mode / Live A/B Traffic Comparison Service.

When enabled, every successful `/v1/chat/completions` request returns the primary
provider's response immediately (zero added user latency) and asynchronously
dispatches the same PII-redacted prompt to `shadow_provider` in the background,
recording latency, cost (₹), and winner telemetry in memory.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any

from app.config import Settings
from app.providers import (
    SUPPORTED_PROVIDERS,
    BaseOpenAICompatAdapter,
    default_model_for_provider,
)
from app.services.limits import calculate_cost_inr

logger = logging.getLogger(__name__)


class ShadowModeService:
    """Manages Shadow Mode configuration and live A/B comparison records."""

    def __init__(self, settings: Settings, max_records: int = 100) -> None:
        self.settings = settings
        self._enabled: bool = False
        self._shadow_provider: str = "groq"
        self._records: deque[dict[str, Any]] = deque(maxlen=max_records)
        self._pending_tasks: set[asyncio.Task[None]] = set()
        self._total_comparisons: int = 0
        self._primary_wins: int = 0
        self._shadow_wins: int = 0

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def shadow_provider(self) -> str:
        return self._shadow_provider

    def configure(self, *, enabled: bool, shadow_provider: str | None = None) -> dict[str, Any]:
        self._enabled = bool(enabled)
        if shadow_provider is not None:
            canonical = shadow_provider.strip().lower()
            if canonical not in SUPPORTED_PROVIDERS:
                raise ValueError(
                    f"Invalid shadow_provider '{shadow_provider}'. Must be one of {list(SUPPORTED_PROVIDERS)}."
                )
            self._shadow_provider = canonical
        logger.info(
            "Shadow Mode updated: enabled=%s, shadow_provider=%s",
            self._enabled,
            self._shadow_provider,
        )
        return self.get_state()

    def get_state(self) -> dict[str, Any]:
        return {
            "enabled": self._enabled,
            "shadow_provider": self._shadow_provider,
            "total_comparisons": self._total_comparisons,
            "primary_wins": self._primary_wins,
            "shadow_wins": self._shadow_wins,
            "in_flight": len(self._pending_tasks),
            "records": list(self._records),
        }

    def schedule_comparison(
        self,
        *,
        request_id: str,
        primary_provider: str,
        primary_model: str,
        primary_latency_ms: float,
        primary_cost_inr: float,
        sanitized_payload: dict[str, Any],
        providers: dict[str, BaseOpenAICompatAdapter],
    ) -> None:
        """Fire-and-forget shadow request; returns immediately with zero user latency."""
        if not self._enabled:
            return

        target_provider = self._shadow_provider
        if target_provider == primary_provider:
            return

        adapter = providers.get(target_provider)
        if adapter is None or not adapter.is_configured():
            return

        # Build a clean non-streaming copy of the already PII-redacted payload
        shadow_payload = copy.deepcopy(sanitized_payload)
        shadow_payload["stream"] = False
        shadow_model = default_model_for_provider(target_provider, self.settings, "fastest")

        task = asyncio.create_task(
            self._run_shadow_call(
                request_id=request_id,
                primary_provider=primary_provider,
                primary_model=primary_model,
                primary_latency_ms=primary_latency_ms,
                primary_cost_inr=primary_cost_inr,
                shadow_provider=target_provider,
                shadow_model=shadow_model,
                shadow_payload=shadow_payload,
                adapter=adapter,
            ),
            name=f"shadow-{request_id[:12]}",
        )
        self._pending_tasks.add(task)
        task.add_done_callback(self._pending_tasks.discard)

    async def _run_shadow_call(
        self,
        *,
        request_id: str,
        primary_provider: str,
        primary_model: str,
        primary_latency_ms: float,
        primary_cost_inr: float,
        shadow_provider: str,
        shadow_model: str,
        shadow_payload: dict[str, Any],
        adapter: BaseOpenAICompatAdapter,
    ) -> None:
        t0 = time.perf_counter()
        shadow_cost_inr = 0.0
        shadow_status = "ok"
        shadow_error: str | None = None
        tokens_in = 0
        tokens_out = 0

        try:
            resp = await adapter.complete(shadow_payload, model=shadow_model)
            shadow_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            usage = resp.get("usage") or {}
            tokens_in = int(usage.get("prompt_tokens") or 0)
            tokens_out = int(usage.get("completion_tokens") or 0)
            shadow_cost_inr = calculate_cost_inr(
                model=shadow_model,
                prompt_tokens=tokens_in,
                completion_tokens=tokens_out,
                usd_to_inr_rate=self.settings.usd_to_inr_rate,
            )
            winner = (
                "Shadow Faster"
                if shadow_latency_ms < primary_latency_ms
                else "Primary Faster"
            )
        except Exception as exc:
            shadow_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            shadow_status = "error"
            shadow_error = str(exc)[:240]
            winner = "Primary Faster"
            logger.debug(
                "Shadow call failed (request_id=%s, provider=%s): %s",
                request_id,
                shadow_provider,
                shadow_error,
            )

        self._total_comparisons += 1
        if winner == "Shadow Faster":
            self._shadow_wins += 1
        else:
            self._primary_wins += 1

        record = {
            "request_id": request_id,
            "primary_provider": primary_provider,
            "primary_model": primary_model,
            "primary_latency_ms": round(primary_latency_ms, 2),
            "primary_cost_inr": round(primary_cost_inr, 6),
            "shadow_provider": shadow_provider,
            "shadow_model": shadow_model,
            "shadow_latency_ms": shadow_latency_ms,
            "shadow_cost_inr": round(shadow_cost_inr, 6),
            "shadow_tokens_in": tokens_in,
            "shadow_tokens_out": tokens_out,
            "shadow_status": shadow_status,
            "shadow_error": shadow_error,
            "winner": winner,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        self._records.appendleft(record)
