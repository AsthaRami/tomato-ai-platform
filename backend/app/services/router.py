"""M2: Routing Policies, Exponential Backoff Retries, & 3-State Circuit Breaker.

Features:
- Per-team routing strategies (`cheapest`, `fastest`, `best_quality`)
- Automatic fallback on HTTP `429`, `5xx`, timeouts, and `X-Tomato-Chaos: fail-provider=<name>`
- Exponential backoff retries with jitter (configurable max retries per provider)
- Real 3-state Circuit Breaker (`CLOSED`, `OPEN`, `HALF_OPEN`) persisted in Redis
  with automatic in-memory fallback:
    * Opens after 5 consecutive failures within 30 seconds
    * Cooldown of 20 seconds before entering `HALF_OPEN`
    * In `HALF_OPEN`, permits exactly 1 probe request:
        - success -> `CLOSED`
        - failure -> `OPEN` (fresh 20s cooldown)
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.config import Settings
from app.providers import (
    SUPPORTED_PROVIDERS,
    BaseOpenAICompatAdapter,
    ProviderChaosError,
    ProviderConfigError,
    ProviderError,
    ProviderUpstreamError,
    RouteCandidate,
    parse_chaos_failed_providers,
    resolve_route_candidates,
)
from app.state import StateStore

logger = logging.getLogger(__name__)

STATE_CLOSED = "CLOSED"
STATE_OPEN = "OPEN"
STATE_HALF_OPEN = "HALF_OPEN"


def _is_retryable_error(exc: ProviderError) -> bool:
    """Return True for transient errors eligible for backoff retry (429, 5xx, timeouts)."""
    if isinstance(exc, (ProviderChaosError, ProviderConfigError)):
        return False
    code = exc.status_code
    return code == 429 or 500 <= code < 600


class CircuitBreaker:
    """Per-provider 3-state circuit breaker backed by Redis/in-memory `StateStore`."""

    def __init__(
        self,
        store: StateStore,
        failure_threshold: int = 5,
        window_seconds: int = 30,
        recovery_seconds: int = 20,
    ) -> None:
        self._store = store
        self.failure_threshold = failure_threshold
        self.window_seconds = window_seconds
        self.recovery_seconds = recovery_seconds
        self._lock = asyncio.Lock()

    def _key(self, provider: str) -> str:
        return f"tomato:cb:{provider}"

    def _default_state(self) -> dict[str, Any]:
        return {
            "state": STATE_CLOSED,
            "consecutive_failures": 0,
            "failure_timestamps": [],
            "opened_until": 0.0,
            "probe_in_flight": False,
            "simulated_outage": False,
            "last_error": None,
            "last_transition_at": time.time(),
            "total_trips": 0,
        }

    async def _load(self, provider: str) -> dict[str, Any]:
        data = await self._store.get_json(self._key(provider))
        if not data:
            return self._default_state()
        merged = self._default_state()
        merged.update(data)
        return merged

    async def _save(self, provider: str, state: dict[str, Any]) -> None:
        # Keep state alive well beyond cooldown window so observability retains history
        ttl = max(3600, self.recovery_seconds * 10)
        await self._store.set_json(self._key(provider), state, ttl_seconds=ttl)

    async def allow_request(self, provider: str) -> tuple[bool, str, bool]:
        """Determine whether a request may call `provider`.

        Returns:
            `(allowed, current_state, is_half_open_probe)`
        """
        now = time.time()
        async with self._lock:
            state = await self._load(provider)
            current = state["state"]

            if current == STATE_CLOSED:
                return True, STATE_CLOSED, False

            if current == STATE_OPEN:
                if not state.get("simulated_outage", False) and now >= float(state.get("opened_until", 0.0)):
                    state["state"] = STATE_HALF_OPEN
                    state["probe_in_flight"] = True
                    state["last_transition_at"] = now
                    await self._save(provider, state)
                    logger.info("Circuit breaker for '%s' -> HALF_OPEN (probe allowed).", provider)
                    return True, STATE_HALF_OPEN, True
                return False, STATE_OPEN, False

            # HALF_OPEN: allow only 1 probe at a time
            if current == STATE_HALF_OPEN:
                if not state.get("probe_in_flight", False):
                    state["probe_in_flight"] = True
                    await self._save(provider, state)
                    return True, STATE_HALF_OPEN, True
                return False, STATE_HALF_OPEN, False

            return True, STATE_CLOSED, False

    async def record_success(self, provider: str) -> None:
        """Reset failures and close circuit on success (including HALF_OPEN probe)."""
        now = time.time()
        async with self._lock:
            state = await self._load(provider)
            prev = state["state"]
            if prev != STATE_CLOSED or state.get("consecutive_failures", 0) > 0:
                state["state"] = STATE_CLOSED
                state["consecutive_failures"] = 0
                state["failure_timestamps"] = []
                state["opened_until"] = 0.0
                state["probe_in_flight"] = False
                state["last_error"] = None
                if prev != STATE_CLOSED:
                    state["last_transition_at"] = now
                    logger.info("Circuit breaker for '%s' -> CLOSED (recovered).", provider)
                await self._save(provider, state)

    async def record_failure(self, provider: str, error_message: str) -> str:
        """Record a real provider failure and return the resulting circuit state."""
        now = time.time()
        async with self._lock:
            state = await self._load(provider)
            current = state["state"]

            # HALF_OPEN probe failure immediately re-opens circuit
            if current == STATE_HALF_OPEN:
                state["state"] = STATE_OPEN
                state["opened_until"] = now + self.recovery_seconds
                state["probe_in_flight"] = False
                state["last_error"] = error_message[:300]
                state["last_transition_at"] = now
                state["total_trips"] = int(state.get("total_trips", 0)) + 1
                await self._save(provider, state)
                logger.warning(
                    "Circuit breaker for '%s' HALF_OPEN probe failed -> re-OPEN for %ss.",
                    provider,
                    self.recovery_seconds,
                )
                return STATE_OPEN

            cutoff = now - self.window_seconds
            recent_ts = [float(t) for t in state.get("failure_timestamps", []) if float(t) >= cutoff]
            recent_ts.append(now)

            state["failure_timestamps"] = recent_ts
            state["consecutive_failures"] = len(recent_ts)
            state["last_error"] = error_message[:300]

            if len(recent_ts) >= self.failure_threshold:
                state["state"] = STATE_OPEN
                state["opened_until"] = now + self.recovery_seconds
                state["probe_in_flight"] = False
                state["last_transition_at"] = now
                state["total_trips"] = int(state.get("total_trips", 0)) + 1
                logger.warning(
                    "Circuit breaker for '%s' -> OPEN (%d failures within %ss; cooldown %ss).",
                    provider,
                    len(recent_ts),
                    self.window_seconds,
                    self.recovery_seconds,
                )

            await self._save(provider, state)
            return state["state"]

    async def force_outage(self, provider: str, enabled: bool) -> dict[str, Any]:
        """Force a provider's circuit breaker OPEN (simulated outage) or reset it CLOSED."""
        now = time.time()
        async with self._lock:
            state = await self._load(provider)
            if enabled:
                state["state"] = STATE_OPEN
                state["simulated_outage"] = True
                # Keep circuit OPEN until explicitly restored via enabled=false
                state["opened_until"] = now + 86_400.0
                state["probe_in_flight"] = False
                state["last_error"] = "Simulated outage enabled from Admin Dashboard."
                state["last_transition_at"] = now
                state["total_trips"] = int(state.get("total_trips", 0)) + 1
                await self._save(provider, state)
                logger.warning("Simulated outage ENABLED for provider '%s' (circuit -> OPEN).", provider)
            else:
                state["state"] = STATE_CLOSED
                state["simulated_outage"] = False
                state["consecutive_failures"] = 0
                state["failure_timestamps"] = []
                state["opened_until"] = 0.0
                state["probe_in_flight"] = False
                state["last_error"] = None
                state["last_transition_at"] = now
                await self._save(provider, state)
                logger.info("Simulated outage DISABLED for provider '%s' (circuit -> CLOSED).", provider)

        statuses = await self.get_status((provider,))
        return statuses[provider]

    async def get_status(self, providers: tuple[str, ...] = SUPPORTED_PROVIDERS) -> dict[str, dict[str, Any]]:
        """Expose current circuit breaker snapshot for `/health` and `/api/admin/metrics`."""
        now = time.time()
        snapshot: dict[str, dict[str, Any]] = {}
        for provider in providers:
            state = await self._load(provider)
            effective_state = state["state"]
            is_simulated = bool(state.get("simulated_outage", False))
            opened_until = float(state.get("opened_until", 0.0))
            cooldown_remaining = 0.0
            if effective_state == STATE_OPEN:
                if is_simulated:
                    cooldown_remaining = 0.0
                else:
                    cooldown_remaining = max(0.0, opened_until - now)
                    if cooldown_remaining == 0.0:
                        effective_state = STATE_HALF_OPEN
            cutoff = now - self.window_seconds
            recent_failures = sum(
                1 for t in state.get("failure_timestamps", []) if float(t) >= cutoff
            )
            snapshot[provider] = {
                "state": effective_state,
                "simulated_outage": is_simulated,
                "failures_in_window": recent_failures,
                "failure_threshold": self.failure_threshold,
                "window_seconds": self.window_seconds,
                "cooldown_seconds": self.recovery_seconds,
                "cooldown_remaining_s": round(cooldown_remaining, 2),
                "total_trips": int(state.get("total_trips", 0)),
                "last_error": state.get("last_error"),
            }
        return snapshot


