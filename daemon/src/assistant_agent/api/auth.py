"""Loopback bearer-token auth, Host/Origin guards, and security headers."""

from __future__ import annotations

import hmac
import html
import os
import re
import secrets
from pathlib import Path

SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}

_HEAD_CLOSE_RE = re.compile(r"</head>", re.IGNORECASE)
_BODY_OPEN_RE = re.compile(r"<body\b", re.IGNORECASE)


def load_or_create_token(token_path: Path) -> str:
    """Load an existing loopback token or create a 0600 32-byte URL-safe token."""
    token_path.parent.mkdir(parents=True, exist_ok=True)
    if token_path.is_file():
        existing = token_path.read_text(encoding="utf-8").strip()
        if existing:
            os.chmod(token_path, 0o600)
            return existing

    token = secrets.token_urlsafe(32)
    fd = os.open(token_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(f"{token}\n")
    except Exception:
        raise
    os.chmod(token_path, 0o600)
    return token


def extract_bearer_token(authorization: str | None) -> str | None:
    """Extract the token from an HTTP Authorization: Bearer <token> header."""
    if not authorization:
        return None
    parts = authorization.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def verify_token(candidate: str | None, expected: str) -> bool:
    """Constant-time comparison for bearer tokens."""
    if not candidate or not expected:
        return False
    return hmac.compare_digest(candidate, expected)


def allowed_hosts(daemon_port: int) -> frozenset[str]:
    """Return permitted Host header values for loopback-only access."""
    return frozenset(
        {
            f"127.0.0.1:{daemon_port}",
            f"localhost:{daemon_port}",
            f"[::1]:{daemon_port}",
            "testserver",
        }
    )


def is_allowed_host(host: str | None, daemon_port: int) -> bool:
    """Return True if the Host header matches a permitted loopback host."""
    if not host:
        return False
    return host.strip().lower() in allowed_hosts(daemon_port)


def allowed_origins(daemon_port: int = 8787) -> frozenset[str]:
    """Return permitted Origin header values for loopback-only access."""
    return frozenset(
        {
            f"http://127.0.0.1:{daemon_port}",
            f"http://localhost:{daemon_port}",
            "http://127.0.0.1:8787",
            "http://localhost:8787",
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        }
    )


def is_allowed_origin(origin: str | None, daemon_port: int = 8787) -> bool:
    """Return True when Origin is absent or matches a permitted loopback origin."""
    if origin is None:
        return True
    return origin.strip().lower() in allowed_origins(daemon_port)


def inject_token_meta(html_text: str, token: str) -> str:
    """Inject <meta name=\"assistant-token\" content=\"...\" /> into the SPA HTML."""
    escaped = html.escape(token, quote=True)
    meta_tag = f'<meta name="assistant-token" content="{escaped}" />'
    if _HEAD_CLOSE_RE.search(html_text):
        return _HEAD_CLOSE_RE.sub(f"    {meta_tag}\n  </head>", html_text, count=1)
    if _BODY_OPEN_RE.search(html_text):
        return _BODY_OPEN_RE.sub(f"<head>{meta_tag}</head><body", html_text, count=1)
    return f"{meta_tag}\n{html_text}"
