"""Live cloud model auto-discovery, text/vision classification, quality ranking & 6h auto-sync."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from assistant_agent.cloud.registry import (
    DEFAULT_ANTHROPIC_VERSION,
    CloudApiKey,
    CloudCapabilityKind,
    CloudProviderRecord,
    CloudProviderRegistry,
)
from assistant_agent.memory.dlp import redact_secrets

logger = logging.getLogger(__name__)

DEFAULT_DISCOVERY_TIMEOUT_SECONDS = 25.0
AUTO_SYNC_POLL_INTERVAL_SECONDS = 60.0

_EXCLUDED_NON_CHAT_TOKENS: tuple[str, ...] = (
    "embed",
    "embedding",
    "rerank",
    "riva",
    "whisper",
    "tts",
    "asr",
    "stt",
    "transcrib",
    "moderation",
    "guard",
    "shield",
    "safeguard",
    "imagen",
    "image-gen",
    "dall-e",
    "flux",
    "sdxl",
    "stable-diffusion",
    "sora",
    "veo",
    "lyria",
    "audio",
    "speech",
    "realtime",
    "aqa",
    "nvclip",
    "nemoretriever",
    "bge-",
    "e5-",
    "deplot",
    "kosmos",
    "paligemma",
    "streampetr",
    "cosmos",
    "robotics",
    "paddleocr",
    "nemotron-parse",
)

_LIVE_ONLY_RE = re.compile(r"(?:^|[-_/])live(?:$|[-_/])")
_PARAM_SIZE_RE = re.compile(r"(?:^|[-_/:\s])(\d+(?:\.\d+)?)\s*b(?:$|[-_/:\s])")


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _is_zero_price(val: Any) -> bool:
    if val is None:
        return False
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val) == 0.0
    if isinstance(val, str):
        cleaned = val.strip()
        if not cleaned:
            return False
        try:
            return float(cleaned) == 0.0
        except ValueError:
            return False
    return False


def _is_excluded_non_chat_model(model_id: str, display_name: str = "") -> bool:
    hay = f"{model_id} {display_name}".lower()
    if any(tok in hay for tok in _EXCLUDED_NON_CHAT_TOKENS):
        return True
    return bool(_LIVE_ONLY_RE.search(model_id.lower()))


def _extract_param_billions(text: str) -> float | None:
    matches = _PARAM_SIZE_RE.findall(text.lower())
    if not matches:
        return None
    nums: list[float] = []
    for raw in matches:
        try:
            nums.append(float(raw))
        except ValueError:
            continue
    return max(nums) if nums else None


def classify_capability(
    model_id: str,
    *,
    display_name: str = "",
    input_modalities: Sequence[str] = (),
) -> CloudCapabilityKind:
    """Classify a chat model as 'text' or 'text+vision'."""
    mods = {str(m).strip().lower() for m in input_modalities if isinstance(m, str)}
    if "image" in mods or "vision" in mods:
        return "text+vision"
    if mods and mods == {"text"}:
        return "text"

    hay = f"{model_id} {display_name}".lower()
    vision_markers = (
        "-vl",
        "_vl",
        "vl-",
        "vision",
        "multimodal",
        "pixtral",
        "llava",
        "internvl",
        "super-vl",
        "qwen2.5-vl",
        "qwen3-vl",
        "qwen-vl",
        "llama-4-scout",
        "llama-4-maverick",
        "gemini-1.5",
        "gemini-2",
        "gemini-3",
        "gemini-4",
        "gemma-3-4b",
        "gemma-3-12b",
        "gemma-3-27b",
        "gemma-4",
        "gpt-4o",
        "gpt-5",
        "gpt-6",
        "claude-3",
        "claude-4",
        "claude-sonnet",
        "claude-opus",
        "claude-haiku",
        "claude-fable",
    )
    if any(marker in hay for marker in vision_markers):
        return "text+vision"
    return "text"


def score_model_quality(
    model_id: str,
    *,
    display_name: str = "",
    supports_vision: bool = False,
    supports_reasoning: bool = False,
) -> tuple[int, bool]:
    """Return deterministic (quality_score 0..100, is_meta_router) for a cloud chat model."""
    mid = model_id.strip().lower()
    hay = f"{mid} {display_name.strip().lower()}"

    if mid == "openrouter/free":
        return 5, True

    param_b = _extract_param_billions(hay)

    # Tier S (85-100): flagship reasoning & frontier models
    if any(
        tok in hay
        for tok in (
            "deepseek-r1",
            "deepseek-v4-pro",
            "gpt-5",
            "gpt-6",
            "claude-opus",
            "gemini-2.5-pro",
            "gemini-3-pro",
            "gemini-4-carbon",
            "gemini-4-neon",
            "nemotron-3-ultra",
        )
    ):
        return 95, False
    if any(
        tok in hay
        for tok in (
            "qwq",
            "o3",
            "o4",
            "claude-sonnet",
            "claude-fable",
            "405b",
            "397b",
            "480b",
            "671b",
        )
    ) or (param_b is not None and param_b >= 350):
        return 90, False

    # Tier B check for explicit flash-lite BEFORE general gemini-flash Tier A match
    if any(tok in hay for tok in ("flash-lite", "haiku", "lightning")):
        return 52, False

    # Tier A (65-84): large strong general / coding / VLM models
    if any(
        tok in hay
        for tok in (
            "super-vl",
            "gemini-4-hydrogen",
            "gemini-2.5-flash",
            "gemini-2.0-flash",
            "gemini-3-flash",
            "gemini-flash",
            "gemma-4-31b",
            "gpt-4o",
            "deepseek-v4-flash",
            "deepseek-v3",
            "llama-4-maverick",
        )
    ):
        return 78, False
    if "coder" in hay and (param_b is None or param_b >= 30):
        return 76, False
    if param_b is not None and 65 <= param_b < 350:
        score = 72 + min(10, int((param_b - 65) / 20))
        if supports_vision:
            score = min(84, score + 2)
        return score, False

    # Tier B (40-64): mid-size fast models (14b-32b, mini, etc.)
    if any(tok in hay for tok in ("gemma-4-26b", "mini", "llama-4-scout")):
        return 50, False
    if param_b is not None and 12 <= param_b < 65:
        score = 44 + min(18, int((param_b - 12) / 2))
        if "coder" in hay or supports_reasoning:
            score = min(64, score + 3)
        return score, False

    # Tier C (10-39): small edge models (<= 9b, nano, tiny, 1.7b)
    if any(tok in hay for tok in ("nano", "tiny")) or (param_b is not None and param_b <= 9.5):
        if param_b is not None and param_b <= 2.5:
            return 18, False
        if "nano" in hay or "tiny" in hay:
            return 22, False
        return 30, False

    base = 50
    if supports_reasoning:
        base += 5
    if supports_vision:
        base += 3
    return min(64, base), False


@dataclass(frozen=True, slots=True)
class CloudProviderSyncResult:
    """Result summary of syncing a single cloud provider's live catalog & quota."""

    provider_id: str
    added: int = 0
    updated: int = 0
    deprecated: int = 0
    quota_checked: bool = False
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize sync result for API responses."""
        return {
            "provider_id": self.provider_id,
            "added": self.added,
            "updated": self.updated,
            "deprecated": self.deprecated,
            "quota_checked": self.quota_checked,
            "error": self.error,
        }


@dataclass(frozen=True, slots=True)
class CloudSyncAllResult:
    """Result summary of syncing all enabled cloud providers."""

    results: tuple[CloudProviderSyncResult, ...]
    total_added: int
    total_updated: int
    total_deprecated: int
    last_sync_at: str | None

    def to_dict(self) -> dict[str, Any]:
        """Serialize bulk sync result for API responses."""
        return {
            "results": [r.to_dict() for r in self.results],
            "total_added": self.total_added,
            "total_updated": self.total_updated,
            "total_deprecated": self.total_deprecated,
            "last_sync_at": self.last_sync_at,
        }


def _parse_openrouter_models(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw_items = payload.get("data")
    if not isinstance(raw_items, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, Mapping):
            continue
        mid = str(item.get("id") or "").strip()
        if not mid:
            continue
        is_meta = mid == "openrouter/free"
        pricing = item.get("pricing") if isinstance(item.get("pricing"), Mapping) else {}
        is_free_price = _is_zero_price(pricing.get("prompt")) and _is_zero_price(
            pricing.get("completion")
        )
        if not (is_meta or is_free_price or mid.endswith(":free")):
            continue

        display_name = str(item.get("name") or mid).strip() or mid
        if not is_meta and _is_excluded_non_chat_model(mid, display_name):
            continue

        arch = item.get("architecture") if isinstance(item.get("architecture"), Mapping) else {}
        in_mods = [
            str(m).strip().lower()
            for m in (arch.get("input_modalities") or [])
            if isinstance(m, str)
        ]
        out_mods = [
            str(m).strip().lower()
            for m in (arch.get("output_modalities") or [])
            if isinstance(m, str)
        ]
        if out_mods and "text" not in out_mods:
            continue
        if in_mods and "text" not in in_mods:
            continue

        capability = classify_capability(mid, display_name=display_name, input_modalities=in_mods)
        supports_vision = capability == "text+vision"

        supported_params = [
            str(p).strip().lower()
            for p in (item.get("supported_parameters") or [])
            if isinstance(p, str)
        ]
        if supported_params:
            supports_tools = "tools" in supported_params
            supports_reasoning = any(
                p in supported_params for p in ("reasoning", "include_reasoning")
            )
        else:
            supports_tools = True
            supports_reasoning = any(
                tok in mid.lower() for tok in ("r1", "qwq", "thinking", "reasoner")
            )

        context_window = max(1024, int(item.get("context_length") or 128000))
        top_prov = item.get("top_provider") if isinstance(item.get("top_provider"), Mapping) else {}
        raw_max_out = top_prov.get("max_completion_tokens") or item.get("max_output_tokens") or 4096
        max_output_tokens = max(1, int(raw_max_out))
        quality_score, is_meta_router = score_model_quality(
            mid,
            display_name=display_name,
            supports_vision=supports_vision,
            supports_reasoning=supports_reasoning,
        )
        out.append(
            {
                "model_id": mid,
                "display_name": display_name,
                "capability": capability,
                "supports_vision": supports_vision,
                "supports_tools": supports_tools,
                "supports_reasoning": supports_reasoning,
                "context_window": context_window,
                "max_output_tokens": max_output_tokens,
                "quality_score": quality_score,
                "is_meta_router": is_meta_router,
                "provider_may_log": True,
            }
        )
    return out


def _parse_gemini_models(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw_items = payload.get("models")
    if not isinstance(raw_items, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, Mapping):
            continue
        methods = [
            str(m).strip()
            for m in (item.get("supportedGenerationMethods") or [])
            if isinstance(m, str)
        ]
        if "generateContent" not in methods:
            continue
        raw_name = str(item.get("name") or "").strip()
        mid = raw_name[len("models/") :] if raw_name.startswith("models/") else raw_name
        if not mid:
            continue
        display_name = str(item.get("displayName") or mid).strip() or mid
        if _is_excluded_non_chat_model(mid, display_name):
            continue

        capability = classify_capability(mid, display_name=display_name)
        supports_vision = capability == "text+vision"
        mid_low = mid.lower()
        supports_tools = "gemma" not in mid_low or "gemma-4" in mid_low
        supports_reasoning = bool(item.get("thinking")) or any(
            tok in mid_low for tok in ("thinking", "2.5", "3-", "4-", "carbon", "neon", "pro")
        )
        context_window = max(1024, int(item.get("inputTokenLimit") or 128000))
        max_output_tokens = max(1, int(item.get("outputTokenLimit") or 8192))
        quality_score, is_meta_router = score_model_quality(
            mid,
            display_name=display_name,
            supports_vision=supports_vision,
            supports_reasoning=supports_reasoning,
        )
        out.append(
            {
                "model_id": mid,
                "display_name": display_name,
                "capability": capability,
                "supports_vision": supports_vision,
                "supports_tools": supports_tools,
                "supports_reasoning": supports_reasoning,
                "context_window": context_window,
                "max_output_tokens": max_output_tokens,
                "quality_score": quality_score,
                "is_meta_router": is_meta_router,
                "provider_may_log": False,
            }
        )
    return out


def _parse_openai_compatible_models(
    payload: Mapping[str, Any],
    *,
    preset: str,
) -> list[dict[str, Any]]:
    raw_items = payload.get("data")
    if not isinstance(raw_items, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, Mapping):
            continue
        mid = str(item.get("id") or "").strip()
        if not mid:
            continue
        display_name = str(item.get("display_name") or item.get("name") or mid).strip() or mid
        if _is_excluded_non_chat_model(mid, display_name):
            continue
        if preset == "groq" and "whisper" in mid.lower():
            continue

        raw_mods = item.get("input_modalities") or item.get("modalities") or []
        in_mods = [str(m).strip().lower() for m in raw_mods if isinstance(m, str)]
        capability = classify_capability(mid, display_name=display_name, input_modalities=in_mods)
        supports_vision = capability == "text+vision"
        mid_low = mid.lower()
        supports_reasoning = any(
            tok in mid_low for tok in ("r1", "qwq", "thinking", "reasoner", "ultra", "o3", "o4")
        )
        supports_tools = True
        raw_ctx = item.get("context_length") or item.get("context_window") or 128000
        context_window = max(1024, int(raw_ctx))
        max_output_tokens = max(1, int(item.get("max_output_tokens") or 4096))
        quality_score, is_meta_router = score_model_quality(
            mid,
            display_name=display_name,
            supports_vision=supports_vision,
            supports_reasoning=supports_reasoning,
        )
        out.append(
            {
                "model_id": mid,
                "display_name": display_name,
                "capability": capability,
                "supports_vision": supports_vision,
                "supports_tools": supports_tools,
                "supports_reasoning": supports_reasoning,
                "context_window": context_window,
                "max_output_tokens": max_output_tokens,
                "quality_score": quality_score,
                "is_meta_router": is_meta_router,
                "provider_may_log": False,
            }
        )
    return out


def _resolve_gemini_models_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    if cleaned.endswith("/openai"):
        cleaned = cleaned[: -len("/openai")].rstrip("/")
    return f"{cleaned}/models"


def _resolve_openai_models_url(provider: CloudProviderRecord) -> str:
    base = provider.base_url.strip().rstrip("/")
    if provider.adapter == "anthropic" and base.endswith("/messages"):
        base = base[: -len("/messages")].rstrip("/")
    return f"{base}/models"


class CloudCatalogSyncService:
    """Live model discovery, OpenRouter quota checker, and periodic 6h auto-sync loop."""

    def __init__(
        self,
        *,
        registry: CloudProviderRegistry,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = DEFAULT_DISCOVERY_TIMEOUT_SECONDS,
        poll_interval_seconds: float = AUTO_SYNC_POLL_INTERVAL_SECONDS,
    ) -> None:
        self.registry = registry
        self.transport = transport
        self.timeout = timeout
        self.poll_interval_seconds = poll_interval_seconds
        self._sync_lock = asyncio.Lock()
        self._auto_task: asyncio.Task[None] | None = None

    def _safe_error(self, text: str) -> str:
        return redact_secrets(text, extra_secrets=self.registry.get_extra_secrets())

    async def _check_openrouter_key_quota(
        self,
        client: httpx.AsyncClient,
        provider: CloudProviderRecord,
        key: CloudApiKey,
    ) -> bool:
        url = f"{provider.base_url.strip().rstrip('/')}/key"
        headers: dict[str, str] = {}
        for k, v in provider.extra_headers.items():
            if k.lower() not in {"authorization", "content-type"}:
                headers[k] = v
        headers["Authorization"] = f"Bearer {key.api_key.strip()}"
        try:
            resp = await client.get(url, headers=headers)
        except httpx.HTTPError:
            return False
        if resp.status_code != 200:
            return False
        try:
            payload = resp.json()
        except ValueError:
            return False
        data = payload.get("data") if isinstance(payload, Mapping) else None
        if not isinstance(data, Mapping):
            data = payload if isinstance(payload, Mapping) else {}

        quota_val: int | None = None
        for field in ("free_model_daily_requests", "limit_remaining"):
            raw = data.get(field)
            if isinstance(raw, Mapping) and raw.get("remaining") is not None:
                raw = raw.get("remaining")
            if isinstance(raw, (int, float)) and not isinstance(raw, bool):
                quota_val = max(0, int(raw))
                break
        if quota_val is not None:
            self.registry.update_provider_key(
                provider.id,
                key.id,
                daily_quota_remaining=quota_val,
                quota_checked_at=_utc_now_iso(),
            )
            return True
        self.registry.update_provider_key(
            provider.id,
            key.id,
            quota_checked_at=_utc_now_iso(),
        )
        return True

    async def sync_provider(self, provider_id: str) -> CloudProviderSyncResult:
        """Fetch live free text/text+vision models & quotas for one provider."""
        provider = self.registry.get_provider(provider_id)
        if not provider.enabled:
            return CloudProviderSyncResult(
                provider_id=provider.id,
                error=f"Provider {provider.name!r} is disabled.",
            )
        enabled_keys = provider.enabled_keys()
        if not enabled_keys:
            return CloudProviderSyncResult(
                provider_id=provider.id,
                error=f"Provider {provider.name!r} has no enabled API keys.",
            )

        primary_key = enabled_keys[0]
        quota_checked = False

        # Paid-only presets (OpenAI, DeepSeek, Anthropic) do not participate in free auto-discovery.
        if provider.preset in {"openai", "deepseek", "anthropic"}:
            return CloudProviderSyncResult(
                provider_id=provider.id,
                added=0,
                updated=0,
                deprecated=0,
                quota_checked=False,
            )

        async with httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout),
            transport=self.transport,
        ) as client:
            if provider.preset == "openrouter":
                for key_rec in enabled_keys:
                    if await self._check_openrouter_key_quota(client, provider, key_rec):
                        quota_checked = True

            if provider.preset == "gemini":
                url = _resolve_gemini_models_url(provider.base_url)
                headers = {"x-goog-api-key": primary_key.api_key.strip()}
            else:
                url = _resolve_openai_models_url(provider)
                headers = {
                    k: v
                    for k, v in provider.extra_headers.items()
                    if k.lower() not in {"authorization", "x-api-key", "content-type"}
                }
                if provider.adapter == "anthropic":
                    headers["x-api-key"] = primary_key.api_key.strip()
                    headers["anthropic-version"] = (
                        provider.anthropic_version or DEFAULT_ANTHROPIC_VERSION
                    )
                else:
                    headers["Authorization"] = f"Bearer {primary_key.api_key.strip()}"

            try:
                resp = await client.get(url, headers=headers)
            except httpx.HTTPError as exc:
                return CloudProviderSyncResult(
                    provider_id=provider.id,
                    quota_checked=quota_checked,
                    error=self._safe_error(f"Catalog fetch failed for {provider.name}: {exc}"),
                )

            if resp.status_code != 200:
                return CloudProviderSyncResult(
                    provider_id=provider.id,
                    quota_checked=quota_checked,
                    error=self._safe_error(
                        f"{provider.name} catalog returned HTTP {resp.status_code}: "
                        f"{resp.text[:250]}"
                    ),
                )

            try:
                payload = resp.json()
            except ValueError as exc:
                return CloudProviderSyncResult(
                    provider_id=provider.id,
                    quota_checked=quota_checked,
                    error=self._safe_error(f"Invalid JSON catalog from {provider.name}: {exc}"),
                )

        if not isinstance(payload, Mapping):
            return CloudProviderSyncResult(
                provider_id=provider.id,
                quota_checked=quota_checked,
                error=f"Unexpected catalog shape from {provider.name}.",
            )

        if provider.preset == "openrouter":
            discovered = _parse_openrouter_models(payload)
        elif provider.preset == "gemini":
            discovered = _parse_gemini_models(payload)
        else:
            discovered = _parse_openai_compatible_models(payload, preset=provider.preset)

        added, updated, deprecated = self.registry.upsert_discovered_models(
            provider.id,
            discovered,
        )
        return CloudProviderSyncResult(
            provider_id=provider.id,
            added=added,
            updated=updated,
            deprecated=deprecated,
            quota_checked=quota_checked,
        )

    async def sync_all(self) -> CloudSyncAllResult:
        """Sync all enabled providers that have at least one enabled API key."""
        async with self._sync_lock:
            results: list[CloudProviderSyncResult] = []
            for provider in self.registry.list_providers():
                if not provider.enabled or not provider.enabled_keys():
                    continue
                res = await self.sync_provider(provider.id)
                results.append(res)
            now_iso = _utc_now_iso()
            self.registry.update_sync_settings(last_sync_at=now_iso)
            return CloudSyncAllResult(
                results=tuple(results),
                total_added=sum(r.added for r in results),
                total_updated=sum(r.updated for r in results),
                total_deprecated=sum(r.deprecated for r in results),
                last_sync_at=now_iso,
            )

    def is_sync_due(self) -> bool:
        """Return True when auto-sync is enabled and the configured interval has elapsed."""
        settings = self.registry.get_sync_settings()
        if settings.auto_sync_interval_hours <= 0:
            return False
        if not any(p.enabled and p.enabled_keys() for p in self.registry.list_providers()):
            return False
        if not settings.last_sync_at:
            return True
        try:
            last_dt = datetime.fromisoformat(settings.last_sync_at)
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=UTC)
        except ValueError:
            return True
        return datetime.now(UTC) - last_dt >= timedelta(hours=settings.auto_sync_interval_hours)

    async def run_auto_sync_if_due(self) -> CloudSyncAllResult | None:
        """Run sync_all() only if the configured interval has elapsed."""
        if not self.is_sync_due():
            return None
        return await self.sync_all()

    def start_auto_sync_loop(self) -> None:
        """Start the lightweight background periodic auto-sync task if not already running."""
        if self._auto_task is not None and not self._auto_task.done():
            return

        async def _loop() -> None:
            while True:
                await asyncio.sleep(self.poll_interval_seconds)
                try:
                    await self.run_auto_sync_if_due()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # pragma: no cover - defensive background guard
                    logger.warning("Periodic cloud catalog auto-sync failed: %s", exc)

        self._auto_task = asyncio.create_task(_loop(), name="cloud-catalog-auto-sync")

    async def stop_auto_sync_loop(self) -> None:
        """Cancel and await the background periodic auto-sync task cleanly."""
        task = self._auto_task
        self._auto_task = None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
