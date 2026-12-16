"""DLP secret detection and redaction for persisted local AI memories."""

from __future__ import annotations

import re
from collections.abc import Sequence

REDACTED_PLACEHOLDER = "[REDACTED_SECRET]"

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?"
            r"(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)",
            re.IGNORECASE,
        ),
        "private key block",
    ),
    (
        re.compile(r"\b(?:sk-(?:ant-|proj-)?[A-Za-z0-9_-]{8,})\b"),
        "OpenAI/Anthropic API key",
    ),
    (
        re.compile(
            r"\b(?:gh[pousr]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|glpat-[A-Za-z0-9_-]{10,})\b"
        ),
        "GitHub/GitLab access token",
    ),
    (
        re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
        "Google API key",
    ),
    (
        re.compile(r"\bya29\.[A-Za-z0-9._-]+"),
        "Google OAuth access token",
    ),
    (
        re.compile(r"\b1//[A-Za-z0-9._-]{16,}"),
        "Google OAuth refresh token",
    ),
    (
        re.compile(r"\bGOCSPX-[A-Za-z0-9_-]{8,}"),
        "Google OAuth client secret",
    ),
    (
        re.compile(
            r'"(?:access_token|refresh_token|client_secret|id_token)"\s*:\s*"[^"]+"',
            re.IGNORECASE,
        ),
        "OAuth JSON credential field",
    ),
    (
        re.compile(r"(?:[^\s'\"]*[/\\])?runtime[/\\]credentials(?:[/\\][^\s'\"]*)?"),
        "runtime credentials path",
    ),
    (
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        "AWS access key ID",
    ),
    (
        re.compile(r"authorization\s*:\s*bearer\s+\S+", re.IGNORECASE),
        "Authorization Bearer header",
    ),
    (
        re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE),
        "Bearer token",
    ),
    (
        re.compile(
            r"\b(?:password|passwd|pwd|token|secret|api[_-]?key|access[_-]?key|private[_-]?key)"
            r"\s*[:=]\s*['\"]?\S+['\"]?",
            re.IGNORECASE,
        ),
        "credential assignment",
    ),
)


def _clean_extra_secrets(extra_secrets: Sequence[str]) -> list[str]:
    unique = {s.strip() for s in extra_secrets if isinstance(s, str) and len(s.strip()) >= 8}
    return sorted(unique, key=len, reverse=True)


def contains_secret(text: str, extra_secrets: Sequence[str] = ()) -> str | None:
    """Return a short reason string if text contains a secret or token, else None."""
    if not text:
        return None
    for secret in _clean_extra_secrets(extra_secrets):
        if secret in text:
            return "daemon bearer token"
    for pattern, label in _SECRET_PATTERNS:
        if pattern.search(text):
            return label
    return None


def redact_secrets(text: str, extra_secrets: Sequence[str] = ()) -> str:
    """Replace matched secrets and extra secret tokens with [REDACTED_SECRET]."""
    if not text:
        return text
    cleaned = text
    for secret in _clean_extra_secrets(extra_secrets):
        if secret in cleaned:
            cleaned = cleaned.replace(secret, REDACTED_PLACEHOLDER)
    for pattern, _ in _SECRET_PATTERNS:
        cleaned = pattern.sub(REDACTED_PLACEHOLDER, cleaned)
    return cleaned
