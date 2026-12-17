"""Secure 0600 JSON vault, multi-key pools, presets, and CRUD for cloud LLM providers/models."""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

CloudAdapterKind = Literal["openai_compatible", "anthropic"]
CloudPoolKind = Literal["free", "paid"]
CloudCapabilityKind = Literal["text", "text+vision"]
CloudModelSource = Literal["discovered", "manual"]
CloudMetadataSource = Literal[
    "openrouter_api",
    "gemini_api",
    "ngc_catalog",
    "models_dev",
    "heuristic",
    "manual",
]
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

_ALLOWED_METADATA_SOURCES = frozenset(
    {"openrouter_api", "gemini_api", "ngc_catalog", "models_dev", "heuristic", "manual"}
)


def default_catalog_pipeline_for_preset(preset: str, provider_name: str = "") -> str:
    """Return human-readable catalog enrichment pipeline label for a provider preset."""
    if preset == "openrouter":
        return "OpenRouter Native API"
    if preset == "gemini":
        return "Gemini Native API + models.dev"
    if preset == "nvidia_nim":
        return "NVIDIA NIM /models + NGC Catalog + models.dev"
    if preset == "groq":
        return "Groq /models + models.dev"
    if preset in {"openai", "deepseek", "anthropic"}:
        return "Manual Registry"
    label = provider_name.strip() or "Provider"
    return f"{label} /models + models.dev"


DEFAULT_ANTHROPIC_VERSION = "2026-10-21"
DEFAULT_DAILY_USD_CAP = 2.00
DEFAULT_DAILY_TOKEN_CAP = 200_000
DEFAULT_AUTO_SYNC_INTERVAL_HOURS = 6
ALLOWED_AUTO_SYNC_INTERVAL_HOURS = frozenset({0, 1, 6, 12, 24})

_PROVIDER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_KEY_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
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
    """Raised when provider, key, model, or budget configuration fails validation."""


class CloudProviderAlreadyExistsError(CloudRegistryError):
    """Raised when creating a provider with an ID that already exists."""


class CloudProviderNotFoundError(CloudRegistryError, KeyError):
    """Raised when a requested cloud provider ID does not exist."""


class CloudApiKeyNotFoundError(CloudRegistryError, KeyError):
    """Raised when a requested cloud provider API key ID does not exist."""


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
class CloudApiKey:
    """Single API key slot in a cloud provider's multi-key pool."""

    id: str
    label: str
    api_key: str
    enabled: bool = True
    rpm_limit_enabled: bool = True
    rpm_limit: int = 40
    rpd_limit_enabled: bool = False
    rpd_limit: int | None = None
    daily_quota_remaining: int | None = None
    quota_checked_at: str | None = None

    def to_storage_dict(self) -> dict[str, Any]:
        """Serialize full key entry (including raw api_key) for 0600 vault persistence."""
        return {
            "id": self.id,
            "label": self.label,
            "api_key": self.api_key,
            "enabled": self.enabled,
            "rpm_limit_enabled": self.rpm_limit_enabled,
            "rpm_limit": self.rpm_limit,
            "rpd_limit_enabled": self.rpd_limit_enabled,
            "rpd_limit": self.rpd_limit,
            "daily_quota_remaining": self.daily_quota_remaining,
            "quota_checked_at": self.quota_checked_at,
        }

    def to_safe_dict(self) -> dict[str, Any]:
        """Return safe API representation with api_key masked and never raw."""
        return {
            "id": self.id,
            "label": self.label,
            "api_key_set": bool(self.api_key.strip()),
            "api_key_masked": mask_api_key(self.api_key),
            "enabled": self.enabled,
            "rpm_limit_enabled": self.rpm_limit_enabled,
            "rpm_limit": self.rpm_limit,
            "rpd_limit_enabled": self.rpd_limit_enabled,
            "rpd_limit": self.rpd_limit,
            "daily_quota_remaining": self.daily_quota_remaining,
            "quota_checked_at": self.quota_checked_at,
        }


