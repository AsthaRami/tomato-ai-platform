"""M7: Non-Blocking Async Trace Pipeline Background Worker.

Architecture:
    Gateway Hot Path -> Redis List (or asyncio.Queue fallback) -> TraceWorker -> Postgres/SQLite

The gateway hot path only pushes serialized JSON events and NEVER waits on DB
trace writes. This background worker drains events in small batches and persists
them cleanly into the `traces` table (re-verifying PII redaction on previews).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from app.database import AsyncSessionLocal
from app.models import Trace
from app.services.guardrails import redact_object
from app.state import StateStore

logger = logging.getLogger(__name__)


def _parse_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value:
        try:
            normalized = value.replace("Z", "+00:00")
            dt = datetime.fromisoformat(normalized)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def _event_to_trace_model(event: dict[str, Any]) -> Trace:
    """Map an enqueued gateway event dict into a `Trace` ORM instance."""
    req_preview = event.get("request_preview")
    resp_preview = event.get("response_preview")
    if req_preview is not None:
        req_preview, _, _ = redact_object(req_preview)
    if resp_preview is not None:
        resp_preview, _, _ = redact_object(resp_preview)

    err_msg = event.get("error_message")
    if isinstance(err_msg, str) and err_msg:
        err_msg, _, _ = redact_object(err_msg)

    prompt_tokens = int(event.get("prompt_tokens") or event.get("tokens_in") or 0)
    completion_tokens = int(event.get("completion_tokens") or event.get("tokens_out") or 0)
    total_tokens = int(event.get("total_tokens") or (prompt_tokens + completion_tokens))

    return Trace(
        request_id=str(event.get("request_id") or "unknown"),
        team_id=event.get("team_id"),
        api_key_prefix=event.get("api_key_prefix"),
        requested_model=str(event.get("requested_model") or event.get("model_requested") or "auto"),
        resolved_model=event.get("resolved_model") or event.get("model_used"),
        provider=event.get("provider"),
        routing_strategy=event.get("routing_strategy"),
        fallback_used=bool(event.get("fallback_used", False)),
        fallback_from=event.get("fallback_from"),
        chaos_header=event.get("chaos_header"),
        cache_hit=bool(event.get("cache_hit", False)),
        is_streaming=bool(event.get("is_streaming", False)),
        has_tools=bool(event.get("has_tools", False)),
        pii_redacted_count=int(event.get("pii_redacted_count") or 0),
        guardrail_blocked=bool(event.get("guardrail_blocked", False)),
        guardrail_reason=event.get("guardrail_reason"),
        status_code=int(event.get("status_code") or 200),
        latency_ms=float(event.get("latency_ms") or 0.0),
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        cost_inr=float(event.get("cost_inr") or 0.0),
        prompt_version=event.get("prompt_version"),
        request_preview=req_preview if isinstance(req_preview, dict) else ({"data": req_preview} if req_preview is not None else None),
        response_preview=resp_preview if isinstance(resp_preview, dict) else ({"data": resp_preview} if resp_preview is not None else None),
        error_message=err_msg if isinstance(err_msg, str) else None,
        created_at=_parse_datetime(event.get("created_at")),
    )


class TraceWorker:
    """Async background task draining queued traces into SQLAlchemy DB."""

    def __init__(self, store: StateStore, max_batch_size: int = 25) -> None:
        self._store = store
        self._max_batch_size = max_batch_size
        self._running = False
        self._task: asyncio.Task[None] | None = None
        self._persisted_count = 0
        self._failed_count = 0

    @property
    def stats(self) -> dict[str, Any]:
        return {
            "running": self._running,
            "persisted_count": self._persisted_count,
            "failed_count": self._failed_count,
        }

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._running = True
        self._task = asyncio.create_task(self._run_loop(), name="tomato-trace-worker")
        logger.info("Async trace background worker started (queue_mode=%s).", self._store.mode)

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=3.0)
            except asyncio.TimeoutError:
                self._task.cancel()
                try:
                    await self._task
                except asyncio.CancelledError:
                    pass
            finally:
                self._task = None
        # Final best-effort flush of any remaining in-memory items
        await self._flush_pending_nowait()
        logger.info(
            "Async trace background worker stopped (persisted=%d, failed=%d).",
            self._persisted_count,
            self._failed_count,
        )

    async def _flush_pending_nowait(self) -> None:
        batch: list[dict[str, Any]] = []
        while len(batch) < 100:
            evt = self._store.dequeue_trace_nowait()
            if evt is None:
                break
            batch.append(evt)
        if batch:
            await self._persist_batch(batch)

    async def _persist_batch(self, events: list[dict[str, Any]]) -> None:
        if not events:
            return
        rows = [_event_to_trace_model(evt) for evt in events]
        try:
            async with AsyncSessionLocal() as db:
                db.add_all(rows)
                await db.commit()
            self._persisted_count += len(rows)
        except Exception as exc:
            self._failed_count += len(rows)
            logger.warning("TraceWorker failed to persist batch of %d traces: %s", len(rows), exc)

    async def _run_loop(self) -> None:
        while self._running:
            try:
                first = await self._store.dequeue_trace(timeout_s=0.5)
                if first is None:
                    continue

                batch = [first]
                while len(batch) < self._max_batch_size:
                    nxt = self._store.dequeue_trace_nowait()
                    if nxt is None:
                        break
                    batch.append(nxt)

                await self._persist_batch(batch)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("TraceWorker loop error: %s", exc)
                await asyncio.sleep(0.5)
