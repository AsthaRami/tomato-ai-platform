"""Async LLM provider adapters for Google Gemini and Groq.

Both providers expose OpenAI-compatible `/chat/completions` endpoints, enabling
clean pass-through of:
- Normal completions
- Server-Sent Events (SSE) streaming (`stream: true`, ending with `data: [DONE]`)
- Tool calls (`tools`, `tool_choice`, `tool_calls` responses, `role: "tool"` messages)
- Structured outputs (`response_format`)

Also contains model routing policy resolution, chaos-header parsing, and cost
estimation in INR.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

# Exact canonical provider names accepted by `X-Tomato-Chaos` and `/api/eval/providers`.
SUPPORTED_PROVIDERS: tuple[str, ...] = ("gemini", "groq")

# Approximate pricing in USD per 1M tokens (input, output) for cost telemetry.
MODEL_PRICING_USD_PER_1M: dict[str, tuple[float, float]] = {
    # Gemini models
    "gemini-3.5-flash-lite": (0.10, 0.40),
    "gemini-2.0-flash": (0.10, 0.40),
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-1.5-flash": (0.075, 0.30),
    "gemini-1.5-pro": (1.25, 5.00),
    # Groq models
    "llama-3.3-70b-versatile": (0.59, 0.79),
    "mixtral-8x7b-32768": (0.24, 0.24),
    "gemma2-9b-it": (0.20, 0.20),
    "qwen-qwq-32b": (0.29, 0.39),
    "deepseek-r1-distill-llama-70b": (0.75, 0.99),
}

# Transparently redirect deprecated model names to active replacements
DEPRECATED_MODEL_ALIASES: dict[str, str] = {
    "llama-3.1-8b-instant": "llama-3.3-70b-versatile",
    "gemini-2.5-flash": "gemini-3.5-flash-lite",
}

GROQ_MODEL_PREFIXES = (
    "llama-",
    "mixtral-",
    "gemma",
    "qwen",
    "deepseek",
    "moonshotai/",
    "openai/gpt-oss",
    "meta-llama/",
)


# ---------------------------------------------------------------------------
# Typed provider exceptions
# ---------------------------------------------------------------------------

class ProviderError(Exception):
    """Base error raised by provider adapters."""

    def __init__(self, provider: str, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.provider = provider
        self.message = message
        self.status_code = status_code


class ProviderChaosError(ProviderError):
    """Raised when `X-Tomato-Chaos: fail-provider=<name>` targets a provider."""

    def __init__(self, provider: str) -> None:
        super().__init__(
            provider=provider,
            message=f"Simulated chaos failure injected for provider '{provider}'.",
            status_code=503,
        )


class ProviderConfigError(ProviderError):
    """Raised when a provider lacks an API key or is misconfigured."""

    def __init__(self, provider: str, message: str) -> None:
        super().__init__(provider=provider, message=message, status_code=503)


class ProviderUpstreamError(ProviderError):
    """Raised when an upstream LLM API returns an error or network failure."""


# ---------------------------------------------------------------------------
# Routing & chaos helpers
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RouteCandidate:
    """One ordered provider/model attempt chosen by the gateway router."""

    provider: str
    model: str


def parse_chaos_failed_providers(chaos_header: str | None) -> set[str]:
    """Parse `X-Tomato-Chaos` header and return canonical provider names to fail.

    Examples accepted:
        - `fail-provider=gemini`
        - `fail-provider=groq`
        - `fail-provider=gemini, fail-provider=groq`
        - `fail-provider=GEMINI; other=1`
    """
    if not chaos_header:
        return set()

    failed: set[str] = set()
    # Split on both commas and semicolons for resilience
    tokens = chaos_header.replace(";", ",").split(",")
    for raw_token in tokens:
        token = raw_token.strip()
        if "=" not in token:
            continue
        key, value = token.split("=", 1)
        if key.strip().lower() == "fail-provider":
            provider = value.strip().lower()
            if provider:
                failed.add(provider)
    return failed


def estimate_cost_inr(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    usd_to_inr_rate: float,
) -> float:
    """Estimate request cost in INR from token counts and known catalog pricing."""
    in_price, out_price = MODEL_PRICING_USD_PER_1M.get(model, (0.20, 0.60))
    usd_cost = (
        (max(prompt_tokens, 0) / 1_000_000.0) * in_price
        + (max(completion_tokens, 0) / 1_000_000.0) * out_price
    )
    return round(usd_cost * usd_to_inr_rate, 6)


def detect_provider_for_model(model: str) -> str | None:
    """Infer canonical provider if caller requested a known model or provider alias."""
    m = (model or "").strip().lower()
    if not m or m == "auto":
        return None
    if m == "gemini" or m.startswith("gemini-") or m.startswith("models/gemini-"):
        return "gemini"
    if m == "groq" or any(m.startswith(prefix) for prefix in GROQ_MODEL_PREFIXES):
        return "groq"
    return None


def normalize_model_name(model: str) -> str:
    """Redirect deprecated model identifiers to their active replacements."""
    cleaned = model.strip()
    if cleaned.lower().startswith("models/"):
        cleaned = cleaned[len("models/") :]
    return DEPRECATED_MODEL_ALIASES.get(cleaned.lower(), cleaned)


def default_model_for_provider(provider: str, settings: Settings, strategy: str = "fastest") -> str:
    """Return default active model for a given provider and routing strategy."""
    if provider == "gemini":
        chosen = settings.gemini_quality_model if strategy == "best_quality" else settings.gemini_model
        return normalize_model_name(chosen)
    if provider == "groq":
        chosen = settings.groq_fast_model if strategy == "cheapest" else settings.groq_model
        return normalize_model_name(chosen)
    raise ValueError(f"Unsupported provider: {provider}")


def resolve_route_candidates(
    requested_model: str,
    settings: Settings,
    policy_strategy: str | None = None,
    primary_provider_override: str | None = None,
    fallback_provider_override: str | None = None,
    primary_model_override: str | None = None,
    fallback_model_override: str | None = None,
) -> tuple[list[RouteCandidate], str]:
    """Build ordered list of `(provider, model)` candidates for failover.

    Returns:
        `(candidates, active_strategy)`
    """
    strategy = (policy_strategy or settings.default_routing_strategy).lower()
    if strategy not in ("cheapest", "fastest", "best_quality"):
        strategy = settings.default_routing_strategy

    explicit_provider = detect_provider_for_model(requested_model)

    if explicit_provider is not None:
        # Caller explicitly targeted a known model/provider; still configure cross-provider fallback.
        normalized_model = normalize_model_name(requested_model)
        if normalized_model.lower() in SUPPORTED_PROVIDERS:
            primary_model = default_model_for_provider(explicit_provider, settings, strategy)
        else:
            primary_model = normalized_model

        fallback_provider = "groq" if explicit_provider == "gemini" else "gemini"
        fallback_model = default_model_for_provider(fallback_provider, settings, strategy)
        return [
            RouteCandidate(provider=explicit_provider, model=primary_model),
            RouteCandidate(provider=fallback_provider, model=fallback_model),
        ], "explicit"

    # `model == "auto"` or unknown model -> route by team's routing policy.
    if strategy == "best_quality":
        default_order = ["gemini", "groq"]
    else:
        # "cheapest" and "fastest" prefer Groq first, then Gemini fallback.
        default_order = ["groq", "gemini"]

    primary_provider = (
        primary_provider_override.lower()
        if primary_provider_override and primary_provider_override.lower() in SUPPORTED_PROVIDERS
        else default_order[0]
    )
    fallback_provider = (
        fallback_provider_override.lower()
        if fallback_provider_override and fallback_provider_override.lower() in SUPPORTED_PROVIDERS
        else ("groq" if primary_provider == "gemini" else "gemini")
    )

    primary_model = (
        normalize_model_name(primary_model_override)
        if primary_model_override
        else default_model_for_provider(primary_provider, settings, strategy)
    )
    fallback_model = (
        normalize_model_name(fallback_model_override)
        if fallback_model_override
        else default_model_for_provider(fallback_provider, settings, strategy)
    )

    candidates = [RouteCandidate(provider=primary_provider, model=primary_model)]
    if fallback_provider != primary_provider:
        candidates.append(RouteCandidate(provider=fallback_provider, model=fallback_model))
    return candidates, strategy


# ---------------------------------------------------------------------------
# Provider adapter base & concrete implementations
# ---------------------------------------------------------------------------

class BaseOpenAICompatAdapter:
    """Async adapter for OpenAI-compatible `/chat/completions` endpoints."""

    name: str

    def __init__(self, settings: Settings, http_client: httpx.AsyncClient) -> None:
        self.settings = settings
        self.client = http_client

    @property
    def api_key(self) -> str | None:
        raise NotImplementedError

    @property
    def base_url(self) -> str:
        raise NotImplementedError

    def is_configured(self) -> bool:
        return bool(self.api_key and self.api_key.strip())

    def _endpoint(self) -> str:
        return f"{self.base_url.rstrip('/')}/chat/completions"

    def _headers(self) -> dict[str, str]:
        if not self.is_configured():
            raise ProviderConfigError(
                self.name,
                f"Provider '{self.name}' API key is not configured.",
            )
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }

    def build_payload(self, request_payload: dict[str, Any], model: str, stream: bool) -> dict[str, Any]:
        """Clone request payload, override target model, and drop null fields."""
        payload = {k: v for k, v in request_payload.items() if v is not None}
        payload["model"] = model
        payload["stream"] = stream
        return payload

    async def complete(self, request_payload: dict[str, Any], model: str) -> dict[str, Any]:
        """Execute a non-streaming chat completion request."""
        headers = self._headers()
        payload = self.build_payload(request_payload, model=model, stream=False)

        try:
            response = await self.client.post(
                self._endpoint(),
                headers=headers,
                json=payload,
                timeout=httpx.Timeout(
                    self.settings.upstream_timeout_s,
                    connect=self.settings.upstream_connect_timeout_s,
                ),
            )
        except httpx.RequestError as exc:
            raise ProviderUpstreamError(
                self.name,
                f"{self.name} network error: {exc}",
                status_code=502,
            ) from exc

        if response.status_code >= 400:
            err_text = response.text[:600]
            raise ProviderUpstreamError(
                self.name,
                f"{self.name} returned HTTP {response.status_code}: {err_text}",
                status_code=response.status_code,
            )

        try:
            return response.json()
        except ValueError as exc:
            raise ProviderUpstreamError(
                self.name,
                f"{self.name} returned invalid JSON: {exc}",
                status_code=502,
            ) from exc

    async def open_stream(
        self, request_payload: dict[str, Any], model: str
    ) -> tuple[Any, httpx.Response]:
        """Open and validate an upstream SSE streaming response.

        Entering the stream context *before* returning FastAPI's `StreamingResponse`
        allows clean pre-stream failover on chaos, auth, rate-limit, or 5xx errors.

        Caller is responsible for calling `await stream_ctx.__aexit__(None, None, None)`
        in a `finally` block once consumption finishes.
        """
        headers = self._headers()
        payload = self.build_payload(request_payload, model=model, stream=True)

        stream_ctx = self.client.stream(
            "POST",
            self._endpoint(),
            headers=headers,
            json=payload,
            timeout=httpx.Timeout(
                self.settings.upstream_timeout_s,
                connect=self.settings.upstream_connect_timeout_s,
            ),
        )
        try:
            response = await stream_ctx.__aenter__()
        except httpx.RequestError as exc:
            raise ProviderUpstreamError(
                self.name,
                f"{self.name} stream network error: {exc}",
                status_code=502,
            ) from exc

        if response.status_code >= 400:
            try:
                body = (await response.aread()).decode("utf-8", errors="replace")[:600]
            finally:
                await stream_ctx.__aexit__(None, None, None)
            raise ProviderUpstreamError(
                self.name,
                f"{self.name} stream returned HTTP {response.status_code}: {body}",
                status_code=response.status_code,
            )

        return stream_ctx, response


class GeminiAdapter(BaseOpenAICompatAdapter):
    """Adapter for Google Gemini via its OpenAI-compatible REST endpoint."""

    name = "gemini"

    @property
    def api_key(self) -> str | None:
        return self.settings.gemini_api_key

    @property
    def base_url(self) -> str:
        return self.settings.gemini_base_url

    def build_payload(self, request_payload: dict[str, Any], model: str, stream: bool) -> dict[str, Any]:
        payload = super().build_payload(request_payload, model=model, stream=stream)
        # Gemini OpenAI-compat rejects `stream_options` in some versions or empty `tools: []`.
        if not payload.get("tools"):
            payload.pop("tools", None)
            payload.pop("tool_choice", None)
        return payload


class GroqAdapter(BaseOpenAICompatAdapter):
    """Adapter for Groq via its OpenAI-compatible REST endpoint."""

    name = "groq"

    @property
    def api_key(self) -> str | None:
        return self.settings.groq_api_key

    @property
    def base_url(self) -> str:
        return self.settings.groq_base_url

    def build_payload(self, request_payload: dict[str, Any], model: str, stream: bool) -> dict[str, Any]:
        payload = super().build_payload(request_payload, model=model, stream=stream)
        if not payload.get("tools"):
            payload.pop("tools", None)
            payload.pop("tool_choice", None)
        return payload


def build_provider_registry(
    settings: Settings, http_client: httpx.AsyncClient
) -> dict[str, BaseOpenAICompatAdapter]:
    """Instantiate canonical provider adapter map."""
    return {
        "gemini": GeminiAdapter(settings, http_client),
        "groq": GroqAdapter(settings, http_client),
    }
