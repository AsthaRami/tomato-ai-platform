"""API key generation, hashing, and bearer-token authentication helpers."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import datetime, timezone

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.models import ApiKey, Team

API_KEY_PREFIX = "tmt_"


def generate_api_key() -> tuple[str, str, str]:
    """Generate a new Tomato API key.

    Returns:
        `(raw_key, key_prefix, sha256_hex_hash)`
    """
    token = secrets.token_urlsafe(32)
    raw_key = f"{API_KEY_PREFIX}{token}"
    key_prefix = raw_key[:12]
    key_hash = hash_api_key(raw_key)
    return raw_key, key_prefix, key_hash


def hash_api_key(raw_key: str) -> str:
    """Compute SHA-256 hex digest of a high-entropy API key."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def verify_api_key_hash(raw_key: str, expected_hash: str) -> bool:
    """Constant-time hash verification."""
    return hmac.compare_digest(hash_api_key(raw_key), expected_hash)


def slugify(text: str) -> str:
    """Convert a team name into a clean URL/DB-safe slug."""
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or f"team-{secrets.token_hex(4)}"


def _openai_auth_error(message: str, code: str = "invalid_api_key") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={
            "error": {
                "message": message,
                "type": "authentication_error",
                "param": None,
                "code": code,
            }
        },
        headers={"WWW-Authenticate": "Bearer"},
    )


def extract_bearer_token(authorization: str | None) -> str:
    """Extract token from `Authorization: Bearer <api_key>` header."""
    if not authorization:
        raise _openai_auth_error(
            "Missing Authorization header. Expected: Authorization: Bearer <api_key>",
            code="missing_api_key",
        )
    parts = authorization.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise _openai_auth_error(
            "Malformed Authorization header. Expected: Authorization: Bearer <api_key>",
            code="malformed_authorization",
        )
    return parts[1].strip()


async def authenticate_api_key(
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: AsyncSession = Depends(get_db),
) -> tuple[Team, ApiKey]:
    """FastAPI dependency validating a team API key and eager-loading its routing policy."""
    raw_key = extract_bearer_token(authorization)
    key_hash = hash_api_key(raw_key)

    stmt = (
        select(ApiKey)
        .options(selectinload(ApiKey.team).selectinload(Team.routing_policy))
        .where(ApiKey.key_hash == key_hash)
    )
    result = await db.execute(stmt)
    api_key = result.scalar_one_or_none()

    if api_key is None or not verify_api_key_hash(raw_key, api_key.key_hash):
        raise _openai_auth_error("Invalid API key provided.")

    if not api_key.is_active or api_key.revoked_at is not None:
        raise _openai_auth_error("API key has been revoked or disabled.", code="revoked_api_key")

    team = api_key.team
    if team is None or not team.is_active:
        raise _openai_auth_error("Associated team is disabled or missing.", code="team_disabled")

    # Best-effort last_used_at update (non-fatal if skipped later)
    api_key.last_used_at = datetime.now(timezone.utc)
    try:
        await db.commit()
    except Exception:
        await db.rollback()

    return team, api_key
