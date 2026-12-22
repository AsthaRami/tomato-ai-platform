"""OpenAI-compatible LLM Gateway routes (`POST /v1/chat/completions`).

Hot-path execution order (M1–M5):
  1. Auth (`Authorization: Bearer tmt_...`)
  2. Rate Limit & Budget Check (M3: per-key RPM + per-team INR/token budget -> HTTP 429)
  3. Blocked Topic Check (M5: team policy -> HTTP 400 before any LLM call)
  4. PII Redaction (M5: Indian phone, email, Aadhaar, PAN redacted before LLM & logs)
  5. Semantic Cache Lookup (M4: isolated per team_id; skipped for tools / no_cache)
  6. Router + Circuit Breaker + Fallback LLM Call (M2: backoff + jitter + chaos hook)
  7. JSON Repair (M5: 1 auto-repair retry when response_format JSON/schema fails)
  8. Cost Accounting (M3: atomic INR deduction in DB + semantic cache store + async trace)
  9. Return Response with X-Tomato-* headers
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
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.database import AsyncSessionLocal, get_db
from app.models import ApiKey, Team
from app.schemas import ChatCompletionRequest
from app.security import authenticate_api_key
from app.services.guardrails import (
    build_json_repair_messages,
    check_blocked_topics,
    redact_messages,
    redact_object,
    validate_json_output,
)
from app.services.limits import LimitsService, calculate_cost_inr
from app.services.router import AllProvidersFailedError, SmartRouter
from app.services.semantic_cache import SemanticCacheService, check_cache_eligibility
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
    *,
    request_id: str,
    provider: str | None,
    model: str | None,
    cache_status: str,
    routing_strategy: str,
    fallback_used: bool,
    chaos_triggered: bool,
    latency_ms: float,
    pii_redacted_count: int = 0,
    json_repaired: bool = False,
    cost_inr: float | None = None,
) -> dict[str, str]:
    fallback_str = "true" if fallback_used else "false"
    headers = {
        "X-Tomato-Request-Id": request_id,
        "X-Tomato-Cache": cache_status,
        "X-Tomato-Fallback": fallback_str,
        "X-Tomato-Fallback-Used": fallback_str,
        "X-Tomato-Routing-Strategy": routing_strategy,
        "X-Tomato-Chaos-Triggered": "true" if chaos_triggered else "false",
        "X-Tomato-Latency-Ms": f"{latency_ms:.1f}",
        "X-Tomato-PII-Redacted": str(pii_redacted_count),
    }
    if provider:
        headers["X-Tomato-Provider"] = provider
    if model:
        headers["X-Tomato-Model"] = model
    if json_repaired:
        headers["X-Tomato-JSON-Repaired"] = "true"
    if cost_inr is not None:
        headers["X-Tomato-Cost-INR"] = f"{cost_inr:.6f}"
    return headers


def _extract_usage(response_json: dict[str, Any]) -> tuple[int, int, int]:
    usage = response_json.get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    total_tokens = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))
    return prompt_tokens, completion_tokens, total_tokens


def _extract_assistant_content(response_json: dict[str, Any]) -> tuple[str | None, bool]:
    choices = response_json.get("choices") or []
    if not choices:
        return None, False
    message = (choices[0] or {}).get("message") or {}
    has_tool_calls = bool(message.get("tool_calls"))
    content = message.get("content")
    return (content if isinstance(content, str) else None), has_tool_calls


def _safe_preview(value: Any, max_chars: int = 1200) -> dict[str, Any] | None:
    """Create a compact PII-redacted JSON snapshot suitable for async trace storage."""
    if value is None:
        return None
    redacted, _, _ = redact_object(value)
    serialized = json.dumps(redacted, default=str)
    if len(serialized) <= max_chars:
        return {"data": redacted}
    return {"truncated": serialized[:max_chars]}


async def _enqueue_trace_safe(payload: dict[str, Any]) -> None:
    """Enqueue trace event without ever blocking or failing the gateway response."""
    try:
        await state_store.enqueue_trace(payload)
    except Exception as exc:
        logger.warning("Failed to enqueue trace event: %s", exc)


async def _cached_sse_replay(
    cached_json: dict[str, Any],
    request_id: str,
    model: str,
) -> AsyncIterator[bytes]:
    """Replay a cached non-tool completion as valid OpenAI SSE chunks."""
    content, _ = _extract_assistant_content(cached_json)
    created = int(time.time())
    if content:
        chunk = {
            "id": cached_json.get("id") or request_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", "content": content},
                    "finish_reason": None,
                }
            ],
        }
        yield f"data: {json.dumps(chunk)}\n\n".encode("utf-8")

    done_chunk = {
        "id": cached_json.get("id") or request_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }
    yield f"data: {json.dumps(done_chunk)}\n\n".encode("utf-8")
    yield b"data: [DONE]\n\n"


async def _sse_passthrough(
    *,
    stream_ctx: Any,
    response: Any,
    trace_base: dict[str, Any],
    started_at: float,
    team_id: str,
    resolved_provider: str,
    resolved_model: str,
    settings: Settings,
    limits: LimitsService,
    semantic_cache: SemanticCacheService,
    sanitized_messages: list[dict[str, Any]],
    response_format: dict[str, Any] | None,
    cache_eligible: bool,
    cache_embedding: list[float] | None,
    cache_embedding_backend: str | None,
    shadow_svc: Any = None,
    shadow_payload: dict[str, Any] | None = None,
    providers_map: dict[str, Any] | None = None,
) -> AsyncIterator[bytes]:
    """Yield upstream SSE chunks verbatim, guarantee `data: [DONE]`, and account cost."""
    saw_done = False
    prompt_tokens = 0
    completion_tokens = 0
    total_tokens = 0
    chunks_sent = 0
    saw_tool_calls = False
    streamed_text_parts: list[str] = []
    stream_error: str | None = None

    try:
        async for raw_line in response.aiter_lines():
            line = raw_line.strip()
            if not line or line.startswith(":"):
                continue

            if line.startswith("data:"):
                data_part = line[5:].strip()
                if data_part == "[DONE]":
                    saw_done = True
                    yield b"data: [DONE]\n\n"
                    continue

                try:
                    chunk_obj = json.loads(data_part)
                    if isinstance(chunk_obj, dict):
                        if chunk_obj.get("usage"):
                            prompt_tokens, completion_tokens, total_tokens = _extract_usage(chunk_obj)
                        choices = chunk_obj.get("choices") or []
                        if choices:
                            delta = (choices[0] or {}).get("delta") or {}
                            if delta.get("tool_calls"):
                                saw_tool_calls = True
                                completion_tokens += 1
                            elif isinstance(delta.get("content"), str) and delta["content"]:
                                streamed_text_parts.append(delta["content"])
                                completion_tokens += 1
                except ValueError:
                    pass

                chunks_sent += 1
                yield f"data: {data_part}\n\n".encode("utf-8")
            else:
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
        cost_inr = calculate_cost_inr(
            model=resolved_model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            usd_to_inr_rate=settings.usd_to_inr_rate,
        )

        # Deduct cost using a fresh DB session because request-scoped session may already be closing
        async with AsyncSessionLocal() as bg_db:
            await limits.record_usage_and_cost(
                db=bg_db,
                team_id=team_id,
                model=resolved_model,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_override_inr=cost_inr,
            )

        assembled_text = "".join(streamed_text_parts)
        if (
            cache_eligible
            and not stream_error
            and not saw_tool_calls
            and assembled_text
        ):
            synthetic_response = {
                "id": trace_base["request_id"],
                "object": "chat.completion",
                "created": int(time.time()),
                "model": resolved_model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": assembled_text},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": final_total,
                },
            }
            await semantic_cache.store(
                team_id=team_id,
                messages=sanitized_messages,
                response_format=response_format,
                response_json=synthetic_response,
                provider=resolved_provider,
                model=resolved_model,
                embedding=cache_embedding,
                embedding_backend=cache_embedding_backend,
            )

        # Fire-and-forget Shadow Mode comparison for streaming requests too
        if shadow_svc is not None and shadow_payload is not None and providers_map is not None:
            shadow_svc.schedule_comparison(
                request_id=trace_base["request_id"],
                primary_provider=resolved_provider,
                primary_model=resolved_model,
                primary_latency_ms=latency_ms,
                primary_cost_inr=cost_inr,
                sanitized_payload=shadow_payload,
                providers=providers_map,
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
                "response_preview": _safe_preview(assembled_text) if assembled_text else None,
                "chunks_sent": chunks_sent,
            }
        )


@router.post("/v1/chat/completions")
async def chat_completions(
    payload: ChatCompletionRequest,
    request: Request,
    # 1. Auth
    auth: tuple[Team, ApiKey] = Depends(authenticate_api_key),
    db: AsyncSession = Depends(get_db),
    chaos_header: str | None = Header(default=None, alias="X-Tomato-Chaos"),
    cache_control_header: str | None = Header(default=None, alias="X-Tomato-Cache-Control"),
    prompt_version_header: str | None = Header(default=None, alias="X-Tomato-Prompt-Version"),
    settings: Settings = Depends(get_settings),
) -> Any:
    """OpenAI-compatible chat completions endpoint with M1–M5 data-plane intelligence."""
    started_at = time.perf_counter()
    request_id = f"req_{uuid.uuid4().hex[:24]}"
    team, api_key = auth
    policy = team.routing_policy
    active_strategy = policy.strategy if policy else settings.default_routing_strategy

    router_svc: SmartRouter = request.app.state.router
    limits_svc: LimitsService = request.app.state.limits
    cache_svc: SemanticCacheService = request.app.state.semantic_cache
    providers = request.app.state.providers

    request_dict = payload.model_dump(exclude_none=True)
    has_tools = bool(request_dict.get("tools"))

    # 2. Rate Limit & Budget Check (M3) -> HTTP 429
    limit_check = await limits_svc.check_request_allowed(
        team=team, api_key=api_key, db=db
    )
    if not limit_check.allowed:
        latency_ms = (time.perf_counter() - started_at) * 1000.0
        headers = _gateway_headers(
            request_id=request_id,
            provider=None,
            model=None,
            cache_status="MISS",
            routing_strategy=active_strategy,
            fallback_used=False,
            chaos_triggered=False,
            latency_ms=latency_ms,
        )
        if limit_check.retry_after_seconds > 0:
            headers["Retry-After"] = str(limit_check.retry_after_seconds)
        await _enqueue_trace_safe(
            {
                "request_id": request_id,
                "team_id": team.id,
                "api_key_prefix": api_key.key_prefix,
                "requested_model": payload.model,
                "routing_strategy": active_strategy,
                "is_streaming": payload.stream,
                "has_tools": has_tools,
                "status_code": 429,
                "latency_ms": round(latency_ms, 2),
                "error_message": limit_check.message,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        return _openai_error_response(
            status_code=429,
            message=limit_check.message or "Quota exceeded.",
            error_type="rate_limit_error" if limit_check.error_code == "rate_limit_exceeded" else "insufficient_quota",
            code=limit_check.error_code,
            extra_headers=headers,
        )

    # 3. Blocked Topic Check (M5) -> HTTP 400 BEFORE any LLM call
    is_blocked, matched_topic = check_blocked_topics(payload.messages, team.blocked_topics)
    if is_blocked:
        latency_ms = (time.perf_counter() - started_at) * 1000.0
        headers = _gateway_headers(
            request_id=request_id,
            provider=None,
            model=None,
            cache_status="MISS",
            routing_strategy=active_strategy,
            fallback_used=False,
            chaos_triggered=False,
            latency_ms=latency_ms,
        )
        reason = f"Request blocked by team content policy (topic: '{matched_topic}')."
        await _enqueue_trace_safe(
            {
                "request_id": request_id,
                "team_id": team.id,
                "api_key_prefix": api_key.key_prefix,
                "requested_model": payload.model,
                "routing_strategy": active_strategy,
                "guardrail_blocked": True,
                "guardrail_reason": f"blocked_topic:{matched_topic}",
                "is_streaming": payload.stream,
                "has_tools": has_tools,
                "status_code": 400,
                "latency_ms": round(latency_ms, 2),
                "error_message": reason,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        return _openai_error_response(
            status_code=400,
            message=reason,
            error_type="policy_violation",
            code="content_policy_violation",
            extra_headers=headers,
        )

    # 4. PII Redaction (M5) -> applied BEFORE LLM call, cache lookup, and trace logs
    if settings.guardrails_pii_redaction_enabled:
        sanitized_messages, pii_count, pii_breakdown = redact_messages(payload.messages)
    else:
        sanitized_messages, pii_count, pii_breakdown = payload.messages, 0, {}
    request_dict["messages"] = sanitized_messages

    # 5. Semantic Cache Lookup (M4) -> strictly isolated per team_id
    cache_eligible, _ = check_cache_eligibility(
        messages=sanitized_messages,
        tools=payload.tools,
        stream=payload.stream,
        cache_control_header=cache_control_header,
    )
    cache_result = await cache_svc.lookup(
        team_id=team.id,
        messages=sanitized_messages,
        tools=payload.tools,
        response_format=payload.response_format,
        stream=payload.stream,
        cache_control_header=cache_control_header,
    )

    if cache_result.hit and cache_result.response_json is not None:
        latency_ms = (time.perf_counter() - started_at) * 1000.0
        cached_model = cache_result.source_model or payload.model
        cached_provider = cache_result.source_provider or "cache"
        headers = _gateway_headers(
            request_id=request_id,
            provider=cached_provider,
            model=cached_model,
            cache_status="HIT",
            routing_strategy=active_strategy,
            fallback_used=False,
            chaos_triggered=False,
            latency_ms=latency_ms,
            pii_redacted_count=pii_count,
            cost_inr=0.0,
        )
        await _enqueue_trace_safe(
            {
                "request_id": request_id,
                "team_id": team.id,
                "api_key_prefix": api_key.key_prefix,
                "requested_model": payload.model,
                "resolved_model": cached_model,
                "provider": cached_provider,
                "routing_strategy": active_strategy,
                "cache_hit": True,
                "cache_similarity": cache_result.similarity,
                "pii_redacted_count": pii_count,
                "pii_breakdown": pii_breakdown,
                "is_streaming": payload.stream,
                "has_tools": has_tools,
                "status_code": 200,
                "latency_ms": round(latency_ms, 2),
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "cost_inr": 0.0,
                "prompt_version": prompt_version_header,
                "request_preview": _safe_preview(sanitized_messages),
                "response_preview": _safe_preview(
                    _extract_assistant_content(cache_result.response_json)[0]
                ),
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        if payload.stream:
            headers.update(
                {
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                }
            )
            return StreamingResponse(
                _cached_sse_replay(cache_result.response_json, request_id, cached_model),
                media_type="text/event-stream",
                headers=headers,
            )
        return JSONResponse(status_code=200, content=cache_result.response_json, headers=headers)

    # 6. Router + Circuit Breaker + Retries + Fallback LLM Call (M2)
    try:
        route_result = await router_svc.execute(
            requested_model=payload.model,
            request_payload=request_dict,
            providers=providers,
            stream=payload.stream,
            chaos_header=chaos_header,
            policy_strategy=policy.strategy if policy else settings.default_routing_strategy,
            primary_provider_override=policy.primary_provider if policy else None,
            fallback_provider_override=policy.fallback_provider if policy else None,
            primary_model_override=policy.primary_model if policy else None,
            fallback_model_override=policy.fallback_model if policy else None,
        )
    except AllProvidersFailedError as exc:
        latency_ms = (time.perf_counter() - started_at) * 1000.0
        headers = _gateway_headers(
            request_id=request_id,
            provider=None,
            model=None,
            cache_status="MISS",
            routing_strategy=exc.routing_strategy,
            fallback_used=len(exc.errors) > 1,
            chaos_triggered=exc.chaos_triggered,
            latency_ms=latency_ms,
            pii_redacted_count=pii_count,
        )
        await _enqueue_trace_safe(
            {
                "request_id": request_id,
                "team_id": team.id,
                "api_key_prefix": api_key.key_prefix,
                "requested_model": payload.model,
                "routing_strategy": exc.routing_strategy,
                "fallback_used": len(exc.errors) > 1,
                "fallback_from": exc.fallback_from,
                "chaos_header": chaos_header,
                "pii_redacted_count": pii_count,
                "is_streaming": payload.stream,
                "has_tools": has_tools,
                "status_code": exc.status_code,
                "latency_ms": round(latency_ms, 2),
                "error_message": exc.message,
                "request_preview": _safe_preview(sanitized_messages),
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        return _openai_error_response(
            status_code=exc.status_code,
            message=exc.message,
            error_type="service_unavailable" if exc.status_code == 503 else "upstream_error",
            code="all_providers_failed",
            extra_headers=headers,
        )

    # Streaming response branch
    if payload.stream:
        ttfb_ms = (time.perf_counter() - started_at) * 1000.0
        headers = {
            **_gateway_headers(
                request_id=request_id,
                provider=route_result.provider,
                model=route_result.model,
                cache_status="MISS",
                routing_strategy=route_result.routing_strategy,
                fallback_used=route_result.fallback_used,
                chaos_triggered=route_result.chaos_triggered,
                latency_ms=ttfb_ms,
                pii_redacted_count=pii_count,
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
            "resolved_model": route_result.model,
            "provider": route_result.provider,
            "routing_strategy": route_result.routing_strategy,
            "fallback_used": route_result.fallback_used,
            "fallback_from": route_result.fallback_from,
            "chaos_header": chaos_header,
            "cache_hit": False,
            "pii_redacted_count": pii_count,
            "pii_breakdown": pii_breakdown,
            "is_streaming": True,
            "has_tools": has_tools,
            "prompt_version": prompt_version_header,
            "request_preview": _safe_preview(sanitized_messages),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        return StreamingResponse(
            _sse_passthrough(
                stream_ctx=route_result.stream_ctx,
                response=route_result.stream_response,
                trace_base=trace_base,
                started_at=started_at,
                team_id=team.id,
                resolved_provider=route_result.provider,
                resolved_model=route_result.model,
                settings=settings,
                limits=limits_svc,
                semantic_cache=cache_svc,
                sanitized_messages=sanitized_messages,
                response_format=payload.response_format,
                cache_eligible=cache_eligible,
                cache_embedding=cache_result.embedding,
                cache_embedding_backend=cache_result.embedding_backend,
                shadow_svc=getattr(request.app.state, "shadow_mode", None),
                shadow_payload=request_dict,
                providers_map=providers,
            ),
            media_type="text/event-stream",
            headers=headers,
        )

    # Non-streaming response branch
    assert route_result.response_json is not None
    final_json = route_result.response_json
    prompt_tokens, completion_tokens, total_tokens = _extract_usage(final_json)
    total_cost_inr = calculate_cost_inr(
        model=route_result.model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        usd_to_inr_rate=settings.usd_to_inr_rate,
    )

    # 7. JSON-Schema Output Validation + 1 Auto-Repair Retry (M5)
    json_repaired = False
    assistant_content, has_response_tool_calls = _extract_assistant_content(final_json)
    if (
        settings.guardrails_json_repair_enabled
        and payload.response_format
        and not has_response_tool_calls
    ):
        validation = validate_json_output(assistant_content, payload.response_format)
        if validation.required and not validation.valid:
            logger.info(
                "Invalid JSON output on request_id=%s (%s); attempting 1 auto-repair retry.",
                request_id,
                validation.error,
            )
            repair_messages = build_json_repair_messages(
                original_content=assistant_content or "",
                validation_error=validation.error or "Invalid JSON",
                schema=validation.schema,
            )
            repair_payload = {
                "messages": repair_messages,
                "model": route_result.model,
                "stream": False,
                "temperature": 0.0,
                "response_format": payload.response_format,
            }
            try:
                repair_res = await router_svc.execute(
                    requested_model=route_result.model,
                    request_payload=repair_payload,
                    providers=providers,
                    stream=False,
                    chaos_header=chaos_header,
                )
                if repair_res.response_json is not None:
                    r_pt, r_ct, r_tt = _extract_usage(repair_res.response_json)
                    prompt_tokens += r_pt
                    completion_tokens += r_ct
                    total_tokens += r_tt
                    total_cost_inr = round(
                        total_cost_inr
                        + calculate_cost_inr(
                            model=repair_res.model,
                            prompt_tokens=r_pt,
                            completion_tokens=r_ct,
                            usd_to_inr_rate=settings.usd_to_inr_rate,
                        ),
                        6,
                    )
                    repaired_content, _ = _extract_assistant_content(repair_res.response_json)
                    repaired_check = validate_json_output(repaired_content, payload.response_format)
                    if repaired_check.valid and repaired_content is not None:
                        final_json["choices"][0]["message"]["content"] = repaired_content
                        if "usage" in final_json and isinstance(final_json["usage"], dict):
                            final_json["usage"]["prompt_tokens"] = prompt_tokens
                            final_json["usage"]["completion_tokens"] = completion_tokens
                            final_json["usage"]["total_tokens"] = total_tokens
                        assistant_content = repaired_content
                        json_repaired = True
            except AllProvidersFailedError as repair_exc:
                logger.warning("JSON auto-repair retry failed: %s", repair_exc.message)

    # 8. Cost Accounting (M3) + Semantic Cache Store (M4) + Async Trace Enqueue
    await limits_svc.record_usage_and_cost(
        db=db,
        team_id=team.id,
        model=route_result.model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cost_override_inr=total_cost_inr,
    )

    if cache_eligible and not has_response_tool_calls:
        await cache_svc.store(
            team_id=team.id,
            messages=sanitized_messages,
            response_format=payload.response_format,
            response_json=final_json,
            provider=route_result.provider,
            model=route_result.model,
            embedding=cache_result.embedding,
            embedding_backend=cache_result.embedding_backend,
        )

    latency_ms = (time.perf_counter() - started_at) * 1000.0

    # Fire-and-forget Shadow Mode comparison (zero added latency for user)
    shadow_svc = getattr(request.app.state, "shadow_mode", None)
    if shadow_svc is not None:
        shadow_svc.schedule_comparison(
            request_id=request_id,
            primary_provider=route_result.provider,
            primary_model=route_result.model,
            primary_latency_ms=latency_ms,
            primary_cost_inr=total_cost_inr,
            sanitized_payload=request_dict,
            providers=providers,
        )
    await _enqueue_trace_safe(
        {
            "request_id": request_id,
            "team_id": team.id,
            "api_key_prefix": api_key.key_prefix,
            "requested_model": payload.model,
            "resolved_model": route_result.model,
            "provider": route_result.provider,
            "routing_strategy": route_result.routing_strategy,
            "fallback_used": route_result.fallback_used,
            "fallback_from": route_result.fallback_from,
            "chaos_header": chaos_header,
            "cache_hit": False,
            "pii_redacted_count": pii_count,
            "pii_breakdown": pii_breakdown,
            "json_repaired": json_repaired,
            "retries_used": route_result.retries_used,
            "is_streaming": False,
            "has_tools": has_tools,
            "status_code": 200,
            "latency_ms": round(latency_ms, 2),
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "cost_inr": total_cost_inr,
            "prompt_version": prompt_version_header,
            "request_preview": _safe_preview(sanitized_messages),
            "response_preview": _safe_preview(assistant_content),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    )

    # 9. Return Response with required X-Tomato-* headers
    headers = _gateway_headers(
        request_id=request_id,
        provider=route_result.provider,
        model=route_result.model,
        cache_status="MISS",
        routing_strategy=route_result.routing_strategy,
        fallback_used=route_result.fallback_used,
        chaos_triggered=route_result.chaos_triggered,
        latency_ms=latency_ms,
        pii_redacted_count=pii_count,
        json_repaired=json_repaired,
        cost_inr=total_cost_inr,
    )
    return JSONResponse(status_code=200, content=final_json, headers=headers)
