"""Browser domain policy store, URL/domain evaluation, and action guardrail settings."""

from __future__ import annotations

import ipaddress
import json
import os
import tempfile
import threading
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator

DEFAULT_BROWSER_ALLOWLIST: tuple[str, ...] = (
    "localhost",
    "127.0.0.1",
    "chatgpt.com",
    "gemini.google.com",
)

PolicyDecision = Literal["blocked", "allowed", "needs_approval"]
ProfileMode = Literal["isolated", "attach"]

_SAFE_WEB_SCHEMES = frozenset({"http", "https"})
_DANGEROUS_SCHEMES = frozenset(
    {
        "file",
        "javascript",
        "chrome",
        "chrome-extension",
        "data",
        "vbscript",
        "blob",
        "view-source",
        "filesystem",
        "about",
    }
)


class BrowserPolicyError(RuntimeError):
    """Base error for browser navigation/action policy rejections."""


class BrowserDomainBlockedError(BrowserPolicyError):
    """Raised when navigation targets a blocklisted domain or disallowed URL scheme."""

    def __init__(self, url: str, domain: str, reason: str) -> None:
        self.url = url
        self.domain = domain
        self.reason = reason
        super().__init__(f"Browser navigation blocked ({domain or url}): {reason}")


class BrowserDomainApprovalRequiredError(BrowserPolicyError):
    """Raised when navigation targets a domain not yet allowlisted."""

    def __init__(self, url: str, domain: str, reason: str) -> None:
        self.url = url
        self.domain = domain
        self.reason = reason
        super().__init__(f"Browser navigation requires approval for {domain}: {reason}")


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def normalize_domain(value: str) -> str:
    """Normalize a domain, host:port, or URL into a lowercase canonical hostname."""
    raw = value.strip()
    if not raw:
        raise ValueError("Domain must not be empty")
    if any(ch.isspace() for ch in raw):
        raise ValueError(f"Domain must not contain whitespace: {value!r}")

    if "://" in raw:
        parsed = urlparse(raw)
        host = parsed.hostname
    else:
        stripped = raw.lstrip(".")
        if stripped.startswith("*."):
            stripped = stripped[2:]
        if (
            "/" in stripped
            or "?" in stripped
            or "#" in stripped
            or stripped.startswith("[")
            or ":" in stripped
        ):
            parsed = urlparse(f"http://{stripped}")
            host = parsed.hostname
        else:
            host = stripped

    if not host:
        raise ValueError(f"Could not extract hostname from {value!r}")
    normalized = host.strip().lower().rstrip(".")
    if not normalized or any(ch.isspace() for ch in normalized) or "/" in normalized:
        raise ValueError(f"Invalid domain: {value!r}")
    return normalized


def domain_matches(hostname: str, pattern: str) -> bool:
    """Return True if hostname equals pattern or is a subdomain of pattern."""
    host = normalize_domain(hostname)
    pat = normalize_domain(pattern)
    if _is_ip_literal(pat) or _is_ip_literal(host):
        return host == pat
    return host == pat or host.endswith(f".{pat}")


@dataclass(frozen=True, slots=True)
class UrlPolicyDecision:
    """Outcome of evaluating a target URL against browser policy."""

    decision: PolicyDecision
    domain: str
    url: str
    reason: str


class ActionGuardrails(BaseModel):
    """Confirmation guardrails for sensitive in-page actions."""

    model_config = ConfigDict(extra="forbid")

    confirm_uploads: bool = True
    confirm_downloads: bool = True
    confirm_auth_or_checkout_submits: bool = True


