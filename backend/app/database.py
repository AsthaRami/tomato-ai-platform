"""Async SQLAlchemy database engine, session factory, and initialization helpers."""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    """Declarative base for all Tomato AI Platform ORM models."""


def _build_engine() -> AsyncEngine:
    settings = get_settings()
    url = settings.normalized_database_url

    if settings.is_sqlite:
        return create_async_engine(
            url,
            echo=settings.db_echo,
            future=True,
            connect_args={"check_same_thread": False},
        )

    return create_async_engine(
        url,
        echo=settings.db_echo,
        future=True,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
    )


engine: AsyncEngine = _build_engine()

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency yielding an async database session."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


async def init_db() -> None:
    """Initialize database schema (and enable pgvector when running on PostgreSQL)."""
    settings = get_settings()

    # Ensure all ORM models are registered on Base.metadata before create_all
    from app import models  # noqa: F401

    async with engine.begin() as conn:
        if not settings.is_sqlite:
            try:
                await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
                logger.info("PostgreSQL pgvector extension verified.")
            except Exception as exc:
                # Non-fatal so local Postgres without pgvector still boots cleanly
                logger.warning("Could not enable pgvector extension (continuing): %s", exc)

        if settings.auto_create_tables:
            await conn.run_sync(Base.metadata.create_all)
            logger.info("Database schema verified (auto_create_tables=true).")


async def check_db_health() -> tuple[bool, str | None]:
    """Run a lightweight connectivity check against the configured database."""
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True, None
    except Exception as exc:
        return False, str(exc)


async def close_db() -> None:
    """Dispose the async database engine pool on shutdown."""
    await engine.dispose()
