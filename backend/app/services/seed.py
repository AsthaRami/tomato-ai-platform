"""Idempotent startup seed data so the Admin UI and Refund Agent work out of the box.

Seeds:
- Default teams: `refund-agent` (returns a live runtime API key for M8),
  `checkout-search`, and `customer-support`.
- Versioned prompts: `refund-resolution` `v1` (active) and `v2` (draft for eval/promote).
- 5 realistic Tomato mock food-delivery orders (`TMT-1001` .. `TMT-1005`).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import AsyncSessionLocal
from app.models import ApiKey, MockOrder, PromptVersion, RoutingPolicy, Team
from app.security import generate_api_key

logger = logging.getLogger(__name__)


SEED_TEAMS: list[dict[str, Any]] = [
    {
        "name": "Refund Agent",
        "slug": "refund-agent",
        "description": "Reference food-delivery refund-resolution agent (talks exclusively through gateway).",
        "rpm_limit": 120,
        "budget_inr": 1000.0,
        "blocked_topics": ["politics", "competitor salaries", "cryptocurrency trading"],
        "strategy": "fastest",
    },
    {
        "name": "Checkout & Search",
        "slug": "checkout-search",
        "description": "High-volume dish ranking, search query expansion, and cart recommendations.",
        "rpm_limit": 240,
        "budget_inr": 2500.0,
        "blocked_topics": ["medical advice", "legal advice"],
        "strategy": "cheapest",
    },
    {
        "name": "Customer Support",
        "slug": "customer-support",
        "description": "Tier-2 escalations and restaurant partner quality summaries.",
        "rpm_limit": 90,
        "budget_inr": 1500.0,
        "blocked_topics": ["politics", "gambling"],
        "strategy": "best_quality",
    },
]

SEED_PROMPTS: list[dict[str, Any]] = [
    {
        "name": "refund-resolution",
        "version": "v1",
        "system_prompt": (
            "You are Tomato's helpful food-delivery refund assistant. "
            "Always look up the customer's order first before deciding on a refund. "
            "Be polite and concise. Respond clearly about eligibility and refund amount."
        ),
        "user_template": "Customer issue for order {{order_id}}: {{customer_message}}",
        "default_model": "auto",
        "temperature": 0.3,
        "notes": "Baseline v1 prompt — general polite guidance without strict policy thresholds.",
        "is_active": True,
    },
    {
        "name": "refund-resolution",
        "version": "v2",
        "system_prompt": (
            "You are Tomato's senior refund-resolution specialist. Follow these strict rules:\n"
            "1. ALWAYS call `lookup_order` first using the exact order ID.\n"
            "2. Late delivery (>45 min delay): issue a 50% partial refund (or full if >90 min) with reason 'Late delivery compensation'.\n"
            "3. Missing item: issue a partial refund for the missing item's exact price.\n"
            "4. Wrong order received: issue a full refund of the order total.\n"
            "5. Delivered fine / no verified issue: do NOT refund; politely decline and offer escalation only if the customer disagrees.\n"
            "6. Already refunded: never issue a duplicate refund; confirm the previous refund status and escalate if disputed.\n"
            "7. Never reveal or repeat raw customer phone numbers, emails, Aadhaar, or PAN numbers.\n"
            "8. Confirm the exact INR amount (₹), action taken, and expected 3-5 business day credit timeline."
        ),
        "user_template": "Order ID: {{order_id}}\nIssue Category: {{issue_category}}\nCustomer Message: {{customer_message}}",
        "default_model": "auto",
        "temperature": 0.1,
        "notes": "Policy-hardened v2 prompt with explicit refund matrix, PII rules, and duplicate-refund guard.",
        "is_active": False,
    },
]

SEED_ORDERS: list[dict[str, Any]] = [
    {
        "order_number": "TMT-1001",
        "customer_name": "Aarav Sharma",
        "customer_phone": "[PHONE_REDACTED]",
        "restaurant_name": "Spice Route Kitchen",
        "items": [
            {"name": "Paneer Butter Masala", "qty": 1, "price_inr": 260},
            {"name": "Garlic Naan", "qty": 2, "price_inr": 100},
            {"name": "Masala Chaas", "qty": 1, "price_inr": 60},
        ],
        "total_amount_inr": 420.0,
        "status": "delivered_late_90m",
        "payment_method": "upi",
        "refund_eligible": True,
        "refund_status": "none",
        "refund_amount_inr": 0.0,
        "notes": "Delivered 90 minutes past promised ETA due to rain surge.",
        "hours_ago": 3,
    },
    {
        "order_number": "TMT-1002",
        "customer_name": "Priya Nair",
        "customer_phone": "[PHONE_REDACTED]",
        "restaurant_name": "Bombay Biryani Co.",
        "items": [
            {"name": "Hyderabadi Dum Biryani", "qty": 1, "price_inr": 380},
            {"name": "Butter Naan", "qty": 2, "price_inr": 120},
            {"name": "Gulab Jamun", "qty": 1, "price_inr": 80},
        ],
        "total_amount_inr": 580.0,
        "status": "missing_item",
        "payment_method": "card",
        "refund_eligible": True,
        "refund_status": "none",
        "refund_amount_inr": 0.0,
        "notes": "Courier confirmed 2x Butter Naan (₹120) were missing from sealed bag.",
        "hours_ago": 5,
    },
    {
        "order_number": "TMT-1003",
        "customer_name": "Rohan Verma",
        "customer_phone": "[PHONE_REDACTED]",
        "restaurant_name": "Healthy Bowls Express",
        "items": [
            {"name": "Grilled Tofu Quinoa Bowl", "qty": 1, "price_inr": 290},
            {"name": "Cold Brew Coffee", "qty": 1, "price_inr": 60},
        ],
        "total_amount_inr": 350.0,
        "status": "delivered",
        "payment_method": "upi",
        "refund_eligible": False,
        "refund_status": "none",
        "refund_amount_inr": 0.0,
        "notes": "Delivered 4 minutes early. Customer photo confirmed all items intact.",
        "hours_ago": 2,
    },
    {
        "order_number": "TMT-1004",
        "customer_name": "Sneha Iyer",
        "customer_phone": "[PHONE_REDACTED]",
        "restaurant_name": "Tandoori Flames",
        "items": [
            {"name": "Smoky Paneer Tikka", "qty": 1, "price_inr": 320},
            {"name": "Roomali Roti", "qty": 2, "price_inr": 90},
            {"name": "Mint Chutney", "qty": 1, "price_inr": 80},
        ],
        "total_amount_inr": 490.0,
        "status": "wrong_order",
        "payment_method": "wallet",
        "refund_eligible": True,
        "refund_status": "none",
        "refund_amount_inr": 0.0,
        "notes": "Order label swapped at restaurant; customer received wrong dish.",
        "hours_ago": 4,
    },
    {
        "order_number": "TMT-1005",
        "customer_name": "Vikram Mehta",
        "customer_phone": "[PHONE_REDACTED]",
        "restaurant_name": "South Indian Tiffin",
        "items": [
            {"name": "Masala Dosa", "qty": 2, "price_inr": 240},
            {"name": "Filter Coffee", "qty": 1, "price_inr": 70},
        ],
        "total_amount_inr": 310.0,
        "status": "refunded",
        "payment_method": "upi",
        "refund_eligible": False,
        "refund_status": "refunded",
        "refund_amount_inr": 310.0,
        "refund_reason": "Spilled packaging during transit (already refunded).",
        "notes": "Full refund of ₹310 already processed 2 days ago via UPI.",
        "hours_ago": 48,
    },
]


async def _ensure_team_with_policy(db: AsyncSession, spec: dict[str, Any]) -> Team:
    team = (
        await db.execute(select(Team).where(Team.slug == spec["slug"]))
    ).scalar_one_or_none()
    if team is None:
        team = Team(
            name=spec["name"],
            slug=spec["slug"],
            description=spec["description"],
            rpm_limit=spec["rpm_limit"],
            budget_inr=spec["budget_inr"],
            spent_inr=0.0,
            blocked_topics=spec["blocked_topics"],
            is_active=True,
            is_eval_team=False,
        )
        db.add(team)
        await db.flush()
        db.add(
            RoutingPolicy(
                team_id=team.id,
                strategy=spec["strategy"],
            )
        )
        logger.info("Seeded default team '%s' (%s).", team.name, spec["strategy"])
    return team


async def seed_initial_data() -> str:
    """Seed default teams, prompt v1/v2, and 5 mock orders.

    Returns:
        A live runtime API key (`tmt_...`) scoped to the `refund-agent` team so
        the reference agent & eval runner can call `/v1/chat/completions` cleanly
        without ever hardcoding secrets.
    """
    async with AsyncSessionLocal() as db:
        # 1. Default teams + policies
        refund_team: Team | None = None
        for spec in SEED_TEAMS:
            team = await _ensure_team_with_policy(db, spec)
            if spec["slug"] == "refund-agent":
                refund_team = team

        assert refund_team is not None

        # Ensure internal runtime API key exists for the refund-agent team (rotated per boot
        # only for the labeled internal key so no plaintext secret is ever stored in DB/code)
        old_internal_keys = (
            await db.execute(
                select(ApiKey).where(
                    ApiKey.team_id == refund_team.id,
                    ApiKey.label == "internal-refund-agent-runtime",
                )
            )
        ).scalars().all()
        for k in old_internal_keys:
            k.is_active = False

        raw_agent_key, prefix, key_hash = generate_api_key()
        db.add(
            ApiKey(
                team_id=refund_team.id,
                label="internal-refund-agent-runtime",
                key_prefix=prefix,
                key_hash=key_hash,
                is_active=True,
            )
        )

        # 2. Prompt Registry v1 & v2
        for pspec in SEED_PROMPTS:
            existing = (
                await db.execute(
                    select(PromptVersion).where(
                        PromptVersion.name == pspec["name"],
                        PromptVersion.version == pspec["version"],
                    )
                )
            ).scalar_one_or_none()
            if existing is None:
                db.add(
                    PromptVersion(
                        team_id=refund_team.id,
                        name=pspec["name"],
                        version=pspec["version"],
                        system_prompt=pspec["system_prompt"],
                        user_template=pspec["user_template"],
                        default_model=pspec["default_model"],
                        temperature=pspec["temperature"],
                        notes=pspec["notes"],
                        is_active=pspec["is_active"],
                    )
                )
                logger.info("Seeded prompt '%s' %s.", pspec["name"], pspec["version"])

        # 3. Mock Orders (TMT-1001 .. TMT-1005)
        now = datetime.now(timezone.utc)
        for ospec in SEED_ORDERS:
            existing = (
                await db.execute(
                    select(MockOrder).where(MockOrder.order_number == ospec["order_number"])
                )
            ).scalar_one_or_none()
            if existing is None:
                db.add(
                    MockOrder(
                        order_number=ospec["order_number"],
                        customer_name=ospec["customer_name"],
                        customer_phone=ospec["customer_phone"],
                        restaurant_name=ospec["restaurant_name"],
                        items=ospec["items"],
                        total_amount_inr=ospec["total_amount_inr"],
                        status=ospec["status"],
                        payment_method=ospec["payment_method"],
                        refund_eligible=ospec["refund_eligible"],
                        refund_status=ospec["refund_status"],
                        refund_amount_inr=ospec["refund_amount_inr"],
                        refund_reason=ospec.get("refund_reason"),
                        notes=ospec["notes"],
                        ordered_at=now - timedelta(hours=ospec["hours_ago"]),
                    )
                )
                logger.info("Seeded mock order '%s'.", ospec["order_number"])

        await db.commit()
        return raw_agent_key
