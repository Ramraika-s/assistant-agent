"""Loopback-only configuration for the assistant-agent KDE Tray service."""

from __future__ import annotations

import ipaddress
from pathlib import Path
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _is_loopback_hostname(hostname: str) -> bool:
    normalized = hostname.strip().lower()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def default_token_path() -> Path:
    """Return the default <repo_root>/runtime/daemon.token path."""
    return Path(__file__).resolve().parents[4] / "runtime" / "daemon.token"


class TrayConfig(BaseModel):
    """Configuration enforcing strict localhost-only daemon polling."""

    model_config = ConfigDict(extra="forbid")

    daemon_base_url: str = "http://127.0.0.1:8787"
    token_path: Path = Field(default_factory=default_token_path)
    poll_interval_seconds: float = Field(default=2.5, ge=0.5, le=30.0)
    health_timeout_seconds: float = Field(default=5.0, gt=0.0, le=30.0)
    resolve_timeout_seconds: float = Field(default=120.0, gt=0.0, le=300.0)

    @field_validator("daemon_base_url")
    @classmethod
    def _validate_daemon_base_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        parsed = urlparse(cleaned)
        if parsed.scheme not in {"http", "https"}:
            raise ValueError(f"daemon_base_url must use http or https scheme (got {value!r})")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("daemon_base_url must not contain embedded credentials")
        if not parsed.hostname or not _is_loopback_hostname(parsed.hostname):
            raise ValueError(
                f"daemon_base_url must target a loopback address (got {value!r}); "
                "non-loopback or external URLs are forbidden"
            )
        return cleaned
