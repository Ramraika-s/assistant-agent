"""Multi-key RPM/RPD rate limiter, headroom scheduler, recovery prober & budget enforcement."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import math
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

import httpx

from assistant_agent.agent.prompt_registry import PromptRegistry
from assistant_agent.agent.prompts import resolve_prompt_target, resolve_worker_system_prompt
from assistant_agent.cloud.adapters import (
    AnthropicMessagesAdapter,
    CloudAdapterError,
    CloudProbeResult,
    OpenAICompatibleAdapter,
)
from assistant_agent.cloud.privacy import sanitize_outbound_messages
from assistant_agent.cloud.registry import (
    CloudApiKey,
    CloudBudgetConfig,
    CloudModelRecord,
    CloudProviderRecord,
    CloudProviderRegistry,
)
from assistant_agent.llm.client import (
    LLMResponse,
    LocalLLMUnavailableError,
    StreamDeltaCallback,
)
from assistant_agent.memory.dlp import redact_secrets
from assistant_agent.storage.db import Database
from assistant_agent.utils import utc_now_iso as _utc_now_iso
from assistant_agent.web_llm.driver import WebLlmDriver, WebLlmDriverError
from assistant_agent.web_llm.registry import WebLlmSiteId

HealthStatus = Literal[
    "unverified", "healthy", "cooling_down", "rate_limited", "unusable", "deprecated"
]
KeyHealthStatus = Literal["healthy", "cooling_down", "rate_limited", "unusable"]

RECOVERY_BACKOFF_SECONDS: tuple[float, ...] = (120.0, 600.0, 1800.0)
STICKY_MIN_RPM_HEADROOM = 0.30


def _utc_today_str() -> str:
    return datetime.now(UTC).date().isoformat()


class CloudUnavailableError(LocalLLMUnavailableError):
    """Raised when a cloud model or failover chain cannot complete a request."""


class CloudBudgetExceededError(CloudUnavailableError):
    """Raised (fail-closed) when Paid Pool daily USD or token caps are exceeded."""


@dataclass(slots=True)
class CloudModelHealth:
    """Live runtime circuit-breaker state for a single cloud model slug."""

    status: HealthStatus = "unverified"
    cooldown_until: float | None = None
    consecutive_failures: int = 0
    probe_attempts: int = 0
    last_error: str | None = None
    last_status_code: int | None = None
    last_error_at: str | None = None

    def refresh(self, now: float) -> HealthStatus:
        """Auto-recover rate_limited states after cooldown expiry (cooling_down awaits probes)."""
        if (
            self.status == "rate_limited"
            and self.cooldown_until is not None
            and now >= self.cooldown_until
        ):
            self.status = "healthy"
            self.cooldown_until = None
            self.consecutive_failures = 0
        return self.status

    def retry_after_seconds(self, now: float) -> int | None:
        """Return remaining cooldown seconds if currently cooling down or rate-limited."""
        self.refresh(now)
        if self.status not in {"rate_limited", "cooling_down"} or self.cooldown_until is None:
            return None
        remaining = self.cooldown_until - now
        if remaining <= 0:
            return None
        return max(1, math.ceil(remaining))

    def to_dict(self, now: float) -> dict[str, Any]:
        """Serialize current health state for API and status reporting."""
        status = self.refresh(now)
        return {
            "health_status": status,
            "last_error": self.last_error,
            "last_status_code": self.last_status_code,
            "last_error_at": self.last_error_at,
            "retry_after_seconds": self.retry_after_seconds(now),
            "consecutive_failures": self.consecutive_failures,
        }


@dataclass(slots=True)
class CloudKeyHealth:
    """Live runtime circuit-breaker state for a single (provider_id, key_id) slot."""

    status: KeyHealthStatus = "healthy"
    cooldown_until: float | None = None
    consecutive_failures: int = 0
    probe_attempts: int = 0
    last_error: str | None = None
    last_status_code: int | None = None
    last_error_at: str | None = None

    def refresh(self, now: float) -> KeyHealthStatus:
        """Auto-recover transient rate_limited states after cooldown expiry."""
        if (
            self.status == "rate_limited"
            and self.cooldown_until is not None
            and now >= self.cooldown_until
        ):
            self.status = "healthy"
            self.cooldown_until = None
            self.consecutive_failures = 0
        return self.status

    def retry_after_seconds(self, now: float) -> int | None:
        """Return remaining cooldown seconds if currently cooling down or rate-limited."""
        self.refresh(now)
        if self.status not in {"rate_limited", "cooling_down"} or self.cooldown_until is None:
            return None
        remaining = self.cooldown_until - now
        if remaining <= 0:
            return None
        return max(1, math.ceil(remaining))

    def to_dict(self, now: float) -> dict[str, Any]:
        """Serialize current key health state."""
        status = self.refresh(now)
        return {
            "health_status": status,
            "last_error": self.last_error,
            "last_status_code": self.last_status_code,
            "last_error_at": self.last_error_at,
            "retry_after_seconds": self.retry_after_seconds(now),
            "consecutive_failures": self.consecutive_failures,
        }


def estimate_cost_usd(
    model: CloudModelRecord,
    prompt_tokens: int,
    completion_tokens: int,
) -> float:
    """Estimate USD cost for a request from per-1M input/output token pricing."""
    if (
        model.pool == "free"
        and model.input_cost_per_1m_usd == 0
        and model.output_cost_per_1m_usd == 0
    ):
        return 0.0
    in_cost = (max(0, prompt_tokens) / 1_000_000.0) * model.input_cost_per_1m_usd
    out_cost = (max(0, completion_tokens) / 1_000_000.0) * model.output_cost_per_1m_usd
    return round(in_cost + out_cost, 6)


def compute_bayesian_reliability(
    base_quality_score: int,
    stats: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Compute rolling 24h penalty-only Bayesian effective_quality_score (auto-recovers to base)."""
    base_q = int(base_quality_score)
    if not stats:
        return {
            "effective_quality_score": max(1, base_q) if base_q > 0 else 0,
            "reliability_penalty": 0,
            "reliability_sample_count": 0,
            "reliability_success_rate": None,
        }
    calls = int(stats.get("calls") or 0)
    passes = int(stats.get("passes") or 0)
    success_rate = stats.get("success_rate")
    if calls < 5:
        penalty = 0
    else:
        smoothed_rate = (passes + 8.0) / (calls + 10.0)
        penalty = min(8, max(0, round((0.90 - smoothed_rate) * 20)))
    effective_q = max(1, base_q - penalty)
    return {
        "effective_quality_score": effective_q,
        "reliability_penalty": penalty,
        "reliability_sample_count": calls,
        "reliability_success_rate": (
            round(float(success_rate), 4) if success_rate is not None else None
        ),
    }


