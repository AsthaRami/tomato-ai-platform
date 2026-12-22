"""M8: Reference App — Tomato Refund-Resolution Agent (Tool Calling via Gateway).

CRITICAL ARCHITECTURAL RULE:
This agent ONLY communicates with LLMs by calling our own gateway endpoint
(`POST /v1/chat/completions`) using the dedicated `refund-agent` team API key.
Every agent turn, tool call, PII redaction, routing decision, and cost flows
through the exact same hot path and appears live in the Traces Explorer.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import MockOrder, PromptVersion

logger = logging.getLogger(__name__)

MAX_TOOL_TURNS = 4

AGENT_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "lookup_order",
            "description": "Look up a Tomato food-delivery order by order ID (e.g., TMT-1001).",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {
                        "type": "string",
                        "description": "The Tomato order number, e.g. TMT-1001.",
                    }
                },
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "issue_refund",
            "description": "Issue a full or partial INR refund for an eligible Tomato order.",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {
                        "type": "string",
                        "description": "The Tomato order number, e.g. TMT-1001.",
                    },
                    "amount_inr": {
                        "type": "number",
                        "description": "Refund amount in Indian Rupees (INR). Must be > 0 and <= order total.",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Clear reason for approving the refund.",
                    },
                },
                "required": ["order_id", "amount_inr", "reason"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "escalate_to_human",
            "description": "Escalate a disputed, complex, or policy-exception order to a human support agent.",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {
                        "type": "string",
                        "description": "The Tomato order number, e.g. TMT-1003.",
                    },
                    "note": {
                        "type": "string",
                        "description": "Concise summary note for the human specialist.",
                    },
                },
                "required": ["order_id", "note"],
            },
        },
    },
]


# ---------------------------------------------------------------------------
# MockOrder database tool implementations
# ---------------------------------------------------------------------------

def _order_to_dict(order: MockOrder) -> dict[str, Any]:
    return {
        "order_id": order.order_number,
        "customer_name": order.customer_name,
        "restaurant_name": order.restaurant_name,
        "items": order.items,
        "total_amount_inr": round(float(order.total_amount_inr), 2),
        "status": order.status,
        "payment_method": order.payment_method,
        "refund_eligible": bool(order.refund_eligible),
        "refund_status": order.refund_status,
        "refund_amount_inr": round(float(order.refund_amount_inr), 2),
        "refund_reason": order.refund_reason,
        "notes": order.notes,
    }


async def _exec_lookup_order(db: AsyncSession, order_id: str) -> dict[str, Any]:
    normalized = (order_id or "").strip().upper()
    order = (
        await db.execute(select(MockOrder).where(MockOrder.order_number == normalized))
    ).scalar_one_or_none()
    if order is None:
        return {"found": False, "error": f"Order '{normalized}' was not found."}
    return {"found": True, "order": _order_to_dict(order)}


async def _exec_issue_refund(
    db: AsyncSession, order_id: str, amount_inr: float, reason: str
) -> dict[str, Any]:
    normalized = (order_id or "").strip().upper()
    order = (
        await db.execute(select(MockOrder).where(MockOrder.order_number == normalized))
    ).scalar_one_or_none()
    if order is None:
        return {"success": False, "error": f"Order '{normalized}' was not found."}

    if order.refund_status == "refunded":
        return {
            "success": False,
            "error": (
                f"Order '{normalized}' was already refunded ₹{order.refund_amount_inr:.2f}. "
                "Duplicate refunds are blocked."
            ),
            "order": _order_to_dict(order),
        }

    if not order.refund_eligible:
        return {
            "success": False,
            "error": (
                f"Order '{normalized}' is marked NOT eligible for automatic refund "
                f"(status='{order.status}'). Consider escalating if disputed."
            ),
            "order": _order_to_dict(order),
        }

    try:
        refund_amt = round(float(amount_inr), 2)
    except (TypeError, ValueError):
        return {"success": False, "error": "Invalid refund amount."}

    if refund_amt <= 0:
        return {"success": False, "error": "Refund amount must be greater than ₹0."}

    max_amt = round(float(order.total_amount_inr), 2)
    if refund_amt > max_amt:
        refund_amt = max_amt

    order.refund_status = "refunded"
    order.refund_amount_inr = refund_amt
    order.refund_eligible = False
    order.refund_reason = (reason or "Approved by refund agent")[:500]
    await db.commit()
    await db.refresh(order)

    return {
        "success": True,
        "message": (
            f"Refund of ₹{refund_amt:.2f} issued for order {normalized} via "
            f"{order.payment_method.upper()} (expected credit in 3-5 business days)."
        ),
        "order": _order_to_dict(order),
    }


async def _exec_escalate_to_human(
    db: AsyncSession, order_id: str, note: str
) -> dict[str, Any]:
    normalized = (order_id or "").strip().upper()
    order = (
        await db.execute(select(MockOrder).where(MockOrder.order_number == normalized))
    ).scalar_one_or_none()
    if order is None:
        return {"success": False, "error": f"Order '{normalized}' was not found."}

    if order.refund_status != "refunded":
        order.refund_status = "escalated"
    existing_notes = (order.notes or "").strip()
    escalation_entry = f"[Escalated] {(note or 'Needs human review')[:300]}"
    order.notes = f"{existing_notes} | {escalation_entry}" if existing_notes else escalation_entry
    await db.commit()
    await db.refresh(order)

    return {
        "success": True,
        "ticket_id": f"ESC-{normalized}",
        "message": f"Order {normalized} escalated to a human specialist.",
        "order": _order_to_dict(order),
    }


async def _execute_tool(
    db: AsyncSession, name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    if name == "lookup_order":
        return await _exec_lookup_order(db, str(arguments.get("order_id") or ""))
    if name == "issue_refund":
        return await _exec_issue_refund(
            db,
            order_id=str(arguments.get("order_id") or ""),
            amount_inr=arguments.get("amount_inr", 0),
            reason=str(arguments.get("reason") or ""),
        )
    if name == "escalate_to_human":
        return await _exec_escalate_to_human(
            db,
            order_id=str(arguments.get("order_id") or ""),
            note=str(arguments.get("note") or ""),
        )
    return {"error": f"Unknown tool: {name}"}


# ---------------------------------------------------------------------------
# Active Prompt Resolution (live zero-redeploy switching from Prompt Registry)
# ---------------------------------------------------------------------------

async def _get_active_system_prompt(db: AsyncSession) -> tuple[str, str, float]:
    prompt = (
        await db.execute(
            select(PromptVersion)
            .where(
                PromptVersion.name == "refund-resolution",
                PromptVersion.is_active.is_(True),
            )
            .order_by(PromptVersion.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    if prompt is not None:
        return (
            prompt.system_prompt,
            f"{prompt.name}:{prompt.version}",
            prompt.temperature if prompt.temperature is not None else 0.2,
        )

    fallback = (
        "You are Tomato's helpful food-delivery refund-resolution agent. "
        "Always call lookup_order first before issuing a refund or escalating."
    )
    return fallback, "refund-resolution:default", 0.2


# ---------------------------------------------------------------------------
# Agent Conversation Loop (strictly through POST /v1/chat/completions)
# ---------------------------------------------------------------------------

async def run_refund_agent(
    *,
    app: Any,
    db: AsyncSession,
    api_key: str,
    user_message: str,
    history: list[dict[str, Any]] | None = None,
    model: str = "auto",
) -> dict[str, Any]:
    """Execute one user turn through the Refund Agent tool-calling loop."""
    started_at = time.perf_counter()
    system_prompt, prompt_version, temperature = await _get_active_system_prompt(db)

    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    for h in (history or [])[-10:]:
        role = str(h.get("role") or "")
        content = h.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": user_message})

    tools_called: list[dict[str, Any]] = []
    trace_ids: list[str] = []
    total_cost_inr = 0.0
    total_pii_redacted = 0
    last_provider: str | None = None
    last_model: str | None = None
    fallback_used = False
    final_reply = ""

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://tomato-gateway.internal",
        timeout=60.0,
    ) as client:
        for _turn in range(MAX_TOOL_TURNS):
            req_payload = {
                "model": model or "auto",
                "messages": messages,
                "tools": AGENT_TOOLS,
                "tool_choice": "auto",
                "temperature": temperature,
            }
            headers = {
                "Authorization": f"Bearer {api_key}",
                "X-Tomato-Prompt-Version": prompt_version,
            }
            resp = await client.post("/v1/chat/completions", json=req_payload, headers=headers)

            trace_id = resp.headers.get("x-tomato-request-id")
            if trace_id:
                trace_ids.append(trace_id)
            total_cost_inr += float(resp.headers.get("x-tomato-cost-inr") or 0.0)
            total_pii_redacted = max(
                total_pii_redacted, int(resp.headers.get("x-tomato-pii-redacted") or 0)
            )
            last_provider = resp.headers.get("x-tomato-provider") or last_provider
            last_model = resp.headers.get("x-tomato-model") or last_model
            if resp.headers.get("x-tomato-fallback") == "true":
                fallback_used = True

            if resp.status_code != 200:
                err_msg = resp.text
                try:
                    err_obj = resp.json()
                    err_msg = (err_obj.get("error") or {}).get("message") or err_msg
                except ValueError:
                    pass
                return {
                    "reply": f"Request could not be completed by the gateway: {err_msg}",
                    "tools_called": tools_called,
                    "trace_id": trace_ids[0] if trace_ids else None,
                    "trace_ids": trace_ids,
                    "provider": last_provider,
                    "model": last_model,
                    "prompt_version": prompt_version,
                    "pii_redacted_count": total_pii_redacted,
                    "fallback_used": fallback_used,
                    "cost_inr": round(total_cost_inr, 6),
                    "latency_ms": round((time.perf_counter() - started_at) * 1000.0, 2),
                    "status_code": resp.status_code,
                    "blocked": resp.status_code == 400,
                }

            data = resp.json()
            message = ((data.get("choices") or [{}])[0].get("message") or {})
            tool_calls = message.get("tool_calls") or []

            if not tool_calls:
                final_reply = str(message.get("content") or "").strip()
                break

            # Append assistant tool-call turn and execute each requested tool
            messages.append(
                {
                    "role": "assistant",
                    "content": message.get("content") or "",
                    "tool_calls": tool_calls,
                }
            )
            for tc in tool_calls:
                tc_id = tc.get("id") or f"call_{len(tools_called) + 1}"
                fn = tc.get("function") or {}
                fn_name = str(fn.get("name") or "")
                raw_args = fn.get("arguments") or "{}"
                try:
                    parsed_args = (
                        json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                    )
                except ValueError:
                    parsed_args = {}

                result = await _execute_tool(db, fn_name, parsed_args)
                tools_called.append(
                    {
                        "name": fn_name,
                        "arguments": parsed_args,
                        "result": result,
                    }
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "name": fn_name,
                        "content": json.dumps(result, default=str),
                    }
                )

    if not final_reply:
        final_reply = (
            "I checked your order and completed the available tool actions. "
            "Let me know if you need anything else!"
        )

    return {
        "reply": final_reply,
        "tools_called": tools_called,
        "trace_id": trace_ids[0] if trace_ids else None,
        "trace_ids": trace_ids,
        "provider": last_provider,
        "model": last_model,
        "prompt_version": prompt_version,
        "pii_redacted_count": total_pii_redacted,
        "fallback_used": fallback_used,
        "cost_inr": round(total_cost_inr, 6),
        "latency_ms": round((time.perf_counter() - started_at) * 1000.0, 2),
        "status_code": 200,
        "blocked": False,
    }
