"""Secure 0600 JSON vault, presets, and CRUD for cloud LLM providers and models."""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from assistant_agent.memory.dlp import (
    MIN_RUNTIME_SECRET_LENGTH,
    register_runtime_secret,
    unregister_runtime_secret,
)

CloudAdapterKind = Literal["openai_compatible", "anthropic"]
CloudPoolKind = Literal["free", "paid"]
CloudPresetId = Literal[
    "nvidia_nim",
    "openrouter",
    "gemini",
    "openai",
    "groq",
    "deepseek",
    "anthropic",
    "custom",
]

DEFAULT_ANTHROPIC_VERSION = "2026-10-21"
DEFAULT_DAILY_USD_CAP = 2.00
DEFAULT_DAILY_TOKEN_CAP = 200_000

_PROVIDER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_MODEL_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,95}$")
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9-]+$")


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _slugify_token(raw: str, *, allow_dots: bool = False) -> str:
    cleaned = raw.strip().lower()
    pattern = r"[^a-z0-9._-]+" if allow_dots else r"[^a-z0-9_-]+"
    slug = re.sub(pattern, "-", cleaned).strip("-._")
    if not slug:
        return ""
    if not slug[0].isalnum():
        slug = f"m{slug}"
    return slug[:64]


def mask_api_key(api_key: str) -> str:
    """Return a non-reversible masked preview of an API key (never raw)."""
    cleaned = (api_key or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 4:
        return "*" * len(cleaned)
    if len(cleaned) < 8:
        return f"{cleaned[:2]}...{cleaned[-2:]}"
    return f"{cleaned[:3]}...{cleaned[-4:]}"


class CloudRegistryError(Exception):
    """Base error for cloud provider & model registry operations."""


class CloudValidationError(CloudRegistryError, ValueError):
    """Raised when provider, model, or budget configuration fails validation."""


class CloudProviderAlreadyExistsError(CloudRegistryError):
    """Raised when creating a provider with an ID that already exists."""


class CloudProviderNotFoundError(CloudRegistryError, KeyError):
    """Raised when a requested cloud provider ID does not exist."""


class CloudModelNotFoundError(CloudRegistryError, KeyError):
    """Raised when a requested cloud model slug does not exist."""


@dataclass(frozen=True, slots=True)
class CloudProviderPreset:
    """Built-in cloud LLM provider preset metadata."""

    id: CloudPresetId
    name: str
    adapter: CloudAdapterKind
    base_url: str
    default_rpm_limit_enabled: bool
    default_rpm_limit: int
    default_pool: CloudPoolKind
    default_redact_pii: bool
    default_anthropic_version: str = DEFAULT_ANTHROPIC_VERSION
    optional_headers: tuple[str, ...] = ()
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize preset metadata for API responses."""
        return {
            "id": self.id,
            "name": self.name,
            "adapter": self.adapter,
            "base_url": self.base_url,
            "default_rpm_limit_enabled": self.default_rpm_limit_enabled,
            "default_rpm_limit": self.default_rpm_limit,
            "default_pool": self.default_pool,
            "default_redact_pii": self.default_redact_pii,
            "default_anthropic_version": self.default_anthropic_version,
            "optional_headers": list(self.optional_headers),
            "description": self.description,
        }


CLOUD_PROVIDER_PRESETS: dict[str, CloudProviderPreset] = {
    "nvidia_nim": CloudProviderPreset(
        id="nvidia_nim",
        name="NVIDIA NIM",
        adapter="openai_compatible",
        base_url="https://integrate.api.nvidia.com/v1",
        default_rpm_limit_enabled=True,
        default_rpm_limit=40,
        default_pool="free",
        default_redact_pii=True,
        description="NVIDIA NIM hosted open-weight models (default 40 RPM free tier).",
    ),
    "openrouter": CloudProviderPreset(
        id="openrouter",
        name="OpenRouter",
        adapter="openai_compatible",
        base_url="https://openrouter.ai/api/v1",
        default_rpm_limit_enabled=True,
        default_rpm_limit=20,
        default_pool="free",
        default_redact_pii=True,
        optional_headers=("HTTP-Referer", "X-OpenRouter-Title"),
        description="OpenRouter unified gateway with optional attribution headers.",
    ),
    "gemini": CloudProviderPreset(
        id="gemini",
        name="Google Gemini",
        adapter="openai_compatible",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        default_rpm_limit_enabled=True,
        default_rpm_limit=15,
        default_pool="free",
        default_redact_pii=True,
        description="Google Gemini OpenAI-compatible endpoint.",
    ),
    "openai": CloudProviderPreset(
        id="openai",
        name="OpenAI",
        adapter="openai_compatible",
        base_url="https://api.openai.com/v1",
        default_rpm_limit_enabled=False,
        default_rpm_limit=60,
        default_pool="paid",
        default_redact_pii=False,
        description="OpenAI Chat Completions API.",
    ),
    "groq": CloudProviderPreset(
        id="groq",
        name="Groq",
        adapter="openai_compatible",
        base_url="https://api.groq.com/openai/v1",
        default_rpm_limit_enabled=True,
        default_rpm_limit=30,
        default_pool="free",
        default_redact_pii=True,
        description="Groq fast inference OpenAI-compatible endpoint.",
    ),
    "deepseek": CloudProviderPreset(
        id="deepseek",
        name="DeepSeek",
        adapter="openai_compatible",
        base_url="https://api.deepseek.com/v1",
        default_rpm_limit_enabled=False,
        default_rpm_limit=60,
        default_pool="paid",
        default_redact_pii=False,
        description="DeepSeek Chat & Reasoner OpenAI-compatible API.",
    ),
    "anthropic": CloudProviderPreset(
        id="anthropic",
        name="Anthropic",
        adapter="anthropic",
        base_url="https://api.anthropic.com/v1/messages",
        default_rpm_limit_enabled=False,
        default_rpm_limit=50,
        default_pool="paid",
        default_redact_pii=False,
        default_anthropic_version=DEFAULT_ANTHROPIC_VERSION,
        description="Native Anthropic Messages API (2026-10-21 compliant).",
    ),
    "custom": CloudProviderPreset(
        id="custom",
        name="Custom OpenAI-Compatible",
        adapter="openai_compatible",
        base_url="",
        default_rpm_limit_enabled=True,
        default_rpm_limit=40,
        default_pool="free",
        default_redact_pii=True,
        description="Any custom OpenAI-compatible endpoint with user-supplied base URL.",
    ),
}


@dataclass(frozen=True, slots=True)
class CloudProviderRecord:
    """Validated cloud LLM provider entry stored in 0600 vault."""

    id: str
    name: str
    preset: CloudPresetId
    adapter: CloudAdapterKind
    base_url: str
    api_key: str
    enabled: bool = True
    rpm_limit_enabled: bool = True
    rpm_limit: int = 40
    rpd_limit_enabled: bool = False
    rpd_limit: int | None = None
    redact_pii: bool = True
    anthropic_version: str = DEFAULT_ANTHROPIC_VERSION
    extra_headers: dict[str, str] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""

    def to_storage_dict(self) -> dict[str, Any]:
        """Serialize full record (including api_key) for 0600 vault persistence."""
        return {
            "id": self.id,
            "name": self.name,
            "preset": self.preset,
            "adapter": self.adapter,
            "base_url": self.base_url,
            "api_key": self.api_key,
            "enabled": self.enabled,
            "rpm_limit_enabled": self.rpm_limit_enabled,
            "rpm_limit": self.rpm_limit,
            "rpd_limit_enabled": self.rpd_limit_enabled,
            "rpd_limit": self.rpd_limit,
            "redact_pii": self.redact_pii,
            "anthropic_version": self.anthropic_version,
            "extra_headers": dict(sorted(self.extra_headers.items())),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def to_safe_dict(self) -> dict[str, Any]:
        """Return safe API representation with api_key masked and never raw."""
        return {
            "id": self.id,
            "name": self.name,
            "preset": self.preset,
            "adapter": self.adapter,
            "base_url": self.base_url,
            "api_key_set": bool(self.api_key.strip()),
            "api_key_masked": mask_api_key(self.api_key),
            "enabled": self.enabled,
            "rpm_limit_enabled": self.rpm_limit_enabled,
            "rpm_limit": self.rpm_limit,
            "rpd_limit_enabled": self.rpd_limit_enabled,
            "rpd_limit": self.rpd_limit,
            "redact_pii": self.redact_pii,
            "anthropic_version": self.anthropic_version,
            "extra_headers": dict(sorted(self.extra_headers.items())),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True, slots=True)
class CloudModelRecord:
    """Validated cloud LLM model entry bound to a CloudProviderRecord."""

    id: str
    provider_id: str
    display_name: str
    model_id: str
    pool: CloudPoolKind = "free"
    priority: int = 100
    enabled: bool = True
    context_window: int = 128000
    max_output_tokens: int = 4096
    input_cost_per_1m_usd: float = 0.0
    output_cost_per_1m_usd: float = 0.0
    supports_tools: bool = True
    supports_vision: bool = False
    allow_in_chat: bool = True
    allow_in_consult: bool = True
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize model configuration for disk and API responses."""
        return {
            "id": self.id,
            "provider_id": self.provider_id,
            "display_name": self.display_name,
            "model_id": self.model_id,
            "pool": self.pool,
            "priority": self.priority,
            "enabled": self.enabled,
            "context_window": self.context_window,
            "max_output_tokens": self.max_output_tokens,
            "input_cost_per_1m_usd": self.input_cost_per_1m_usd,
            "output_cost_per_1m_usd": self.output_cost_per_1m_usd,
            "supports_tools": self.supports_tools,
            "supports_vision": self.supports_vision,
            "allow_in_chat": self.allow_in_chat,
            "allow_in_consult": self.allow_in_consult,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True, slots=True)
class CloudBudgetConfig:
    """Global Paid Pool daily budget caps and spillover control."""

    daily_usd_cap: float = DEFAULT_DAILY_USD_CAP
    daily_token_cap: int = DEFAULT_DAILY_TOKEN_CAP
    auto_spillover_to_paid: bool = True

    def to_dict(self) -> dict[str, Any]:
        """Serialize budget configuration."""
        return {
            "daily_usd_cap": self.daily_usd_cap,
            "daily_token_cap": self.daily_token_cap,
            "auto_spillover_to_paid": self.auto_spillover_to_paid,
        }


def _validate_base_url(raw_url: str) -> str:
    cleaned = (raw_url or "").strip().rstrip("/")
    if not cleaned:
        raise CloudValidationError("base_url must be non-empty.")
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise CloudValidationError("base_url must not contain whitespace or control characters.")
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise CloudValidationError(f"base_url must use http or https scheme (got {raw_url!r}).")
    if parsed.username is not None or parsed.password is not None:
        raise CloudValidationError("base_url must not contain embedded credentials.")
    if not parsed.hostname:
        raise CloudValidationError(f"base_url must include a valid hostname (got {raw_url!r}).")
    return cleaned


def _validate_extra_headers(raw_headers: Mapping[str, Any] | None) -> dict[str, str]:
    if not raw_headers:
        return {}
    cleaned: dict[str, str] = {}
    for k, v in raw_headers.items():
        if not isinstance(k, str) or not isinstance(v, str):
            raise CloudValidationError("extra_headers keys and values must be strings.")
        key = k.strip()
        val = v.strip()
        if not key or not _HEADER_NAME_RE.fullmatch(key):
            raise CloudValidationError(f"Invalid HTTP header name: {k!r}")
        if any(ch in val for ch in ("\r", "\n", "\x00")):
            raise CloudValidationError(f"Invalid control characters in header {key!r}.")
        lowered = key.lower()
        if lowered in {"authorization", "x-api-key", "content-type"}:
            raise CloudValidationError(
                f"Header {key!r} is managed automatically and cannot be set in extra_headers."
            )
        if val:
            cleaned[key] = val
    return cleaned


def _validate_provider_fields(
    *,
    provider_id: str,
    name: str,
    preset: str,
    adapter: str,
    base_url: str,
    api_key: str,
    rpm_limit_enabled: bool,
    rpm_limit: int,
    rpd_limit_enabled: bool,
    rpd_limit: int | None,
    redact_pii: bool,
    anthropic_version: str,
    extra_headers: Mapping[str, Any] | None,
) -> dict[str, Any]:
    clean_id = provider_id.strip().lower()
    if not _PROVIDER_ID_RE.fullmatch(clean_id):
        raise CloudValidationError(
            f"Invalid provider id {provider_id!r}; use lowercase letters, digits, '-' or '_'."
        )
    if preset not in CLOUD_PROVIDER_PRESETS:
        raise CloudValidationError(f"Unknown provider preset: {preset!r}")
    if adapter not in {"openai_compatible", "anthropic"}:
        raise CloudValidationError(f"Unsupported adapter {adapter!r}")
    clean_name = name.strip()
    if not clean_name:
        raise CloudValidationError("Provider name must be non-empty.")
    clean_url = _validate_base_url(base_url)
    clean_key = api_key.strip()
    if not clean_key:
        raise CloudValidationError("api_key must be non-empty.")
    if any(ch in clean_key for ch in ("\r", "\n", "\x00")):
        raise CloudValidationError("api_key contains invalid control characters.")
    if isinstance(rpm_limit, bool) or not isinstance(rpm_limit, int) or rpm_limit < 1:
        raise CloudValidationError("rpm_limit must be an integer >= 1.")
    if rpd_limit is not None and (
        isinstance(rpd_limit, bool) or not isinstance(rpd_limit, int) or rpd_limit < 1
    ):
        raise CloudValidationError("rpd_limit must be an integer >= 1 when set.")
    clean_version = anthropic_version.strip() or DEFAULT_ANTHROPIC_VERSION
    if any(ch.isspace() or ord(ch) < 32 for ch in clean_version):
        raise CloudValidationError("anthropic_version contains invalid characters.")
    clean_headers = _validate_extra_headers(extra_headers)
    return {
        "id": clean_id,
        "name": clean_name,
        "preset": preset,
        "adapter": adapter,
        "base_url": clean_url,
        "api_key": clean_key,
        "rpm_limit_enabled": bool(rpm_limit_enabled),
        "rpm_limit": rpm_limit,
        "rpd_limit_enabled": bool(rpd_limit_enabled),
        "rpd_limit": rpd_limit,
        "redact_pii": bool(redact_pii),
        "anthropic_version": clean_version,
        "extra_headers": clean_headers,
    }


def _validate_model_fields(
    *,
    slug: str,
    provider_id: str,
    display_name: str,
    model_id: str,
    pool: str,
    priority: int,
    context_window: int,
    max_output_tokens: int,
    input_cost_per_1m_usd: float,
    output_cost_per_1m_usd: float,
) -> dict[str, Any]:
    expected_prefix = f"cloud:{provider_id}:"
    clean_slug = slug.strip().lower()
    if not clean_slug.startswith(expected_prefix):
        raise CloudValidationError(f"Model slug must start with {expected_prefix!r}.")
    model_key = clean_slug[len(expected_prefix) :]
    if not _MODEL_KEY_RE.fullmatch(model_key):
        raise CloudValidationError(
            f"Invalid cloud model slug {slug!r}; key after {expected_prefix!r} must match "
            "^[a-z0-9][a-z0-9._-]{0,95}$."
        )
    clean_display = display_name.strip()
    if not clean_display:
        raise CloudValidationError("display_name must be non-empty.")
    clean_model_id = model_id.strip()
    if not clean_model_id:
        raise CloudValidationError("model_id must be non-empty.")
    if any(ch in clean_model_id for ch in ("\r", "\n", "\x00")):
        raise CloudValidationError("model_id contains invalid control characters.")
    if pool not in {"free", "paid"}:
        raise CloudValidationError(f"pool must be 'free' or 'paid' (got {pool!r}).")
    if isinstance(priority, bool) or not isinstance(priority, int) or priority < 0:
        raise CloudValidationError("priority must be an integer >= 0.")
    if (
        isinstance(context_window, bool)
        or not isinstance(context_window, int)
        or context_window < 1024
    ):
        raise CloudValidationError("context_window must be an integer >= 1024.")
    if (
        isinstance(max_output_tokens, bool)
        or not isinstance(max_output_tokens, int)
        or max_output_tokens < 1
    ):
        raise CloudValidationError("max_output_tokens must be an integer >= 1.")
    if isinstance(input_cost_per_1m_usd, bool) or input_cost_per_1m_usd < 0:
        raise CloudValidationError("input_cost_per_1m_usd must be >= 0.")
    if isinstance(output_cost_per_1m_usd, bool) or output_cost_per_1m_usd < 0:
        raise CloudValidationError("output_cost_per_1m_usd must be >= 0.")
    return {
        "id": clean_slug,
        "provider_id": provider_id,
        "display_name": clean_display,
        "model_id": clean_model_id,
        "pool": pool,
        "priority": priority,
        "context_window": context_window,
        "max_output_tokens": max_output_tokens,
        "input_cost_per_1m_usd": float(input_cost_per_1m_usd),
        "output_cost_per_1m_usd": float(output_cost_per_1m_usd),
    }


class CloudProviderRegistry:
    """Thread-safe 0600 JSON vault for cloud LLM providers, models, and paid budgets."""

    def __init__(self, path: Path | str = Path("runtime/credentials/cloud_providers.json")) -> None:
        self.path = Path(path).resolve(strict=False)
        self._lock = threading.RLock()
        self._providers: dict[str, CloudProviderRecord] = {}
        self._models: dict[str, CloudModelRecord] = {}
        self._budgets = CloudBudgetConfig()
        self._registered_keys: set[str] = set()
        self.load()

    def _sync_dlp_locked(self) -> None:
        current_keys = {
            p.api_key.strip()
            for p in self._providers.values()
            if isinstance(p.api_key, str) and len(p.api_key.strip()) >= MIN_RUNTIME_SECRET_LENGTH
        }
        removed = self._registered_keys - current_keys
        for old_key in removed:
            unregister_runtime_secret(old_key)
        for key in current_keys:
            register_runtime_secret(key)
        self._registered_keys = current_keys

    def sync_dlp_secrets(self) -> int:
        """Ensure all stored cloud API keys are registered in the exact-secret DLP scrubber."""
        with self._lock:
            self._sync_dlp_locked()
            return len(self._registered_keys)

    def get_extra_secrets(self) -> list[str]:
        """Return all stored cloud API keys (including shorter keys) for extra DLP scrubbing."""
        with self._lock:
            return [
                p.api_key.strip()
                for p in self._providers.values()
                if isinstance(p.api_key, str) and p.api_key.strip()
            ]

    def load(self) -> None:
        """Load vault from disk if present, enforcing 0600 permissions and DLP registration."""
        with self._lock:
            if not self.path.exists():
                self._providers = {}
                self._models = {}
                self._budgets = CloudBudgetConfig()
                self._sync_dlp_locked()
                return

            try:
                mode = os.stat(self.path).st_mode & 0o777
                if mode & 0o077:
                    os.chmod(self.path, 0o600)
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise CloudValidationError(
                    f"Failed to read cloud provider vault {self.path}: {exc}"
                ) from exc

            if not isinstance(raw, Mapping):
                raise CloudValidationError("Cloud provider vault JSON root must be an object.")

            providers: dict[str, CloudProviderRecord] = {}
            for item in raw.get("providers") or []:
                if not isinstance(item, Mapping):
                    continue
                preset_id = str(item.get("preset") or "custom")
                if preset_id not in CLOUD_PROVIDER_PRESETS:
                    preset_id = "custom"
                preset = CLOUD_PROVIDER_PRESETS[preset_id]
                rec = CloudProviderRecord(
                    id=str(item["id"]),
                    name=str(item.get("name") or preset.name),
                    preset=preset.id,
                    adapter=str(item.get("adapter") or preset.adapter),  # type: ignore[arg-type]
                    base_url=str(item.get("base_url") or preset.base_url),
                    api_key=str(item.get("api_key") or ""),
                    enabled=bool(item.get("enabled", True)),
                    rpm_limit_enabled=bool(
                        item.get("rpm_limit_enabled", preset.default_rpm_limit_enabled)
                    ),
                    rpm_limit=int(item.get("rpm_limit", preset.default_rpm_limit)),
                    rpd_limit_enabled=bool(item.get("rpd_limit_enabled", False)),
                    rpd_limit=(
                        int(item["rpd_limit"]) if item.get("rpd_limit") is not None else None
                    ),
                    redact_pii=bool(item.get("redact_pii", preset.default_redact_pii)),
                    anthropic_version=str(
                        item.get("anthropic_version") or DEFAULT_ANTHROPIC_VERSION
                    ),
                    extra_headers={
                        str(k): str(v) for k, v in (item.get("extra_headers") or {}).items()
                    },
                    created_at=str(item.get("created_at") or ""),
                    updated_at=str(item.get("updated_at") or ""),
                )
                providers[rec.id] = rec

            models: dict[str, CloudModelRecord] = {}
            for item in raw.get("models") or []:
                if not isinstance(item, Mapping):
                    continue
                pid = str(item.get("provider_id") or "")
                if pid not in providers:
                    continue
                rec = CloudModelRecord(
                    id=str(item["id"]),
                    provider_id=pid,
                    display_name=str(
                        item.get("display_name") or item.get("model_id") or item["id"]
                    ),
                    model_id=str(item["model_id"]),
                    pool=str(item.get("pool") or "free"),  # type: ignore[arg-type]
                    priority=int(item.get("priority", 100)),
                    enabled=bool(item.get("enabled", True)),
                    context_window=int(item.get("context_window", 128000)),
                    max_output_tokens=int(item.get("max_output_tokens", 4096)),
                    input_cost_per_1m_usd=float(item.get("input_cost_per_1m_usd", 0.0)),
                    output_cost_per_1m_usd=float(item.get("output_cost_per_1m_usd", 0.0)),
                    supports_tools=bool(item.get("supports_tools", True)),
                    supports_vision=bool(item.get("supports_vision", False)),
                    allow_in_chat=bool(item.get("allow_in_chat", True)),
                    allow_in_consult=bool(item.get("allow_in_consult", True)),
                    created_at=str(item.get("created_at") or ""),
                    updated_at=str(item.get("updated_at") or ""),
                )
                models[rec.id] = rec

            raw_budgets = raw.get("budgets") if isinstance(raw.get("budgets"), Mapping) else {}
            budgets = CloudBudgetConfig(
                daily_usd_cap=float(raw_budgets.get("daily_usd_cap", DEFAULT_DAILY_USD_CAP)),
                daily_token_cap=int(raw_budgets.get("daily_token_cap", DEFAULT_DAILY_TOKEN_CAP)),
                auto_spillover_to_paid=bool(raw_budgets.get("auto_spillover_to_paid", True)),
            )

            self._providers = providers
            self._models = models
            self._budgets = budgets
            self._sync_dlp_locked()

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=self.path.parent,
            prefix=".cloud_providers_",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            payload = {
                "version": 1,
                "budgets": self._budgets.to_dict(),
                "providers": [p.to_storage_dict() for p in self._providers.values()],
                "models": [m.to_dict() for m in self._models.values()],
            }
            json.dump(payload, tmp, indent=2, sort_keys=True)
            tmp.write("\n")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, self.path)
        os.chmod(self.path, 0o600)
        self._sync_dlp_locked()

    def list_presets(self) -> list[CloudProviderPreset]:
        """Return all built-in cloud provider presets."""
        return list(CLOUD_PROVIDER_PRESETS.values())

    def list_providers(self) -> list[CloudProviderRecord]:
        """Return all configured cloud providers."""
        with self._lock:
            return list(self._providers.values())

    def get_provider(self, provider_id: str) -> CloudProviderRecord:
        """Return a cloud provider by ID or raise CloudProviderNotFoundError."""
        with self._lock:
            rec = self._providers.get(provider_id.strip().lower())
            if rec is None:
                raise CloudProviderNotFoundError(f"Unknown cloud provider: {provider_id!r}")
            return rec

    def create_provider(
        self,
        *,
        preset: str = "custom",
        name: str | None = None,
        provider_id: str | None = None,
        adapter: str | None = None,
        base_url: str | None = None,
        api_key: str,
        enabled: bool = True,
        rpm_limit_enabled: bool | None = None,
        rpm_limit: int | None = None,
        rpd_limit_enabled: bool = False,
        rpd_limit: int | None = None,
        redact_pii: bool | None = None,
        anthropic_version: str | None = None,
        extra_headers: Mapping[str, Any] | None = None,
    ) -> CloudProviderRecord:
        """Create and persist a new cloud provider in the 0600 vault."""
        if preset not in CLOUD_PROVIDER_PRESETS:
            raise CloudValidationError(f"Unknown provider preset: {preset!r}")
        spec = CLOUD_PROVIDER_PRESETS[preset]

        with self._lock:
            resolved_name = (name or spec.name).strip()
            if provider_id is not None and provider_id.strip():
                resolved_id = provider_id.strip().lower()
                if resolved_id in self._providers:
                    raise CloudProviderAlreadyExistsError(
                        f"Cloud provider {resolved_id!r} already exists."
                    )
            else:
                base_slug = (
                    _slugify_token(preset if preset != "custom" else resolved_name) or "cloud"
                )
                resolved_id = base_slug
                suffix = 2
                while resolved_id in self._providers:
                    resolved_id = f"{base_slug}-{suffix}"
                    suffix += 1

            validated = _validate_provider_fields(
                provider_id=resolved_id,
                name=resolved_name,
                preset=spec.id,
                adapter=adapter or spec.adapter,
                base_url=base_url if base_url is not None else spec.base_url,
                api_key=api_key,
                rpm_limit_enabled=(
                    spec.default_rpm_limit_enabled
                    if rpm_limit_enabled is None
                    else rpm_limit_enabled
                ),
                rpm_limit=spec.default_rpm_limit if rpm_limit is None else rpm_limit,
                rpd_limit_enabled=rpd_limit_enabled,
                rpd_limit=rpd_limit,
                redact_pii=spec.default_redact_pii if redact_pii is None else redact_pii,
                anthropic_version=anthropic_version or spec.default_anthropic_version,
                extra_headers=extra_headers,
            )
            now = _utc_now_iso()
            rec = CloudProviderRecord(
                id=validated["id"],
                name=validated["name"],
                preset=validated["preset"],
                adapter=validated["adapter"],
                base_url=validated["base_url"],
                api_key=validated["api_key"],
                enabled=bool(enabled),
                rpm_limit_enabled=validated["rpm_limit_enabled"],
                rpm_limit=validated["rpm_limit"],
                rpd_limit_enabled=validated["rpd_limit_enabled"],
                rpd_limit=validated["rpd_limit"],
                redact_pii=validated["redact_pii"],
                anthropic_version=validated["anthropic_version"],
                extra_headers=validated["extra_headers"],
                created_at=now,
                updated_at=now,
            )
            self._providers[rec.id] = rec
            self._save_locked()
            return rec

    def update_provider(
        self,
        provider_id: str,
        *,
        name: str | None = None,
        adapter: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        enabled: bool | None = None,
        rpm_limit_enabled: bool | None = None,
        rpm_limit: int | None = None,
        rpd_limit_enabled: bool | None = None,
        rpd_limit: int | None = None,
        clear_rpd_limit: bool = False,
        redact_pii: bool | None = None,
        anthropic_version: str | None = None,
        extra_headers: Mapping[str, Any] | None = None,
    ) -> CloudProviderRecord:
        """Patch an existing cloud provider and re-sync 0600 vault and DLP."""
        with self._lock:
            existing = self.get_provider(provider_id)
            next_rpd = (
                None
                if clear_rpd_limit
                else (rpd_limit if rpd_limit is not None else existing.rpd_limit)
            )
            validated = _validate_provider_fields(
                provider_id=existing.id,
                name=name if name is not None else existing.name,
                preset=existing.preset,
                adapter=adapter if adapter is not None else existing.adapter,
                base_url=base_url if base_url is not None else existing.base_url,
                api_key=api_key if api_key is not None else existing.api_key,
                rpm_limit_enabled=(
                    rpm_limit_enabled
                    if rpm_limit_enabled is not None
                    else existing.rpm_limit_enabled
                ),
                rpm_limit=rpm_limit if rpm_limit is not None else existing.rpm_limit,
                rpd_limit_enabled=(
                    rpd_limit_enabled
                    if rpd_limit_enabled is not None
                    else existing.rpd_limit_enabled
                ),
                rpd_limit=next_rpd,
                redact_pii=redact_pii if redact_pii is not None else existing.redact_pii,
                anthropic_version=(
                    anthropic_version
                    if anthropic_version is not None
                    else existing.anthropic_version
                ),
                extra_headers=(
                    extra_headers if extra_headers is not None else existing.extra_headers
                ),
            )
            updated = CloudProviderRecord(
                id=existing.id,
                name=validated["name"],
                preset=existing.preset,
                adapter=validated["adapter"],
                base_url=validated["base_url"],
                api_key=validated["api_key"],
                enabled=existing.enabled if enabled is None else bool(enabled),
                rpm_limit_enabled=validated["rpm_limit_enabled"],
                rpm_limit=validated["rpm_limit"],
                rpd_limit_enabled=validated["rpd_limit_enabled"],
                rpd_limit=validated["rpd_limit"],
                redact_pii=validated["redact_pii"],
                anthropic_version=validated["anthropic_version"],
                extra_headers=validated["extra_headers"],
                created_at=existing.created_at,
                updated_at=_utc_now_iso(),
            )
            self._providers[existing.id] = updated
            self._save_locked()
            return updated

    def delete_provider(self, provider_id: str) -> tuple[bool, list[str]]:
        """Delete a provider and all models bound to it, returning removed model slugs."""
        with self._lock:
            clean_id = provider_id.strip().lower()
            if clean_id not in self._providers:
                raise CloudProviderNotFoundError(f"Unknown cloud provider: {provider_id!r}")
            removed_models = [slug for slug, m in self._models.items() if m.provider_id == clean_id]
            for slug in removed_models:
                del self._models[slug]
            del self._providers[clean_id]
            self._save_locked()
            return True, removed_models

    def list_models(
        self,
        *,
        provider_id: str | None = None,
        enabled_only: bool = False,
    ) -> list[CloudModelRecord]:
        """List cloud models sorted by (priority, id)."""
        with self._lock:
            items = list(self._models.values())
            if provider_id is not None:
                clean_pid = provider_id.strip().lower()
                items = [m for m in items if m.provider_id == clean_pid]
            if enabled_only:
                items = [
                    m
                    for m in items
                    if m.enabled
                    and (prov := self._providers.get(m.provider_id)) is not None
                    and prov.enabled
                ]
            items.sort(key=lambda m: (m.priority, m.id))
            return items

    def get_model(self, model_slug: str) -> CloudModelRecord:
        """Return a cloud model by canonical slug or raise CloudModelNotFoundError."""
        with self._lock:
            rec = self._models.get(model_slug.strip().lower())
            if rec is None:
                raise CloudModelNotFoundError(f"Unknown cloud model: {model_slug!r}")
            return rec

    def create_model(
        self,
        *,
        provider_id: str,
        model_id: str,
        display_name: str | None = None,
        model_key: str | None = None,
        pool: str | None = None,
        priority: int = 100,
        enabled: bool = True,
        context_window: int = 128000,
        max_output_tokens: int = 4096,
        input_cost_per_1m_usd: float = 0.0,
        output_cost_per_1m_usd: float = 0.0,
        supports_tools: bool = True,
        supports_vision: bool = False,
        allow_in_chat: bool = True,
        allow_in_consult: bool = True,
    ) -> CloudModelRecord:
        """Register a new cloud model under an existing provider."""
        with self._lock:
            provider = self.get_provider(provider_id)
            preset = CLOUD_PROVIDER_PRESETS.get(provider.preset)
            resolved_pool = pool or (preset.default_pool if preset else "free")
            resolved_display = (display_name or model_id).strip()

            if model_key is not None and model_key.strip():
                clean_key = model_key.strip().lower()
                if clean_key.startswith(f"cloud:{provider.id}:"):
                    clean_key = clean_key[len(f"cloud:{provider.id}:") :]
                slug = f"cloud:{provider.id}:{clean_key}"
                if slug in self._models:
                    raise CloudValidationError(f"Cloud model {slug!r} already exists.")
            else:
                base_key = _slugify_token(model_id.split("/")[-1], allow_dots=True) or "model"
                slug = f"cloud:{provider.id}:{base_key}"
                suffix = 2
                while slug in self._models:
                    slug = f"cloud:{provider.id}:{base_key}-{suffix}"
                    suffix += 1

            validated = _validate_model_fields(
                slug=slug,
                provider_id=provider.id,
                display_name=resolved_display,
                model_id=model_id,
                pool=resolved_pool,
                priority=priority,
                context_window=context_window,
                max_output_tokens=max_output_tokens,
                input_cost_per_1m_usd=input_cost_per_1m_usd,
                output_cost_per_1m_usd=output_cost_per_1m_usd,
            )
            now = _utc_now_iso()
            rec = CloudModelRecord(
                id=validated["id"],
                provider_id=provider.id,
                display_name=validated["display_name"],
                model_id=validated["model_id"],
                pool=validated["pool"],
                priority=validated["priority"],
                enabled=bool(enabled),
                context_window=validated["context_window"],
                max_output_tokens=validated["max_output_tokens"],
                input_cost_per_1m_usd=validated["input_cost_per_1m_usd"],
                output_cost_per_1m_usd=validated["output_cost_per_1m_usd"],
                supports_tools=bool(supports_tools),
                supports_vision=bool(supports_vision),
                allow_in_chat=bool(allow_in_chat),
                allow_in_consult=bool(allow_in_consult),
                created_at=now,
                updated_at=now,
            )
            self._models[rec.id] = rec
            self._save_locked()
            return rec

    def update_model(
        self,
        model_slug: str,
        *,
        display_name: str | None = None,
        model_id: str | None = None,
        pool: str | None = None,
        priority: int | None = None,
        enabled: bool | None = None,
        context_window: int | None = None,
        max_output_tokens: int | None = None,
        input_cost_per_1m_usd: float | None = None,
        output_cost_per_1m_usd: float | None = None,
        supports_tools: bool | None = None,
        supports_vision: bool | None = None,
        allow_in_chat: bool | None = None,
        allow_in_consult: bool | None = None,
    ) -> CloudModelRecord:
        """Patch an existing cloud model (e.g., rename upstream model_id, toggle enabled)."""
        with self._lock:
            existing = self.get_model(model_slug)
            validated = _validate_model_fields(
                slug=existing.id,
                provider_id=existing.provider_id,
                display_name=(display_name if display_name is not None else existing.display_name),
                model_id=model_id if model_id is not None else existing.model_id,
                pool=pool if pool is not None else existing.pool,
                priority=priority if priority is not None else existing.priority,
                context_window=(
                    context_window if context_window is not None else existing.context_window
                ),
                max_output_tokens=(
                    max_output_tokens
                    if max_output_tokens is not None
                    else existing.max_output_tokens
                ),
                input_cost_per_1m_usd=(
                    input_cost_per_1m_usd
                    if input_cost_per_1m_usd is not None
                    else existing.input_cost_per_1m_usd
                ),
                output_cost_per_1m_usd=(
                    output_cost_per_1m_usd
                    if output_cost_per_1m_usd is not None
                    else existing.output_cost_per_1m_usd
                ),
            )
            updated = CloudModelRecord(
                id=existing.id,
                provider_id=existing.provider_id,
                display_name=validated["display_name"],
                model_id=validated["model_id"],
                pool=validated["pool"],
                priority=validated["priority"],
                enabled=existing.enabled if enabled is None else bool(enabled),
                context_window=validated["context_window"],
                max_output_tokens=validated["max_output_tokens"],
                input_cost_per_1m_usd=validated["input_cost_per_1m_usd"],
                output_cost_per_1m_usd=validated["output_cost_per_1m_usd"],
                supports_tools=(
                    existing.supports_tools if supports_tools is None else bool(supports_tools)
                ),
                supports_vision=(
                    existing.supports_vision if supports_vision is None else bool(supports_vision)
                ),
                allow_in_chat=(
                    existing.allow_in_chat if allow_in_chat is None else bool(allow_in_chat)
                ),
                allow_in_consult=(
                    existing.allow_in_consult
                    if allow_in_consult is None
                    else bool(allow_in_consult)
                ),
                created_at=existing.created_at,
                updated_at=_utc_now_iso(),
            )
            self._models[existing.id] = updated
            self._save_locked()
            return updated

    def delete_model(self, model_slug: str) -> bool:
        """Delete a cloud model from the vault."""
        with self._lock:
            clean_slug = model_slug.strip().lower()
            if clean_slug not in self._models:
                raise CloudModelNotFoundError(f"Unknown cloud model: {model_slug!r}")
            del self._models[clean_slug]
            self._save_locked()
            return True

    def get_budgets(self) -> CloudBudgetConfig:
        """Return the current Paid Pool daily budget settings."""
        with self._lock:
            return self._budgets

    def update_budgets(
        self,
        *,
        daily_usd_cap: float | None = None,
        daily_token_cap: int | None = None,
        auto_spillover_to_paid: bool | None = None,
    ) -> CloudBudgetConfig:
        """Update and persist global Paid Pool daily caps and spillover flag."""
        with self._lock:
            next_usd = (
                float(daily_usd_cap) if daily_usd_cap is not None else self._budgets.daily_usd_cap
            )
            next_tokens = (
                int(daily_token_cap)
                if daily_token_cap is not None
                else self._budgets.daily_token_cap
            )
            if (daily_usd_cap is not None and isinstance(daily_usd_cap, bool)) or next_usd < 0.0:
                raise CloudValidationError("daily_usd_cap must be >= 0.0.")
            if (
                daily_token_cap is not None and isinstance(daily_token_cap, bool)
            ) or next_tokens < 0:
                raise CloudValidationError("daily_token_cap must be an integer >= 0.")
            next_spill = (
                self._budgets.auto_spillover_to_paid
                if auto_spillover_to_paid is None
                else bool(auto_spillover_to_paid)
            )
            self._budgets = CloudBudgetConfig(
                daily_usd_cap=round(next_usd, 6),
                daily_token_cap=next_tokens,
                auto_spillover_to_paid=next_spill,
            )
            self._save_locked()
            return self._budgets
