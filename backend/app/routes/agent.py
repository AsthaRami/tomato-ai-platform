"""M8: Reference Refund-Resolution Agent API routes (`POST /api/agent/chat`, `POST /api/agent/cache-demo`)."""

from __future__ import annotations

import time
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.services.refund_agent import run_refund_agent

router = APIRouter(prefix="/api/agent", tags=["refund-agent"])

CACHE_DEMO_PROMPT = (
    "Order TMT-1001 was 90 minutes late due to rain. What is Tomato's refund policy for this?"
)


class AgentChatRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: str = Field(..., min_length=1, max_length=4000)
    history: list[dict[str, Any]] = Field(default_factory=list)
    model: str = Field(default="auto")


class CacheDemoRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: str = Field(default=CACHE_DEMO_PROMPT, min_length=1, max_length=2000)
    prime_if_miss: bool = Field(default=True)


@router.post("/chat")
async def agent_chat(
    body: AgentChatRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Chat with the Tomato refund-resolution agent (routed through our own gateway)."""
    api_key = getattr(request.app.state, "refund_agent_api_key", None)
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="Refund agent runtime API key is not initialized.",
        )

    return await run_refund_agent(
        app=request.app,
        db=db,
        api_key=api_key,
        user_message=body.message,
        history=body.history,
        model=body.model,
    )


@router.post("/cache-demo")
async def agent_cache_demo(
    body: CacheDemoRequest,
    request: Request,
) -> dict[str, Any]:
    """Send a non-tool refund query through `/v1/chat/completions` to demonstrate a real M4 cache hit.

    Tool-calling agent turns intentionally bypass the semantic cache (`tools` safety rule),
    so this endpoint routes a deterministic non-tool version of the TMT-1001 prompt through
    the exact same gateway hot path to produce genuine `X-Tomato-Cache: HIT` telemetry.
    """
    api_key = getattr(request.app.state, "refund_agent_api_key", None)
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="Refund agent runtime API key is not initialized.",
        )

    payload = {
        "model": "auto",
        "temperature": 0.0,
        "messages": [
            {
                "role": "system",
                "content": "You are Tomato's concise refund-policy assistant. Summarize eligibility clearly in 1-2 sentences.",
            },
            {"role": "user", "content": body.message},
        ],
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "X-Tomato-Prompt-Version": "refund-resolution:cache-demo",
    }

    transport = httpx.ASGITransport(app=request.app)
    primed = False
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://tomato-gateway.internal",
        timeout=60.0,
    ) as client:
        t0 = time.perf_counter()
        resp = await client.post("/v1/chat/completions", json=payload, headers=headers)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        if (
            body.prime_if_miss
            and resp.status_code == 200
            and resp.headers.get("x-tomato-cache") != "HIT"
        ):
            # Immediately repeat the exact same request so reviewers see a real cache HIT trace
            primed = True
            t0 = time.perf_counter()
            resp = await client.post("/v1/chat/completions", json=payload, headers=headers)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    if resp.status_code != 200:
        raise HTTPException(status_code=resp.status_code, detail=resp.text[:400])

    data = resp.json()
    reply = str(
        ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    ).strip()
    cache_status = resp.headers.get("x-tomato-cache", "MISS")
    gw_latency = float(resp.headers.get("x-tomato-latency-ms") or elapsed_ms)

    return {
        "reply": reply,
        "tools_called": [],
        "trace_id": resp.headers.get("x-tomato-request-id"),
        "trace_ids": [resp.headers.get("x-tomato-request-id")] if resp.headers.get("x-tomato-request-id") else [],
        "provider": resp.headers.get("x-tomato-provider"),
        "model": resp.headers.get("x-tomato-model"),
        "prompt_version": "refund-resolution:cache-demo",
        "pii_redacted_count": int(resp.headers.get("x-tomato-pii-redacted") or 0),
        "fallback_used": resp.headers.get("x-tomato-fallback") == "true",
        "cache_hit": cache_status == "HIT",
        "cache_status": cache_status,
        "primed": primed,
        "cost_inr": float(resp.headers.get("x-tomato-cost-inr") or 0.0),
        "latency_ms": round(gw_latency, 2),
        "status_code": resp.status_code,
        "blocked": False,
    }
