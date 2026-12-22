"""Redis client wrapper with automatic in-memory fallback.

Ensures local development and evaluation tests never break when Redis is not
running. Backs:
- Async trace queue (`enqueue_trace` -> Redis list or in-memory deque)
- Per-key sliding-window RPM rate limiter (`sliding_window_rate_limit`)
- Provider circuit breaker state (`get_json` / `set_json` / `cb_record_*`)
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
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
        self._trace_queue: asyncio.Queue[str] = asyncio.Queue(maxsize=10_000)
        self._sliding_windows: dict[str, deque[float]] = {}
        self._kv_store: dict[str, tuple[str, float | None]] = {}

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def is_redis(self) -> bool:
        return self._mode == "redis" and self._redis is not None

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
        if self.is_redis:
            try:
                await self._redis.ping()
                return {"status": "ok", "mode": "redis"}
            except Exception as exc:
                return {"status": "degraded", "mode": "memory_fallback", "error": str(exc)}
        return {"status": "ok", "mode": "memory"}

    # ------------------------------------------------------------------
    # Generic JSON KV store (used by Circuit Breaker state persistence)
    # ------------------------------------------------------------------

    async def get_json(self, key: str) -> dict[str, Any] | None:
        if self.is_redis:
            try:
                raw = await self._redis.get(key)
                if raw is None:
                    return None
                data = json.loads(raw)
                return data if isinstance(data, dict) else None
            except Exception as exc:
                logger.warning("Redis GET failed for %s, falling back to memory: %s", key, exc)

        now = time.time()
        async with self._lock:
            item = self._kv_store.get(key)
            if item is None:
                return None
            raw, expires_at = item
            if expires_at is not None and now >= expires_at:
                self._kv_store.pop(key, None)
                return None
            data = json.loads(raw)
            return data if isinstance(data, dict) else None

    async def set_json(
        self, key: str, value: dict[str, Any], ttl_seconds: int | None = None
    ) -> None:
        serialized = json.dumps(value, default=str)
        if self.is_redis:
            try:
                if ttl_seconds and ttl_seconds > 0:
                    await self._redis.set(key, serialized, ex=ttl_seconds)
                else:
                    await self._redis.set(key, serialized)
                return
            except Exception as exc:
                logger.warning("Redis SET failed for %s, falling back to memory: %s", key, exc)

        expires_at = (time.time() + ttl_seconds) if (ttl_seconds and ttl_seconds > 0) else None
        async with self._lock:
            self._kv_store[key] = (serialized, expires_at)

    # ------------------------------------------------------------------
    # Async Trace Queue (non-blocking push from gateway hot path)
    # ------------------------------------------------------------------

    async def enqueue_trace(self, payload: dict[str, Any]) -> None:
        """Push a serialized trace event to Redis list or in-memory asyncio.Queue."""
        settings = get_settings()
        serialized = json.dumps(payload, default=str)

        if self.is_redis:
            try:
                await self._redis.rpush(settings.trace_queue_key, serialized)
                return
            except Exception as exc:
                logger.warning("Redis trace enqueue failed, buffering in memory: %s", exc)

        try:
            self._trace_queue.put_nowait(serialized)
        except asyncio.QueueFull:
            # Drop oldest event rather than ever blocking the gateway hot path
            try:
                _ = self._trace_queue.get_nowait()
                self._trace_queue.put_nowait(serialized)
            except Exception:
                pass

    async def dequeue_trace(self, timeout_s: float = 0.5) -> dict[str, Any] | None:
        """Pop one trace event for the background worker (Redis or asyncio.Queue)."""
        settings = get_settings()
        if self.is_redis:
            try:
                item = await self._redis.blpop(
                    settings.trace_queue_key, timeout=max(1, int(timeout_s))
                )
                if item and len(item) == 2:
                    data = json.loads(item[1])
                    return data if isinstance(data, dict) else None
                return None
            except Exception as exc:
                logger.debug("Redis trace dequeue fallback to memory: %s", exc)

        try:
            raw = await asyncio.wait_for(self._trace_queue.get(), timeout=timeout_s)
            data = json.loads(raw)
            return data if isinstance(data, dict) else None
        except asyncio.TimeoutError:
            return None
        except Exception:
            return None

    def dequeue_trace_nowait(self) -> dict[str, Any] | None:
        """Non-blocking drain helper used when batching writes in the worker."""
        try:
            raw = self._trace_queue.get_nowait()
            data = json.loads(raw)
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    async def queue_depth(self) -> int:
        """Return approximate number of queued trace events."""
        settings = get_settings()
        if self.is_redis:
            try:
                return int(await self._redis.llen(settings.trace_queue_key)) + self._trace_queue.qsize()
            except Exception:
                pass
        return self._trace_queue.qsize()

    # ------------------------------------------------------------------
    # Sliding-window RPM rate limiter (Redis ZSET + in-memory deque)
    # ------------------------------------------------------------------

    async def sliding_window_rate_limit(
        self, key: str, limit: int, window_seconds: int = 60
    ) -> tuple[bool, int, int]:
        """Check and record one request against a sliding time window.

        Returns:
            `(allowed, current_count, retry_after_seconds)`
        """
        now = time.time()
        window_start = now - window_seconds

        if self.is_redis:
            try:
                member = f"{now:.6f}:{uuid.uuid4().hex[:8]}"
                pipe = self._redis.pipeline()
                pipe.zremrangebyscore(key, 0, window_start)
                pipe.zcard(key)
                _, current_count = await pipe.execute()
                current_count = int(current_count)

                if current_count >= limit:
                    oldest = await self._redis.zrange(key, 0, 0, withscores=True)
                    retry_after = (
                        max(1, int(window_seconds - (now - float(oldest[0][1])) + 1))
                        if oldest
                        else 1
                    )
                    return False, current_count, retry_after

                pipe = self._redis.pipeline()
                pipe.zadd(key, {member: now})
                pipe.expire(key, window_seconds + 5)
                await pipe.execute()
                return True, current_count + 1, 0
            except Exception as exc:
                logger.warning("Redis sliding window failed, falling back to memory: %s", exc)

        async with self._lock:
            timestamps = self._sliding_windows.setdefault(key, deque())
            while timestamps and timestamps[0] <= window_start:
                timestamps.popleft()

            if len(timestamps) >= limit:
                oldest_ts = timestamps[0]
                retry_after = max(1, int(window_seconds - (now - oldest_ts) + 1))
                return False, len(timestamps), retry_after

            timestamps.append(now)
            return True, len(timestamps), 0


# Module-level singleton shared across FastAPI app lifespan
state_store = StateStore()
