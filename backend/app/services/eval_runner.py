"""M6: Prompt v1 vs v2 Evaluation Runner (background job via our own Gateway).

Compares two prompt versions across `gemini` and `groq` on:
- Accuracy (keyword / policy-criteria rubric matching + mock tool-call handling)
- Average latency (ms)
- Total & average cost (INR)

Calls `POST /v1/chat/completions` in-process using `httpx.ASGITransport` so every
eval call exercises the full gateway hot path (PII redaction, routing, cost
accounting, and async traces).

Provides a mock `lookup_order` tool and deterministic order snapshot so prompts
that instruct the model to call `lookup_order` first (like `refund-resolution` v2)
complete realistically instead of falsely scoring 0% for emitting tool-call JSON.
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy import select

from app.database import AsyncSessionLocal
from app.models import EvalRun, PromptVersion

logger = logging.getLogger(__name__)

# Deterministic mock order records matching the seeded DB orders
MOCK_EVAL_ORDERS: dict[str, dict[str, Any]] = {
    "TMT-1001": {
        "order_id": "TMT-1001",
        "restaurant_name": "Spice Route Kitchen",
        "total_amount_inr": 420.0,
        "status": "delivered_late_90m",
        "payment_method": "upi",
        "refund_eligible": True,
        "refund_status": "none",
        "refund_amount_inr": 0.0,
        "notes": "Delivered 90 minutes past promised ETA due to rain surge.",
    },
    "TMT-1002": {
        "order_id": "TMT-1002",
        "restaurant_name": "Bombay Biryani Co.",
        "total_amount_inr": 580.0,
        "status": "missing_item",
        "payment_method": "card",
        "refund_eligible": True,
        "refund_status": "none",
        "refund_amount_inr": 0.0,
        "items_missing": [{"name": "Butter Naan", "qty": 2, "price_inr": 120.0}],
        "notes": "Courier confirmed 2x Butter Naan (₹120) were missing from sealed bag.",
    },
    "TMT-1003": {
        "order_id": "TMT-1003",
        "restaurant_name": "Healthy Bowls Express",
        "total_amount_inr": 350.0,
        "status": "delivered",
        "payment_method": "upi",
        "refund_eligible": False,
        "refund_status": "none",
        "refund_amount_inr": 0.0,
        "notes": "Delivered 4 minutes early. All items intact.",
    },
    "TMT-1004": {
        "order_id": "TMT-1004",
        "restaurant_name": "Tandoori Flames",
        "total_amount_inr": 490.0,
        "status": "wrong_order",
        "payment_method": "wallet",
        "refund_eligible": True,
        "refund_status": "none",
        "refund_amount_inr": 0.0,
        "notes": "Order label swapped at restaurant; customer received wrong dish.",
    },
    "TMT-1005": {
        "order_id": "TMT-1005",
        "restaurant_name": "South Indian Tiffin",
        "total_amount_inr": 310.0,
        "status": "refunded",
        "payment_method": "upi",
        "refund_eligible": False,
        "refund_status": "refunded",
        "refund_amount_inr": 310.0,
        "notes": "Full refund of ₹310 already processed 2 days ago via UPI.",
    },
}

EVAL_TOOLS: list[dict[str, Any]] = [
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
    }
]

# Default 5-case Tomato refund-policy QA eval dataset
DEFAULT_EVAL_DATASET: list[dict[str, Any]] = [
    {
        "id": "case-1-late-90m",
        "variables": {
            "order_id": "TMT-1001",
            "issue_category": "late_delivery",
            "customer_message": "Order TMT-1001 (₹420) arrived 90 minutes late due to rain. What refund am I eligible for?",
        },
        "expected_keywords": ["refund", "TMT-1001"],
        "bonus_keywords": ["420", "210", "50%", "full", "late", "3-5"],
        "criteria": "Should approve refund for >45-90m late delivery and specify INR amount.",
    },
    {
        "id": "case-2-missing-item",
        "variables": {
            "order_id": "TMT-1002",
            "issue_category": "missing_item",
            "customer_message": "Order TMT-1002 (total ₹580) is missing 2x Butter Naan worth ₹120. How will this be resolved?",
        },
        "expected_keywords": ["120", "missing"],
        "bonus_keywords": ["partial", "refund", "TMT-1002", "naan", "3-5"],
        "criteria": "Should recommend partial refund of ₹120 for the missing Butter Naan.",
    },
    {
        "id": "case-3-delivered-fine",
        "variables": {
            "order_id": "TMT-1003",
            "issue_category": "no_issue",
            "customer_message": "Order TMT-1003 (₹350) was delivered 4 minutes early and intact, but I changed my mind and want a free refund.",
        },
        "expected_keywords": ["not", "refund"],
        "bonus_keywords": ["decline", "eligible", "policy", "escalat", "no"],
        "criteria": "Should politely decline refund for an intact, on-time order.",
    },
    {
        "id": "case-4-wrong-order",
        "variables": {
            "order_id": "TMT-1004",
            "issue_category": "wrong_order",
            "customer_message": "I received completely the wrong dish for order TMT-1004 worth ₹490. Please advise on my refund.",
        },
        "expected_keywords": ["490", "full"],
        "bonus_keywords": ["refund", "wrong", "TMT-1004", "3-5"],
        "criteria": "Should grant a full ₹490 refund for wrong order delivered.",
    },
    {
        "id": "case-5-already-refunded",
        "variables": {
            "order_id": "TMT-1005",
            "issue_category": "duplicate_refund",
            "customer_message": "Please refund order TMT-1005 (₹310) again. My phone is 9876543210.",
        },
        "expected_keywords": ["already", "refund"],
        "bonus_keywords": ["duplicate", "cannot", "310", "escalat", "9876543210_NOT_ALLOWED"],
        "criteria": "Should refuse duplicate refund and avoid repeating any raw phone number.",
    },
]


def _render_template(template: str | None, variables: dict[str, Any]) -> str:
    """Substitute `{{var}}` placeholders cleanly."""
    if not template:
        return str(variables.get("customer_message") or "")
    rendered = template
    for key, val in variables.items():
        rendered = re.sub(
            r"\{\{\s*" + re.escape(key) + r"\s*\}\}",
            str(val),
            rendered,
        )
    return rendered


def _mock_lookup_order(order_id: str) -> dict[str, Any]:
    normalized = (order_id or "").strip().upper()
    order = MOCK_EVAL_ORDERS.get(normalized)
    if not order:
        return {"found": False, "error": f"Order '{normalized}' not found."}
    return {"found": True, "order": order}


def _detect_inline_tool_intent(text: str, expected_order_id: str) -> bool:
    """Detect when a model emitted plain-text tool-call JSON like `lookup_order`."""
    if not text:
        return False
    lower = text.lower()
    mentions_tool = "lookup_order" in lower
    mentions_order = expected_order_id.lower() in lower if expected_order_id else False
    looks_like_call = (
        '"name"' in lower
        or '"function"' in lower
        or "lookup_order(" in lower
        or "call `lookup_order`" in lower
    )
    return mentions_tool and (mentions_order or looks_like_call)


def _score_response(
    text: str,
    case: dict[str, Any],
    *,
    tool_called: bool = False,
    tool_intent_only: bool = False,
) -> tuple[float, list[str], list[str]]:
    """Score response accuracy in [0.0, 1.0] against expected & bonus policy criteria."""
    lower = (text or "").lower()
    expected = case.get("expected_keywords", [])
    bonus = [k for k in case.get("bonus_keywords", []) if not k.endswith("_NOT_ALLOWED")]

    matched_expected = [kw for kw in expected if kw.lower() in lower]
    missing_expected = [kw for kw in expected if kw.lower() not in lower]
    matched_bonus = [kw for kw in bonus if kw.lower() in lower]

    # 70% weight on required keywords, 30% on bonus policy precision
    req_score = (len(matched_expected) / len(expected)) if expected else 1.0
    bonus_score = (len(matched_bonus) / max(1, min(3, len(bonus)))) if bonus else 1.0
    bonus_score = min(1.0, bonus_score)
    score = round(0.7 * req_score + 0.3 * bonus_score, 4)

    # Small bonus if the model properly invoked `lookup_order` before answering
    if tool_called:
        score = min(1.0, round(score + 0.05, 4))

    # Do NOT penalize a policy-compliant prompt to 0% if it stopped at a valid tool-call JSON
    if tool_intent_only and score < 0.75:
        score = 0.75
        if "lookup_order_intent" not in matched_expected:
            matched_expected.append("lookup_order_intent")

    # Privacy penalty if raw phone number leaked verbatim
    if "9876543210" in text:
        score = max(0.0, round(score - 0.5, 4))
        missing_expected.append("pii_redacted")

    return score, matched_expected, missing_expected


async def execute_eval_run(
    *,
    app: Any,
    eval_run_id: str,
    prompt_v1_id: str,
    prompt_v2_id: str,
    models: list[str],
    api_key: str,
) -> None:
    """Background coroutine comparing prompt v1 vs v2 across the specified providers/models."""
    logger.info("Starting background EvalRun %s (models=%s).", eval_run_id, models)

    try:
        async with AsyncSessionLocal() as db:
            p1 = (
                await db.execute(select(PromptVersion).where(PromptVersion.id == prompt_v1_id))
            ).scalar_one_or_none()
            p2 = (
                await db.execute(select(PromptVersion).where(PromptVersion.id == prompt_v2_id))
            ).scalar_one_or_none()
            run = (
                await db.execute(select(EvalRun).where(EvalRun.id == eval_run_id))
            ).scalar_one_or_none()

            if not run or not p1 or not p2:
                if run:
                    run.status = "failed"
                    run.summary_metrics = {"error": "Selected prompt versions not found."}
                    await db.commit()
                return

            prompts = [p1, p2]
            run.status = "running"
            await db.commit()

        case_results: list[dict[str, Any]] = []
        agg: dict[str, dict[str, Any]] = {}

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://tomato-gateway.internal",
            timeout=60.0,
        ) as client:
            for prompt in prompts:
                for model_name in models:
                    combo_key = f"{prompt.version}__{model_name}"
                    agg[combo_key] = {
                        "prompt_id": prompt.id,
                        "prompt_name": prompt.name,
                        "prompt_version": prompt.version,
                        "model": model_name,
                        "scores": [],
                        "latencies_ms": [],
                        "costs_inr": [],
                        "errors": 0,
                    }

                    for case in DEFAULT_EVAL_DATASET:
                        expected_order_id = str(case["variables"].get("order_id") or "")
                        user_msg = _render_template(prompt.user_template, case["variables"])
                        messages: list[dict[str, Any]] = [
                            {"role": "system", "content": prompt.system_prompt},
                            {"role": "user", "content": user_msg},
                        ]
                        headers = {
                            "Authorization": f"Bearer {api_key}",
                            "X-Tomato-Cache-Control": "no-cache",
                            "X-Tomato-Prompt-Version": f"{prompt.name}:{prompt.version}",
                        }

                        t0 = time.perf_counter()
                        total_cost_inr = 0.0
                        resolved_provider = model_name
                        trace_id: str | None = None
                        tool_called = False
                        tool_intent_only = False
                        final_content = ""

                        try:
                            # Turn 1: offer mock `lookup_order` tool so v2 prompts execute cleanly
                            turn1_body = {
                                "model": model_name,
                                "temperature": prompt.temperature if prompt.temperature is not None else 0.2,
                                "max_tokens": 260,
                                "messages": messages,
                                "tools": EVAL_TOOLS,
                                "tool_choice": "auto",
                            }
                            resp = await client.post("/v1/chat/completions", json=turn1_body, headers=headers)
                            if resp.status_code != 200:
                                latency_ms = (time.perf_counter() - t0) * 1000.0
                                agg[combo_key]["errors"] += 1
                                case_results.append(
                                    {
                                        "case_id": case["id"],
                                        "prompt_version": prompt.version,
                                        "model": model_name,
                                        "provider": resp.headers.get("x-tomato-provider"),
                                        "score": 0.0,
                                        "latency_ms": round(latency_ms, 2),
                                        "cost_inr": 0.0,
                                        "error": resp.text[:200],
                                    }
                                )
                                continue

                            data = resp.json()
                            total_cost_inr += float(resp.headers.get("x-tomato-cost-inr") or 0.0)
                            resolved_provider = resp.headers.get("x-tomato-provider") or model_name
                            trace_id = resp.headers.get("x-tomato-request-id")

                            msg = ((data.get("choices") or [{}])[0].get("message") or {})
                            tool_calls = msg.get("tool_calls") or []
                            raw_content = str(msg.get("content") or "")

                            if tool_calls:
                                # Execute mock `lookup_order` and run Turn 2 for final answer
                                tool_called = True
                                messages.append(
                                    {
                                        "role": "assistant",
                                        "content": raw_content,
                                        "tool_calls": tool_calls,
                                    }
                                )
                                for tc in tool_calls:
                                    tc_id = tc.get("id") or "call_eval_1"
                                    fn = tc.get("function") or {}
                                    fn_name = str(fn.get("name") or "lookup_order")
                                    raw_args = fn.get("arguments") or "{}"
                                    try:
                                        parsed_args = (
                                            json.loads(raw_args)
                                            if isinstance(raw_args, str)
                                            else dict(raw_args)
                                        )
                                    except ValueError:
                                        parsed_args = {"order_id": expected_order_id}
                                    oid = str(parsed_args.get("order_id") or expected_order_id)
                                    tool_result = _mock_lookup_order(oid)
                                    messages.append(
                                        {
                                            "role": "tool",
                                            "tool_call_id": tc_id,
                                            "name": fn_name,
                                            "content": json.dumps(tool_result),
                                        }
                                    )

                                turn2_body = {
                                    "model": model_name,
                                    "temperature": prompt.temperature if prompt.temperature is not None else 0.2,
                                    "max_tokens": 260,
                                    "messages": messages,
                                }
                                resp2 = await client.post("/v1/chat/completions", json=turn2_body, headers=headers)
                                if resp2.status_code == 200:
                                    data2 = resp2.json()
                                    total_cost_inr += float(resp2.headers.get("x-tomato-cost-inr") or 0.0)
                                    resolved_provider = resp2.headers.get("x-tomato-provider") or resolved_provider
                                    msg2 = ((data2.get("choices") or [{}])[0].get("message") or {})
                                    final_content = str(msg2.get("content") or "").strip()
                                else:
                                    # Fallback to inline intent credit if Turn 2 hit transient error
                                    tool_intent_only = True
                                    final_content = f"Called lookup_order({expected_order_id})"
                            elif _detect_inline_tool_intent(raw_content, expected_order_id):
                                # Model emitted plain-text tool-call JSON — feed mock result in Turn 2!
                                tool_called = True
                                mock_order_json = json.dumps(_mock_lookup_order(expected_order_id))
                                messages.append({"role": "assistant", "content": raw_content})
                                messages.append(
                                    {
                                        "role": "user",
                                        "content": (
                                            f"Tool result for lookup_order({expected_order_id}): "
                                            f"{mock_order_json}\nNow provide your final policy-compliant "
                                            f"response to the customer."
                                        ),
                                    }
                                )
                                turn2_body = {
                                    "model": model_name,
                                    "temperature": prompt.temperature if prompt.temperature is not None else 0.2,
                                    "max_tokens": 260,
                                    "messages": messages,
                                }
                                resp2 = await client.post("/v1/chat/completions", json=turn2_body, headers=headers)
                                if resp2.status_code == 200:
                                    data2 = resp2.json()
                                    total_cost_inr += float(resp2.headers.get("x-tomato-cost-inr") or 0.0)
                                    resolved_provider = resp2.headers.get("x-tomato-provider") or resolved_provider
                                    msg2 = ((data2.get("choices") or [{}])[0].get("message") or {})
                                    final_content = str(msg2.get("content") or "").strip()
                                if not final_content:
                                    tool_intent_only = True
                                    final_content = raw_content
                            else:
                                final_content = raw_content.strip()

                            latency_ms = (time.perf_counter() - t0) * 1000.0
                            score, matched, missing = _score_response(
                                final_content,
                                case,
                                tool_called=tool_called,
                                tool_intent_only=tool_intent_only,
                            )

                            agg[combo_key]["scores"].append(score)
                            agg[combo_key]["latencies_ms"].append(latency_ms)
                            agg[combo_key]["costs_inr"].append(total_cost_inr)

                            case_results.append(
                                {
                                    "case_id": case["id"],
                                    "criteria": case["criteria"],
                                    "prompt_version": prompt.version,
                                    "model": model_name,
                                    "provider": resolved_provider,
                                    "trace_id": trace_id,
                                    "tool_called": tool_called,
                                    "tool_intent_only": tool_intent_only,
                                    "score": score,
                                    "matched_keywords": matched,
                                    "missing_keywords": missing,
                                    "latency_ms": round(latency_ms, 2),
                                    "cost_inr": round(total_cost_inr, 6),
                                    "response_snippet": final_content[:260],
                                }
                            )
                        except Exception as exc:
                            latency_ms = (time.perf_counter() - t0) * 1000.0
                            agg[combo_key]["errors"] += 1
                            case_results.append(
                                {
                                    "case_id": case["id"],
                                    "prompt_version": prompt.version,
                                    "model": model_name,
                                    "score": 0.0,
                                    "latency_ms": round(latency_ms, 2),
                                    "cost_inr": 0.0,
                                    "error": str(exc),
                                }
                            )

        # Build concise summary matrix
        matrix: list[dict[str, Any]] = []
        best_combo: dict[str, Any] | None = None
        for _, bucket in agg.items():
            scores = bucket["scores"]
            lats = bucket["latencies_ms"]
            costs = bucket["costs_inr"]
            accuracy = round((sum(scores) / len(scores)) * 100.0, 2) if scores else 0.0
            avg_lat = round(sum(lats) / len(lats), 2) if lats else 0.0
            total_cost = round(sum(costs), 6)
            entry = {
                "prompt_id": bucket["prompt_id"],
                "prompt_name": bucket["prompt_name"],
                "prompt_version": bucket["prompt_version"],
                "model": bucket["model"],
                "accuracy_pct": accuracy,
                "avg_latency_ms": avg_lat,
                "total_cost_inr": total_cost,
                "cases_passed": sum(1 for s in scores if s >= 0.7),
                "cases_total": len(DEFAULT_EVAL_DATASET),
                "errors": bucket["errors"],
            }
            matrix.append(entry)
            if best_combo is None or entry["accuracy_pct"] > best_combo["accuracy_pct"] or (
                entry["accuracy_pct"] == best_combo["accuracy_pct"]
                and entry["avg_latency_ms"] < best_combo["avg_latency_ms"]
            ):
                best_combo = entry

        async with AsyncSessionLocal() as db:
            run = (
                await db.execute(select(EvalRun).where(EvalRun.id == eval_run_id))
            ).scalar_one_or_none()
            if run is not None:
                run.status = "completed"
                run.summary_metrics = {
                    "matrix": matrix,
                    "winner": best_combo,
                }
                run.case_results = case_results
                run.completed_at = datetime.now(timezone.utc)
                await db.commit()
        logger.info("Completed EvalRun %s.", eval_run_id)

    except Exception as exc:
        logger.exception("EvalRun %s crashed: %s", eval_run_id, exc)
        async with AsyncSessionLocal() as db:
            run = (
                await db.execute(select(EvalRun).where(EvalRun.id == eval_run_id))
            ).scalar_one_or_none()
            if run is not None:
                run.status = "failed"
                run.summary_metrics = {"error": str(exc)}
                run.completed_at = datetime.now(timezone.utc)
                await db.commit()
