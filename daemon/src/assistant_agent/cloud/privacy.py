"""Outbound secret DLP gate and optional PII redaction for cloud LLM requests."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from assistant_agent.memory.dlp import contains_secret, redact_secrets

REDACTED_EMAIL_PLACEHOLDER = "[REDACTED_EMAIL]"
REDACTED_USER_PLACEHOLDER = "[REDACTED_USER]"

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_HOME_PATH_RE = re.compile(r"/home/(?!\[REDACTED_USER\])[A-Za-z0-9._-]+(?=/|$|[\s'\"`.,;:)\]>])")
_DATA_IMAGE_URI_PREFIX = "data:image/"


@dataclass(frozen=True, slots=True)
class OutboundSanitizationResult:
    """Result of mandatory secret DLP and optional PII scrubbing on outbound messages."""

    messages: list[dict[str, Any]]
    secrets_redacted: bool
    pii_redacted: bool


def redact_pii_text(text: str) -> tuple[str, bool]:
    """Deterministically redact personal emails and /home/<user>/... paths in text."""
    if not text:
        return text, False
    cleaned, email_hits = _EMAIL_RE.subn(REDACTED_EMAIL_PLACEHOLDER, text)
    cleaned, path_hits = _HOME_PATH_RE.subn(f"/home/{REDACTED_USER_PLACEHOLDER}", cleaned)
    return cleaned, bool(email_hits or path_hits)


def _sanitize_text(
    text: str,
    *,
    redact_pii: bool,
    extra_secrets: Sequence[str],
    counters: dict[str, bool],
) -> str:
    if not text:
        return text
    if text.startswith(_DATA_IMAGE_URI_PREFIX):
        return text
    had_secret = contains_secret(text, extra_secrets=extra_secrets) is not None
    scrubbed = redact_secrets(text, extra_secrets=extra_secrets)
    if had_secret or scrubbed != text:
        counters["secrets_redacted"] = True
    if redact_pii:
        scrubbed, pii_hit = redact_pii_text(scrubbed)
        if pii_hit:
            counters["pii_redacted"] = True
    return scrubbed


def _sanitize_value(
    value: Any,
    *,
    redact_pii: bool,
    extra_secrets: Sequence[str],
    counters: dict[str, bool],
) -> Any:
    if isinstance(value, str):
        return _sanitize_text(
            value,
            redact_pii=redact_pii,
            extra_secrets=extra_secrets,
            counters=counters,
        )
    if isinstance(value, Mapping):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if (
                key_str == "url"
                and isinstance(item, str)
                and item.startswith(_DATA_IMAGE_URI_PREFIX)
            ):
                sanitized[key_str] = item
                continue
            sanitized[key_str] = _sanitize_value(
                item,
                redact_pii=redact_pii,
                extra_secrets=extra_secrets,
                counters=counters,
            )
        return sanitized
    if isinstance(value, list):
        return [
            _sanitize_value(
                item,
                redact_pii=redact_pii,
                extra_secrets=extra_secrets,
                counters=counters,
            )
            for item in value
        ]
    if isinstance(value, tuple):
        return [
            _sanitize_value(
                item,
                redact_pii=redact_pii,
                extra_secrets=extra_secrets,
                counters=counters,
            )
            for item in value
        ]
    return value


def contains_outbound_secret(
    messages: Sequence[Mapping[str, Any]],
    *,
    extra_secrets: Sequence[str] = (),
) -> str | None:
    """Return a reason label if any outbound message text contains a secret, else None."""
    stack: list[Any] = list(messages)
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if item.startswith(_DATA_IMAGE_URI_PREFIX):
                continue
            reason = contains_secret(item, extra_secrets=extra_secrets)
            if reason is not None:
                return reason
        elif isinstance(item, Mapping):
            stack.extend(item.values())
        elif isinstance(item, (list, tuple)):
            stack.extend(item)
    return None


def sanitize_outbound_messages(
    messages: Sequence[Mapping[str, Any]],
    *,
    redact_pii: bool = False,
    extra_secrets: Sequence[str] = (),
) -> OutboundSanitizationResult:
    """Apply mandatory exact-secret DLP and optional PII redaction to outbound messages."""
    counters = {"secrets_redacted": False, "pii_redacted": False}
    sanitized_messages: list[dict[str, Any]] = []
    for msg in messages:
        cleaned = _sanitize_value(
            dict(msg),
            redact_pii=redact_pii,
            extra_secrets=extra_secrets,
            counters=counters,
        )
        sanitized_messages.append(cleaned)
    return OutboundSanitizationResult(
        messages=sanitized_messages,
        secrets_redacted=counters["secrets_redacted"],
        pii_redacted=counters["pii_redacted"],
    )
