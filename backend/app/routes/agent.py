"""M8: Reference Refund-Resolution Agent API route (`POST /api/agent/chat`)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.services.refund_agent import run_refund_agent

router = APIRouter(prefix="/api/agent", tags=["refund-agent"])


class AgentChatRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: str = Field(..., min_length=1, max_length=4000)
    history: list[dict[str, Any]] = Field(default_factory=list)
    model: str = Field(default="auto")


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
