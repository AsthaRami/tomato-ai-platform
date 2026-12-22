"""Redis client wrapper with automatic in-memory fallback.

Ensures local development and evaluation tests never break when Redis is not
running. Provides foundations for:
- Async trace queue (`enqueue_trace` -> Redis list or in-memory deque)
- Rate limiting (`check_rate_limit`, wired into gateway in M2)
- Circuit breaker state (`record_provider_success` / `record_provider_failure`, M2)
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from typing import Any

from app.config import get_settings

logger = logging.getLogger(__name__)


class StateStore:
    """Unified state/queue abstraction backed by Redis or an in-memory fallback."""

    def __init__(self) -> None:
        self._redis: Any = None
        self._mode: str = "memory"
        self._lock = asyncio.Lock()

        # In-memory fallback stores
        self._trace_queue: deque[str] = deque(maxlen=10_000)
        self._rate_counters: dict[str, tuple[int, float]] = {}
        self._cb_state: dict[str, dict[str, Any]] = {}

    @property
    def mode(self) -> str:
        return self._mode

    async def connect(self) -> None:
        """Attempt to connect to Redis; fall back cleanly to in-memory mode."""
        settings = get_settings()
        if not settings.redis_url:
            self._mode = "memory"
            logger.info("REDIS_URL not set; using in-memory state store fallback.")
            return

        try:
            import redis.asyncio as aioredis

            client = aioredis.from_url(
                settings.redis_url,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=settings.redis_connect_timeout_s,
                socket_timeout=settings.redis_connect_timeout_s,
            )
            await client.ping()
            self._redis = client
            self._mode = "redis"
            logger.info("Connected to Redis successfully.")
        except Exception as exc:
            self._redis = None
            self._mode = "memory"
            logger.warning(
                "Redis unavailable (%s); falling back to in-memory state store.", exc
            )

    async def close(self) -> None:
        """Close Redis connection if active."""
        if self._redis is not None:
            try:
                await self._redis.aclose()
            except Exception:
                pass
            finally:
                self._redis = None

    async def health(self) -> dict[str, Any]:
        """Return state store health metadata without raising."""
        if self._mode == "redis" and self._redis is not None:
            try:
                await self._redis.ping()
                return {"status": "ok", "mode": "redis"}
            except Exception as exc:
                return {"status": "degraded", "mode": "memory_fallback", "error": str(exc)}
        return {"status": "ok", "mode": "memory"}

    # ------------------------------------------------------------------
    # Async Trace Queue (non-blocking push from gateway hot path)
    # ------------------------------------------------------------------

    async def enqueue_trace(self, payload: dict[str, Any]) -> None:
        """Push a serialized trace event to Redis list or in-memory deque."""
        settings = get_settings()
        serialized = json.dumps(payload, default=str)

        if self._mode == "redis" and self._redis is not None:
            try:
                await self._redis.rpush(settings.trace_queue_key, serialized)
                return
            except Exception as exc:
                logger.warning("Redis trace enqueue failed, buffering in memory: %s", exc)

        async with self._lock:
            self._trace_queue.append(serialized)

    async def queue_depth(self) -> int:
        """Return approximate number of queued trace events."""
        settings = get_settings()
        if self._mode == "redis" and self._redis is not None:
            try:
                return int(await self._redis.llen(settings.trace_queue_key))
            except Exception:
                pass
        return len(self._trace_queue)

    # ------------------------------------------------------------------
    # Fixed-window RPM helper (ready for M2 enforcement)
    # ------------------------------------------------------------------

    async def check_rate_limit(self, team_id: str, rpm_limit: int) -> tuple[bool, int]:
        """Increment and check per-minute request count.

        Returns:
            `(allowed, current_count)`
        """
        window = int(time.time() // 60)
        key = f"tomato:rpm:{team_id}:{window}"

        if self._mode == "redis" and self._redis is not None:
            try:
                count = int(await self._redis.incr(key))
                if count == 1:
                    await self._redis.expire(key, 65)
                return count <= rpm_limit, count
            except Exception as exc:
                logger.warning("Redis RPM check failed, falling back to memory: %s", exc)

        now = time.time()
        async with self._lock:
            # Prune expired windows opportunistically
            expired = [k for k, (_, exp) in self._rate_counters.items() if exp < now]
            for k in expired:
                self._rate_counters.pop(k, None)

            count, _ = self._rate_counters.get(key, (0, now + 65.0))
            count += 1
            self._rate_counters[key] = (count, now + 65.0)
            return count <= rpm_limit, count

    # ------------------------------------------------------------------
    # Provider circuit-breaker primitives (ready for M2 enforcement)
    # ------------------------------------------------------------------

    async def record_provider_success(self, provider: str) -> None:
        async with self._lock:
            self._cb_state[provider] = {"failures": 0, "opened_until": 0.0}

    async def record_provider_failure(self, provider: str) -> None:
        settings = get_settings()
        async with self._lock:
            state = self._cb_state.setdefault(
                provider, {"failures": 0, "opened_until": 0.0}
            )
            state["failures"] += 1
            if state["failures"] >= settings.circuit_breaker_failure_threshold:
                state["opened_until"] = (
                    time.time() + settings.circuit_breaker_recovery_seconds
                )

    async def is_provider_circuit_open(self, provider: str) -> bool:
        async with self._lock:
            state = self._cb_state.get(provider)
            if not state:
                return False
            return time.time() < float(state.get("opened_until", 0.0))


# Module-level singleton shared across FastAPI app lifespan
state_store = StateStore()
