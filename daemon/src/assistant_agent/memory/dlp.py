"""DLP secret detection and redaction for persisted local AI memories."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

REDACTED_PLACEHOLDER = "[REDACTED_SECRET]"
MIN_RUNTIME_SECRET_LENGTH = 12

_RUNTIME_SECRETS_LOCK = threading.RLock()
_RUNTIME_SECRETS: set[str] = set()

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


def register_runtime_secret(value: str) -> None:
    """Register a literal runtime secret value for exact-match DLP scrubbing."""
    if not isinstance(value, str):
        return
    cleaned = value.strip()
    if len(cleaned) < MIN_RUNTIME_SECRET_LENGTH:
        return
    with _RUNTIME_SECRETS_LOCK:
        _RUNTIME_SECRETS.add(cleaned)


def unregister_runtime_secret(value: str) -> None:
    """Remove a literal runtime secret value from the exact-match DLP registry."""
    if not isinstance(value, str):
        return
    cleaned = value.strip()
    with _RUNTIME_SECRETS_LOCK:
        _RUNTIME_SECRETS.discard(value)
        if cleaned:
            _RUNTIME_SECRETS.discard(cleaned)


def clear_runtime_secrets() -> None:
    """Clear all registered runtime secrets (intended for unit tests)."""
    with _RUNTIME_SECRETS_LOCK:
        _RUNTIME_SECRETS.clear()


def _snapshot_runtime_secrets() -> list[str]:
    with _RUNTIME_SECRETS_LOCK:
        return sorted(_RUNTIME_SECRETS, key=len, reverse=True)


def contains_runtime_secret(text: str) -> bool:
    """Return True if text contains any literal secret registered in the runtime registry."""
    if not text:
        return False
    return any(secret in text for secret in _snapshot_runtime_secrets())


def _extract_secrets_from_mapping(
    payload: Mapping[str, Any], *, keys: tuple[str, ...]
) -> list[str]:
    found: list[str] = []
    for key in keys:
        val = payload.get(key)
        if isinstance(val, str) and len(val.strip()) >= MIN_RUNTIME_SECRET_LENGTH:
            found.append(val.strip())
    return found


def sync_credentials_dir_secrets(
    credentials_dir: Path | str,
    *,
    token_path: Path | str | None = None,
) -> int:
    """Load existing runtime credentials and daemon token into the exact-secret DLP registry."""
    count = 0
    if token_path is not None:
        tpath = Path(token_path)
        if tpath.is_file():
            try:
                tok = tpath.read_text(encoding="utf-8").strip()
                if len(tok) >= MIN_RUNTIME_SECRET_LENGTH:
                    register_runtime_secret(tok)
                    count += 1
            except OSError:
                pass

    creds_dir = Path(credentials_dir)
    if not creds_dir.is_dir():
        return count

    client_secret_file = creds_dir / "google_client_secret.json"
    if client_secret_file.is_file():
        try:
            raw = json.loads(client_secret_file.read_text(encoding="utf-8"))
            if isinstance(raw, Mapping):
                for section_key in ("installed", "web"):
                    sec = raw.get(section_key)
                    if isinstance(sec, Mapping):
                        for val in _extract_secrets_from_mapping(sec, keys=("client_secret",)):
                            register_runtime_secret(val)
                            count += 1
                for val in _extract_secrets_from_mapping(raw, keys=("client_secret",)):
                    register_runtime_secret(val)
                    count += 1
        except (OSError, ValueError):
            pass

    for token_file in sorted(creds_dir.glob("google_token*.json")):
        if not token_file.is_file():
            continue
        try:
            raw = json.loads(token_file.read_text(encoding="utf-8"))
            if isinstance(raw, Mapping):
                for val in _extract_secrets_from_mapping(
                    raw,
                    keys=("access_token", "refresh_token", "client_secret", "id_token"),
                ):
                    register_runtime_secret(val)
                    count += 1
        except (OSError, ValueError):
            pass

    for gh_file in sorted(creds_dir.glob("github_token*")):
        if not gh_file.is_file():
            continue
        try:
            text = gh_file.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if not text:
            continue
        if text.startswith("{"):
            try:
                raw = json.loads(text)
                if isinstance(raw, Mapping):
                    for val in _extract_secrets_from_mapping(
                        raw, keys=("token", "access_token", "refresh_token")
                    ):
                        register_runtime_secret(val)
                        count += 1
            except ValueError:
                pass
        elif len(text) >= MIN_RUNTIME_SECRET_LENGTH:
            register_runtime_secret(text)
            count += 1

    return count


def _clean_extra_secrets(extra_secrets: Sequence[str]) -> list[str]:
    unique = {s.strip() for s in extra_secrets if isinstance(s, str) and len(s.strip()) >= 8}
    with _RUNTIME_SECRETS_LOCK:
        unique.update(_RUNTIME_SECRETS)
    return sorted(unique, key=len, reverse=True)


def contains_secret(text: str, extra_secrets: Sequence[str] = ()) -> str | None:
    """Return a short reason string if text contains a secret or token, else None."""
    if not text:
        return None
    if contains_runtime_secret(text):
        return "registered runtime secret"
    for secret in _clean_extra_secrets(extra_secrets):
        if secret in text:
            return "daemon bearer token"
    for pattern, label in _SECRET_PATTERNS:
        if pattern.search(text):
            return label
    return None


def redact_secrets(text: str, extra_secrets: Sequence[str] = ()) -> str:
    """Replace matched secrets, runtime secrets, and extra secret tokens with [REDACTED_SECRET]."""
    if not text:
        return text
    cleaned = text
    for secret in _clean_extra_secrets(extra_secrets):
        if secret in cleaned:
            cleaned = cleaned.replace(secret, REDACTED_PLACEHOLDER)
    for pattern, _ in _SECRET_PATTERNS:
        cleaned = pattern.sub(REDACTED_PLACEHOLDER, cleaned)
    return cleaned
