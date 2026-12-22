"""M5: Guardrails — PII Redaction, Blocked Topics, & JSON Schema Auto-Repair.

Features:
- PII Redaction applied BEFORE sending prompts to LLMs AND before storing traces:
    * Aadhaar numbers (12 digits, with/without spaces/hyphens) -> `[AADHAAR_REDACTED]`
    * PAN card numbers (`[A-Z]{5}[0-9]{4}[A-Z]`)              -> `[PAN_REDACTED]`
    * Email addresses                                          -> `[EMAIL_REDACTED]`
    * Indian Phone numbers (`+91` / 10-digit starting 6-9)     -> `[PHONE_REDACTED]`
- Blocked Topics policy enforcement against team `blocked_topics` (HTTP 400)
- JSON / JSON-Schema output validation with 1 automatic repair retry
"""

from __future__ import annotations

import copy
import json
import logging
import re
from dataclasses import dataclass
from typing import Any

import jsonschema

logger = logging.getLogger(__name__)

# Order matters: match 12-digit Aadhaar BEFORE 10-digit Indian phone numbers.
_AADHAAR_RE = re.compile(r"(?<!\d)(?:\d{4}[\s\-]?\d{4}[\s\-]?\d{4})(?!\d)")
_PAN_RE = re.compile(r"\b[A-Za-z]{5}[0-9]{4}[A-Za-z]\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_IN_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+91[\s\-]?|91[\s\-]?|0)?[6-9]\d{4}[\s\-]?\d{5}(?!\d)"
)

_PII_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("aadhaar", _AADHAAR_RE, "[AADHAAR_REDACTED]"),
    ("pan", _PAN_RE, "[PAN_REDACTED]"),
    ("email", _EMAIL_RE, "[EMAIL_REDACTED]"),
    ("phone", _IN_PHONE_RE, "[PHONE_REDACTED]"),
)


# ---------------------------------------------------------------------------
# 1. PII Redaction
# ---------------------------------------------------------------------------

def redact_text(text: str) -> tuple[str, int, dict[str, int]]:
    """Redact Indian PII from text and return `(redacted_text, total_count, breakdown)`."""
    if not text:
        return text, 0, {}

    redacted = text
    total = 0
    breakdown: dict[str, int] = {}

    for label, pattern, replacement in _PII_RULES:
        redacted, count = pattern.subn(replacement, redacted)
        if count > 0:
            total += count
            breakdown[label] = breakdown.get(label, 0) + count

    return redacted, total, breakdown


def redact_object(value: Any) -> tuple[Any, int, dict[str, int]]:
    """Recursively redact PII across strings, lists, and dicts (safe for trace logs)."""
    if isinstance(value, str):
        return redact_text(value)

    if isinstance(value, list):
        total = 0
        breakdown: dict[str, int] = {}
        new_list: list[Any] = []
        for item in value:
            clean_item, count, sub = redact_object(item)
            new_list.append(clean_item)
            total += count
            for k, v in sub.items():
                breakdown[k] = breakdown.get(k, 0) + v
        return new_list, total, breakdown

    if isinstance(value, dict):
        total = 0
        breakdown = {}
        new_dict: dict[str, Any] = {}
        for k, v in value.items():
            clean_v, count, sub = redact_object(v)
            new_dict[k] = clean_v
            total += count
            for sk, sv in sub.items():
                breakdown[sk] = breakdown.get(sk, 0) + sv
        return new_dict, total, breakdown

    return value, 0, {}


def redact_messages(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int, dict[str, int]]:
    """Return a deep-copied, PII-redacted messages list safe to send to LLM providers."""
    total = 0
    breakdown: dict[str, int] = {}
    sanitized_messages: list[dict[str, Any]] = []

    for msg in messages:
        clean_msg = copy.deepcopy(msg)
        content = clean_msg.get("content")
        if isinstance(content, str):
            clean_content, count, sub = redact_text(content)
            clean_msg["content"] = clean_content
            total += count
            for k, v in sub.items():
                breakdown[k] = breakdown.get(k, 0) + v
        elif isinstance(content, list):
            new_parts: list[Any] = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                    clean_text, count, sub = redact_text(part["text"])
                    part["text"] = clean_text
                    total += count
                    for k, v in sub.items():
                        breakdown[k] = breakdown.get(k, 0) + v
                new_parts.append(part)
            clean_msg["content"] = new_parts
        sanitized_messages.append(clean_msg)

    return sanitized_messages, total, breakdown