@dataclass
class RouteExecutionResult:
    """Result returned by `SmartRouter` for both streaming and non-streaming calls."""

    provider: str
    model: str
    routing_strategy: str
    fallback_used: bool
    fallback_from: str | None
    chaos_triggered: bool
    attempts: int
    retries_used: int
    circuit_breaker_skipped: list[str] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    # Populated for non-streaming calls
    response_json: dict[str, Any] | None = None
    # Populated for streaming calls
    stream_ctx: Any = None
    stream_response: httpx.Response | None = None


class AllProvidersFailedError(Exception):
    """Raised when every candidate provider fails or is unavailable."""

    def __init__(
        self,
        message: str,
        status_code: int,
        errors: list[dict[str, Any]],
        routing_strategy: str,
        fallback_from: str | None,
        chaos_triggered: bool,
        attempts: int,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.errors = errors
        self.routing_strategy = routing_strategy
        self.fallback_from = fallback_from
        self.chaos_triggered = chaos_triggered
        self.attempts = attempts


class SmartRouter:
    """Coordinates policy routing, retries with backoff, circuit breaking, and failover."""

    def __init__(self, settings: Settings, store: StateStore) -> None:
        self.settings = settings
        self.circuit_breaker = CircuitBreaker(
            store=store,
            failure_threshold=settings.circuit_breaker_failure_threshold,
            window_seconds=settings.circuit_breaker_window_seconds,
            recovery_seconds=settings.circuit_breaker_recovery_seconds,
        )

    def _backoff_delay(self, retry_index: int) -> float:
        base = self.settings.router_retry_base_delay_s * (2 ** retry_index)
        capped = min(self.settings.router_retry_max_delay_s, base)
        jitter = random.uniform(0.0, min(0.15, capped * 0.5))
        return capped + jitter

    async def execute(
        self,
        *,
        requested_model: str,
        request_payload: dict[str, Any],
        providers: dict[str, BaseOpenAICompatAdapter],
        stream: bool,
        chaos_header: str | None,
        policy_strategy: str | None = None,
        primary_provider_override: str | None = None,
        fallback_provider_override: str | None = None,
        primary_model_override: str | None = None,
        fallback_model_override: str | None = None,
    ) -> RouteExecutionResult:
        """Execute a chat completion across ordered provider candidates."""
        candidates, active_strategy = resolve_route_candidates(
            requested_model=requested_model,
            settings=self.settings,
            policy_strategy=policy_strategy,
            primary_provider_override=primary_provider_override,
            fallback_provider_override=fallback_provider_override,
            primary_model_override=primary_model_override,
            fallback_model_override=fallback_model_override,
        )

        chaos_failed = parse_chaos_failed_providers(chaos_header)
        max_retries = max(0, self.settings.router_max_retries_per_provider)

        errors: list[dict[str, Any]] = []
        cb_skipped: list[str] = []
        chaos_triggered = False
        fallback_from: str | None = None
        total_attempts = 0
        total_retries = 0

        for idx, candidate in enumerate(candidates):
            is_fallback_attempt = idx > 0
            adapter = providers.get(candidate.provider)
            if adapter is None:
                errors.append(
                    {
                        "provider": candidate.provider,
                        "model": candidate.model,
                        "reason": f"Unknown provider adapter '{candidate.provider}'.",
                        "status_code": 500,
                    }
                )
                continue

            # 1. Per-request Chaos Hook — intentionally does NOT mutate shared circuit breaker state
            if candidate.provider in chaos_failed:
                chaos_triggered = True
                if fallback_from is None:
                    fallback_from = candidate.provider
                err = ProviderChaosError(candidate.provider)
                errors.append(
                    {
                        "provider": candidate.provider,
                        "model": candidate.model,
                        "reason": err.message,
                        "status_code": err.status_code,
                        "chaos": True,
                    }
                )
                continue

            # 2. Circuit Breaker check (OPEN skips immediately; HALF_OPEN allows 1 probe)
            allowed, cb_state, is_probe = await self.circuit_breaker.allow_request(
                candidate.provider
            )
            if not allowed:
                cb_skipped.append(candidate.provider)
                if fallback_from is None:
                    fallback_from = candidate.provider
                errors.append(
                    {
                        "provider": candidate.provider,
                        "model": candidate.model,
                        "reason": f"Circuit breaker for '{candidate.provider}' is {cb_state}; skipping.",
                        "status_code": 503,
                        "circuit_state": cb_state,
                    }
                )
                continue

            # 3. Retry loop with exponential backoff + jitter
            #    In HALF_OPEN probe mode, do NOT retry — fail fast back to OPEN.
            allowed_retries = 0 if is_probe else max_retries
            last_exc: ProviderError | None = None

            for retry_idx in range(allowed_retries + 1):
                total_attempts += 1
                if retry_idx > 0:
                    total_retries += 1
                    delay = self._backoff_delay(retry_idx - 1)
                    logger.info(
                        "Retrying provider '%s' (attempt %d/%d) after %.2fs backoff.",
                        candidate.provider,
                        retry_idx + 1,
                        allowed_retries + 1,
                        delay,
                    )
                    await asyncio.sleep(delay)

                try:
                    if stream:
                        stream_ctx, upstream_resp = await adapter.open_stream(
                            request_payload, model=candidate.model
                        )
                        await self.circuit_breaker.record_success(candidate.provider)
                        return RouteExecutionResult(
                            provider=candidate.provider,
                            model=candidate.model,
                            routing_strategy=active_strategy,
                            fallback_used=is_fallback_attempt,
                            fallback_from=fallback_from,
                            chaos_triggered=chaos_triggered,
                            attempts=total_attempts,
                            retries_used=total_retries,
                            circuit_breaker_skipped=cb_skipped,
                            errors=errors,
                            stream_ctx=stream_ctx,
                            stream_response=upstream_resp,
                        )

                    resp_json = await adapter.complete(
                        request_payload, model=candidate.model
                    )
                    await self.circuit_breaker.record_success(candidate.provider)
                    return RouteExecutionResult(
                        provider=candidate.provider,
                        model=candidate.model,
                        routing_strategy=active_strategy,
                        fallback_used=is_fallback_attempt,
                        fallback_from=fallback_from,
                        chaos_triggered=chaos_triggered,
                        attempts=total_attempts,
                        retries_used=total_retries,
                        circuit_breaker_skipped=cb_skipped,
                        errors=errors,
                        response_json=resp_json,
                    )

                except (ProviderConfigError, ProviderUpstreamError, ProviderError) as exc:
                    last_exc = exc
                    if not _is_retryable_error(exc) or retry_idx >= allowed_retries:
                        break

            # Exhausted retries for this provider -> record circuit breaker failure once
            assert last_exc is not None
            if not isinstance(last_exc, ProviderConfigError):
                await self.circuit_breaker.record_failure(
                    candidate.provider, last_exc.message
                )
            if fallback_from is None:
                fallback_from = candidate.provider
            logger.warning(
                "Provider '%s' (model='%s') failed after attempts: %s",
                candidate.provider,
                candidate.model,
                last_exc.message,
            )
            errors.append(
                {
                    "provider": candidate.provider,
                    "model": candidate.model,
                    "reason": last_exc.message,
                    "status_code": last_exc.status_code,
                }
            )

        summary = "; ".join(f"{e['provider']} ({e['reason']})" for e in errors)
        all_503 = bool(errors) and all(e.get("status_code") == 503 for e in errors)
        final_status = 503 if all_503 else 502
        raise AllProvidersFailedError(
            message=f"All LLM providers failed: {summary}",
            status_code=final_status,
            errors=errors,
            routing_strategy=active_strategy,
            fallback_from=fallback_from,
            chaos_triggered=chaos_triggered,
            attempts=total_attempts,
        )