@dataclass(frozen=True, slots=True)
class CloudProviderRecord:
    """Validated cloud LLM provider entry stored in 0600 vault."""

    id: str
    name: str
    preset: CloudPresetId
    adapter: CloudAdapterKind
    base_url: str
    api_keys: tuple[CloudApiKey, ...] = ()
    enabled: bool = True
    rpm_limit_enabled: bool = True
    rpm_limit: int = 40
    rpd_limit_enabled: bool = False
    rpd_limit: int | None = None
    redact_pii: bool = True
    anthropic_version: str = DEFAULT_ANTHROPIC_VERSION
    extra_headers: dict[str, str] = field(default_factory=dict)
    catalog_pipeline: str = ""
    created_at: str = ""
    updated_at: str = ""

    @property
    def api_key(self) -> str:
        """Return the primary (first enabled, else first) raw API key for backward compat."""
        for key in self.api_keys:
            if key.enabled and key.api_key.strip():
                return key.api_key
        for key in self.api_keys:
            if key.api_key.strip():
                return key.api_key
        return ""

    def get_key(self, key_id: str) -> CloudApiKey | None:
        """Look up a key slot by ID."""
        clean = key_id.strip().lower()
        for key in self.api_keys:
            if key.id == clean:
                return key
        return None

    def enabled_keys(self) -> list[CloudApiKey]:
        """Return all enabled key slots with non-empty secrets."""
        return [key for key in self.api_keys if key.enabled and key.api_key.strip()]

    def to_storage_dict(self) -> dict[str, Any]:
        """Serialize full record (including api_keys secrets) for 0600 vault persistence."""
        return {
            "id": self.id,
            "name": self.name,
            "preset": self.preset,
            "adapter": self.adapter,
            "base_url": self.base_url,
            "api_keys": [k.to_storage_dict() for k in self.api_keys],
            "enabled": self.enabled,
            "rpm_limit_enabled": self.rpm_limit_enabled,
            "rpm_limit": self.rpm_limit,
            "rpd_limit_enabled": self.rpd_limit_enabled,
            "rpd_limit": self.rpd_limit,
            "redact_pii": self.redact_pii,
            "anthropic_version": self.anthropic_version,
            "extra_headers": dict(sorted(self.extra_headers.items())),
            "catalog_pipeline": (
                self.catalog_pipeline or default_catalog_pipeline_for_preset(self.preset, self.name)
            ),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def to_safe_dict(self) -> dict[str, Any]:
        """Return safe API representation with all API keys masked and never raw."""
        primary_key = self.api_key
        return {
            "id": self.id,
            "name": self.name,
            "preset": self.preset,
            "adapter": self.adapter,
            "base_url": self.base_url,
            "api_key_set": any(bool(k.api_key.strip()) for k in self.api_keys),
            "api_key_masked": mask_api_key(primary_key),
            "api_keys": [k.to_safe_dict() for k in self.api_keys],
            "enabled": self.enabled,
            "rpm_limit_enabled": self.rpm_limit_enabled,
            "rpm_limit": self.rpm_limit,
            "rpd_limit_enabled": self.rpd_limit_enabled,
            "rpd_limit": self.rpd_limit,
            "redact_pii": self.redact_pii,
            "anthropic_version": self.anthropic_version,
            "extra_headers": dict(sorted(self.extra_headers.items())),
            "catalog_pipeline": (
                self.catalog_pipeline or default_catalog_pipeline_for_preset(self.preset, self.name)
            ),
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
    capability: CloudCapabilityKind = "text"
    supports_reasoning: bool = False
    quality_score: int = 50
    is_meta_router: bool = False
    provider_may_log: bool = False
    deprecated: bool = False
    deprecated_at: str | None = None
    last_error: str | None = None
    source: CloudModelSource = "manual"
    metadata_source: CloudMetadataSource = "manual"
    priority_override: bool = False
    user_overridden_score: bool = False
    auto_quality_score: int = 50
    temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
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
            "capability": self.capability,
            "supports_reasoning": self.supports_reasoning,
            "quality_score": self.quality_score,
            "is_meta_router": self.is_meta_router,
            "provider_may_log": self.provider_may_log,
            "deprecated": self.deprecated,
            "deprecated_at": self.deprecated_at,
            "last_error": self.last_error,
            "source": self.source,
            "metadata_source": self.metadata_source,
            "priority_override": self.priority_override,
            "user_overridden_score": self.user_overridden_score,
            "auto_quality_score": self.auto_quality_score,
            "temperature": self.temperature,
            "top_p": self.top_p,
            "top_k": self.top_k,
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


@dataclass(frozen=True, slots=True)
class CloudSyncSettings:
    """Global periodic catalog auto-sync configuration."""

    auto_sync_interval_hours: int = DEFAULT_AUTO_SYNC_INTERVAL_HOURS
    last_sync_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize sync configuration."""
        return {
            "auto_sync_interval_hours": self.auto_sync_interval_hours,
            "last_sync_at": self.last_sync_at,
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


def _validate_api_key_fields(
    *,
    key_id: str,
    label: str,
    api_key: str,
    enabled: bool,
    rpm_limit_enabled: bool,
    rpm_limit: int,
    rpd_limit_enabled: bool,
    rpd_limit: int | None,
    daily_quota_remaining: int | None = None,
    quota_checked_at: str | None = None,
) -> CloudApiKey:
    clean_id = key_id.strip().lower()
    if not _KEY_ID_RE.fullmatch(clean_id):
        raise CloudValidationError(
            f"Invalid key id {key_id!r}; use lowercase letters, digits, '-' or '_'."
        )
    clean_label = label.strip()
    if not clean_label:
        raise CloudValidationError("API key label must be non-empty.")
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
    if daily_quota_remaining is not None and (
        isinstance(daily_quota_remaining, bool)
        or not isinstance(daily_quota_remaining, int)
        or daily_quota_remaining < 0
    ):
        raise CloudValidationError("daily_quota_remaining must be an integer >= 0 when set.")
    return CloudApiKey(
        id=clean_id,
        label=clean_label[:80],
        api_key=clean_key,
        enabled=bool(enabled),
        rpm_limit_enabled=bool(rpm_limit_enabled),
        rpm_limit=rpm_limit,
        rpd_limit_enabled=bool(rpd_limit_enabled),
        rpd_limit=rpd_limit,
        daily_quota_remaining=daily_quota_remaining,
        quota_checked_at=quota_checked_at,
    )


def _validate_provider_fields(
    *,
    provider_id: str,
    name: str,
    preset: str,
    adapter: str,
    base_url: str,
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
    capability: str = "text",
    quality_score: int = 50,
    source: str = "manual",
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
    if capability not in {"text", "text+vision"}:
        raise CloudValidationError(
            f"capability must be 'text' or 'text+vision' (got {capability!r})."
        )
    if (
        isinstance(quality_score, bool)
        or not isinstance(quality_score, int)
        or not (0 <= quality_score <= 100)
    ):
        raise CloudValidationError("quality_score must be an integer in 0..100.")
    if source not in {"discovered", "manual"}:
        raise CloudValidationError(f"source must be 'discovered' or 'manual' (got {source!r}).")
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
        "capability": capability,
        "quality_score": quality_score,
        "source": source,
    }


class CloudProviderRegistry:
    """Thread-safe 0600 JSON vault for cloud LLM providers, key pools, models, and budgets."""

    def __init__(self, path: Path | str = Path("runtime/credentials/cloud_providers.json")) -> None:
        self.path = Path(path).resolve(strict=False)
        self._lock = threading.RLock()
        self._providers: dict[str, CloudProviderRecord] = {}
        self._models: dict[str, CloudModelRecord] = {}
        self._budgets = CloudBudgetConfig()
        self._sync_settings = CloudSyncSettings()
        self._registered_keys: set[str] = set()
        self.load()

    def _sync_dlp_locked(self) -> None:
        from assistant_agent.memory.dlp import (
            MIN_RUNTIME_SECRET_LENGTH,
            register_runtime_secret,
            unregister_runtime_secret,
        )

        current_keys: set[str] = set()
        for provider in self._providers.values():
            for key_rec in provider.api_keys:
                raw = key_rec.api_key.strip() if isinstance(key_rec.api_key, str) else ""
                if len(raw) >= MIN_RUNTIME_SECRET_LENGTH:
                    current_keys.add(raw)
        removed = self._registered_keys - current_keys
        for old_key in removed:
            unregister_runtime_secret(old_key)
        for key in current_keys:
            register_runtime_secret(key)
        self._registered_keys = current_keys

    def sync_dlp_secrets(self) -> int:
        """Ensure all stored cloud API keys across all pools are registered in exact-secret DLP."""
        with self._lock:
            self._sync_dlp_locked()
            return len(self._registered_keys)

    def get_extra_secrets(self) -> list[str]:
        """Return all stored cloud API keys (including shorter keys) for extra DLP scrubbing."""
        with self._lock:
            seen: set[str] = set()
            secrets: list[str] = []
            for provider in self._providers.values():
                for key_rec in provider.api_keys:
                    raw = key_rec.api_key.strip() if isinstance(key_rec.api_key, str) else ""
                    if raw and raw not in seen:
                        seen.add(raw)
                        secrets.append(raw)
            return secrets

    def load(self) -> None:
        """Load vault from disk if present, migrate legacy keys, enforce 0600, and sync DLP."""
        with self._lock:
            if not self.path.exists():
                self._providers = {}
                self._models = {}
                self._budgets = CloudBudgetConfig()
                self._sync_settings = CloudSyncSettings()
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

            migrated_legacy = False
            providers: dict[str, CloudProviderRecord] = {}
            for item in raw.get("providers") or []:
                if not isinstance(item, Mapping):
                    continue
                preset_id = str(item.get("preset") or "custom")
                if preset_id not in CLOUD_PROVIDER_PRESETS:
                    preset_id = "custom"
                preset = CLOUD_PROVIDER_PRESETS[preset_id]

                prov_rpm_enabled = bool(
                    item.get("rpm_limit_enabled", preset.default_rpm_limit_enabled)
                )
                prov_rpm_limit = int(item.get("rpm_limit", preset.default_rpm_limit))
                prov_rpd_enabled = bool(item.get("rpd_limit_enabled", False))
                prov_rpd_limit = (
                    int(item["rpd_limit"]) if item.get("rpd_limit") is not None else None
                )

                parsed_keys: list[CloudApiKey] = []
                raw_keys = item.get("api_keys")
                if isinstance(raw_keys, list):
                    for idx, kitem in enumerate(raw_keys, start=1):
                        if not isinstance(kitem, Mapping):
                            continue
                        raw_secret = str(kitem.get("api_key") or "").strip()
                        if not raw_secret:
                            continue
                        kid = str(kitem.get("id") or f"key_{idx}").strip().lower()
                        label = str(kitem.get("label") or f"Key {idx}").strip() or f"Key {idx}"
                        parsed_keys.append(
                            CloudApiKey(
                                id=kid,
                                label=label,
                                api_key=raw_secret,
                                enabled=bool(kitem.get("enabled", True)),
                                rpm_limit_enabled=bool(
                                    kitem.get("rpm_limit_enabled", prov_rpm_enabled)
                                ),
                                rpm_limit=int(kitem.get("rpm_limit", prov_rpm_limit)),
                                rpd_limit_enabled=bool(
                                    kitem.get("rpd_limit_enabled", prov_rpd_enabled)
                                ),
                                rpd_limit=(
                                    int(kitem["rpd_limit"])
                                    if kitem.get("rpd_limit") is not None
                                    else prov_rpd_limit
                                ),
                                daily_quota_remaining=(
                                    int(kitem["daily_quota_remaining"])
                                    if kitem.get("daily_quota_remaining") is not None
                                    else None
                                ),
                                quota_checked_at=(
                                    str(kitem["quota_checked_at"])
                                    if kitem.get("quota_checked_at") is not None
                                    else None
                                ),
                            )
                        )
                elif isinstance(item.get("api_key"), str) and item.get("api_key", "").strip():
                    migrated_legacy = True
                    parsed_keys.append(
                        CloudApiKey(
                            id="default",
                            label="Primary Key",
                            api_key=str(item["api_key"]).strip(),
                            enabled=True,
                            rpm_limit_enabled=prov_rpm_enabled,
                            rpm_limit=prov_rpm_limit,
                            rpd_limit_enabled=prov_rpd_enabled,
                            rpd_limit=prov_rpd_limit,
                        )
                    )

                rec = CloudProviderRecord(
                    id=str(item["id"]),
                    name=str(item.get("name") or preset.name),
                    preset=preset.id,
                    adapter=str(item.get("adapter") or preset.adapter),  # type: ignore[arg-type]
                    base_url=str(item.get("base_url") or preset.base_url),
                    api_keys=tuple(parsed_keys),
                    enabled=bool(item.get("enabled", True)),
                    rpm_limit_enabled=prov_rpm_enabled,
                    rpm_limit=prov_rpm_limit,
                    rpd_limit_enabled=prov_rpd_enabled,
                    rpd_limit=prov_rpd_limit,
                    redact_pii=bool(item.get("redact_pii", preset.default_redact_pii)),
                    anthropic_version=str(
                        item.get("anthropic_version") or DEFAULT_ANTHROPIC_VERSION
                    ),
                    extra_headers={
                        str(k): str(v) for k, v in (item.get("extra_headers") or {}).items()
                    },
                    catalog_pipeline=str(
                        item.get("catalog_pipeline")
                        or default_catalog_pipeline_for_preset(
                            preset.id, str(item.get("name") or preset.name)
                        )
                    ),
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
                supports_vision = bool(item.get("supports_vision", False))
                raw_cap = item.get("capability")
                capability: CloudCapabilityKind = (
                    raw_cap
                    if raw_cap in {"text", "text+vision"}
                    else ("text+vision" if supports_vision else "text")
                )
                raw_source = item.get("source")
                source: CloudModelSource = (
                    raw_source if raw_source in {"discovered", "manual"} else "manual"
                )
                raw_meta_source = item.get("metadata_source")
                metadata_source: CloudMetadataSource = (
                    raw_meta_source
                    if raw_meta_source in _ALLOWED_METADATA_SOURCES
                    else ("heuristic" if source == "discovered" else "manual")
                )
                priority_val = int(item.get("priority", 100))
                priority_override = bool(
                    item.get("priority_override", source == "manual" and priority_val != 100)
                )
                quality_val = int(item.get("quality_score", 50))
                user_overridden_score = bool(item.get("user_overridden_score", priority_override))
                auto_quality_val = int(item.get("auto_quality_score", quality_val))
                rec = CloudModelRecord(
                    id=str(item["id"]),
                    provider_id=pid,
                    display_name=str(
                        item.get("display_name") or item.get("model_id") or item["id"]
                    ),
                    model_id=str(item["model_id"]),
                    pool=str(item.get("pool") or "free"),  # type: ignore[arg-type]
                    priority=priority_val,
                    enabled=bool(item.get("enabled", True)),
                    context_window=int(item.get("context_window", 128000)),
                    max_output_tokens=int(item.get("max_output_tokens", 4096)),
                    input_cost_per_1m_usd=float(item.get("input_cost_per_1m_usd", 0.0)),
                    output_cost_per_1m_usd=float(item.get("output_cost_per_1m_usd", 0.0)),
                    supports_tools=bool(item.get("supports_tools", True)),
                    supports_vision=supports_vision,
                    allow_in_chat=bool(item.get("allow_in_chat", True)),
                    allow_in_consult=bool(item.get("allow_in_consult", True)),
                    capability=capability,
                    supports_reasoning=bool(item.get("supports_reasoning", False)),
                    quality_score=quality_val,
                    is_meta_router=bool(item.get("is_meta_router", False)),
                    provider_may_log=bool(item.get("provider_may_log", False)),
                    deprecated=bool(item.get("deprecated", False)),
                    deprecated_at=(
                        str(item["deprecated_at"])
                        if item.get("deprecated_at") is not None
                        else None
                    ),
                    last_error=(
                        str(item["last_error"]) if item.get("last_error") is not None else None
                    ),
                    source=source,
                    metadata_source=metadata_source,
                    priority_override=priority_override,
                    user_overridden_score=user_overridden_score,
                    auto_quality_score=max(0, min(100, auto_quality_val)),
                    temperature=(
                        float(item["temperature"]) if item.get("temperature") is not None else None
                    ),
                    top_p=float(item["top_p"]) if item.get("top_p") is not None else None,
                    top_k=int(item["top_k"]) if item.get("top_k") is not None else None,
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

            raw_sync = (
                raw.get("sync_settings") if isinstance(raw.get("sync_settings"), Mapping) else {}
            )
            interval_raw = int(
                raw_sync.get("auto_sync_interval_hours", DEFAULT_AUTO_SYNC_INTERVAL_HOURS)
            )
            if interval_raw not in ALLOWED_AUTO_SYNC_INTERVAL_HOURS:
                interval_raw = DEFAULT_AUTO_SYNC_INTERVAL_HOURS
            sync_settings = CloudSyncSettings(
                auto_sync_interval_hours=interval_raw,
                last_sync_at=(
                    str(raw_sync["last_sync_at"])
                    if raw_sync.get("last_sync_at") is not None
                    else None
                ),
            )

            self._providers = providers
            self._models = models
            self._budgets = budgets
            self._sync_settings = sync_settings
            if migrated_legacy:
                self._save_locked()
            else:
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
                "version": 2,
                "budgets": self._budgets.to_dict(),
                "sync_settings": self._sync_settings.to_dict(),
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

    def _next_key_id_locked(self, existing: Sequence[CloudApiKey], label: str | None) -> str:
        used = {k.id for k in existing}
        if label and label.strip():
            base = _slugify_token(label) or "key"
            if base not in used:
                return base
            idx = 2
            while f"{base}_{idx}" in used:
                idx += 1
            return f"{base}_{idx}"
        idx = 1
        while f"key_{idx}" in used:
            idx += 1
        return f"key_{idx}"

    def create_provider(
        self,
        *,
        preset: str = "custom",
        name: str | None = None,
        provider_id: str | None = None,
        adapter: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        api_keys: Sequence[Mapping[str, Any]] | None = None,
        enabled: bool = True,
        rpm_limit_enabled: bool | None = None,
        rpm_limit: int | None = None,
        rpd_limit_enabled: bool = False,
        rpd_limit: int | None = None,
        redact_pii: bool | None = None,
        anthropic_version: str | None = None,
        extra_headers: Mapping[str, Any] | None = None,
    ) -> CloudProviderRecord:
        """Create and persist a new cloud provider with 1+ API keys in the 0600 vault."""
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

            eff_rpm_enabled = (
                spec.default_rpm_limit_enabled if rpm_limit_enabled is None else rpm_limit_enabled
            )
            eff_rpm_limit = spec.default_rpm_limit if rpm_limit is None else rpm_limit
            validated = _validate_provider_fields(
                provider_id=resolved_id,
                name=resolved_name,
                preset=spec.id,
                adapter=adapter or spec.adapter,
                base_url=base_url if base_url is not None else spec.base_url,
                rpm_limit_enabled=eff_rpm_enabled,
                rpm_limit=eff_rpm_limit,
                rpd_limit_enabled=rpd_limit_enabled,
                rpd_limit=rpd_limit,
                redact_pii=spec.default_redact_pii if redact_pii is None else redact_pii,
                anthropic_version=anthropic_version or spec.default_anthropic_version,
                extra_headers=extra_headers,
            )

            built_keys: list[CloudApiKey] = []
            if api_keys is not None:
                for idx, raw_k in enumerate(api_keys, start=1):
                    kid = str(
                        raw_k.get("id")
                        or self._next_key_id_locked(built_keys, str(raw_k.get("label") or ""))
                    )
                    if any(existing_k.id == kid.strip().lower() for existing_k in built_keys):
                        raise CloudValidationError(f"Duplicate key id {kid!r}.")
                    built_keys.append(
                        _validate_api_key_fields(
                            key_id=kid,
                            label=str(raw_k.get("label") or f"Key {idx}"),
                            api_key=str(raw_k.get("api_key") or ""),
                            enabled=bool(raw_k.get("enabled", True)),
                            rpm_limit_enabled=bool(
                                raw_k.get("rpm_limit_enabled", validated["rpm_limit_enabled"])
                            ),
                            rpm_limit=int(raw_k.get("rpm_limit", validated["rpm_limit"])),
                            rpd_limit_enabled=bool(
                                raw_k.get("rpd_limit_enabled", validated["rpd_limit_enabled"])
                            ),
                            rpd_limit=raw_k.get("rpd_limit", validated["rpd_limit"]),
                        )
                    )
            if api_key is not None:
                if not api_key.strip() and not built_keys:
                    raise CloudValidationError("api_key must be non-empty.")
                if api_key.strip():
                    built_keys.insert(
                        0,
                        _validate_api_key_fields(
                            key_id="default"
                            if all(k.id != "default" for k in built_keys)
                            else self._next_key_id_locked(built_keys, "Primary Key"),
                            label="Primary Key",
                            api_key=api_key,
                            enabled=True,
                            rpm_limit_enabled=validated["rpm_limit_enabled"],
                            rpm_limit=validated["rpm_limit"],
                            rpd_limit_enabled=validated["rpd_limit_enabled"],
                            rpd_limit=validated["rpd_limit"],
                        ),
                    )
            if not built_keys and api_keys is None:
                raise CloudValidationError("api_key or api_keys must be provided.")

            now = _utc_now_iso()
            rec = CloudProviderRecord(
                id=validated["id"],
                name=validated["name"],
                preset=validated["preset"],
                adapter=validated["adapter"],
                base_url=validated["base_url"],
                api_keys=tuple(built_keys),
                enabled=bool(enabled),
                rpm_limit_enabled=validated["rpm_limit_enabled"],
                rpm_limit=validated["rpm_limit"],
                rpd_limit_enabled=validated["rpd_limit_enabled"],
                rpd_limit=validated["rpd_limit"],
                redact_pii=validated["redact_pii"],
                anthropic_version=validated["anthropic_version"],
                extra_headers=validated["extra_headers"],
                catalog_pipeline=default_catalog_pipeline_for_preset(spec.id, validated["name"]),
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

            next_keys = list(existing.api_keys)
            if api_key is not None:
                if next_keys:
                    first = next_keys[0]
                    next_keys[0] = _validate_api_key_fields(
                        key_id=first.id,
                        label=first.label,
                        api_key=api_key,
                        enabled=first.enabled,
                        rpm_limit_enabled=first.rpm_limit_enabled,
                        rpm_limit=first.rpm_limit,
                        rpd_limit_enabled=first.rpd_limit_enabled,
                        rpd_limit=first.rpd_limit,
                        daily_quota_remaining=first.daily_quota_remaining,
                        quota_checked_at=first.quota_checked_at,
                    )
                else:
                    next_keys.append(
                        _validate_api_key_fields(
                            key_id="default",
                            label="Primary Key",
                            api_key=api_key,
                            enabled=True,
                            rpm_limit_enabled=validated["rpm_limit_enabled"],
                            rpm_limit=validated["rpm_limit"],
                            rpd_limit_enabled=validated["rpd_limit_enabled"],
                            rpd_limit=validated["rpd_limit"],
                        )
                    )

            # Keep single-key defaults aligned when patching provider-level limits
            if (
                len(next_keys) == 1
                and any(
                    val is not None
                    for val in (rpm_limit_enabled, rpm_limit, rpd_limit_enabled, rpd_limit)
                )
                or (len(next_keys) == 1 and clear_rpd_limit)
            ):
                only = next_keys[0]
                next_keys[0] = replace(
                    only,
                    rpm_limit_enabled=validated["rpm_limit_enabled"],
                    rpm_limit=validated["rpm_limit"],
                    rpd_limit_enabled=validated["rpd_limit_enabled"],
                    rpd_limit=validated["rpd_limit"],
                )

            updated = CloudProviderRecord(
                id=existing.id,
                name=validated["name"],
                preset=existing.preset,
                adapter=validated["adapter"],
                base_url=validated["base_url"],
                api_keys=tuple(next_keys),
                enabled=existing.enabled if enabled is None else bool(enabled),
                rpm_limit_enabled=validated["rpm_limit_enabled"],
                rpm_limit=validated["rpm_limit"],
                rpd_limit_enabled=validated["rpd_limit_enabled"],
                rpd_limit=validated["rpd_limit"],
                redact_pii=validated["redact_pii"],
                anthropic_version=validated["anthropic_version"],
                extra_headers=validated["extra_headers"],
                catalog_pipeline=(
                    existing.catalog_pipeline
                    or default_catalog_pipeline_for_preset(existing.preset, validated["name"])
                ),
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

    def add_provider_key(
        self,
        provider_id: str,
        *,
        api_key: str,
        label: str | None = None,
        key_id: str | None = None,
        enabled: bool = True,
        rpm_limit_enabled: bool | None = None,
        rpm_limit: int | None = None,
        rpd_limit_enabled: bool | None = None,
        rpd_limit: int | None = None,
    ) -> tuple[CloudApiKey, bool]:
        """Add an API key to a provider pool. Returns (new_key, is_first_enabled_key)."""
        with self._lock:
            provider = self.get_provider(provider_id)
            had_enabled_key = any(k.enabled and k.api_key.strip() for k in provider.api_keys)
            resolved_label = (
                label.strip() if label and label.strip() else f"Key {len(provider.api_keys) + 1}"
            )
            if key_id is not None and key_id.strip():
                resolved_kid = key_id.strip().lower()
                if provider.get_key(resolved_kid) is not None:
                    raise CloudValidationError(
                        f"API key {resolved_kid!r} already exists on provider {provider.id!r}."
                    )
            else:
                resolved_kid = self._next_key_id_locked(provider.api_keys, label)

            new_key = _validate_api_key_fields(
                key_id=resolved_kid,
                label=resolved_label,
                api_key=api_key,
                enabled=enabled,
                rpm_limit_enabled=(
                    provider.rpm_limit_enabled if rpm_limit_enabled is None else rpm_limit_enabled
                ),
                rpm_limit=provider.rpm_limit if rpm_limit is None else rpm_limit,
                rpd_limit_enabled=(
                    provider.rpd_limit_enabled if rpd_limit_enabled is None else rpd_limit_enabled
                ),
                rpd_limit=provider.rpd_limit if rpd_limit is None else rpd_limit,
            )
            updated = replace(
                provider,
                api_keys=(*provider.api_keys, new_key),
                updated_at=_utc_now_iso(),
            )
            self._providers[provider.id] = updated
            self._save_locked()
            return new_key, (not had_enabled_key and new_key.enabled)

    def update_provider_key(
        self,
        provider_id: str,
        key_id: str,
        *,
        label: str | None = None,
        api_key: str | None = None,
        enabled: bool | None = None,
        rpm_limit_enabled: bool | None = None,
        rpm_limit: int | None = None,
        rpd_limit_enabled: bool | None = None,
        rpd_limit: int | None = None,
        clear_rpd_limit: bool = False,
        daily_quota_remaining: int | None = None,
        quota_checked_at: str | None = None,
        clear_quota: bool = False,
    ) -> CloudApiKey:
        """Patch an existing API key entry in a provider's pool."""
        with self._lock:
            provider = self.get_provider(provider_id)
            clean_kid = key_id.strip().lower()
            target_idx = -1
            for idx, item in enumerate(provider.api_keys):
                if item.id == clean_kid:
                    target_idx = idx
                    break
            if target_idx < 0:
                raise CloudApiKeyNotFoundError(
                    f"Unknown API key {key_id!r} on provider {provider.id!r}."
                )
            existing = provider.api_keys[target_idx]
            next_rpd = (
                None
                if clear_rpd_limit
                else (rpd_limit if rpd_limit is not None else existing.rpd_limit)
            )
            next_quota = (
                None
                if clear_quota
                else (
                    daily_quota_remaining
                    if daily_quota_remaining is not None
                    else existing.daily_quota_remaining
                )
            )
            next_checked = (
                None
                if clear_quota
                else (
                    quota_checked_at if quota_checked_at is not None else existing.quota_checked_at
                )
            )
            patched = _validate_api_key_fields(
                key_id=existing.id,
                label=label if label is not None else existing.label,
                api_key=api_key if api_key is not None else existing.api_key,
                enabled=existing.enabled if enabled is None else bool(enabled),
                rpm_limit_enabled=(
                    existing.rpm_limit_enabled
                    if rpm_limit_enabled is None
                    else bool(rpm_limit_enabled)
                ),
                rpm_limit=existing.rpm_limit if rpm_limit is None else rpm_limit,
                rpd_limit_enabled=(
                    existing.rpd_limit_enabled
                    if rpd_limit_enabled is None
                    else bool(rpd_limit_enabled)
                ),
                rpd_limit=next_rpd,
                daily_quota_remaining=next_quota,
                quota_checked_at=next_checked,
            )
            keys_list = list(provider.api_keys)
            keys_list[target_idx] = patched
            self._providers[provider.id] = replace(
                provider,
                api_keys=tuple(keys_list),
                updated_at=_utc_now_iso(),
            )
            self._save_locked()
            return patched

    def delete_provider_key(self, provider_id: str, key_id: str) -> bool:
        """Delete an API key from a provider pool and refresh DLP secrets."""
        with self._lock:
            provider = self.get_provider(provider_id)
            clean_kid = key_id.strip().lower()
            remaining = [k for k in provider.api_keys if k.id != clean_kid]
            if len(remaining) == len(provider.api_keys):
                raise CloudApiKeyNotFoundError(
                    f"Unknown API key {key_id!r} on provider {provider.id!r}."
                )
            self._providers[provider.id] = replace(
                provider,
                api_keys=tuple(remaining),
                updated_at=_utc_now_iso(),
            )
            self._save_locked()
            return True

    def list_models(
        self,
        *,
        provider_id: str | None = None,
        enabled_only: bool = False,
    ) -> list[CloudModelRecord]:
        """List cloud models sorted by (priority_override desc, priority asc, quality desc, id)."""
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
                    and not m.deprecated
                    and (prov := self._providers.get(m.provider_id)) is not None
                    and prov.enabled
                ]
            items.sort(
                key=lambda m: (
                    1 if m.is_meta_router else 0,
                    0 if m.priority_override else 1,
                    m.priority if m.priority_override else -m.quality_score,
                    m.priority,
                    m.id,
                )
            )
            return items

    def get_model(self, model_slug: str) -> CloudModelRecord:
        """Return a cloud model by canonical slug or raise CloudModelNotFoundError."""
        with self._lock:
            rec = self._models.get(model_slug.strip().lower())
            if rec is None:
                raise CloudModelNotFoundError(f"Unknown cloud model: {model_slug!r}")
            return rec

    def _build_model_record_locked(
        self,
        *,
        provider: CloudProviderRecord,
        model_id: str,
        display_name: str | None = None,
        model_key: str | None = None,
        pool: str | None = None,
        priority: int | None = None,
        enabled: bool = True,
        context_window: int = 128000,
        max_output_tokens: int = 4096,
        input_cost_per_1m_usd: float = 0.0,
        output_cost_per_1m_usd: float = 0.0,
        supports_tools: bool = True,
        supports_vision: bool = False,
        allow_in_chat: bool = True,
        allow_in_consult: bool = True,
        capability: str | None = None,
        supports_reasoning: bool = False,
        quality_score: int = 50,
        is_meta_router: bool = False,
        provider_may_log: bool = False,
        source: str = "manual",
        metadata_source: str | None = None,
        priority_override: bool | None = None,
        user_overridden_score: bool | None = None,
        auto_quality_score: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        top_k: int | None = None,
    ) -> CloudModelRecord:
        preset = CLOUD_PROVIDER_PRESETS.get(provider.preset)
        resolved_pool = pool or (preset.default_pool if preset else "free")
        resolved_display = (display_name or model_id).strip()
        resolved_cap = (
            capability if capability is not None else ("text+vision" if supports_vision else "text")
        )
        resolved_vision = bool(supports_vision) or resolved_cap == "text+vision"
        if resolved_vision and resolved_cap == "text":
            resolved_cap = "text+vision"
        resolved_priority = 100 if priority is None else priority
        resolved_override = (
            priority_override
            if priority_override is not None
            else (priority is not None and source == "manual")
        )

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
            priority=resolved_priority,
            context_window=context_window,
            max_output_tokens=max_output_tokens,
            input_cost_per_1m_usd=input_cost_per_1m_usd,
            output_cost_per_1m_usd=output_cost_per_1m_usd,
            capability=resolved_cap,
            quality_score=quality_score,
            source=source,
        )
        now = _utc_now_iso()
        resolved_meta_source: CloudMetadataSource = (
            metadata_source  # type: ignore[assignment]
            if metadata_source in _ALLOWED_METADATA_SOURCES
            else ("heuristic" if validated["source"] == "discovered" else "manual")
        )
        resolved_auto_q = (
            max(0, min(100, int(auto_quality_score)))
            if auto_quality_score is not None
            else validated["quality_score"]
        )
        resolved_user_overridden = (
            bool(user_overridden_score)
            if user_overridden_score is not None
            else bool(resolved_override)
        )
        return CloudModelRecord(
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
            supports_vision=resolved_vision,
            allow_in_chat=bool(allow_in_chat),
            allow_in_consult=bool(allow_in_consult),
            capability=validated["capability"],
            supports_reasoning=bool(supports_reasoning),
            quality_score=validated["quality_score"],
            is_meta_router=bool(is_meta_router),
            provider_may_log=bool(provider_may_log),
            deprecated=False,
            deprecated_at=None,
            last_error=None,
            source=validated["source"],
            metadata_source=resolved_meta_source,
            priority_override=bool(resolved_override),
            user_overridden_score=resolved_user_overridden,
            auto_quality_score=resolved_auto_q,
            temperature=float(temperature) if temperature is not None else None,
            top_p=float(top_p) if top_p is not None else None,
            top_k=int(top_k) if top_k is not None else None,
            created_at=now,
            updated_at=now,
        )

    def create_model(
        self,
        *,
        provider_id: str,
        model_id: str,
        display_name: str | None = None,
        model_key: str | None = None,
        pool: str | None = None,
        priority: int | None = None,
        enabled: bool = True,
        context_window: int = 128000,
        max_output_tokens: int = 4096,
        input_cost_per_1m_usd: float = 0.0,
        output_cost_per_1m_usd: float = 0.0,
        supports_tools: bool = True,
        supports_vision: bool = False,
        allow_in_chat: bool = True,
        allow_in_consult: bool = True,
        capability: str | None = None,
        supports_reasoning: bool = False,
        quality_score: int = 50,
        is_meta_router: bool = False,
        provider_may_log: bool = False,
        source: str = "manual",
        metadata_source: str | None = None,
        priority_override: bool | None = None,
        user_overridden_score: bool | None = None,
        auto_quality_score: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        top_k: int | None = None,
    ) -> CloudModelRecord:
        """Register a new cloud model under an existing provider."""
        with self._lock:
            provider = self.get_provider(provider_id)
            rec = self._build_model_record_locked(
                provider=provider,
                model_id=model_id,
                display_name=display_name,
                model_key=model_key,
                pool=pool,
                priority=priority,
                enabled=enabled,
                context_window=context_window,
                max_output_tokens=max_output_tokens,
                input_cost_per_1m_usd=input_cost_per_1m_usd,
                output_cost_per_1m_usd=output_cost_per_1m_usd,
                supports_tools=supports_tools,
                supports_vision=supports_vision,
                allow_in_chat=allow_in_chat,
                allow_in_consult=allow_in_consult,
                capability=capability,
                supports_reasoning=supports_reasoning,
                quality_score=quality_score,
                is_meta_router=is_meta_router,
                provider_may_log=provider_may_log,
                source=source,
                metadata_source=metadata_source,
                priority_override=priority_override,
                user_overridden_score=user_overridden_score,
                auto_quality_score=auto_quality_score,
                temperature=temperature,
                top_p=top_p,
                top_k=top_k,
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
        capability: str | None = None,
        supports_reasoning: bool | None = None,
        quality_score: int | None = None,
        is_meta_router: bool | None = None,
        provider_may_log: bool | None = None,
        deprecated: bool | None = None,
        deprecated_at: str | None = None,
        last_error: str | None = None,
        clear_deprecated: bool = False,
        priority_override: bool | None = None,
        reset_score_override: bool = False,
        metadata_source: str | None = None,
        user_overridden_score: bool | None = None,
        auto_quality_score: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        top_k: int | None = None,
    ) -> CloudModelRecord:
        """Patch an existing cloud model (e.g., rename upstream model_id, toggle enabled)."""
        with self._lock:
            existing = self.get_model(model_slug)
            next_vision = (
                existing.supports_vision if supports_vision is None else bool(supports_vision)
            )
            if capability is not None:
                next_cap = capability
                next_vision = next_cap == "text+vision"
            elif supports_vision is not None:
                next_cap = "text+vision" if next_vision else "text"
            else:
                next_cap = existing.capability

            if reset_score_override:
                next_priority = 100
                next_override = False
                next_quality = existing.auto_quality_score
                next_user_overridden = False
            else:
                next_priority = priority if priority is not None else existing.priority
                next_override = (
                    priority_override
                    if priority_override is not None
                    else (True if priority is not None else existing.priority_override)
                )
                next_quality = (
                    quality_score if quality_score is not None else existing.quality_score
                )
                next_user_overridden = (
                    bool(user_overridden_score)
                    if user_overridden_score is not None
                    else (
                        True
                        if (priority is not None or quality_score is not None)
                        else existing.user_overridden_score
                    )
                )

            next_enabled = existing.enabled if enabled is None else bool(enabled)
            if (
                clear_deprecated
                or (deprecated is False)
                or (enabled is True and existing.deprecated)
            ):
                next_deprecated = False
                next_deprecated_at = None
                next_last_error = last_error if last_error is not None else None
            elif deprecated is True:
                next_deprecated = True
                next_deprecated_at = deprecated_at or existing.deprecated_at or _utc_now_iso()
                next_last_error = last_error if last_error is not None else existing.last_error
                next_enabled = False
            else:
                next_deprecated = existing.deprecated
                next_deprecated_at = (
                    deprecated_at if deprecated_at is not None else existing.deprecated_at
                )
                next_last_error = last_error if last_error is not None else existing.last_error

            validated = _validate_model_fields(
                slug=existing.id,
                provider_id=existing.provider_id,
                display_name=(display_name if display_name is not None else existing.display_name),
                model_id=model_id if model_id is not None else existing.model_id,
                pool=pool if pool is not None else existing.pool,
                priority=next_priority,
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
                capability=next_cap,
                quality_score=next_quality,
                source=existing.source,
            )
            resolved_meta_source: CloudMetadataSource = (
                metadata_source  # type: ignore[assignment]
                if metadata_source in _ALLOWED_METADATA_SOURCES
                else existing.metadata_source
            )
            resolved_auto_q = (
                max(0, min(100, int(auto_quality_score)))
                if auto_quality_score is not None
                else existing.auto_quality_score
            )
            updated = CloudModelRecord(
                id=existing.id,
                provider_id=existing.provider_id,
                display_name=validated["display_name"],
                model_id=validated["model_id"],
                pool=validated["pool"],
                priority=validated["priority"],
                enabled=next_enabled,
                context_window=validated["context_window"],
                max_output_tokens=validated["max_output_tokens"],
                input_cost_per_1m_usd=validated["input_cost_per_1m_usd"],
                output_cost_per_1m_usd=validated["output_cost_per_1m_usd"],
                supports_tools=(
                    existing.supports_tools if supports_tools is None else bool(supports_tools)
                ),
                supports_vision=next_vision,
                allow_in_chat=(
                    existing.allow_in_chat if allow_in_chat is None else bool(allow_in_chat)
                ),
                allow_in_consult=(
                    existing.allow_in_consult
                    if allow_in_consult is None
                    else bool(allow_in_consult)
                ),
                capability=validated["capability"],
                supports_reasoning=(
                    existing.supports_reasoning
                    if supports_reasoning is None
                    else bool(supports_reasoning)
                ),
                quality_score=validated["quality_score"],
                is_meta_router=(
                    existing.is_meta_router if is_meta_router is None else bool(is_meta_router)
                ),
                provider_may_log=(
                    existing.provider_may_log
                    if provider_may_log is None
                    else bool(provider_may_log)
                ),
                deprecated=next_deprecated,
                deprecated_at=next_deprecated_at,
                last_error=next_last_error,
                source=existing.source,
                metadata_source=resolved_meta_source,
                priority_override=next_override,
                user_overridden_score=next_user_overridden,
                auto_quality_score=resolved_auto_q,
                temperature=existing.temperature if temperature is None else float(temperature),
                top_p=existing.top_p if top_p is None else float(top_p),
                top_k=existing.top_k if top_k is None else int(top_k),
                created_at=existing.created_at,
                updated_at=_utc_now_iso(),
            )
            self._models[existing.id] = updated
            self._save_locked()
            return updated

    def deprecate_model(self, model_slug: str, *, error: str | None = None) -> CloudModelRecord:
        """Mark a cloud model deprecated, disable it, and persist to the 0600 vault."""
        return self.update_model(
            model_slug,
            enabled=False,
            deprecated=True,
            deprecated_at=_utc_now_iso(),
            last_error=error,
        )

    def clear_model_deprecation(self, model_slug: str, *, enable: bool = True) -> CloudModelRecord:
        """Clear deprecation flags on a model (used on explicit /reset)."""
        return self.update_model(
            model_slug,
            enabled=True if enable else None,
            clear_deprecated=True,
        )

    def prune_deprecated_models(self) -> list[str]:
        """Delete all models marked deprecated=True and return their slugs."""
        with self._lock:
            to_delete = [slug for slug, m in self._models.items() if m.deprecated]
            if not to_delete:
                return []
            for slug in to_delete:
                del self._models[slug]
            self._save_locked()
            return to_delete

    def upsert_discovered_models(
        self,
        provider_id: str,
        discovered: Sequence[Mapping[str, Any]],
        *,
        catalog_pipeline: str | None = None,
    ) -> tuple[int, int, int]:
        """Atomically reconcile discovered free models for provider_id.

        Preserves user manual enabled/priority/quality overrides on existing models, updates
        metadata on discovered models, and marks vanished discovered models deprecated
        without ever touching source='manual' models.
        Returns (added, updated, deprecated).
        """
        with self._lock:
            provider = self.get_provider(provider_id)
            existing_by_mid: dict[str, CloudModelRecord] = {
                m.model_id: m for m in self._models.values() if m.provider_id == provider.id
            }
            seen_mids: set[str] = set()
            added = 0
            updated = 0
            deprecated_count = 0
            now = _utc_now_iso()

            if catalog_pipeline is not None and catalog_pipeline.strip():
                self._providers[provider.id] = replace(
                    provider,
                    catalog_pipeline=catalog_pipeline.strip(),
                    updated_at=now,
                )

            for item in discovered:
                mid = str(item["model_id"]).strip()
                if not mid or mid in seen_mids:
                    continue
                seen_mids.add(mid)
                cap = str(item.get("capability") or "text")
                supports_vision = bool(item.get("supports_vision", cap == "text+vision"))
                if supports_vision:
                    cap = "text+vision"
                supports_tools = bool(item.get("supports_tools", True))
                supports_reasoning = bool(item.get("supports_reasoning", False))
                context_window = max(1024, int(item.get("context_window") or 128000))
                max_output_tokens = max(1, int(item.get("max_output_tokens") or 4096))
                quality_score = max(0, min(100, int(item.get("quality_score") or 50)))
                auto_quality_score = max(
                    0, min(100, int(item.get("auto_quality_score", quality_score)))
                )
                raw_meta_src = str(item.get("metadata_source") or "heuristic")
                metadata_source: CloudMetadataSource = (
                    raw_meta_src  # type: ignore[assignment]
                    if raw_meta_src in _ALLOWED_METADATA_SOURCES
                    else "heuristic"
                )
                is_meta_router = bool(item.get("is_meta_router", False))
                provider_may_log = bool(item.get("provider_may_log", False))
                display_name = str(item.get("display_name") or mid).strip() or mid

                existing = existing_by_mid.get(mid)
                if existing is not None:
                    was_deprecated_discovered = (
                        existing.deprecated and existing.source == "discovered"
                    )
                    keep_score = existing.user_overridden_score or existing.priority_override
                    next_rec = replace(
                        existing,
                        display_name=(
                            display_name
                            if existing.source == "discovered"
                            else existing.display_name
                        ),
                        context_window=context_window,
                        max_output_tokens=max_output_tokens,
                        supports_tools=supports_tools,
                        supports_vision=supports_vision,
                        capability=cap,  # type: ignore[arg-type]
                        supports_reasoning=supports_reasoning,
                        quality_score=(existing.quality_score if keep_score else quality_score),
                        auto_quality_score=auto_quality_score,
                        metadata_source=(
                            metadata_source
                            if existing.source == "discovered"
                            else existing.metadata_source
                        ),
                        is_meta_router=is_meta_router,
                        provider_may_log=provider_may_log,
                        enabled=True if was_deprecated_discovered else existing.enabled,
                        deprecated=False if was_deprecated_discovered else existing.deprecated,
                        deprecated_at=(
                            None if was_deprecated_discovered else existing.deprecated_at
                        ),
                        last_error=None if was_deprecated_discovered else existing.last_error,
                        updated_at=now,
                    )
                    self._models[existing.id] = next_rec
                    updated += 1
                else:
                    rec = self._build_model_record_locked(
                        provider=provider,
                        model_id=mid,
                        display_name=display_name,
                        pool="free",
                        priority=100,
                        enabled=True,
                        context_window=context_window,
                        max_output_tokens=max_output_tokens,
                        input_cost_per_1m_usd=0.0,
                        output_cost_per_1m_usd=0.0,
                        supports_tools=supports_tools,
                        supports_vision=supports_vision,
                        allow_in_chat=True,
                        allow_in_consult=True,
                        capability=cap,
                        supports_reasoning=supports_reasoning,
                        quality_score=quality_score,
                        is_meta_router=is_meta_router,
                        provider_may_log=provider_may_log,
                        source="discovered",
                        metadata_source=metadata_source,
                        priority_override=False,
                        user_overridden_score=False,
                        auto_quality_score=auto_quality_score,
                    )
                    self._models[rec.id] = rec
                    added += 1

            for existing in list(self._models.values()):
                if existing.provider_id != provider.id:
                    continue
                if existing.source != "discovered":
                    continue
                if existing.model_id in seen_mids:
                    continue
                if not existing.deprecated:
                    self._models[existing.id] = replace(
                        existing,
                        enabled=False,
                        deprecated=True,
                        deprecated_at=now,
                        last_error="Removed from provider live catalog.",
                        updated_at=now,
                    )
                    deprecated_count += 1

            self._save_locked()
            return added, updated, deprecated_count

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

    def get_sync_settings(self) -> CloudSyncSettings:
        """Return global periodic auto-sync settings."""
        with self._lock:
            return self._sync_settings

    def update_sync_settings(
        self,
        *,
        auto_sync_interval_hours: int | None = None,
        last_sync_at: str | None = None,
    ) -> CloudSyncSettings:
        """Update and persist global periodic auto-sync settings."""
        with self._lock:
            next_interval = (
                self._sync_settings.auto_sync_interval_hours
                if auto_sync_interval_hours is None
                else auto_sync_interval_hours
            )
            if (
                isinstance(next_interval, bool)
                or not isinstance(next_interval, int)
                or next_interval not in ALLOWED_AUTO_SYNC_INTERVAL_HOURS
            ):
                raise CloudValidationError(
                    "auto_sync_interval_hours must be one of 0, 1, 6, 12, or 24."
                )
            next_last = (
                last_sync_at if last_sync_at is not None else self._sync_settings.last_sync_at
            )
            self._sync_settings = CloudSyncSettings(
                auto_sync_interval_hours=next_interval,
                last_sync_at=next_last,
            )
            self._save_locked()
            return self._sync_settings