class BrowserPolicyConfig(BaseModel):
    """Persisted browser automation policy and runtime defaults."""

    model_config = ConfigDict(extra="forbid")

    allowlist: list[str] = Field(default_factory=lambda: list(DEFAULT_BROWSER_ALLOWLIST))
    blocklist: list[str] = Field(default_factory=list)
    headless: bool = False
    profile_mode: ProfileMode = "isolated"
    idle_close_seconds: int = Field(default=300, ge=0, le=86400)
    step_checkpoint: int = Field(default=25, ge=1, le=500)
    max_identical_failures: int = Field(default=4, ge=1, le=50)
    action_guardrails: ActionGuardrails = Field(default_factory=ActionGuardrails)

    @field_validator("allowlist", "blocklist")
    @classmethod
    def _normalize_domain_list(cls, values: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for item in values:
            norm = normalize_domain(item)
            if norm not in seen:
                seen.add(norm)
                out.append(norm)
        return out


class BrowserPolicyStore:
    """Atomic JSON-backed policy store for browser domains and execution guardrails."""

    def __init__(self, path: Path | str = Path("runtime/browser_policy.json")) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._config = self._load_or_init()

    def _atomic_write(self, config: BrowserPolicyConfig) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(config.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            dir=self.path.parent,
            prefix=f".{self.path.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self.path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    def _load_or_init(self) -> BrowserPolicyConfig:
        with self._lock:
            if not self.path.exists():
                default_cfg = BrowserPolicyConfig()
                self._atomic_write(default_cfg)
                return default_cfg
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return BrowserPolicyConfig.model_validate(raw)

    def reload(self) -> BrowserPolicyConfig:
        """Reload configuration from disk."""
        with self._lock:
            self._config = self._load_or_init()
            return self._config.model_copy(deep=True)

    def get(self) -> BrowserPolicyConfig:
        """Return a deep copy of the current browser policy configuration."""
        with self._lock:
            return self._config.model_copy(deep=True)

    def evaluate_url(
        self,
        url: str,
        *,
        run_allowed_domains: Collection[str] | None = None,
    ) -> UrlPolicyDecision:
        """Evaluate a URL against dangerous-scheme rules, blocklist, allowlist, and run scope."""
        raw_url = url.strip()
        if not raw_url:
            return UrlPolicyDecision(
                decision="blocked",
                domain="",
                url=raw_url,
                reason="URL must not be empty",
            )

        if raw_url.lower() == "about:blank":
            return UrlPolicyDecision(
                decision="allowed",
                domain="about:blank",
                url="about:blank",
                reason="explicit safe blank page",
            )

        parsed = urlparse(raw_url)
        scheme = parsed.scheme.lower()
        if scheme in _DANGEROUS_SCHEMES or scheme not in _SAFE_WEB_SCHEMES:
            return UrlPolicyDecision(
                decision="blocked",
                domain="",
                url=raw_url,
                reason=f"disallowed URL scheme: {scheme or 'none'}",
            )

        if not parsed.hostname:
            return UrlPolicyDecision(
                decision="blocked",
                domain="",
                url=raw_url,
                reason="URL is missing a valid hostname",
            )

        try:
            domain = normalize_domain(parsed.hostname)
        except ValueError as exc:
            return UrlPolicyDecision(
                decision="blocked",
                domain="",
                url=raw_url,
                reason=str(exc),
            )

        with self._lock:
            cfg = self._config

        # Blocklist takes strict precedence over allowlist and per-run Allow Once.
        for blocked in cfg.blocklist:
            if domain_matches(domain, blocked):
                return UrlPolicyDecision(
                    decision="blocked",
                    domain=domain,
                    url=raw_url,
                    reason=f"domain {domain!r} matches blocklist entry {blocked!r}",
                )

        for allowed in cfg.allowlist:
            if domain_matches(domain, allowed):
                return UrlPolicyDecision(
                    decision="allowed",
                    domain=domain,
                    url=raw_url,
                    reason=f"domain {domain!r} matches allowlist entry {allowed!r}",
                )

        if run_allowed_domains:
            for temp_allowed in run_allowed_domains:
                try:
                    norm_temp = normalize_domain(temp_allowed)
                except ValueError:
                    continue
                if domain_matches(domain, norm_temp):
                    return UrlPolicyDecision(
                        decision="allowed",
                        domain=domain,
                        url=raw_url,
                        reason=f"domain {domain!r} allowed for current run ({norm_temp!r})",
                    )

        return UrlPolicyDecision(
            decision="needs_approval",
            domain=domain,
            url=raw_url,
            reason=f"domain {domain!r} is not in allowlist",
        )

    def add_allowlist(self, domain: str) -> BrowserPolicyConfig:
        """Add domain to allowlist and remove it from blocklist if present."""
        norm = normalize_domain(domain)
        with self._lock:
            cfg = self._load_or_init()
            allowlist = [d for d in cfg.allowlist if d != norm] + [norm]
            blocklist = [d for d in cfg.blocklist if d != norm]
            updated = cfg.model_copy(update={"allowlist": allowlist, "blocklist": blocklist})
            self._atomic_write(updated)
            self._config = updated
            return updated.model_copy(deep=True)

    def remove_allowlist(self, domain: str) -> BrowserPolicyConfig:
        """Remove domain from allowlist."""
        norm = normalize_domain(domain)
        with self._lock:
            cfg = self._load_or_init()
            updated = cfg.model_copy(update={"allowlist": [d for d in cfg.allowlist if d != norm]})
            self._atomic_write(updated)
            self._config = updated
            return updated.model_copy(deep=True)

    def add_blocklist(self, domain: str) -> BrowserPolicyConfig:
        """Add domain to blocklist and remove it from allowlist if present."""
        norm = normalize_domain(domain)
        with self._lock:
            cfg = self._load_or_init()
            blocklist = [d for d in cfg.blocklist if d != norm] + [norm]
            allowlist = [d for d in cfg.allowlist if d != norm]
            updated = cfg.model_copy(update={"allowlist": allowlist, "blocklist": blocklist})
            self._atomic_write(updated)
            self._config = updated
            return updated.model_copy(deep=True)

    def remove_blocklist(self, domain: str) -> BrowserPolicyConfig:
        """Remove domain from blocklist."""
        norm = normalize_domain(domain)
        with self._lock:
            cfg = self._load_or_init()
            updated = cfg.model_copy(update={"blocklist": [d for d in cfg.blocklist if d != norm]})
            self._atomic_write(updated)
            self._config = updated
            return updated.model_copy(deep=True)

    def update_settings(
        self,
        *,
        headless: bool | None = None,
        profile_mode: ProfileMode | None = None,
        idle_close_seconds: int | None = None,
        step_checkpoint: int | None = None,
        max_identical_failures: int | None = None,
        action_guardrails: ActionGuardrails | Mapping[str, Any] | None = None,
    ) -> BrowserPolicyConfig:
        """Update non-domain browser runtime settings atomically."""
        with self._lock:
            cfg = self._load_or_init()
            updates: dict[str, Any] = {}
            if headless is not None:
                updates["headless"] = headless
            if profile_mode is not None:
                updates["profile_mode"] = profile_mode
            if idle_close_seconds is not None:
                updates["idle_close_seconds"] = idle_close_seconds
            if step_checkpoint is not None:
                updates["step_checkpoint"] = step_checkpoint
            if max_identical_failures is not None:
                updates["max_identical_failures"] = max_identical_failures
            if action_guardrails is not None:
                if isinstance(action_guardrails, ActionGuardrails):
                    updates["action_guardrails"] = action_guardrails
                else:
                    merged = cfg.action_guardrails.model_dump()
                    merged.update(dict(action_guardrails))
                    updates["action_guardrails"] = ActionGuardrails.model_validate(merged)

            updated = BrowserPolicyConfig.model_validate(
                {**cfg.model_dump(mode="python"), **updates}
            )
            self._atomic_write(updated)
            self._config = updated
            return updated.model_copy(deep=True)
