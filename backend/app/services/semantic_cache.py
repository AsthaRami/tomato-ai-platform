"""M4: Team-Isolated Embedding Semantic Cache (pgvector + in-memory fallback).

Features:
- Strictly isolated per `team_id` (plus response_format & embedding backend)
- Configurable cosine similarity threshold (default `0.92`) and TTL (default `3600s`)
- Bypass rules: NEVER caches requests with:
    * `tools` (non-empty)
    * `role: "tool"` or `tool_calls` in messages/response
    * dynamic system prompts marked `no_cache` (or `X-Tomato-Cache-Control: no-cache`)
    * `stream: true` requests containing tool calls
- Real embeddings via Gemini `text-embedding-004` with automatic local hashed
  TF-style vector fallback (256-dim normalized) when the embedding API is
  unconfigured or unreachable.
- PostgreSQL `pgvector` table persistence when running on Postgres with pgvector,
  plus fast automatic in-memory cosine store fallback on SQLite / local dev.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import text

from app.config import Settings
from app.database import engine

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_NO_CACHE_RE = re.compile(r"\bno[_\- ]?cache\b", re.IGNORECASE)
LOCAL_EMBEDDING_DIM = 256
GEMINI_EMBEDDING_DIM = 768


@dataclass
class CacheEntry:
    id: str
    team_id: str
    embedding_backend: str
    format_signature: str
    prompt_preview: str
    embedding: list[float]
    response_json: dict[str, Any]
    provider: str
    model: str
    created_at: float
    expires_at: float


@dataclass
class CacheLookupResult:
    hit: bool
    response_json: dict[str, Any] | None = None
    similarity: float = 0.0
    source_provider: str | None = None
    source_model: str | None = None
    embedding_backend: str | None = None
    embedding: list[float] | None = None
    bypassed: bool = False
    bypass_reason: str | None = None


def _cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    if len(vec_a) != len(vec_b) or not vec_a:
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def _local_hashed_embedding(text_input: str, dim: int = LOCAL_EMBEDDING_DIM) -> list[float]:
    """Deterministic L2-normalized hashed token + bigram vector fallback.

    Preserves strong cosine similarity for identical or near-identical prompts
    without requiring external embedding API keys or heavy ML dependencies.
    """
    tokens = _TOKEN_RE.findall(text_input.lower())
    if not tokens:
        return [0.0] * dim

    vec = [0.0] * dim
    features: list[tuple[str, float]] = [(f"t:{tok}", 1.0) for tok in tokens]
    for i in range(len(tokens) - 1):
        features.append((f"b:{tokens[i]}_{tokens[i + 1]}", 0.6))

    for feat, weight in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "big") % dim
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign * weight

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0.0:
        vec = [v / norm for v in vec]
    return vec


def _extract_message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    return ""


def _build_cache_prompt_text(messages: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for msg in messages:
        role = str(msg.get("role") or "user").lower()
        content = _extract_message_text(msg.get("content"))
        lines.append(f"{role}: {content.strip()}")
    return "\n".join(lines).strip()


def _format_signature(response_format: dict[str, Any] | None) -> str:
    if not response_format:
        return "text"
    return hashlib.sha256(
        json.dumps(response_format, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:16]


def check_cache_eligibility(
    *,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    stream: bool,
    cache_control_header: str | None = None,
) -> tuple[bool, str | None]:
    """Return `(eligible, bypass_reason)` for semantic caching."""
    if cache_control_header and _NO_CACHE_RE.search(cache_control_header):
        return False, "cache_control_no_cache"

    if tools:
        return False, "has_tools"

    for msg in messages:
        role = str(msg.get("role") or "").lower()
        if role == "tool" or msg.get("tool_calls"):
            return False, "has_tool_history"
        if role == "system":
            sys_text = _extract_message_text(msg.get("content"))
            if _NO_CACHE_RE.search(sys_text):
                return False, "system_prompt_no_cache"

    # Non-tool streaming responses may hit cache and replay cleanly as SSE,
    # whereas tool-bearing streams are already blocked above.
    _ = stream
    return True, None


class SemanticCacheService:
    """Per-team semantic cache backed by `pgvector` (Postgres) or in-memory cosine store."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.threshold = settings.semantic_cache_similarity_threshold
        self.ttl_seconds = settings.semantic_cache_ttl_seconds
        self.max_entries_per_team = settings.semantic_cache_max_entries_per_team

        self._lock = asyncio.Lock()
        self._store: dict[str, list[CacheEntry]] = {}
        self._pgvector_ready = False
        self._http_client: httpx.AsyncClient | None = None

        # Telemetry metrics
        self._hits = 0
        self._misses = 0
        self._bypassed = 0
        self._stores = 0
        self._last_embedding_backend = "local"

    def set_http_client(self, client: httpx.AsyncClient) -> None:
        self._http_client = client

    async def initialize(self) -> None:
        """Create `pgvector` cache table when running on PostgreSQL with vector extension."""
        if self.settings.is_sqlite:
            self._pgvector_ready = False
            logger.info("Semantic cache initialized using in-memory cosine store (SQLite mode).")
            return

        ddl = f"""
        CREATE TABLE IF NOT EXISTS semantic_cache_entries (
            id VARCHAR(36) PRIMARY KEY,
            team_id VARCHAR(36) NOT NULL,
            embedding_backend VARCHAR(24) NOT NULL,
            format_signature VARCHAR(32) NOT NULL,
            prompt_preview TEXT NOT NULL,
            embedding_vec vector({GEMINI_EMBEDDING_DIM}),
            response_json JSONB NOT NULL,
            provider VARCHAR(32) NOT NULL,
            model VARCHAR(120) NOT NULL,
            created_at DOUBLE PRECISION NOT NULL,
            expires_at DOUBLE PRECISION NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_semcache_team_exp
            ON semantic_cache_entries (team_id, format_signature, expires_at);
        """
        try:
            async with engine.begin() as conn:
                for stmt in ddl.strip().split(";"):
                    if stmt.strip():
                        await conn.execute(text(stmt))
            self._pgvector_ready = True
            logger.info("Semantic cache initialized with PostgreSQL pgvector storage.")
        except Exception as exc:
            self._pgvector_ready = False
            logger.warning(
                "pgvector semantic cache table unavailable (%s); using in-memory cosine store.",
                exc,
            )

    @property
    def backend_name(self) -> str:
        return "pgvector" if self._pgvector_ready else "memory"

    async def _embed(self, text_input: str) -> tuple[list[float], str]:
        """Compute embedding using Gemini `text-embedding-004` with local hashed fallback."""
        api_key = (self.settings.gemini_api_key or "").strip()
        if (
            self.settings.semantic_cache_use_remote_embeddings
            and api_key
            and self._http_client is not None
        ):
            model_name = self.settings.gemini_embedding_model
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model_name}:embedContent?key={api_key}"
            )
            try:
                resp = await self._http_client.post(
                    url,
                    json={"content": {"parts": [{"text": text_input[:8000]}]}},
                    timeout=httpx.Timeout(4.0, connect=2.0),
                )
                if resp.status_code == 200:
                    values = (resp.json().get("embedding") or {}).get("values")
                    if isinstance(values, list) and len(values) == GEMINI_EMBEDDING_DIM:
                        self._last_embedding_backend = "gemini"
                        return [float(x) for x in values], "gemini"
            except Exception as exc:
                logger.debug("Gemini embedding fallback to local hashed vector: %s", exc)

        self._last_embedding_backend = "local"
        return _local_hashed_embedding(text_input), "local"

    def _vector_literal(self, vec: list[float]) -> str:
        return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"

    async def lookup(
        self,
        *,
        team_id: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        response_format: dict[str, Any] | None,
        stream: bool,
        cache_control_header: str | None = None,
    ) -> CacheLookupResult:
        """Check semantic cache for a matching response strictly inside `team_id`."""
        if not self.settings.semantic_cache_enabled:
            self._bypassed += 1
            return CacheLookupResult(hit=False, bypassed=True, bypass_reason="cache_disabled")

        eligible, reason = check_cache_eligibility(
            messages=messages,
            tools=tools,
            stream=stream,
            cache_control_header=cache_control_header,
        )
        if not eligible:
            self._bypassed += 1
            return CacheLookupResult(hit=False, bypassed=True, bypass_reason=reason)

        prompt_text = _build_cache_prompt_text(messages)
        if not prompt_text:
            self._bypassed += 1
            return CacheLookupResult(hit=False, bypassed=True, bypass_reason="empty_prompt")

        fmt_sig = _format_signature(response_format)
        embedding, backend = await self._embed(prompt_text)
        now = time.time()

        # 1. Try pgvector similarity query when enabled & embedding matches pgvector dim
        if self._pgvector_ready and backend == "gemini":
            try:
                vec_lit = self._vector_literal(embedding)
                sql = text(
                    """
                    SELECT response_json, provider, model,
                           1 - (embedding_vec <=> CAST(:vec AS vector)) AS similarity
                    FROM semantic_cache_entries
                    WHERE team_id = :team_id
                      AND embedding_backend = 'gemini'
                      AND format_signature = :fmt_sig
                      AND expires_at > :now
                    ORDER BY embedding_vec <=> CAST(:vec AS vector)
                    LIMIT 1
                    """
                )
                async with engine.connect() as conn:
                    row = (
                        await conn.execute(
                            sql,
                            {
                                "vec": vec_lit,
                                "team_id": team_id,
                                "fmt_sig": fmt_sig,
                                "now": now,
                            },
                        )
                    ).first()
                if row and float(row[3]) >= self.threshold:
                    resp_obj = row[0] if isinstance(row[0], dict) else json.loads(row[0])
                    self._hits += 1
                    return CacheLookupResult(
                        hit=True,
                        response_json=resp_obj,
                        similarity=round(float(row[3]), 4),
                        source_provider=str(row[1]),
                        source_model=str(row[2]),
                        embedding_backend=backend,
                        embedding=embedding,
                    )
            except Exception as exc:
                logger.warning("pgvector lookup failed, checking memory fallback: %s", exc)

        # 2. In-memory per-team cosine similarity scan (with lazy TTL eviction)
        best_entry: CacheEntry | None = None
        best_sim = -1.0
        async with self._lock:
            entries = self._store.get(team_id, [])
            active_entries = [e for e in entries if e.expires_at > now]
            self._store[team_id] = active_entries

            for entry in active_entries:
                if entry.embedding_backend != backend or entry.format_signature != fmt_sig:
                    continue
                sim = _cosine_similarity(embedding, entry.embedding)
                if sim > best_sim:
                    best_sim = sim
                    best_entry = entry

        if best_entry is not None and best_sim >= self.threshold:
            self._hits += 1
            return CacheLookupResult(
                hit=True,
                response_json=best_entry.response_json,
                similarity=round(best_sim, 4),
                source_provider=best_entry.provider,
                source_model=best_entry.model,
                embedding_backend=backend,
                embedding=embedding,
            )

        self._misses += 1
        return CacheLookupResult(
            hit=False,
            similarity=round(max(0.0, best_sim), 4),
            embedding_backend=backend,
            embedding=embedding,
        )

    async def store(
        self,
        *,
        team_id: str,
        messages: list[dict[str, Any]],
        response_format: dict[str, Any] | None,
        response_json: dict[str, Any],
        provider: str,
        model: str,
        embedding: list[float] | None = None,
        embedding_backend: str | None = None,
    ) -> None:
        """Persist a cacheable response strictly under `team_id`."""
        if not self.settings.semantic_cache_enabled:
            return

        # Never cache tool_calls responses
        choices = response_json.get("choices") or []
        if choices:
            msg = (choices[0] or {}).get("message") or {}
            if msg.get("tool_calls"):
                return

        prompt_text = _build_cache_prompt_text(messages)
        if not prompt_text:
            return

        if embedding is None or embedding_backend is None:
            embedding, embedding_backend = await self._embed(prompt_text)

        now = time.time()
        expires_at = now + self.ttl_seconds
        fmt_sig = _format_signature(response_format)
        entry_id = str(uuid.uuid4())
        preview = prompt_text[:240]

        if self._pgvector_ready and embedding_backend == "gemini":
            try:
                sql = text(
                    """
                    INSERT INTO semantic_cache_entries (
                        id, team_id, embedding_backend, format_signature,
                        prompt_preview, embedding_vec, response_json,
                        provider, model, created_at, expires_at
                    ) VALUES (
                        :id, :team_id, :backend, :fmt_sig,
                        :preview, CAST(:vec AS vector), CAST(:resp AS jsonb),
                        :provider, :model, :created_at, :expires_at
                    )
                    """
                )
                async with engine.begin() as conn:
                    await conn.execute(
                        sql,
                        {
                            "id": entry_id,
                            "team_id": team_id,
                            "backend": embedding_backend,
                            "fmt_sig": fmt_sig,
                            "preview": preview,
                            "vec": self._vector_literal(embedding),
                            "resp": json.dumps(response_json),
                            "provider": provider,
                            "model": model,
                            "created_at": now,
                            "expires_at": expires_at,
                        },
                    )
                self._stores += 1
                return
            except Exception as exc:
                logger.warning("pgvector store failed, storing in memory: %s", exc)

        entry = CacheEntry(
            id=entry_id,
            team_id=team_id,
            embedding_backend=embedding_backend,
            format_signature=fmt_sig,
            prompt_preview=preview,
            embedding=embedding,
            response_json=response_json,
            provider=provider,
            model=model,
            created_at=now,
            expires_at=expires_at,
        )
        async with self._lock:
            entries = [e for e in self._store.get(team_id, []) if e.expires_at > now]
            entries.append(entry)
            # Evict oldest entries if per-team cap is exceeded
            if len(entries) > self.max_entries_per_team:
                entries = entries[-self.max_entries_per_team :]
            self._store[team_id] = entries
        self._stores += 1

    def metrics(self) -> dict[str, Any]:
        """Return cache telemetry including overall hit rate."""
        total_lookups = self._hits + self._misses
        hit_rate = (self._hits / total_lookups) if total_lookups > 0 else 0.0
        memory_entries = sum(len(v) for v in self._store.values())
        return {
            "enabled": self.settings.semantic_cache_enabled,
            "backend": self.backend_name,
            "embedding_backend_last": self._last_embedding_backend,
            "similarity_threshold": self.threshold,
            "ttl_seconds": self.ttl_seconds,
            "hits": self._hits,
            "misses": self._misses,
            "bypassed": self._bypassed,
            "stores": self._stores,
            "hit_rate": round(hit_rate, 4),
            "memory_entries": memory_entries,
            "teams_cached": len(self._store),
        }
