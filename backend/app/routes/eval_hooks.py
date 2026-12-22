"""Evaluation & benchmark hook endpoints (enabled only when ENABLE_EVAL_HOOKS=true).

Required exact contract:
- `POST /api/eval/team` -> accepts optional JSON `{"rpm", "budget_inr", "blocked_topics"}`
  and returns `{"api_key": "tmt_...", "team_id": "..."}`
- `GET /api/eval/providers` -> returns `{"providers": ["gemini", "groq"]}`
"""

from __future__ import annotations

import json
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import ApiKey, RoutingPolicy, Team
from app.providers import SUPPORTED_PROVIDERS
from app.schemas import (
    EvalProvidersResponse,
    EvalTeamCreateRequest,
    EvalTeamCreateResponse,
)
from app.security import generate_api_key, slugify

router = APIRouter(prefix="/api/eval", tags=["eval-hooks"])


@router.post(
    "/team",
    response_model=EvalTeamCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_eval_team(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> EvalTeamCreateResponse:
    """Provision a temporary team + API key for automated evaluation suites.

    Handles empty POST bodies, `{}` payloads, and partial JSON payloads cleanly.
    """
    raw_body = await request.body()
    if raw_body and raw_body.strip():
        try:
            parsed = json.loads(raw_body)
            if not isinstance(parsed, dict):
                raise ValueError("JSON body must be an object.")
            payload = EvalTeamCreateRequest.model_validate(parsed)
        except (ValueError, ValidationError) as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Invalid request body: {exc}",
            ) from exc
    else:
        payload = EvalTeamCreateRequest()

    suffix = secrets.token_hex(4)
    cleaned_name = (payload.name or "").strip()
    team_name = f"{cleaned_name}-{suffix}" if cleaned_name else f"eval-team-{suffix}"
    team_slug = slugify(team_name)

    team = Team(
        name=team_name,
        slug=team_slug,
        description="Auto-provisioned team via /api/eval/team",
        rpm_limit=payload.rpm,
        budget_inr=payload.budget_inr,
        spent_inr=0.0,
        blocked_topics=payload.blocked_topics,
        is_active=True,
        is_eval_team=True,
    )
    db.add(team)
    await db.flush()  # Populate team.id

    policy = RoutingPolicy(
        team_id=team.id,
        strategy=payload.routing_strategy,
    )
    db.add(policy)

    raw_key, key_prefix, key_hash = generate_api_key()
    api_key = ApiKey(
        team_id=team.id,
        label="eval-hook-key",
        key_prefix=key_prefix,
        key_hash=key_hash,
        is_active=True,
    )
    db.add(api_key)

    await db.commit()
    return EvalTeamCreateResponse(api_key=raw_key, team_id=team.id)


@router.get("/providers", response_model=EvalProvidersResponse)
async def list_eval_providers() -> EvalProvidersResponse:
    """Return exact canonical provider names accepted by `X-Tomato-Chaos`."""
    return EvalProvidersResponse(providers=list(SUPPORTED_PROVIDERS))
