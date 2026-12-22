"""M6: Prompt Registry CRUD, Zero-Redeploy Promotion, & Eval Runner endpoints.

Endpoints:
- `GET /api/admin/prompts`
- `POST /api/admin/prompts`
- `PATCH /api/admin/prompts/{prompt_id}`
- `POST /api/admin/prompts/{prompt_id}/promote`
- `POST /api/admin/evals/run`
- `GET /api/admin/evals/runs`
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import EvalRun, PromptVersion
from app.services.eval_runner import DEFAULT_EVAL_DATASET, execute_eval_run

router = APIRouter(prefix="/api/admin", tags=["prompts-and-evals"])


class PromptCreateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(..., min_length=1, max_length=120)
    version: str = Field(..., min_length=1, max_length=32)
    template: str | None = None
    system_prompt: str | None = None
    user_template: str | None = None
    default_model: str | None = "auto"
    temperature: float | None = Field(default=0.2, ge=0.0, le=2.0)
    notes: str | None = None
    is_active: bool = False


class PromptPatchBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    template: str | None = None
    system_prompt: str | None = None
    user_template: str | None = None
    default_model: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    notes: str | None = None


class EvalRunBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str | None = None
    prompt_v1_id: str | None = None
    prompt_v2_id: str | None = None
    models: list[str] = Field(default_factory=lambda: ["gemini", "groq"])


def _serialize_prompt(p: PromptVersion) -> dict[str, Any]:
    return {
        "id": p.id,
        "name": p.name,
        "version": p.version,
        "system_prompt": p.system_prompt,
        "template": p.user_template or p.system_prompt,
        "user_template": p.user_template,
        "default_model": p.default_model,
        "temperature": p.temperature,
        "notes": p.notes,
        "is_active": bool(p.is_active),
        "created_at": p.created_at.isoformat() if p.created_at else None,
    }


def _serialize_eval_run(r: EvalRun) -> dict[str, Any]:
    return {
        "id": r.id,
        "name": r.name,
        "status": r.status,
        "prompt_v1_id": r.prompt_v1_id,
        "prompt_v2_id": r.prompt_v2_id,
        "models_compared": list(r.models_compared or []),
        "dataset_name": r.dataset_name,
        "total_cases": int(r.total_cases or 0),
        "summary_metrics": r.summary_metrics or {},
        "case_results": list(r.case_results or []),
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "completed_at": r.completed_at.isoformat() if r.completed_at else None,
    }


# ---------------------------------------------------------------------------
# Prompt Registry
# ---------------------------------------------------------------------------

@router.get("/prompts")
async def list_prompts(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = (
        await db.execute(
            select(PromptVersion).order_by(PromptVersion.name.asc(), PromptVersion.created_at.desc())
        )
    ).scalars().all()
    return {"items": [_serialize_prompt(p) for p in rows]}


@router.post("/prompts", status_code=status.HTTP_201_CREATED)
async def create_prompt(
    body: PromptCreateBody,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    sys_prompt = (body.system_prompt or body.template or "").strip()
    if not sys_prompt:
        raise HTTPException(
            status_code=422, detail="Provide either `system_prompt` or `template`."
        )

    existing = (
        await db.execute(
            select(PromptVersion).where(
                PromptVersion.name == body.name.strip(),
                PromptVersion.version == body.version.strip(),
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Prompt '{body.name}' version '{body.version}' already exists.",
        )

    if body.is_active:
        await db.execute(
            update(PromptVersion)
            .where(PromptVersion.name == body.name.strip())
            .values(is_active=False)
        )

    prompt = PromptVersion(
        name=body.name.strip(),
        version=body.version.strip(),
        system_prompt=sys_prompt,
        user_template=body.user_template or body.template,
        default_model=body.default_model,
        temperature=body.temperature,
        notes=body.notes,
        is_active=body.is_active,
    )
    db.add(prompt)
    await db.commit()
    await db.refresh(prompt)
    return {"prompt": _serialize_prompt(prompt)}


@router.patch("/prompts/{prompt_id}")
async def update_prompt(
    prompt_id: str,
    body: PromptPatchBody,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    prompt = (
        await db.execute(select(PromptVersion).where(PromptVersion.id == prompt_id))
    ).scalar_one_or_none()
    if prompt is None:
        raise HTTPException(status_code=404, detail="Prompt version not found.")

    if body.system_prompt is not None:
        prompt.system_prompt = body.system_prompt
    if body.user_template is not None:
        prompt.user_template = body.user_template
    elif body.template is not None:
        prompt.user_template = body.template
    if body.default_model is not None:
        prompt.default_model = body.default_model
    if body.temperature is not None:
        prompt.temperature = body.temperature
    if body.notes is not None:
        prompt.notes = body.notes

    await db.commit()
    await db.refresh(prompt)
    return {"prompt": _serialize_prompt(prompt)}


@router.post("/prompts/{prompt_id}/promote")
async def promote_prompt(
    prompt_id: str,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Promote a prompt version to live (`is_active=True`) without redeploying."""
    target = (
        await db.execute(select(PromptVersion).where(PromptVersion.id == prompt_id))
    ).scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=404, detail="Prompt version not found.")

    await db.execute(
        update(PromptVersion)
        .where(PromptVersion.name == target.name)
        .values(is_active=False)
    )
    target.is_active = True
    await db.commit()
    await db.refresh(target)
    return {
        "promoted": True,
        "prompt": _serialize_prompt(target),
        "message": f"Prompt '{target.name}' version '{target.version}' is now live.",
    }


