"""Shared RPM/RPD rate limiter, 3-state circuit breaker, failover, and budget enforcement."""

from __future__ import annotations

import asyncio
import math
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

import httpx

from assistant_agent.cloud.adapters import (
    AnthropicMessagesAdapter,
    CloudAdapterError,
    CloudProbeResult,
    OpenAICompatibleAdapter,
)
from assistant_agent.cloud.privacy import sanitize_outbound_messages
from assistant_agent.cloud.registry import (
    CloudBudgetConfig,
    CloudModelRecord,
    CloudProviderRecord,
    CloudProviderRegistry,
)
from assistant_agent.llm.client import LLMResponse, LocalLLMUnavailableError
from assistant_agent.memory.dlp import redact_secrets
from assistant_agent.storage.db import Database

HealthStatus = Literal["healthy", "cooling_down", "rate_limited", "unusable"]


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _utc_today_str() -> str:
    return datetime.now(UTC).date().isoformat()


class CloudUnavailableError(LocalLLMUnavailableError):
    """Raised when a cloud model or failover chain cannot complete a request."""


class CloudBudgetExceededError(CloudUnavailableError):
    """Raised (fail-closed) when Paid Pool daily USD or token caps are exceeded."""


@dataclass(slots=True)
class CloudModelHealth:
    """Live runtime circuit-breaker state for a single cloud model slug."""

    status: HealthStatus = "healthy"
    cooldown_until: float | None = None
    consecutive_failures: int = 0
    last_error: str | None = None
    last_status_code: int | None = None
    last_error_at: str | None = None

    def refresh(self, now: float) -> HealthStatus:
        """Auto-recover transient rate_limited or cooling_down states after cooldown expiry."""
        if (
            self.status in {"rate_limited", "cooling_down"}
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


class CloudRouter:
    """Routes direct cloud chat and cloud.consult calls with shared limits and failover."""

    def __init__(
        self,
        *,
        registry: CloudProviderRegistry,
        db: Database,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] | None = None,
        utc_date_fn: Callable[[], str] | None = None,
        extra_secrets_provider: Callable[[], Sequence[str]] | None = None,
    ) -> None:
        self.registry = registry
        self.db = db
        self._clock = clock or time.monotonic
        self._utc_date_fn = utc_date_fn or _utc_today_str
        self._extra_secrets_provider = extra_secrets_provider
        self._openai_adapter = OpenAICompatibleAdapter(transport=transport)
        self._anthropic_adapter = AnthropicMessagesAdapter(transport=transport)
        self._lock = threading.RLock()
        self._rpm_windows: dict[str, deque[float]] = {}
        self._rpd_counts: dict[str, tuple[str, int]] = {}
        self._health: dict[str, CloudModelHealth] = {}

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
        if provider is not None and provider.api_key:
            secrets_list.append(provider.api_key)
        return secrets_list

    def _get_health_locked(self, model_slug: str) -> CloudModelHealth:
        key = model_slug.strip().lower()
        health = self._health.get(key)
        if health is None:
            health = CloudModelHealth()
            self._health[key] = health
        health.refresh(self._clock())
        return health

    def get_model_health(self, model_slug: str) -> CloudModelHealth:
        """Return a copy/snapshot of the model's current health state."""
        with self._lock:
            h = self._get_health_locked(model_slug)
            return CloudModelHealth(
                status=h.status,
                cooldown_until=h.cooldown_until,
                consecutive_failures=h.consecutive_failures,
                last_error=h.last_error,
                last_status_code=h.last_status_code,
                last_error_at=h.last_error_at,
            )

    def get_model_health_dict(self, model_slug: str) -> dict[str, Any]:
        """Return serialized live health dictionary for API/status responses."""
        with self._lock:
            now = self._clock()
            return self._get_health_locked(model_slug).to_dict(now)

    def reset_model_health(self, model_slug: str) -> dict[str, Any]:
        """Reset a model's circuit breaker back to healthy."""
        self.registry.get_model(model_slug)
        with self._lock:
            key = model_slug.strip().lower()
            self._health[key] = CloudModelHealth()
            return self._health[key].to_dict(self._clock())

    def remove_model_state(self, model_slug: str) -> None:
        """Clean up health tracking for a deleted model."""
        with self._lock:
            self._health.pop(model_slug.strip().lower(), None)

    def remove_provider_state(self, provider_id: str, model_slugs: Sequence[str] = ()) -> None:
        """Clean up rate-limit and health state for a deleted provider."""
        with self._lock:
            clean_id = provider_id.strip().lower()
            self._rpm_windows.pop(clean_id, None)
            self._rpd_counts.pop(clean_id, None)
            for slug in model_slugs:
                self._health.pop(slug.strip().lower(), None)

    def get_provider_rpm_status(self, provider_id: str) -> tuple[int, int | None]:
        """Return (requests_in_last_60s, effective_rpm_limit_or_none) for a provider."""
        provider = self.registry.get_provider(provider_id)
        with self._lock:
            now = self._clock()
            window = self._rpm_windows.setdefault(provider.id, deque())
            cutoff = now - 60.0
            while window and window[0] <= cutoff:
                window.popleft()
            limit = provider.rpm_limit if provider.rpm_limit_enabled else None
            return len(window), limit

    def _reserve_rate_limit_slot(
        self,
        provider: CloudProviderRecord,
        model: CloudModelRecord,
    ) -> None:
        """Check and reserve a shared RPM/RPD slot or raise rate-limited CloudAdapterError."""
        with self._lock:
            now = self._clock()
            today = self._utc_date_fn()
            window = self._rpm_windows.setdefault(provider.id, deque())
            cutoff = now - 60.0
            while window and window[0] <= cutoff:
                window.popleft()

            if provider.rpm_limit_enabled and len(window) >= provider.rpm_limit:
                oldest = window[0]
                retry_after = max(1.0, math.ceil(60.0 - (now - oldest)))
                raise CloudAdapterError(
                    f"{provider.name} local RPM limit reached ({len(window)}/{provider.rpm_limit} "
                    f"requests in 60s); retry in {int(retry_after)}s.",
                    provider_id=provider.id,
                    model_slug=model.id,
                    status_code=429,
                    retry_after_seconds=retry_after,
                    rate_limited=True,
                )

            if provider.rpd_limit_enabled and provider.rpd_limit is not None:
                stored_day, stored_count = self._rpd_counts.get(provider.id, (today, 0))
                current_rpd = stored_count if stored_day == today else 0
                if current_rpd >= provider.rpd_limit:
                    raise CloudAdapterError(
                        f"{provider.name} daily RPD limit reached ({current_rpd}/"
                        f"{provider.rpd_limit} requests today).",
                        provider_id=provider.id,
                        model_slug=model.id,
                        status_code=429,
                        retry_after_seconds=3600.0,
                        rate_limited=True,
                    )
                self._rpd_counts[provider.id] = (today, current_rpd + 1)

            window.append(now)

    def _record_success(self, model_slug: str) -> None:
        with self._lock:
            health = self._get_health_locked(model_slug)
            health.status = "healthy"
            health.cooldown_until = None
            health.consecutive_failures = 0
            health.last_error = None
            health.last_status_code = None
            health.last_error_at = None

    def _record_failure(
        self,
        model_slug: str,
        err: CloudAdapterError,
        *,
        mark_unusable_on_retry_exhausted: bool = True,
    ) -> None:
        with self._lock:
            now = self._clock()
            health = self._get_health_locked(model_slug)
            safe_detail = redact_secrets(err.detail, extra_secrets=self._collect_extra_secrets())
            health.last_error = safe_detail
            health.last_status_code = err.status_code
            health.last_error_at = _utc_now_iso()

            if err.rate_limited or err.status_code == 429:
                retry_after = float(err.retry_after_seconds or 60.0)
                health.status = "rate_limited"
                health.cooldown_until = now + max(1.0, retry_after)
                return

            if err.hard_error:
                health.status = "unusable"
                health.cooldown_until = None
                health.consecutive_failures += 1
                return

            # Retryable / 5xx / network error after retry exhaustion
            health.consecutive_failures += 1
            if mark_unusable_on_retry_exhausted or health.consecutive_failures >= 2:
                health.status = "unusable"
                health.cooldown_until = None
            else:
                health.status = "cooling_down"
                health.cooldown_until = now + 30.0

    def check_paid_budget(self) -> tuple[bool, CloudBudgetConfig, dict[str, Any]]:
        """Return (within_budget, budget_config, today_paid_totals)."""
        budgets = self.registry.get_budgets()
        today_paid = self.db.get_cloud_daily_totals(pool="paid", utc_date=self._utc_date_fn())
        usd_exceeded = float(today_paid["total_cost_usd"]) >= float(budgets.daily_usd_cap)
        tokens_exceeded = int(today_paid["total_tokens"]) >= int(budgets.daily_token_cap)
        within = not (usd_exceeded or tokens_exceeded)
        return within, budgets, today_paid

    async def _invoke_model_once(
        self,
        *,
        provider: CloudProviderRecord,
        model: CloudModelRecord,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        max_tokens: int | None,
        caller: str,
        session_id: str | None,
    ) -> tuple[LLMResponse, bool, float]:
        """Execute outbound sanitization, shared RPM/RPD check, 1 retry on 5xx, and usage log."""
        extra_secrets = self._collect_extra_secrets(provider)
        sanitized = sanitize_outbound_messages(
            messages,
            redact_pii=provider.redact_pii,
            extra_secrets=extra_secrets,
        )
        adapter = self._adapter_for(provider)
        t0 = time.perf_counter()

        try:
            self._reserve_rate_limit_slot(provider, model)
        except CloudAdapterError as rl_err:
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            self._record_failure(model.id, rl_err)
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
            )
            raise

        last_err: CloudAdapterError | None = None
        for attempt in (1, 2):
            try:
                resp = await adapter.chat_completion(
                    provider,
                    model,
                    sanitized.messages,
                    tools=tools,
                    max_tokens=max_tokens,
                )
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                cost_usd = estimate_cost_usd(
                    model,
                    resp.prompt_tokens,
                    resp.completion_tokens,
                )
                self._record_success(model.id)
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
                )
                return resp, sanitized.pii_redacted, cost_usd
            except asyncio.CancelledError:
                raise
            except CloudAdapterError as exc:
                last_err = exc
                if exc.retryable and attempt == 1:
                    continue
                break

        assert last_err is not None
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        self._record_failure(
            model.id,
            last_err,
            mark_unusable_on_retry_exhausted=True,
        )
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
    ) -> LLMResponse:
        """Execute a direct cloud chat turn for an enabled cloud:* model slug."""
        model = self.registry.get_model(model_slug)
        provider = self.registry.get_provider(model.provider_id)
        if not provider.enabled:
            raise CloudUnavailableError(f"Cloud provider {provider.name!r} is disabled.")
        if not model.enabled or not model.allow_in_chat:
            raise CloudUnavailableError(
                f"Cloud model {model.id!r} is disabled or not allowed in chat."
            )

        with self._lock:
            now = self._clock()
            health = self._get_health_locked(model.id)
            status = health.refresh(now)
            if status == "unusable":
                raise CloudUnavailableError(
                    f"Cloud model {model.id!r} is marked unusable: "
                    f"{health.last_error or 'reset or patch model_id in APIs settings.'}"
                )
            if status in {"rate_limited", "cooling_down"}:
                wait_s = health.retry_after_seconds(now)
                raise CloudUnavailableError(
                    f"Cloud model {model.id!r} is currently {status}"
                    + (f" (retry in {wait_s}s)." if wait_s else ".")
                )

        try:
            resp, _, _ = await self._invoke_model_once(
                provider=provider,
                model=model,
                messages=messages,
                tools=tools,
                max_tokens=max_tokens,
                caller="chat",
                session_id=session_id,
            )
            return resp
        except CloudAdapterError as exc:
            raise CloudUnavailableError(exc.detail) from exc

    async def test_model(self, model_slug: str) -> tuple[CloudProbeResult, dict[str, Any]]:
        """Run a live connectivity probe on a model and update its circuit-breaker state."""
        model = self.registry.get_model(model_slug)
        provider = self.registry.get_provider(model.provider_id)
        adapter = self._adapter_for(provider)
        extra_secrets = self._collect_extra_secrets(provider)
        result = await adapter.test_model(provider, model)

        if result.ok:
            self._record_success(model.id)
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
            self._record_failure(model.id, err, mark_unusable_on_retry_exhausted=True)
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
            )

        return result, self.get_model_health_dict(model.id)

    def _eligible_consult_models(self, pool: str) -> tuple[list[CloudModelRecord], list[str]]:
        """Return (healthy_eligible_models, skipped_reasons) for a given pool."""
        models = [
            m
            for m in self.registry.list_models(enabled_only=True)
            if m.allow_in_consult and m.pool == pool
        ]
        eligible: list[CloudModelRecord] = []
        skipped: list[str] = []
        with self._lock:
            now = self._clock()
            for model in models:
                provider = self.registry.get_provider(model.provider_id)
                if not provider.api_key.strip():
                    skipped.append(f"{model.id}: missing API key")
                    continue
                health = self._get_health_locked(model.id)
                status = health.refresh(now)
                if status != "healthy":
                    skipped.append(f"{model.id}: {status}")
                    continue
                eligible.append(model)
        return eligible, skipped

    async def consult(
        self,
        *,
        task: str,
        context: str | None = None,
        prefer_pool: Literal["auto", "free", "paid"] | None = None,
        max_tokens: int | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Run a monitored cloud.consult request with Free->Paid spillover and failover."""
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
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    "You are an expert technical reasoning and coding consultant. "
                    "Provide a concise, accurate, directly actionable answer."
                ),
            },
            {"role": "user", "content": user_msg},
        ]

        attempts: list[str] = []

        async def _try_pool(pool_name: str) -> dict[str, Any] | None:
            candidates, skipped = self._eligible_consult_models(pool_name)
            attempts.extend(skipped)
            for model in candidates:
                provider = self.registry.get_provider(model.provider_id)
                try:
                    resp, pii_redacted, cost_usd = await self._invoke_model_once(
                        provider=provider,
                        model=model,
                        messages=messages,
                        tools=None,
                        max_tokens=max_tokens,
                        caller="cloud.consult",
                        session_id=session_id,
                    )
                    return {
                        "ok": True,
                        "model_slug": model.id,
                        "provider_id": provider.id,
                        "upstream_model_id": model.model_id,
                        "pool": model.pool,
                        "content": resp.content,
                        "reasoning_content": resp.reasoning_content,
                        "prompt_tokens": resp.prompt_tokens,
                        "completion_tokens": resp.completion_tokens,
                        "total_tokens": resp.total_tokens,
                        "estimated_cost_usd": cost_usd,
                        "pii_redacted": pii_redacted,
                        "failover_attempts": list(attempts),
                    }
                except CloudAdapterError as exc:
                    attempts.append(f"{model.id}: {exc.detail}")
                    continue
            return None

        if mode in {"auto", "free"}:
            free_result = await _try_pool("free")
            if free_result is not None:
                return free_result
            if mode == "free":
                raise CloudUnavailableError(
                    "No eligible Free Pool cloud models succeeded"
                    + (f" ({'; '.join(attempts)})" if attempts else ".")
                )

        # Paid spillover (mode == "paid" or mode == "auto" after free exhaustion)
        budgets = self.registry.get_budgets()
        if mode == "auto" and not budgets.auto_spillover_to_paid:
            raise CloudUnavailableError(
                "All Free Pool cloud models are unavailable and auto_spillover_to_paid is disabled"
                + (f" ({'; '.join(attempts)})" if attempts else ".")
            )

        all_paid = [
            m
            for m in self.registry.list_models(enabled_only=True)
            if m.allow_in_consult and m.pool == "paid"
        ]
        if mode == "paid" or all_paid:
            within_budget, budget_cfg, today_paid = self.check_paid_budget()
            if not within_budget:
                raise CloudBudgetExceededError(
                    f"Paid Pool daily budget exceeded: spent "
                    f"${today_paid['total_cost_usd']:.4f} / ${budget_cfg.daily_usd_cap:.2f} USD, "
                    f"{today_paid['total_tokens']} / {budget_cfg.daily_token_cap} tokens."
                )

            paid_result = await _try_pool("paid")
            if paid_result is not None:
                return paid_result

        raise CloudUnavailableError(
            "No eligible cloud models available or all attempts failed"
            + (f" ({'; '.join(attempts)})" if attempts else ".")
        )

    def get_status_report(self) -> dict[str, Any]:
        """Return live overview of providers, models, health states, RPM counts, and budgets."""
        providers_out: list[dict[str, Any]] = []
        for provider in self.registry.list_providers():
            rpm_current, rpm_limit = self.get_provider_rpm_status(provider.id)
            pdata = provider.to_safe_dict()
            pdata["rpm_current"] = rpm_current
            pdata["rpm_limit_effective"] = rpm_limit
            providers_out.append(pdata)

        models_out: list[dict[str, Any]] = []
        for model in self.registry.list_models():
            health_dict = self.get_model_health_dict(model.id)
            rpm_current, rpm_limit = self.get_provider_rpm_status(model.provider_id)
            mdata = model.to_dict()
            mdata.update(health_dict)
            mdata["rpm_current"] = rpm_current
            mdata["rpm_limit"] = rpm_limit
            models_out.append(mdata)

        within_budget, budgets, today_paid = self.check_paid_budget()
        today_free = self.db.get_cloud_daily_totals(pool="free", utc_date=self._utc_date_fn())
        return {
            "providers": providers_out,
            "models": models_out,
            "budgets": budgets.to_dict(),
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
