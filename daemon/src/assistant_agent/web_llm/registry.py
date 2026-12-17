"""Secure 0600 JSON vault and live per-site health tracking for Web-LLM."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

WebLlmSiteId = Literal["gemini", "chatgpt"]
WebLlmSiteStatus = Literal["healthy", "needs_human_login", "cooling_down", "disabled"]

WEB_LLM_SITES: tuple[WebLlmSiteId, ...] = ("gemini", "chatgpt")

DEFAULT_WEB_LLM_PROVIDERS: dict[str, dict[str, Any]] = {
    "gemini": {
        "enabled": True,
        "url": "https://gemini.google.com/app",
        "label": "Google Gemini",
    },
    "chatgpt": {
        "enabled": True,
        "url": "https://chatgpt.com",
        "label": "ChatGPT",
    },
}


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _atomic_write_0600(path: Path, payload: Mapping[str, Any]) -> None:
    """Atomically write JSON to path with strict 0600 file and 0700 parent permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    raw = json.dumps(payload, indent=2, sort_keys=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


@dataclass(frozen=True, slots=True)
class WebLlmProviderConfig:
    """Persisted configuration for a single Web-LLM web application."""

    id: WebLlmSiteId
    enabled: bool = True
    url: str = ""
    label: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize provider config for JSON persistence and status responses."""
        return {
            "enabled": bool(self.enabled),
            "url": self.url,
            "label": self.label,
        }


@dataclass(frozen=True, slots=True)
class WebLlmConfig:
    """Full persisted Web-LLM configuration & Chrome init state."""

    enabled: bool = False
    default_provider: WebLlmSiteId = "gemini"
    providers: dict[WebLlmSiteId, WebLlmProviderConfig] = field(default_factory=dict)
    idle_close_seconds: int = 300
    max_concurrent_tabs: int = 4
    redact_pii: bool = True
    chrome_initialized: bool = False
    downloaded_by_daemon: bool = False
    needs_chrome_init: bool = False

    def to_storage_dict(self) -> dict[str, Any]:
        """Serialize configuration to the 0600 JSON vault format."""
        return {
            "enabled": bool(self.enabled),
            "default_provider": self.default_provider,
            "providers": {
                site: self.providers[site].to_dict()
                for site in WEB_LLM_SITES
                if site in self.providers
            },
            "idle_close_seconds": int(self.idle_close_seconds),
            "max_concurrent_tabs": int(self.max_concurrent_tabs),
            "redact_pii": bool(self.redact_pii),
            "chrome_initialized": bool(self.chrome_initialized),
            "downloaded_by_daemon": bool(self.downloaded_by_daemon),
            "needs_chrome_init": bool(self.needs_chrome_init),
        }


@dataclass(slots=True)
class WebLlmSiteHealth:
    """Live runtime health state for one Web-LLM provider tab target."""

    status: Literal["healthy", "needs_human_login", "cooling_down"] = "healthy"
    cooldown_until: float | None = None
    last_error: str | None = None
    last_error_at: str | None = None

    def refresh(self, now: float) -> Literal["healthy", "needs_human_login", "cooling_down"]:
        """Auto-recover transient cooling_down states once cooldown expires."""
        if (
            self.status == "cooling_down"
            and self.cooldown_until is not None
            and now >= self.cooldown_until
        ):
            self.status = "healthy"
            self.cooldown_until = None
        return self.status

    def retry_after_seconds(self, now: float) -> int | None:
        """Return remaining seconds until cooldown expires, if applicable."""
        self.refresh(now)
        if self.status not in {"cooling_down", "needs_human_login"} or self.cooldown_until is None:
            return None
        rem = self.cooldown_until - now
        if rem <= 0:
            return None
        return max(1, int(rem + 0.999))


def _default_providers() -> dict[WebLlmSiteId, WebLlmProviderConfig]:
    return {
        "gemini": WebLlmProviderConfig(
            id="gemini",
            enabled=True,
            url=str(DEFAULT_WEB_LLM_PROVIDERS["gemini"]["url"]),
            label=str(DEFAULT_WEB_LLM_PROVIDERS["gemini"]["label"]),
        ),
        "chatgpt": WebLlmProviderConfig(
            id="chatgpt",
            enabled=True,
            url=str(DEFAULT_WEB_LLM_PROVIDERS["chatgpt"]["url"]),
            label=str(DEFAULT_WEB_LLM_PROVIDERS["chatgpt"]["label"]),
        ),
    }


def _default_config() -> WebLlmConfig:
    return WebLlmConfig(
        enabled=False,
        default_provider="gemini",
        providers=_default_providers(),
        idle_close_seconds=300,
        max_concurrent_tabs=4,
        redact_pii=True,
        chrome_initialized=False,
        downloaded_by_daemon=False,
        needs_chrome_init=False,
    )


class WebLlmRegistry:
    """Thread-safe 0600 JSON registry and live site health store for Web-LLM."""

    def __init__(
        self,
        vault_path: Path | str,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.path = Path(vault_path).resolve(strict=False)
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._health: dict[WebLlmSiteId, WebLlmSiteHealth] = {
            "gemini": WebLlmSiteHealth(),
            "chatgpt": WebLlmSiteHealth(),
        }
        self._config = self._load_or_init_locked()

    def _parse_config(self, raw: Mapping[str, Any]) -> WebLlmConfig:
        defaults = _default_providers()
        raw_providers = raw.get("providers")
        providers: dict[WebLlmSiteId, WebLlmProviderConfig] = {}
        for site in WEB_LLM_SITES:
            base = defaults[site]
            entry = raw_providers.get(site) if isinstance(raw_providers, Mapping) else None
            if isinstance(entry, Mapping):
                url_val = str(entry.get("url") or base.url).strip() or base.url
                label_val = str(entry.get("label") or base.label).strip() or base.label
                enabled_val = bool(entry.get("enabled", base.enabled))
                providers[site] = WebLlmProviderConfig(
                    id=site,
                    enabled=enabled_val,
                    url=url_val,
                    label=label_val,
                )
            else:
                providers[site] = base

        raw_default = str(raw.get("default_provider") or "gemini").strip().lower()
        default_provider: WebLlmSiteId = "chatgpt" if raw_default == "chatgpt" else "gemini"

        raw_idle = raw.get("idle_close_seconds", 300)
        idle_close_seconds = (
            max(15, min(3600, int(raw_idle)))
            if isinstance(raw_idle, int) and not isinstance(raw_idle, bool)
            else 300
        )

        raw_tabs = raw.get("max_concurrent_tabs", 4)
        max_concurrent_tabs = (
            max(1, min(8, int(raw_tabs)))
            if isinstance(raw_tabs, int) and not isinstance(raw_tabs, bool)
            else 4
        )

        return WebLlmConfig(
            enabled=bool(raw.get("enabled", False)),
            default_provider=default_provider,
            providers=providers,
            idle_close_seconds=idle_close_seconds,
            max_concurrent_tabs=max_concurrent_tabs,
            redact_pii=bool(raw.get("redact_pii", True)),
            chrome_initialized=bool(raw.get("chrome_initialized", False)),
            downloaded_by_daemon=bool(raw.get("downloaded_by_daemon", False)),
            needs_chrome_init=bool(raw.get("needs_chrome_init", False)),
        )

    def _load_or_init_locked(self) -> WebLlmConfig:
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, Mapping):
                    cfg = self._parse_config(raw)
                    if (os.stat(self.path).st_mode & 0o777) != 0o600:
                        os.chmod(self.path, 0o600)
                    return cfg
            except (OSError, ValueError):
                pass
        cfg = _default_config()
        _atomic_write_0600(self.path, cfg.to_storage_dict())
        return cfg

    def _save_locked(self, cfg: WebLlmConfig) -> WebLlmConfig:
        _atomic_write_0600(self.path, cfg.to_storage_dict())
        self._config = cfg
        return cfg

    def get_config(self) -> WebLlmConfig:
        """Return a snapshot of the current persisted Web-LLM configuration."""
        with self._lock:
            return replace(
                self._config,
                providers=dict(self._config.providers),
            )

    def update_settings(
        self,
        *,
        enabled: bool | None = None,
        default_provider: WebLlmSiteId | None = None,
        providers: Mapping[str, Mapping[str, Any]] | None = None,
        idle_close_seconds: int | None = None,
        max_concurrent_tabs: int | None = None,
        redact_pii: bool | None = None,
    ) -> WebLlmConfig:
        """Update user-editable Web-LLM settings atomically."""
        with self._lock:
            cur = self._config
            new_providers = dict(cur.providers)
            if providers is not None:
                for raw_site, patch in providers.items():
                    site_key = raw_site.strip().lower()
                    if site_key not in WEB_LLM_SITES:
                        raise ValueError(f"Unknown Web-LLM provider: {raw_site!r}")
                    site_id: WebLlmSiteId = "chatgpt" if site_key == "chatgpt" else "gemini"
                    existing_p = new_providers[site_id]
                    if "enabled" in patch and patch["enabled"] is not None:
                        new_providers[site_id] = replace(existing_p, enabled=bool(patch["enabled"]))

            new_default = cur.default_provider
            if default_provider is not None:
                clean_def = default_provider.strip().lower()
                if clean_def not in WEB_LLM_SITES:
                    raise ValueError(f"Invalid default_provider: {default_provider!r}")
                new_default = "chatgpt" if clean_def == "chatgpt" else "gemini"

            new_idle = cur.idle_close_seconds
            if idle_close_seconds is not None:
                if idle_close_seconds < 15 or idle_close_seconds > 3600:
                    raise ValueError("idle_close_seconds must be between 15 and 3600")
                new_idle = int(idle_close_seconds)

            new_tabs = cur.max_concurrent_tabs
            if max_concurrent_tabs is not None:
                if max_concurrent_tabs < 1 or max_concurrent_tabs > 8:
                    raise ValueError("max_concurrent_tabs must be between 1 and 8")
                new_tabs = int(max_concurrent_tabs)

            updated = replace(
                cur,
                enabled=cur.enabled if enabled is None else bool(enabled),
                default_provider=new_default,
                providers=new_providers,
                idle_close_seconds=new_idle,
                max_concurrent_tabs=new_tabs,
                redact_pii=cur.redact_pii if redact_pii is None else bool(redact_pii),
            )
            return self._save_locked(updated)

    def set_downloaded_by_daemon(
        self,
        downloaded: bool,
        *,
        needs_chrome_init: bool | None = None,
    ) -> WebLlmConfig:
        """Persist daemon-managed Chrome installation flags atomically."""
        with self._lock:
            cur = self._config
            updated = replace(
                cur,
                downloaded_by_daemon=bool(downloaded),
                needs_chrome_init=(
                    cur.needs_chrome_init if needs_chrome_init is None else bool(needs_chrome_init)
                ),
            )
            return self._save_locked(updated)

    def mark_open_init(self) -> WebLlmConfig:
        """Mark that Chrome first-run initialization is active."""
        with self._lock:
            updated = replace(self._config, needs_chrome_init=True)
            return self._save_locked(updated)

    def mark_complete_init(self) -> WebLlmConfig:
        """Mark Chrome first-run initialization as complete atomically."""
        with self._lock:
            updated = replace(
                self._config,
                chrome_initialized=True,
                needs_chrome_init=False,
            )
            return self._save_locked(updated)

    def reset_chrome_init(self) -> WebLlmConfig:
        """Reset Chrome initialization state after full profile data reset."""
        with self._lock:
            updated = replace(
                self._config,
                chrome_initialized=False,
                needs_chrome_init=False,
            )
            for site in WEB_LLM_SITES:
                self._health[site] = WebLlmSiteHealth()
            return self._save_locked(updated)

    def get_effective_site_status(self, site: WebLlmSiteId) -> dict[str, Any]:
        """Return serialized live status and config fields for one Web-LLM provider."""
        with self._lock:
            cfg = self._config
            p_cfg = cfg.providers[site]
            now = self._clock()
            health = self._health[site]
            raw_status = health.refresh(now)
            effective_status: WebLlmSiteStatus = "disabled" if not p_cfg.enabled else raw_status
            return {
                "id": site,
                "label": p_cfg.label,
                "url": p_cfg.url,
                "enabled": p_cfg.enabled,
                "status": effective_status,
                "last_error": health.last_error,
                "last_error_at": health.last_error_at,
                "retry_after_seconds": (
                    None if effective_status == "disabled" else health.retry_after_seconds(now)
                ),
            }

    def is_site_healthy(self, site: WebLlmSiteId) -> bool:
        """Return True if provider is enabled and currently healthy."""
        with self._lock:
            p_cfg = self._config.providers[site]
            if not p_cfg.enabled:
                return False
            return self._health[site].refresh(self._clock()) == "healthy"

    def any_site_needs_human_login(self) -> bool:
        """Return True if any enabled provider is waiting on human CAPTCHA/login handoff."""
        with self._lock:
            now = self._clock()
            return any(
                self._config.providers[site].enabled
                and self._health[site].refresh(now) == "needs_human_login"
                for site in WEB_LLM_SITES
            )

    def mark_site_healthy(self, site: WebLlmSiteId) -> None:
        """Clear any cooldown or handoff error for a provider."""
        with self._lock:
            self._health[site] = WebLlmSiteHealth(status="healthy")

    def mark_site_cooling_down(
        self,
        site: WebLlmSiteId,
        *,
        error: str,
        cooldown_seconds: float = 60.0,
    ) -> None:
        """Place a provider into transient cooldown after a non-auth failure."""
        with self._lock:
            now = self._clock()
            self._health[site] = WebLlmSiteHealth(
                status="cooling_down",
                cooldown_until=now + max(1.0, float(cooldown_seconds)),
                last_error=error,
                last_error_at=_utc_now_iso(),
            )

    def mark_site_needs_human_login(
        self,
        site: WebLlmSiteId,
        *,
        error: str,
        cooldown_seconds: float = 1800.0,
    ) -> None:
        """Mark a provider as needing user intervention (CAPTCHA or login wall)."""
        with self._lock:
            now = self._clock()
            self._health[site] = WebLlmSiteHealth(
                status="needs_human_login",
                cooldown_until=now + max(60.0, float(cooldown_seconds)),
                last_error=error,
                last_error_at=_utc_now_iso(),
            )

    def resume_site(self, site: str) -> dict[str, Any]:
        """Clear needs_human_login / cooling_down state for site and return status."""
        clean = site.strip().lower()
        if clean not in WEB_LLM_SITES:
            raise ValueError(f"Unknown Web-LLM provider: {site!r}")
        site_id: WebLlmSiteId = "chatgpt" if clean == "chatgpt" else "gemini"
        with self._lock:
            self._health[site_id] = WebLlmSiteHealth(status="healthy")
            return self.get_effective_site_status(site_id)