# ---------------------------------------------------------------------------
# Eval Runner
# ---------------------------------------------------------------------------

@router.post("/evals/run", status_code=status.HTTP_202_ACCEPTED)
async def trigger_eval_run(
    body: EvalRunBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Launch a background job comparing Prompt v1 vs v2 across Gemini & Groq."""
    p1_id = body.prompt_v1_id
    p2_id = body.prompt_v2_id

    if not p1_id or not p2_id:
        prompts = (
            await db.execute(
                select(PromptVersion)
                .where(PromptVersion.name == "refund-resolution")
                .order_by(PromptVersion.version.asc())
            )
        ).scalars().all()
        if len(prompts) < 2:
            raise HTTPException(
                status_code=400,
                detail="At least two prompt versions are required to run an eval.",
            )
        p1_id = p1_id or prompts[0].id
        p2_id = p2_id or prompts[1].id

    models = [m.strip() for m in body.models if m and m.strip()] or ["gemini", "groq"]
    run_name = body.name or f"Refund Policy Eval ({' vs '.join(models)})"

    eval_run = EvalRun(
        name=run_name,
        status="pending",
        prompt_v1_id=p1_id,
        prompt_v2_id=p2_id,
        models_compared=models,
        dataset_name="tomato-refunds-v1",
        total_cases=len(DEFAULT_EVAL_DATASET),
        summary_metrics={},
        case_results=[],
    )
    db.add(eval_run)
    await db.commit()
    await db.refresh(eval_run)

    api_key = getattr(request.app.state, "refund_agent_api_key", None)
    if not api_key:
        raise HTTPException(
            status_code=500, detail="Internal eval gateway API key is not initialized."
        )

    asyncio.create_task(
        execute_eval_run(
            app=request.app,
            eval_run_id=eval_run.id,
            prompt_v1_id=p1_id,
            prompt_v2_id=p2_id,
            models=models,
            api_key=api_key,
        ),
        name=f"eval-run-{eval_run.id[:8]}",
    )

    return {"eval_run": _serialize_eval_run(eval_run)}


@router.get("/evals/runs")
async def list_eval_runs(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    runs = (
        await db.execute(select(EvalRun).order_by(EvalRun.created_at.desc()).limit(25))
    ).scalars().all()
    return {"items": [_serialize_eval_run(r) for r in runs]}