class CloudRouter:
    """Routes cloud chat & consult calls across multi-key pools with headroom load spreading."""

    def __init__(
        self,
        *,
        registry: CloudProviderRegistry,
        db: Database,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] | None = None,
        utc_date_fn: Callable[[], str] | None = None,
        extra_secrets_provider: Callable[[], Sequence[str]] | None = None,
        recovery_backoff_seconds: Sequence[float] = RECOVERY_BACKOFF_SECONDS,
        enable_background_probes: bool = True,
        web_llm_driver: WebLlmDriver | None = None,
        prompt_registry: PromptRegistry | None = None,
    ) -> None:
        self.registry = registry
        self.db = db
        self.web_llm_driver = web_llm_driver
        self.prompt_registry = prompt_registry
        self._clock = clock or time.monotonic
        self._utc_date_fn = utc_date_fn or _utc_today_str
        self._extra_secrets_provider = extra_secrets_provider
        self._recovery_backoff_seconds = tuple(
            max(0.001, float(s)) for s in recovery_backoff_seconds
        )
        self._enable_background_probes = enable_background_probes
        self._openai_adapter = OpenAICompatibleAdapter(transport=transport)
        self._anthropic_adapter = AnthropicMessagesAdapter(transport=transport)
        self._lock = threading.RLock()
        self._key_rpm_windows: dict[tuple[str, str], deque[float]] = {}
        self._key_rpd_counts: dict[tuple[str, str], tuple[str, int]] = {}
        self._key_health: dict[tuple[str, str], CloudKeyHealth] = {}
        self._key_in_flight: dict[tuple[str, str], int] = {}
        self._key_last_used_seq: dict[tuple[str, str], int] = {}
        self._use_seq: int = 0
        self._session_last_key: dict[tuple[str, str], str] = {}
        self._health: dict[str, CloudModelHealth] = {}
        self._probe_tasks: dict[str, asyncio.Task[None]] = {}

    async def aclose(self) -> None:
        """Cancel and await all active background recovery probe tasks cleanly."""
        tasks = list(self._probe_tasks.values())
        self._probe_tasks.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if self.web_llm_driver is not None:
            await self.web_llm_driver.aclose()

    def _adapter_for(
        self, provider: CloudProviderRecord
    ) -> OpenAICompatibleAdapter | AnthropicMessagesAdapter:
        if provider.adapter == "anthropic":
            return self._anthropic_adapter
        return self._openai_adapter

    def _collect_extra_secrets(self, provider: CloudProviderRecord | None = None) -> list[str]:
        secrets_list: list[str] = list(self.registry.get_extra_secrets())
        if self._extra_secrets_provider is not None:
            secrets_list.extend(self._extra_secrets_provider())
        if provider is not None:
            for key_rec in provider.api_keys:
                if key_rec.api_key:
                    secrets_list.append(key_rec.api_key)
        return secrets_list

    def _get_model_health_locked(self, model_slug: str) -> CloudModelHealth:
        slug = model_slug.strip().lower()
        health = self._health.get(slug)
        if health is None:
            health = CloudModelHealth()
            self._health[slug] = health
        health.refresh(self._clock())
        return health

    def _get_key_health_locked(self, provider_id: str, key_id: str) -> CloudKeyHealth:
        pair = (provider_id.strip().lower(), key_id.strip().lower())
        health = self._key_health.get(pair)
        if health is None:
            health = CloudKeyHealth()
            self._key_health[pair] = health
        health.refresh(self._clock())
        return health

    def _derive_effective_model_health_locked(
        self, model: CloudModelRecord, now: float
    ) -> CloudModelHealth:
        if model.deprecated:
            return CloudModelHealth(
                status="deprecated",
                last_error=model.last_error,
                last_status_code=404,
            )
        mhealth = self._get_model_health_locked(model.id)
        if mhealth.status not in {"healthy", "unverified"}:
            return CloudModelHealth(
                status=mhealth.status,
                cooldown_until=mhealth.cooldown_until,
                consecutive_failures=mhealth.consecutive_failures,
                probe_attempts=mhealth.probe_attempts,
                last_error=mhealth.last_error,
                last_status_code=mhealth.last_status_code,
                last_error_at=mhealth.last_error_at,
            )
        provider = self.registry.get_provider(model.provider_id)
        enabled_keys = provider.enabled_keys()
        if not enabled_keys:
            return CloudModelHealth(
                status="unusable",
                last_error="No enabled API keys configured on provider.",
            )
        key_states = [self._get_key_health_locked(provider.id, k.id) for k in enabled_keys]
        if any(
            kh.status == "healthy"
            and (k.daily_quota_remaining is None or k.daily_quota_remaining > 0)
            for k, kh in zip(enabled_keys, key_states, strict=True)
        ):
            return CloudModelHealth(status=mhealth.status)
        rate_limited_keys = [kh for kh in key_states if kh.status == "rate_limited"]
        if rate_limited_keys:
            earliest = min(
                rate_limited_keys,
                key=lambda kh: kh.cooldown_until if kh.cooldown_until is not None else float("inf"),
            )
            return CloudModelHealth(
                status="rate_limited",
                cooldown_until=earliest.cooldown_until,
                last_error=earliest.last_error,
                last_status_code=earliest.last_status_code,
                last_error_at=earliest.last_error_at,
            )
        cooling = [kh for kh in key_states if kh.status == "cooling_down"]
        if cooling:
            first_c = cooling[0]
            return CloudModelHealth(
                status="cooling_down",
                cooldown_until=first_c.cooldown_until,
                last_error=first_c.last_error,
                last_status_code=first_c.last_status_code,
                last_error_at=first_c.last_error_at,
            )
        last_u = key_states[0]
        return CloudModelHealth(
            status="unusable",
            last_error=last_u.last_error or "All API keys exhausted or unusable.",
            last_status_code=last_u.last_status_code,
            last_error_at=last_u.last_error_at,
        )

    def get_model_health(self, model_slug: str) -> CloudModelHealth:
        """Return a snapshot of the model's current effective health state."""
        model = self.registry.get_model(model_slug)
        with self._lock:
            now = self._clock()
            return self._derive_effective_model_health_locked(model, now)

    def get_model_health_dict(self, model_slug: str) -> dict[str, Any]:
        """Return serialized live health dictionary for API/status responses."""
        model = self.registry.get_model(model_slug)
        with self._lock:
            now = self._clock()
            return self._derive_effective_model_health_locked(model, now).to_dict(now)

    def get_model_reliability_dict(
        self,
        model_slug: str,
        base_quality_score: int,
        *,
        stats_by_slug: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Return rolling 24h penalty-only Bayesian reliability fields for a model."""
        clean_slug = model_slug.strip().lower()
        stats_map = (
            stats_by_slug
            if stats_by_slug is not None
            else self.db.get_cloud_model_reliability_stats(window_hours=24)
        )
        return compute_bayesian_reliability(base_quality_score, stats_map.get(clean_slug))

    def get_key_health_dict(self, provider_id: str, key_id: str) -> dict[str, Any]:
        """Return serialized live health dictionary for a single provider API key."""
        with self._lock:
            now = self._clock()
            return self._get_key_health_locked(provider_id, key_id).to_dict(now)

    def reset_model_health(self, model_slug: str) -> dict[str, Any]:
        """Reset a model's circuit breaker (and clear deprecation if present) back to healthy."""
        model = self.registry.get_model(model_slug)
        if model.deprecated:
            self.registry.clear_model_deprecation(model.id, enable=True)
        with self._lock:
            slug = model.id
            self._cancel_probe_task_locked(f"model:{slug}")
            self._health[slug] = CloudModelHealth(status="healthy")
            return self._health[slug].to_dict(self._clock())

    def reset_key_health(self, provider_id: str, key_id: str) -> dict[str, Any]:
        """Reset a single provider key's circuit breaker back to healthy."""
        provider = self.registry.get_provider(provider_id)
        key = provider.get_key(key_id)
        if key is None:
            raise KeyError(f"Unknown API key {key_id!r} on provider {provider.id!r}")
        with self._lock:
            pair = (provider.id, key.id)
            self._cancel_probe_task_locked(f"key:{provider.id}:{key.id}")
            self._key_health[pair] = CloudKeyHealth()
            return self._key_health[pair].to_dict(self._clock())

    def remove_model_state(self, model_slug: str) -> None:
        """Clean up health tracking and pending probes for a deleted model."""
        with self._lock:
            slug = model_slug.strip().lower()
            self._cancel_probe_task_locked(f"model:{slug}")
            self._health.pop(slug, None)

    def remove_key_state(self, provider_id: str, key_id: str) -> None:
        """Clean up rate-limit and health state for a deleted provider API key."""
        with self._lock:
            pair = (provider_id.strip().lower(), key_id.strip().lower())
            self._cancel_probe_task_locked(f"key:{pair[0]}:{pair[1]}")
            self._key_rpm_windows.pop(pair, None)
            self._key_rpd_counts.pop(pair, None)
            self._key_health.pop(pair, None)
            self._key_in_flight.pop(pair, None)
            self._key_last_used_seq.pop(pair, None)

    def remove_provider_state(self, provider_id: str, model_slugs: Sequence[str] = ()) -> None:
        """Clean up rate-limit and health state for a deleted provider."""
        with self._lock:
            clean_id = provider_id.strip().lower()
            for pair in [p for p in self._key_rpm_windows if p[0] == clean_id]:
                self._key_rpm_windows.pop(pair, None)
            for pair in [p for p in self._key_rpd_counts if p[0] == clean_id]:
                self._key_rpd_counts.pop(pair, None)
            for pair in [p for p in self._key_health if p[0] == clean_id]:
                self._cancel_probe_task_locked(f"key:{pair[0]}:{pair[1]}")
                self._key_health.pop(pair, None)
            for pair in [p for p in self._key_in_flight if p[0] == clean_id]:
                self._key_in_flight.pop(pair, None)
            for pair in [p for p in self._key_last_used_seq if p[0] == clean_id]:
                self._key_last_used_seq.pop(pair, None)
            for sk in [k for k in self._session_last_key if k[1] == clean_id]:
                self._session_last_key.pop(sk, None)
            for slug in model_slugs:
                clean_slug = slug.strip().lower()
                self._cancel_probe_task_locked(f"model:{clean_slug}")
                self._health.pop(clean_slug, None)

    def _prune_key_rpm_locked(self, provider_id: str, key_id: str, now: float) -> deque[float]:
        pair = (provider_id, key_id)
        window = self._key_rpm_windows.setdefault(pair, deque())
        cutoff = now - 60.0
        while window and window[0] <= cutoff:
            window.popleft()
        return window

    def get_key_rpm_status(self, provider_id: str, key_id: str) -> tuple[int, int | None]:
        """Return (requests_in_last_60s, effective_rpm_limit_or_none) for a key."""
        provider = self.registry.get_provider(provider_id)
        key = provider.get_key(key_id)
        if key is None:
            return 0, None
        with self._lock:
            now = self._clock()
            window = self._prune_key_rpm_locked(provider.id, key.id, now)
            limit = key.rpm_limit if key.rpm_limit_enabled else None
            return len(window), limit

    def get_provider_rpm_status(self, provider_id: str) -> tuple[int, int | None]:
        """Return aggregated (requests_in_last_60s, effective_rpm_limit_or_none) across keys."""
        provider = self.registry.get_provider(provider_id)
        with self._lock:
            now = self._clock()
            total_used = 0
            total_limit = 0
            any_limit_enabled = False
            for key in provider.enabled_keys():
                window = self._prune_key_rpm_locked(provider.id, key.id, now)
                total_used += len(window)
                if key.rpm_limit_enabled:
                    any_limit_enabled = True
                    total_limit += key.rpm_limit
            if not provider.enabled_keys():
                fallback_limit = provider.rpm_limit if provider.rpm_limit_enabled else None
                return 0, fallback_limit
            return total_used, (total_limit if any_limit_enabled else None)

    def _compute_key_headroom_locked(
        self,
        provider_id: str,
        key: CloudApiKey,
        now: float,
        today: str,
    ) -> tuple[int, float, int, float, int]:
        """Return (rpm_used, rpm_headroom, rpd_used, effective_headroom, in_flight)."""
        pair = (provider_id, key.id)
        window = self._prune_key_rpm_locked(provider_id, key.id, now)
        rpm_used = len(window)
        if key.rpm_limit_enabled and key.rpm_limit > 0:
            rpm_headroom = max(0.0, 1.0 - (rpm_used / float(key.rpm_limit)))
        else:
            rpm_headroom = 1.0

        stored_day, stored_count = self._key_rpd_counts.get(pair, (today, 0))
        rpd_used = stored_count if stored_day == today else 0
        if key.rpd_limit_enabled and key.rpd_limit is not None and key.rpd_limit > 0:
            rpd_headroom = max(0.0, 1.0 - (rpd_used / float(key.rpd_limit)))
        else:
            rpd_headroom = 1.0

        in_flight = self._key_in_flight.get(pair, 0)
        return rpm_used, rpm_headroom, rpd_used, min(rpm_headroom, rpd_headroom), in_flight

    def _select_ordered_keys_locked(
        self,
        provider: CloudProviderRecord,
        *,
        session_id: str | None = None,
    ) -> list[tuple[CloudApiKey, float]]:
        """Return eligible healthy keys sorted by sticky turn affinity or headroom-first spread."""
        now = self._clock()
        today = self._utc_date_fn()
        candidates: list[tuple[CloudApiKey, int, float, float, int, int]] = []
        for key in provider.enabled_keys():
            if key.daily_quota_remaining is not None and key.daily_quota_remaining <= 0:
                continue
            kh = self._get_key_health_locked(provider.id, key.id)
            if kh.refresh(now) != "healthy":
                continue
            rpm_used, rpm_headroom, rpd_used, eff_headroom, in_flight = (
                self._compute_key_headroom_locked(provider.id, key, now, today)
            )
            if key.rpm_limit_enabled and rpm_used >= key.rpm_limit:
                continue
            if key.rpd_limit_enabled and key.rpd_limit is not None and rpd_used >= key.rpd_limit:
                continue
            seq = self._key_last_used_seq.get((provider.id, key.id), 0)
            candidates.append((key, in_flight, eff_headroom, rpm_headroom, rpm_used, seq))

        if not candidates:
            return []

        sticky_kid = (
            self._session_last_key.get((session_id, provider.id))
            if session_id is not None
            else None
        )
        sticky_entry: tuple[CloudApiKey, int, float, float, int, int] | None = None
        if sticky_kid is not None:
            for item in candidates:
                if (
                    item[0].id == sticky_kid
                    and item[1] == 0  # idle (not concurrently in-flight)
                    and round(item[3], 9) > STICKY_MIN_RPM_HEADROOM
                ):
                    sticky_entry = item
                    break

        others = [item for item in candidates if item is not sticky_entry]
        others.sort(key=lambda item: (item[1], -item[2], item[4], item[5], item[0].id))
        ordered = [sticky_entry, *others] if sticky_entry is not None else others
        return [(item[0], item[2]) for item in ordered]

    def _reserve_rate_limit_slot(
        self,
        provider: CloudProviderRecord,
        key: CloudApiKey,
        model: CloudModelRecord,
    ) -> None:
        """Check and reserve an RPM/RPD slot for (provider, key) or raise rate_limited error."""
        with self._lock:
            now = self._clock()
            today = self._utc_date_fn()
            pair = (provider.id, key.id)
            window = self._prune_key_rpm_locked(provider.id, key.id, now)

            if key.rpm_limit_enabled and len(window) >= key.rpm_limit:
                oldest = window[0]
                retry_after = max(1.0, math.ceil(60.0 - (now - oldest)))
                raise CloudAdapterError(
                    f"{provider.name} ({key.label}) local RPM limit reached "
                    f"({len(window)}/{key.rpm_limit} in 60s); retry in {int(retry_after)}s.",
                    provider_id=provider.id,
                    model_slug=model.id,
                    status_code=429,
                    retry_after_seconds=retry_after,
                    rate_limited=True,
                )

            if key.rpd_limit_enabled and key.rpd_limit is not None:
                stored_day, stored_count = self._key_rpd_counts.get(pair, (today, 0))
                current_rpd = stored_count if stored_day == today else 0
                if current_rpd >= key.rpd_limit:
                    raise CloudAdapterError(
                        f"{provider.name} ({key.label}) daily RPD limit reached "
                        f"({current_rpd}/{key.rpd_limit} requests today).",
                        provider_id=provider.id,
                        model_slug=model.id,
                        status_code=429,
                        retry_after_seconds=3600.0,
                        rate_limited=True,
                    )
                self._key_rpd_counts[pair] = (today, current_rpd + 1)

            window.append(now)
            self._use_seq += 1
            self._key_last_used_seq[pair] = self._use_seq

    def _cancel_probe_task_locked(self, target_key: str) -> None:
        task = self._probe_tasks.pop(target_key, None)
        if task is not None and not task.done():
            task.cancel()

    def _schedule_model_probe_locked(self, model_slug: str) -> None:
        if not self._enable_background_probes:
            return
        target_key = f"model:{model_slug}"
        existing = self._probe_tasks.get(target_key)
        if existing is not None and not existing.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(
            self._probe_model_loop(model_slug),
            name=f"cloud-probe-{model_slug}",
        )
        self._probe_tasks[target_key] = task

    async def run_recovery_probe_once(self, model_slug: str) -> CloudProbeResult | None:
        """Execute one lightweight recovery probe for a cooling_down model."""
        try:
            model = self.registry.get_model(model_slug)
            provider = self.registry.get_provider(model.provider_id)
        except KeyError:
            return None
        if model.deprecated or not provider.enabled:
            return None

        with self._lock:
            ordered = self._select_ordered_keys_locked(provider)
            key = (
                ordered[0][0]
                if ordered
                else (provider.enabled_keys()[0] if provider.enabled_keys() else None)
            )
        if key is None:
            return None

        adapter = self._adapter_for(provider)
        result = await adapter.test_model(provider, model, api_key=key.api_key)
        if result.ok:
            self._record_success(provider.id, key.id, model.id)
        else:
            err = CloudAdapterError(
                result.error or f"Probe failed (HTTP {result.status_code})",
                provider_id=provider.id,
                model_slug=model.id,
                status_code=result.status_code,
                retry_after_seconds=result.retry_after_seconds,
                retryable=result.retryable,
                hard_error=result.hard_error,
                rate_limited=result.rate_limited,
            )
            self._handle_probe_failure(provider, key, model, err)
        return result

    def _handle_probe_failure(
        self,
        provider: CloudProviderRecord,
        key: CloudApiKey,
        model: CloudModelRecord,
        err: CloudAdapterError,
    ) -> None:
        extra_secrets = self._collect_extra_secrets(provider)
        safe_detail = redact_secrets(err.detail, extra_secrets=extra_secrets)
        now = self._clock()
        if err.status_code == 404:
            self._mark_model_deprecated(model.id, safe_detail)
            return
        if err.status_code in {401, 402, 403}:
            with self._lock:
                kh = self._get_key_health_locked(provider.id, key.id)
                kh.status = "unusable"
                kh.cooldown_until = None
                kh.consecutive_failures += 1
                kh.last_error = safe_detail
                kh.last_status_code = err.status_code
                kh.last_error_at = _utc_now_iso()
            return
        if err.rate_limited or err.status_code == 429:
            with self._lock:
                kh = self._get_key_health_locked(provider.id, key.id)
                kh.status = "rate_limited"
                kh.cooldown_until = now + max(1.0, float(err.retry_after_seconds or 60.0))
                kh.last_error = safe_detail
                kh.last_status_code = 429
                kh.last_error_at = _utc_now_iso()
            return
        with self._lock:
            mh = self._get_model_health_locked(model.id)
            mh.probe_attempts += 1
            mh.last_error = safe_detail
            mh.last_status_code = err.status_code
            mh.last_error_at = _utc_now_iso()
            if mh.probe_attempts >= len(self._recovery_backoff_seconds):
                mh.status = "unusable"
                mh.cooldown_until = None
            else:
                next_delay = self._recovery_backoff_seconds[mh.probe_attempts]
                mh.status = "cooling_down"
                mh.cooldown_until = now + next_delay

    async def _probe_model_loop(self, model_slug: str) -> None:
        target_key = f"model:{model_slug}"
        try:
            for delay in self._recovery_backoff_seconds:
                await asyncio.sleep(delay)
                with self._lock:
                    mh = self._health.get(model_slug)
                    if mh is None or mh.status != "cooling_down":
                        return
                result = await self.run_recovery_probe_once(model_slug)
                if result is None:
                    return
                with self._lock:
                    mh = self._health.get(model_slug)
                    if mh is None or mh.status != "cooling_down":
                        return
            with self._lock:
                mh = self._health.get(model_slug)
                if mh is not None and mh.status == "cooling_down":
                    mh.status = "unusable"
                    mh.cooldown_until = None
        except asyncio.CancelledError:
            raise
        finally:
            with self._lock:
                current = self._probe_tasks.get(target_key)
                if current is asyncio.current_task():
                    self._probe_tasks.pop(target_key, None)

    def _record_success(
        self,
        provider_id: str,
        key_id: str,
        model_slug: str,
        *,
        session_id: str | None = None,
    ) -> None:
        with self._lock:
            self._cancel_probe_task_locked(f"model:{model_slug}")
            mh = self._get_model_health_locked(model_slug)
            mh.status = "healthy"
            mh.cooldown_until = None
            mh.consecutive_failures = 0
            mh.probe_attempts = 0
            mh.last_error = None
            mh.last_status_code = None
            mh.last_error_at = None

            kh = self._get_key_health_locked(provider_id, key_id)
            kh.status = "healthy"
            kh.cooldown_until = None
            kh.consecutive_failures = 0
            kh.probe_attempts = 0
            kh.last_error = None
            kh.last_status_code = None
            kh.last_error_at = None

            if session_id is not None:
                self._session_last_key[(session_id, provider_id)] = key_id

    def _mark_model_deprecated(self, model_slug: str, detail: str) -> None:
        with self._lock:
            self._cancel_probe_task_locked(f"model:{model_slug}")
            mh = self._get_model_health_locked(model_slug)
            mh.status = "deprecated"
            mh.cooldown_until = None
            mh.last_error = detail
            mh.last_status_code = 404
            mh.last_error_at = _utc_now_iso()
        with contextlib.suppress(KeyError):
            self.registry.deprecate_model(model_slug, error=detail)

    def _record_failure(
        self,
        provider: CloudProviderRecord,
        key: CloudApiKey,
        model: CloudModelRecord,
        err: CloudAdapterError,
    ) -> None:
        safe_detail = redact_secrets(
            err.detail, extra_secrets=self._collect_extra_secrets(provider)
        )
        now = self._clock()
        err_ts = _utc_now_iso()

        if err.status_code == 404:
            self._mark_model_deprecated(model.id, safe_detail)
            return

        if err.rate_limited or err.status_code == 429:
            with self._lock:
                retry_after = float(err.retry_after_seconds or 60.0)
                kh = self._get_key_health_locked(provider.id, key.id)
                kh.status = "rate_limited"
                kh.cooldown_until = now + max(1.0, retry_after)
                kh.last_error = safe_detail
                kh.last_status_code = 429
                kh.last_error_at = err_ts
            return

        if err.status_code in {401, 402, 403}:
            with self._lock:
                kh = self._get_key_health_locked(provider.id, key.id)
                kh.status = "unusable"
                kh.cooldown_until = None
                kh.consecutive_failures += 1
                kh.last_error = safe_detail
                kh.last_status_code = err.status_code
                kh.last_error_at = err_ts
            return

        if err.hard_error:
            with self._lock:
                mh = self._get_model_health_locked(model.id)
                mh.status = "unusable"
                mh.cooldown_until = None
                mh.consecutive_failures += 1
                mh.last_error = safe_detail
                mh.last_status_code = err.status_code
                mh.last_error_at = err_ts
            return

        # Transient 5xx / timeout / network error -> enter cooling_down & schedule recovery probes
        with self._lock:
            mh = self._get_model_health_locked(model.id)
            mh.consecutive_failures += 1
            mh.probe_attempts = 0
            mh.status = "cooling_down"
            mh.cooldown_until = now + self._recovery_backoff_seconds[0]
            mh.last_error = safe_detail
            mh.last_status_code = err.status_code
            mh.last_error_at = err_ts
            self._schedule_model_probe_locked(model.id)

    def check_paid_budget(self) -> tuple[bool, CloudBudgetConfig, dict[str, Any]]:
        """Return (within_budget, budget_config, today_paid_totals)."""
        budgets = self.registry.get_budgets()
        today_paid = self.db.get_cloud_daily_totals(pool="paid", utc_date=self._utc_date_fn())
        usd_exceeded = float(today_paid["total_cost_usd"]) >= float(budgets.daily_usd_cap)
        tokens_exceeded = int(today_paid["total_tokens"]) >= int(budgets.daily_token_cap)
        within = not (usd_exceeded or tokens_exceeded)
        return within, budgets, today_paid

    async def _invoke_model_with_key(
        self,
        *,
        provider: CloudProviderRecord,
        key: CloudApiKey,
        model: CloudModelRecord,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        max_tokens: int | None,
        caller: str,
        session_id: str | None,
        reasoning_effort: str | None = None,
        on_delta: StreamDeltaCallback | None = None,
    ) -> tuple[LLMResponse, bool, float]:
        """Execute outbound sanitization, per-key RPM/RPD check, 1 retry on 5xx, and usage log."""
        extra_secrets = self._collect_extra_secrets(provider)
        sanitized = sanitize_outbound_messages(
            messages,
            redact_pii=provider.redact_pii,
            extra_secrets=extra_secrets,
        )
        adapter = self._adapter_for(provider)
        t0 = time.perf_counter()

        try:
            self._reserve_rate_limit_slot(provider, key, model)
        except CloudAdapterError as rl_err:
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            self._record_failure(provider, key, model, rl_err)
            safe_err = redact_secrets(rl_err.detail, extra_secrets=extra_secrets)
            self.db.record_cloud_usage(
                caller=caller,
                session_id=session_id,
                provider_id=provider.id,
                model_slug=model.id,
                upstream_model_id=model.model_id,
                pool=model.pool,
                status="rate_limited",
                latency_ms=elapsed_ms,
                pii_redacted=sanitized.pii_redacted,
                error_summary=safe_err,
                key_id=key.id,
                key_label=key.label,
            )
            raise

        pair = (provider.id, key.id)
        with self._lock:
            self._key_in_flight[pair] = self._key_in_flight.get(pair, 0) + 1

        last_err: CloudAdapterError | None = None
        adapter_params = inspect.signature(adapter.chat_completion).parameters
        call_kwargs: dict[str, Any] = {
            "tools": tools,
            "max_tokens": max_tokens,
            "api_key": key.api_key,
        }
        if "reasoning_effort" in adapter_params:
            call_kwargs["reasoning_effort"] = reasoning_effort
        if "on_delta" in adapter_params and on_delta is not None:
            call_kwargs["on_delta"] = on_delta
        try:
            for attempt in (1, 2):
                try:
                    resp = await adapter.chat_completion(
                        provider,
                        model,
                        sanitized.messages,
                        **call_kwargs,
                    )
                    elapsed_ms = int((time.perf_counter() - t0) * 1000)
                    cost_usd = estimate_cost_usd(
                        model,
                        resp.prompt_tokens,
                        resp.completion_tokens,
                    )
                    self._record_success(
                        provider.id,
                        key.id,
                        model.id,
                        session_id=session_id,
                    )
                    self.db.record_cloud_usage(
                        caller=caller,
                        session_id=session_id,
                        provider_id=provider.id,
                        model_slug=model.id,
                        upstream_model_id=model.model_id,
                        pool=model.pool,
                        prompt_tokens=resp.prompt_tokens,
                        completion_tokens=resp.completion_tokens,
                        estimated_cost_usd=cost_usd,
                        status="ok",
                        latency_ms=elapsed_ms,
                        pii_redacted=sanitized.pii_redacted,
                        key_id=key.id,
                        key_label=key.label,
                    )
                    return resp, sanitized.pii_redacted, cost_usd
                except asyncio.CancelledError:
                    raise
                except CloudAdapterError as exc:
                    last_err = exc
                    if exc.retryable and attempt == 1:
                        continue
                    break
        finally:
            with self._lock:
                cur = self._key_in_flight.get(pair, 1)
                if cur <= 1:
                    self._key_in_flight.pop(pair, None)
                else:
                    self._key_in_flight[pair] = cur - 1

        assert last_err is not None
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        self._record_failure(provider, key, model, last_err)
        safe_err = redact_secrets(last_err.detail, extra_secrets=extra_secrets)
        status_label = "rate_limited" if last_err.rate_limited else "error"
        self.db.record_cloud_usage(
            caller=caller,
            session_id=session_id,
            provider_id=provider.id,
            model_slug=model.id,
            upstream_model_id=model.model_id,
            pool=model.pool,
            status=status_label,
            latency_ms=elapsed_ms,
            pii_redacted=sanitized.pii_redacted,
            error_summary=safe_err,
            key_id=key.id,
            key_label=key.label,
        )
        raise last_err

    async def chat_completion(
        self,
        model_slug: str,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        session_id: str | None = None,
        reasoning_effort: str | None = None,
        on_delta: StreamDeltaCallback | None = None,
    ) -> LLMResponse:
        """Execute a direct cloud chat turn using headroom-first key pool spreading."""
        model = self.registry.get_model(model_slug)
        provider = self.registry.get_provider(model.provider_id)
        if not provider.enabled:
            raise CloudUnavailableError(f"Cloud provider {provider.name!r} is disabled.")
        if model.deprecated:
            raise CloudUnavailableError(
                f"Cloud model {model.id!r} is deprecated (upstream 404): "
                f"{model.last_error or 'model not found upstream'}."
            )
        if not model.enabled:
            raise CloudUnavailableError(f"Cloud model {model.id!r} is disabled.")
        if not model.allow_in_chat:
            raise CloudUnavailableError(f"Cloud model {model.id!r} is not allowed in chat.")

        with self._lock:
            now = self._clock()
            eff = self._derive_effective_model_health_locked(model, now)
            if eff.status == "deprecated":
                raise CloudUnavailableError(
                    f"Cloud model {model.id!r} is deprecated (upstream 404): "
                    f"{eff.last_error or 'model not found upstream'}."
                )
            if eff.status == "unusable":
                raise CloudUnavailableError(
                    f"Cloud model {model.id!r} is marked unusable: "
                    f"{eff.last_error or 'reset or patch model_id in APIs settings.'}"
                )
            if eff.status in {"rate_limited", "cooling_down"}:
                wait_s = eff.retry_after_seconds(now)
                raise CloudUnavailableError(
                    f"Cloud model {model.id!r} is currently {eff.status}"
                    + (f" (retry in {wait_s}s)." if wait_s else ".")
                )
            ordered_keys = self._select_ordered_keys_locked(provider, session_id=session_id)

        if not ordered_keys:
            # All keys may have hit local RPM/RPD right now; attempt reservation on first key
            # so local rate-limit 429 transitions the key cleanly to rate_limited.
            enabled_keys = provider.enabled_keys()
            if not enabled_keys:
                raise CloudUnavailableError(
                    f"Cloud provider {provider.name!r} has no eligible API keys."
                )
            ordered_keys = [(enabled_keys[0], 0.0)]

        last_exc: CloudAdapterError | None = None
        for key, _ in ordered_keys:
            try:
                resp, _, _ = await self._invoke_model_with_key(
                    provider=provider,
                    key=key,
                    model=model,
                    messages=messages,
                    tools=tools,
                    max_tokens=max_tokens,
                    caller="chat",
                    session_id=session_id,
                    reasoning_effort=reasoning_effort,
                    on_delta=on_delta,
                )
                return resp
            except CloudAdapterError as exc:
                last_exc = exc
                # If key-level failure (401/402/403/429), fail over to next key on provider
                if exc.status_code in {401, 402, 403, 429} or exc.rate_limited:
                    continue
                raise CloudUnavailableError(exc.detail) from exc

        assert last_exc is not None
        raise CloudUnavailableError(last_exc.detail) from last_exc

    async def test_model(
        self,
        model_slug: str,
        *,
        key_id: str | None = None,
    ) -> tuple[CloudProbeResult, dict[str, Any]]:
        """Run a live connectivity probe on a model and update circuit-breaker/deprecation."""
        model = self.registry.get_model(model_slug)
        provider = self.registry.get_provider(model.provider_id)
        adapter = self._adapter_for(provider)
        extra_secrets = self._collect_extra_secrets(provider)

        key: CloudApiKey | None = None
        if key_id is not None:
            key = provider.get_key(key_id)
        if key is None:
            with self._lock:
                ordered = self._select_ordered_keys_locked(provider)
            key = (
                ordered[0][0]
                if ordered
                else (
                    provider.enabled_keys()[0]
                    if provider.enabled_keys()
                    else (provider.api_keys[0] if provider.api_keys else None)
                )
            )
        if key is None:
            result = CloudProbeResult(
                ok=False,
                status_code=None,
                latency_ms=0,
                error=f"No API key configured for provider {provider.name!r}.",
                hard_error=True,
            )
            return result, self.get_model_health_dict(model.id)

        result = await adapter.test_model(provider, model, api_key=key.api_key)

        if result.ok:
            if model.deprecated:
                self.registry.clear_model_deprecation(model.id, enable=True)
            self._record_success(provider.id, key.id, model.id)
            self.db.record_cloud_usage(
                caller="test",
                session_id=None,
                provider_id=provider.id,
                model_slug=model.id,
                upstream_model_id=model.model_id,
                pool=model.pool,
                status="ok",
                latency_ms=result.latency_ms,
                pii_redacted=False,
                key_id=key.id,
                key_label=key.label,
            )
        else:
            err = CloudAdapterError(
                result.error or f"Probe failed (HTTP {result.status_code})",
                provider_id=provider.id,
                model_slug=model.id,
                status_code=result.status_code,
                retry_after_seconds=result.retry_after_seconds,
                retryable=result.retryable,
                hard_error=result.hard_error,
                rate_limited=result.rate_limited,
            )
            self._record_failure(provider, key, model, err)
            safe_err = redact_secrets(err.detail, extra_secrets=extra_secrets)
            self.db.record_cloud_usage(
                caller="test",
                session_id=None,
                provider_id=provider.id,
                model_slug=model.id,
                upstream_model_id=model.model_id,
                pool=model.pool,
                status="rate_limited" if result.rate_limited else "error",
                latency_ms=result.latency_ms,
                pii_redacted=False,
                error_summary=safe_err,
                key_id=key.id,
                key_label=key.label,
            )

        return result, self.get_model_health_dict(model.id)

    def _schedule_consult_candidates(
        self,
        pool: str,
        *,
        session_id: str | None = None,
        require_vision: bool = False,
        require_tools: bool = False,
    ) -> tuple[list[tuple[CloudProviderRecord, CloudApiKey, CloudModelRecord]], list[str]]:
        """Score and rank eligible (provider, key, model) tuples for consult()."""
        models = [
            m
            for m in self.registry.list_models(enabled_only=True)
            if m.allow_in_consult and m.pool == pool and not m.deprecated
        ]
        reliability_stats = self.db.get_cloud_model_reliability_stats(window_hours=24)
        scored: list[
            tuple[tuple[Any, ...], CloudProviderRecord, CloudApiKey, CloudModelRecord]
        ] = []
        skipped: list[str] = []

        with self._lock:
            now = self._clock()
            provider_in_flight: dict[str, int] = {}
            for (pid, _), cnt in self._key_in_flight.items():
                provider_in_flight[pid] = provider_in_flight.get(pid, 0) + cnt

            for model in models:
                if require_vision and not model.supports_vision:
                    skipped.append(f"{model.id}: lacks vision")
                    continue
                if require_tools and not model.supports_tools:
                    skipped.append(f"{model.id}: lacks tools")
                    continue
                provider = self.registry.get_provider(model.provider_id)
                if not provider.enabled_keys():
                    skipped.append(f"{model.id}: missing API key")
                    continue
                mh = self._get_model_health_locked(model.id)
                mstatus = mh.refresh(now)
                if mstatus not in {"healthy", "unverified"}:
                    skipped.append(f"{model.id}: {mstatus}")
                    continue

                ordered_keys = self._select_ordered_keys_locked(provider, session_id=session_id)
                if not ordered_keys:
                    # Check if keys still exist that might be locally over RPM so we trigger
                    # the same rate-limit transition & skip reason as Phase 11.1.
                    any_healthy_key = False
                    for k in provider.enabled_keys():
                        if k.daily_quota_remaining is not None and k.daily_quota_remaining <= 0:
                            continue
                        kh = self._get_key_health_locked(provider.id, k.id)
                        if kh.refresh(now) == "healthy":
                            any_healthy_key = True
                            # Force local RPM check on this key to mark rate_limited cleanly
                            try:
                                self._reserve_rate_limit_slot_dry_check_locked(provider, k, model)
                            except CloudAdapterError as rl_err:
                                kh.status = "rate_limited"
                                kh.cooldown_until = now + float(rl_err.retry_after_seconds or 60.0)
                                kh.last_error = rl_err.detail
                                kh.last_status_code = 429
                                kh.last_error_at = _utc_now_iso()
                    eff = self._derive_effective_model_health_locked(model, now)
                    eff_label = (
                        eff.status if any_healthy_key or eff.status != "healthy" else "rate_limited"
                    )
                    skipped.append(f"{model.id}: {eff_label}")
                    continue

                prov_active = provider_in_flight.get(provider.id, 0)
                for key_rank, (key, eff_headroom) in enumerate(ordered_keys):
                    key_active = self._key_in_flight.get((provider.id, key.id), 0)
                    meta_flag = 1 if model.is_meta_router else 0
                    if model.priority_override:
                        sort_key: tuple[Any, ...] = (
                            meta_flag,
                            0,
                            model.priority,
                            key_rank,
                            -eff_headroom,
                            key_active,
                            model.id,
                            key.id,
                        )
                    else:
                        eff_q = compute_bayesian_reliability(
                            model.quality_score,
                            reliability_stats.get(model.id),
                        )["effective_quality_score"]
                        composite = (
                            float(eff_q)
                            + (eff_headroom * 8.0)
                            - (prov_active * 5.0)
                            - (key_active * 5.0)
                            - (key_rank * 0.5)
                        )
                        sort_key = (
                            meta_flag,
                            1,
                            -composite,
                            model.priority,
                            model.id,
                            key.id,
                        )
                    scored.append((sort_key, provider, key, model))

        scored.sort(key=lambda item: item[0])
        return [(p, k, m) for _, p, k, m in scored], skipped

    def _reserve_rate_limit_slot_dry_check_locked(
        self,
        provider: CloudProviderRecord,
        key: CloudApiKey,
        model: CloudModelRecord,
    ) -> None:
        now = self._clock()
        today = self._utc_date_fn()
        pair = (provider.id, key.id)
        window = self._prune_key_rpm_locked(provider.id, key.id, now)
        if key.rpm_limit_enabled and len(window) >= key.rpm_limit:
            oldest = window[0]
            retry_after = max(1.0, math.ceil(60.0 - (now - oldest)))
            raise CloudAdapterError(
                f"{provider.name} ({key.label}) local RPM limit reached.",
                provider_id=provider.id,
                model_slug=model.id,
                status_code=429,
                retry_after_seconds=retry_after,
                rate_limited=True,
            )
        if key.rpd_limit_enabled and key.rpd_limit is not None:
            stored_day, stored_count = self._key_rpd_counts.get(pair, (today, 0))
            current_rpd = stored_count if stored_day == today else 0
            if current_rpd >= key.rpd_limit:
                raise CloudAdapterError(
                    f"{provider.name} ({key.label}) daily RPD limit reached.",
                    provider_id=provider.id,
                    model_slug=model.id,
                    status_code=429,
                    retry_after_seconds=3600.0,
                    rate_limited=True,
                )

    def _web_llm_setup_block_reason(self) -> str | None:
        """Return setup/config reason if Web-LLM cannot be used before runtime queries."""
        if self.web_llm_driver is None:
            return "Web-LLM browser driver is not configured."
        return self.web_llm_driver.setup_block_reason()

    async def _consult_web_llm(
        self,
        *,
        messages: list[dict[str, Any]],
        session_id: str | None,
        caller: str,
        preferred_site: WebLlmSiteId | None,
        attempts: list[str],
    ) -> dict[str, Any] | None:
        """Execute a DLP+PII-scrubbed Web-LLM consultation via Chrome if enabled & ready."""
        if self.web_llm_driver is None:
            return None
        ready, reason = self.web_llm_driver.is_ready()
        if not ready:
            if reason:
                attempts.append(f"web_llm: {reason}")
            return None

        web_cfg = self.web_llm_driver.registry.get_config()
        extra_secrets = self._collect_extra_secrets()
        sanitized = sanitize_outbound_messages(
            messages,
            redact_pii=web_cfg.redact_pii,
            extra_secrets=extra_secrets,
        )
        user_parts = [
            str(m.get("content") or "")
            for m in sanitized.messages
            if m.get("role") == "user" and str(m.get("content") or "").strip()
        ]
        clean_prompt = "\n\n".join(user_parts).strip()
        if not clean_prompt:
            return None

        target_site: WebLlmSiteId = preferred_site or web_cfg.default_provider
        t0 = time.perf_counter()
        try:
            res = await self.web_llm_driver.query(
                clean_prompt,
                preferred_site=preferred_site,
            )
            provider_cfg = web_cfg.providers.get(res.site)
            provider_label = provider_cfg.label if provider_cfg is not None else res.site
            self.db.record_cloud_usage(
                caller=caller,
                session_id=session_id,
                provider_id="web_llm",
                model_slug=f"web_llm:{res.site}",
                upstream_model_id=res.site,
                pool="free",
                prompt_tokens=0,
                completion_tokens=0,
                estimated_cost_usd=0.0,
                status="ok",
                latency_ms=res.latency_ms,
                pii_redacted=sanitized.pii_redacted,
                key_id=res.site,
                key_label=provider_label,
            )
            merged_attempts = list(attempts)
            for item in res.failover_attempts or ():
                if item not in merged_attempts:
                    merged_attempts.append(item)
            return {
                "ok": True,
                "provider_id": "web_llm",
                "model_slug": f"web_llm:{res.site}",
                "pool": "free",
                "key_id": res.site,
                "key_label": provider_label,
                "upstream_model_id": res.site,
                "estimated_cost_usd": 0.0,
                "pii_redacted": sanitized.pii_redacted,
                "failover_attempts": merged_attempts,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "content": res.content,
                "reasoning_content": None,
            }
        except asyncio.CancelledError:
            raise
        except WebLlmDriverError as exc:
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            safe_err = redact_secrets(str(exc), extra_secrets=extra_secrets)
            self.db.record_cloud_usage(
                caller=caller,
                session_id=session_id,
                provider_id="web_llm",
                model_slug=f"web_llm:{target_site}",
                upstream_model_id=target_site,
                pool="free",
                prompt_tokens=0,
                completion_tokens=0,
                estimated_cost_usd=0.0,
                status="error",
                latency_ms=elapsed_ms,
                pii_redacted=sanitized.pii_redacted,
                error_summary=safe_err,
                key_id=target_site,
                key_label=web_cfg.providers[target_site].label
                if target_site in web_cfg.providers
                else target_site,
            )
            attempts.append(f"web_llm: {safe_err}")
            return None

    async def consult(
        self,
        *,
        task: str,
        context: str | None = None,
        prefer_pool: Literal["auto", "free", "paid"] | None = None,
        max_tokens: int | None = None,
        session_id: str | None = None,
        require_vision: bool = False,
        require_tools: bool = False,
        prefer_web_llm: bool = False,
        preferred_web_llm_site: WebLlmSiteId | None = None,
    ) -> dict[str, Any]:
        """Run a monitored cloud.consult request with headroom spreading & Tier 3 Web-LLM."""
        clean_task = (task or "").strip()
        if not clean_task:
            raise ValueError("cloud.consult requires a non-empty 'task'.")

        mode = prefer_pool or "auto"
        if mode not in {"auto", "free", "paid"}:
            raise ValueError(
                f"Invalid prefer_pool {prefer_pool!r}; expected 'auto', 'free', or 'paid'."
            )

        user_msg = clean_task
        if context and context.strip():
            user_msg = f"{clean_task}\n\nContext:\n{context.strip()}"
        fallback_sys = (
            "You are an expert technical reasoning and coding consultant. "
            "Provide a concise, accurate, directly actionable answer."
        )

        def _build_consult_messages(
            *,
            provider: CloudProviderRecord | None = None,
            model: CloudModelRecord | None = None,
            is_web_llm: bool = False,
        ) -> list[dict[str, Any]]:
            target = resolve_prompt_target(
                "@web_llm" if is_web_llm else (model.id if model is not None else "cloud:default"),
                cloud_provider_record=provider,
                cloud_model_record=model,
            )
            sys_text = resolve_worker_system_prompt(
                "cloud_consultant",
                registry=self.prompt_registry,
                db=self.db,
                target=target,
                fallback_text=fallback_sys,
            )
            return [
                {"role": "system", "content": sys_text},
                {"role": "user", "content": user_msg},
            ]

        web_messages = _build_consult_messages(is_web_llm=True)

        attempts: list[str] = []

        if prefer_web_llm and not require_vision:
            setup_block = self._web_llm_setup_block_reason()
            if setup_block is not None:
                attempts.append(f"web_llm: {setup_block}")
                target_slug = (
                    f"web_llm:{preferred_web_llm_site}" if preferred_web_llm_site else "web_llm"
                )
                return {
                    "ok": False,
                    "provider_id": "web_llm",
                    "model_slug": target_slug,
                    "failover_attempts": list(attempts),
                    "error": (
                        f"Web-LLM is unavailable ({setup_block}) Enable Web-LLM and finish "
                        "Chrome setup under APIs -> Web-LLM Browser Fallback."
                    ),
                }
            web_res = await self._consult_web_llm(
                messages=web_messages,
                session_id=session_id,
                caller="web_llm",
                preferred_site=preferred_web_llm_site,
                attempts=attempts,
            )
            if web_res is not None:
                return web_res

        async def _try_pool(pool_name: str) -> dict[str, Any] | None:
            candidates, skipped = self._schedule_consult_candidates(
                pool_name,
                session_id=session_id,
                require_vision=require_vision,
                require_tools=require_tools,
            )
            attempts.extend(skipped)
            failed_models: set[str] = set()
            for provider, key, model in candidates:
                if model.id in failed_models:
                    continue
                try:
                    resp, pii_redacted, cost_usd = await self._invoke_model_with_key(
                        provider=provider,
                        key=key,
                        model=model,
                        messages=_build_consult_messages(provider=provider, model=model),
                        tools=None,
                        max_tokens=max_tokens,
                        caller="cloud.consult",
                        session_id=session_id,
                    )
                    if not (resp.content or "").strip():
                        attempts.append(f"{model.id}[{key.id}]: empty_content")
                        continue
                    return {
                        "ok": True,
                        "provider_id": provider.id,
                        "model_slug": model.id,
                        "pool": model.pool,
                        "key_id": key.id,
                        "key_label": key.label,
                        "upstream_model_id": model.model_id,
                        "estimated_cost_usd": cost_usd,
                        "pii_redacted": pii_redacted,
                        "failover_attempts": list(attempts),
                        "prompt_tokens": resp.prompt_tokens,
                        "completion_tokens": resp.completion_tokens,
                        "total_tokens": resp.total_tokens,
                        "content": resp.content,
                        "reasoning_content": resp.reasoning_content,
                    }
                except CloudAdapterError as exc:
                    attempts.append(f"{model.id}[{key.id}]: {exc.detail}")
                    # If model-level error (404/5xx/400/422), skip remaining keys for that model
                    if exc.status_code not in {401, 402, 403, 429} and not exc.rate_limited:
                        failed_models.add(model.id)
                    continue
            return None

        if mode in {"auto", "free"}:
            free_result = await _try_pool("free")
            if free_result is not None:
                return free_result
            if mode == "free":
                if not prefer_web_llm and not require_vision:
                    web_res = await self._consult_web_llm(
                        messages=web_messages,
                        session_id=session_id,
                        caller="cloud.consult",
                        preferred_site=preferred_web_llm_site,
                        attempts=attempts,
                    )
                    if web_res is not None:
                        return web_res
                raise CloudUnavailableError(
                    "No eligible Free Pool cloud models succeeded"
                    + (f" ({'; '.join(attempts)})" if attempts else ".")
                )

        # Paid spillover (mode == "paid" or mode == "auto" after free exhaustion)
        budgets = self.registry.get_budgets()
        if mode == "auto" and not budgets.auto_spillover_to_paid:
            if not prefer_web_llm and not require_vision:
                web_res = await self._consult_web_llm(
                    messages=web_messages,
                    session_id=session_id,
                    caller="cloud.consult",
                    preferred_site=preferred_web_llm_site,
                    attempts=attempts,
                )
                if web_res is not None:
                    return web_res
            raise CloudUnavailableError(
                "All Free Pool cloud models are unavailable and auto_spillover_to_paid is disabled"
                + (f" ({'; '.join(attempts)})" if attempts else ".")
            )

        all_paid = [
            m
            for m in self.registry.list_models(enabled_only=True)
            if m.allow_in_consult and m.pool == "paid" and not m.deprecated
        ]
        if mode == "paid" or all_paid:
            within_budget, budget_cfg, today_paid = self.check_paid_budget()
            if not within_budget:
                if mode == "auto" and not prefer_web_llm and not require_vision:
                    web_res = await self._consult_web_llm(
                        messages=web_messages,
                        session_id=session_id,
                        caller="cloud.consult",
                        preferred_site=preferred_web_llm_site,
                        attempts=attempts,
                    )
                    if web_res is not None:
                        return web_res
                raise CloudBudgetExceededError(
                    f"Paid Pool daily budget exceeded: spent "
                    f"${today_paid['total_cost_usd']:.4f} / ${budget_cfg.daily_usd_cap:.2f} USD, "
                    f"{today_paid['total_tokens']} / {budget_cfg.daily_token_cap} tokens."
                )

            paid_result = await _try_pool("paid")
            if paid_result is not None:
                return paid_result

        if mode == "auto" and not prefer_web_llm and not require_vision:
            web_res = await self._consult_web_llm(
                messages=web_messages,
                session_id=session_id,
                caller="cloud.consult",
                preferred_site=preferred_web_llm_site,
                attempts=attempts,
            )
            if web_res is not None:
                return web_res

        raise CloudUnavailableError(
            "No eligible cloud models available or all attempts failed"
            + (f" ({'; '.join(attempts)})" if attempts else ".")
        )

    def get_status_report(self) -> dict[str, Any]:
        """Return live overview of providers, key pools, models, health states, and budgets."""
        providers_out: list[dict[str, Any]] = []
        for provider in self.registry.list_providers():
            rpm_current, rpm_limit = self.get_provider_rpm_status(provider.id)
            pdata = provider.to_safe_dict()
            pdata["rpm_current"] = rpm_current
            pdata["rpm_limit_effective"] = rpm_limit
            enriched_keys: list[dict[str, Any]] = []
            for kdict in pdata.get("api_keys", []):
                kid = str(kdict["id"])
                krpm_cur, krpm_lim = self.get_key_rpm_status(provider.id, kid)
                khealth = self.get_key_health_dict(provider.id, kid)
                enriched_keys.append(
                    {
                        **kdict,
                        **khealth,
                        "rpm_current": krpm_cur,
                        "rpm_limit_effective": krpm_lim,
                    }
                )
            pdata["api_keys"] = enriched_keys
            providers_out.append(pdata)

        reliability_stats = self.db.get_cloud_model_reliability_stats(window_hours=24)
        models_out: list[dict[str, Any]] = []
        for model in self.registry.list_models():
            health_dict = self.get_model_health_dict(model.id)
            rel_dict = self.get_model_reliability_dict(
                model.id,
                model.quality_score,
                stats_by_slug=reliability_stats,
            )
            rpm_current, rpm_limit = self.get_provider_rpm_status(model.provider_id)
            mdata = model.to_dict()
            mdata.update(health_dict)
            mdata.update(rel_dict)
            mdata["rpm_current"] = rpm_current
            mdata["rpm_limit"] = rpm_limit
            models_out.append(mdata)

        within_budget, budgets, today_paid = self.check_paid_budget()
        today_free = self.db.get_cloud_daily_totals(pool="free", utc_date=self._utc_date_fn())
        return {
            "providers": providers_out,
            "models": models_out,
            "budgets": budgets.to_dict(),
            "sync_settings": self.registry.get_sync_settings().to_dict(),
            "paid_within_budget": within_budget,
            "today_usage": {
                "utc_date": self._utc_date_fn(),
                "free": today_free,
                "paid": today_paid,
                "remaining_paid_usd": round(
                    max(0.0, budgets.daily_usd_cap - float(today_paid["total_cost_usd"])),
                    6,
                ),
                "remaining_paid_tokens": max(
                    0,
                    budgets.daily_token_cap - int(today_paid["total_tokens"]),
                ),
            },
        }