# ---------------------------------------------------------------------------
# 2. Blocked Topics Policy Check
# ---------------------------------------------------------------------------

def check_blocked_topics(
    messages: list[dict[str, Any]], blocked_topics: list[str] | None
) -> tuple[bool, str | None]:
    """Check only the LATEST incoming user message against the team's `blocked_topics` list.

    Scanning only the latest user turn prevents a previously blocked message in
    conversation history from poisoning subsequent benign turns.

    Returns:
        `(is_blocked, matched_topic)`
    """
    if not blocked_topics:
        return False, None

    normalized_topics = [t.strip() for t in blocked_topics if isinstance(t, str) and t.strip()]
    if not normalized_topics:
        return False, None

    latest_user_text = ""
    for msg in reversed(messages):
        if str(msg.get("role") or "").lower() != "user":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            latest_user_text = content
        elif isinstance(content, list):
            parts = [
                part["text"]
                for part in content
                if isinstance(part, dict)
                and part.get("type") == "text"
                and isinstance(part.get("text"), str)
            ]
            latest_user_text = "\n".join(parts)
        break

    combined = latest_user_text.lower()
    if not combined:
        return False, None

    for topic in normalized_topics:
        t_lower = topic.lower()
        # Use word-boundary regex for alphanumeric topics to reduce false positives
        if re.match(r"^[a-z0-9\s\-_]+$", t_lower):
            pattern = r"\b" + re.escape(t_lower) + r"\b"
            if re.search(pattern, combined):
                return True, topic
        elif t_lower in combined:
            return True, topic

    return False, None


# ---------------------------------------------------------------------------
# 3. JSON / JSON-Schema Output Validation + Repair Prompt Builder
# ---------------------------------------------------------------------------

@dataclass
class JsonValidationResult:
    required: bool
    valid: bool
    error: str | None = None
    parsed: Any = None
    schema: dict[str, Any] | None = None


def extract_json_schema_requirement(
    response_format: dict[str, Any] | None,
) -> tuple[bool, dict[str, Any] | None]:
    """Inspect OpenAI `response_format` and return `(expects_json, optional_schema)`."""
    if not isinstance(response_format, dict):
        return False, None

    rf_type = str(response_format.get("type") or "").lower()
    if rf_type == "json_object":
        return True, None
    if rf_type == "json_schema":
        js = response_format.get("json_schema")
        if isinstance(js, dict) and isinstance(js.get("schema"), dict):
            return True, js["schema"]
        if isinstance(response_format.get("schema"), dict):
            return True, response_format["schema"]
        return True, None
    return False, None


def validate_json_output(
    content: str | None, response_format: dict[str, Any] | None
) -> JsonValidationResult:
    """Validate LLM output text against `response_format` (`json_object` / `json_schema`)."""
    expects_json, schema = extract_json_schema_requirement(response_format)
    if not expects_json:
        return JsonValidationResult(required=False, valid=True)

    if not content or not content.strip():
        return JsonValidationResult(
            required=True,
            valid=False,
            error="Response content is empty; expected valid JSON.",
            schema=schema,
        )

    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        return JsonValidationResult(
            required=True,
            valid=False,
            error=f"Invalid JSON syntax: {exc.msg} (line {exc.lineno}, col {exc.colno}).",
            schema=schema,
        )

    if schema is not None:
        try:
            jsonschema.validate(instance=parsed, schema=schema)
        except jsonschema.ValidationError as exc:
            return JsonValidationResult(
                required=True,
                valid=False,
                error=f"JSON schema validation failed: {exc.message}",
                parsed=parsed,
                schema=schema,
            )

    return JsonValidationResult(required=True, valid=True, parsed=parsed, schema=schema)


def build_json_repair_messages(
    original_content: str,
    validation_error: str,
    schema: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Construct a focused 1-shot repair prompt asking the LLM to return valid JSON."""
    schema_hint = (
        f"\nRequired JSON Schema:\n{json.dumps(schema, indent=2)}"
        if schema is not None
        else ""
    )
    return [
        {
            "role": "system",
            "content": (
                "You are a strict JSON repair assistant. "
                "Output ONLY raw valid JSON matching the requirement. "
                "Do NOT include markdown code fences, explanations, or extra text."
            ),
        },
        {
            "role": "user",
            "content": (
                f"The previous output failed validation.\n"
                f"Error: {validation_error}{schema_hint}\n\n"
                f"Invalid output to repair:\n{original_content}\n\n"
                f"Return the corrected valid JSON only."
            ),
        },
    ]
