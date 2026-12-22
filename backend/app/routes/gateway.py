"""OpenAI-compatible LLM Gateway routes (`POST /v1/chat/completions`).

M1 responsibilities implemented here:
- Bearer API key authentication (`Authorization: Bearer tmt_...`)
- Policy-based routing when `model` is `"auto"` or unknown (`cheapest`, `fastest`, `best_quality`)
- Real async calls to Google Gemini and Groq
- Automatic cross-provider fallback
- Chaos hook: `X-Tomato-Chaos: fail-provider=<name>`
- SSE streaming (`stream: true`) with pre-stream failover and guaranteed `data: [DONE]`
- Tool-call (`tools` / `tool_choice` / `tool_calls`) pass-through
- Non-blocking async trace event enqueueing into Redis (or in-memory fallback)
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any, AsyncIterator

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.config import Settings, get_settings
from app.models import ApiKey, Team
from app.providers import (
    BaseOpenAICompatAdapter,
    ProviderChaosError,
    ProviderConfigError,
    ProviderError,
    ProviderUpstreamError,
    estimate_cost_inr,
    parse_chaos_failed_providers,
    resolve_route_candidates,
)
from app.schemas import ChatCompletionRequest
from app.security import authenticate_api_key
from app.state import state_store

logger = logging.getLogger(__name__)

router = APIRouter(tags=["gateway"])


def _openai_error_response(
    status_code: int,
    message: str,
    error_type: str = "server_error",
    code: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {
        "error": {
            "message": message,
            "type": error_type,
            "param": None,
            "code": code,
        }
    }
    return JSONResponse(status_code=status_code, content=body, headers=extra_headers or {})


def _gateway_headers(
    request_id: str,
    provider: str | None,
    model: str | None,
    routing_strategy: str,
    fallback_used: bool,
    chaos_triggered: bool,
    latency_ms: float,
) -> dict[str, str]:
    headers = {
        "X-Tomato-Request-Id": request_id,
        "X-Tomato-Routing-Strategy": routing_strategy,
        "X-Tomato-Fallback-Used": "true" if fallback_used else "false",
        "X-Tomato-Chaos-Triggered": "true" if chaos_triggered else "false",
        "X-Tomato-Latency-Ms": f"{latency_ms:.1f}",
    }
    if provider:
        headers["X-Tomato-Provider"] = provider
    if model:
        headers["X-Tomato-Model"] = model
    return headers


def _extract_usage(response_json: dict[str, Any]) -> tuple[int, int, int]:
    usage = response_json.get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    total_tokens = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))
    return prompt_tokens, completion_tokens, total_tokens


async def _enqueue_trace_safe(payload: dict[str, Any]) -> None:
    """Enqueue trace event without ever blocking or failing the gateway response."""
    try:
        await state_store.enqueue_trace(payload)
    except Exception as exc:
        logger.warning("Failed to enqueue trace event: %s", exc)


async def _sse_passthrough(
    stream_ctx: Any,
    response: Any,
    trace_base: dict[str, Any],
    started_at: float,
    resolved_model: str,
    settings: Settings,
) -> AsyncIterator[bytes]:
    """Yield upstream SSE chunks verbatim and ensure stream ends with `data: [DONE]`."""
    saw_done = False
    prompt_tokens = 0
    completion_tokens = 0
    total_tokens = 0
    chunks_sent = 0
    stream_error: str | None = None

    try:
        async for raw_line in response.aiter_lines():
            line = raw_line.strip()
            if not line:
                continue

            # Ignore SSE comments/keep-alives unless needed
            if line.startswith(":"):
                continue

            if line.startswith("data:"):
                data_part = line[5:].strip()
                if data_part == "[DONE]":
                    saw_done = True
                    yield b"data: [DONE]\n\n"
                    continue

                # Best-effort token usage inspection for telemetry without altering chunk
                try:
                    chunk_obj = json.loads(data_part)
                    if isinstance(chunk_obj, dict) and chunk_obj.get("usage"):
                        prompt_tokens, completion_tokens, total_tokens = _extract_usage(chunk_obj)
                    elif isinstance(chunk_obj, dict):
                        choices = chunk_obj.get("choices") or []
                        if choices:
                            delta = (choices[0] or {}).get("delta") or {}
                            if delta.get("content") or delta.get("tool_calls"):
                                completion_tokens += 1
                except ValueError:
                    pass

                chunks_sent += 1
                yield f"data: {data_part}\n\n".encode("utf-8")
            else:
                # Forward unexpected non-empty SSE fields faithfully
                yield f"{line}\n\n".encode("utf-8")

        if not saw_done:
            yield b"data: [DONE]\n\n"

    except Exception as exc:
        stream_error = str(exc)
        logger.warning("Error during SSE relay (request_id=%s): %s", trace_base["request_id"], exc)
        err_event = {
            "error": {
                "message": f"Upstream stream interrupted: {exc}",
                "type": "upstream_error",
            }
        }
        yield f"data: {json.dumps(err_event)}\n\n".encode("utf-8")
        if not saw_done:
            yield b"data: [DONE]\n\n"
    finally:
        try:
            await stream_ctx.__aexit__(None, None, None)
        except Exception:
            pass

        latency_ms = (time.perf_counter() - started_at) * 1000.0
        final_total = total_tokens or (prompt_tokens + completion_tokens)
        cost_inr = estimate_cost_inr(
            resolved_model,
            prompt_tokens,
            completion_tokens,
            settings.usd_to_inr_rate,
        )
        await _enqueue_trace_safe(
            {
                **trace_base,
                "status_code": 502 if stream_error and chunks_sent == 0 else 200,
                "latency_ms": round(latency_ms, 2),
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": final_total,
                "cost_inr": cost_inr,
                "error_message": stream_error,
                "chunks_sent": chunks_sent,
            }
        )


@router.post("/v1/chat/completions")
async def chat_completions(
    payload: ChatCompletionRequest,
    request: Request,
    auth: tuple[Team, ApiKey] = Depends(authenticate_api_key),
    chaos_header: str | None = Header(default=None, alias="X-Tomato-Chaos"),
    prompt_version_header: str | None = Header(default=None, alias="X-Tomato-Prompt-Version"),
    settings: Settings = Depends(get_settings),
) -> Any:
    """OpenAI-compatible chat completions endpoint with routing, failover, and chaos hooks."""
    started_at = time.perf_counter()
    request_id = f"req_{uuid.uuid4().hex[:24]}"
    team, api_key = auth
    policy = team.routing_policy

    # Resolve ordered provider/model candidates based on explicit model or team policy
    candidates, active_strategy = resolve_route_candidates(
        requested_model=payload.model,
        settings=settings,
        policy_strategy=policy.strategy if policy else settings.default_routing_strategy,
        primary_provider_override=policy.primary_provider if policy else None,
        fallback_provider_override=policy.fallback_provider if policy else None,
        primary_model_override=policy.primary_model if policy else None,
        fallback_model_override=policy.fallback_model if policy else None,
    )

    chaos_failed_providers = parse_chaos_failed_providers(chaos_header)
    providers: dict[str, BaseOpenAICompatAdapter] = request.app.state.providers
    request_dict = payload.model_dump(exclude_none=True)
    has_tools = bool(request_dict.get("tools"))

    errors: list[dict[str, Any]] = []
    chaos_triggered = False
    fallback_from: str | None = None

    for idx, candidate in enumerate(candidates):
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

        is_fallback_attempt = idx > 0

        # 1. Check chaos hook first (NEVER call upstream for chaos-targeted provider)
        if candidate.provider in chaos_failed_providers:
            chaos_triggered = True
            if fallback_from is None:
                fallback_from = candidate.provider
            err = ProviderChaosError(candidate.provider)
            logger.info(
                "Chaos hook triggered fail-provider=%s (request_id=%s, team=%s)",
                candidate.provider,
                request_id,
                team.slug,
            )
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

        # 2. Attempt real upstream call (streaming or non-streaming)
        try:
            if payload.stream:
                stream_ctx, upstream_response = await adapter.open_stream(
                    request_dict, model=candidate.model
                )
                await state_store.record_provider_success(candidate.provider)
                ttfb_ms = (time.perf_counter() - started_at) * 1000.0
                headers = {
                    **_gateway_headers(
                        request_id=request_id,
                        provider=candidate.provider,
                        model=candidate.model,
                        routing_strategy=active_strategy,
                        fallback_used=is_fallback_attempt,
                        chaos_triggered=chaos_triggered,
                        latency_ms=ttfb_ms,
                    ),
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                }
                trace_base = {
                    "request_id": request_id,
                    "team_id": team.id,
                    "api_key_prefix": api_key.key_prefix,
                    "requested_model": payload.model,
                    "resolved_model": candidate.model,
                    "provider": candidate.provider,
                    "routing_strategy": active_strategy,
                    "fallback_used": is_fallback_attempt,
                    "fallback_from": fallback_from,
                    "chaos_header": chaos_header,
                    "is_streaming": True,
                    "has_tools": has_tools,
                    "prompt_version": prompt_version_header,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }
                return StreamingResponse(
                    _sse_passthrough(
                        stream_ctx=stream_ctx,
                        response=upstream_response,
                        trace_base=trace_base,
                        started_at=started_at,
                        resolved_model=candidate.model,
                        settings=settings,
                    ),
                    media_type="text/event-stream",
                    headers=headers,
                )

            # Non-streaming completion
            upstream_json = await adapter.complete(request_dict, model=candidate.model)
            await state_store.record_provider_success(candidate.provider)
            latency_ms = (time.perf_counter() - started_at) * 1000.0
            prompt_tokens, completion_tokens, total_tokens = _extract_usage(upstream_json)
            cost_inr = estimate_cost_inr(
                candidate.model,
                prompt_tokens,
                completion_tokens,
                settings.usd_to_inr_rate,
            )

            await _enqueue_trace_safe(
                {
                    "request_id": request_id,
                    "team_id": team.id,
                    "api_key_prefix": api_key.key_prefix,
                    "requested_model": payload.model,
                    "resolved_model": candidate.model,
                    "provider": candidate.provider,
                    "routing_strategy": active_strategy,
                    "fallback_used": is_fallback_attempt,
                    "fallback_from": fallback_from,
                    "chaos_header": chaos_header,
                    "is_streaming": False,
                    "has_tools": has_tools,
                    "status_code": 200,
                    "latency_ms": round(latency_ms, 2),
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": total_tokens,
                    "cost_inr": cost_inr,
                    "prompt_version": prompt_version_header,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }
            )

            headers = _gateway_headers(
                request_id=request_id,
                provider=candidate.provider,
                model=candidate.model,
                routing_strategy=active_strategy,
                fallback_used=is_fallback_attempt,
                chaos_triggered=chaos_triggered,
                latency_ms=latency_ms,
            )
            return JSONResponse(status_code=200, content=upstream_json, headers=headers)

        except (ProviderConfigError, ProviderUpstreamError, ProviderError) as exc:
            if not isinstance(exc, ProviderConfigError):
                await state_store.record_provider_failure(candidate.provider)
            if fallback_from is None:
                fallback_from = candidate.provider
            logger.warning(
                "Provider '%s' (model='%s') failed for request_id=%s: %s",
                candidate.provider,
                candidate.model,
                request_id,
                exc.message,
            )
            errors.append(
                {
                    "provider": candidate.provider,
                    "model": candidate.model,
                    "reason": exc.message,
                    "status_code": exc.status_code,
                }
            )

    # All candidate providers failed
    latency_ms = (time.perf_counter() - started_at) * 1000.0
    summary = "; ".join(f"{e['provider']} ({e['reason']})" for e in errors)
    all_503 = bool(errors) and all(e.get("status_code") == 503 for e in errors)
    final_status = 503 if all_503 else 502

    await _enqueue_trace_safe(
        {
            "request_id": request_id,
            "team_id": team.id,
            "api_key_prefix": api_key.key_prefix,
            "requested_model": payload.model,
            "resolved_model": None,
            "provider": None,
            "routing_strategy": active_strategy,
            "fallback_used": len(errors) > 1,
            "fallback_from": fallback_from,
            "chaos_header": chaos_header,
            "is_streaming": payload.stream,
            "has_tools": has_tools,
            "status_code": final_status,
            "latency_ms": round(latency_ms, 2),
            "error_message": summary,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    )

    headers = _gateway_headers(
        request_id=request_id,
        provider=None,
        model=None,
        routing_strategy=active_strategy,
        fallback_used=len(errors) > 1,
        chaos_triggered=chaos_triggered,
        latency_ms=latency_ms,
    )
    return _openai_error_response(
        status_code=final_status,
        message=f"All LLM providers failed: {summary}",
        error_type="service_unavailable" if final_status == 503 else "upstream_error",
        code="all_providers_failed",
        extra_headers=headers,
    )
