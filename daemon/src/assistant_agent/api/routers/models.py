"""Local model catalog, Cloud Gateway, Web-LLM, and orchestrator settings APIRouter."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Mapping
from contextlib import suppress
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel

from assistant_agent.cloud import (
    CloudModelNotFoundError,
    CloudModelRecord,
    CloudProviderAlreadyExistsError,
    CloudProviderNotFoundError,
    CloudProviderRecord,
    CloudRouter,
    CloudValidationError,
)
from assistant_agent.cloud.adapters import resolve_cloud_thinking_config
from assistant_agent.cloud.registry import CloudApiKeyNotFoundError
from assistant_agent.memory.dlp import redact_secrets
from assistant_agent.web_llm import WebLlmUnavailableError

from ..context import ApiContext
from ..schemas import (
    CloudApiKeyResponse,
    CloudBudgetResponse,
    CloudDailyBreakdownItem,
    CloudModelResponse,
    CloudOverviewResponse,
    CloudPoolTotalsResponse,
    CloudPresetsResponse,
    CloudProviderPresetResponse,
    CloudProviderResponse,
    CloudSyncAllResponse,
    CloudSyncProviderResponse,
    CloudSyncSettingsResponse,
    CloudTodayUsageResponse,
    CloudUsageEntryResponse,
    CloudUsageResponse,
    CreateCloudApiKeyRequest,
    CreateCloudModelRequest,
    CreateCloudProviderRequest,
    DeleteCloudApiKeyResponse,
    DeleteCloudModelResponse,
    DeleteCloudProviderResponse,
    ModelProfileSummary,
    ModelsDevCacheSummaryResponse,
    OrchestratorSettingsResponse,
    PruneDeprecatedModelsResponse,
    ResetCloudApiKeyResponse,
    ResetCloudModelResponse,
    TestCloudModelResponse,
    UpdateCloudApiKeyRequest,
    UpdateCloudBudgetRequest,
    UpdateCloudModelRequest,
    UpdateCloudProviderRequest,
    UpdateCloudSyncSettingsRequest,
    UpdateOrchestratorSettingsRequest,
    UpdateWebLlmSettingsRequest,
    WebLlmFocusResponse,
    WebLlmOpenSignInRequest,
    WebLlmProviderStatusResponse,
    WebLlmResumeProviderResponse,
    WebLlmSignInResponse,
    WebLlmStatusResponse,
    WebLlmTestRequest,
    WebLlmTestResponse,
)

if TYPE_CHECKING:
    from ..app import AppState


class WebLlmCloseBrowserResponse(BaseModel):
    ok: bool = True
    closed: bool
    status: WebLlmStatusResponse


def _to_cloud_key_response(
    provider_id: str,
    key_dict: dict[str, Any],
    router: CloudRouter,
) -> CloudApiKeyResponse:
    kid = str(key_dict["id"])
    rpm_cur, rpm_lim = router.get_key_rpm_status(provider_id, kid)
    khealth = router.get_key_health_dict(provider_id, kid)
    return CloudApiKeyResponse(
        **key_dict,
        **khealth,
        rpm_current=rpm_cur,
        rpm_limit_effective=rpm_lim,
    )


def _to_cloud_provider_response(
    provider: CloudProviderRecord,
    router: CloudRouter,
) -> CloudProviderResponse:
    rpm_current, rpm_limit_effective = router.get_provider_rpm_status(provider.id)
    data = provider.to_safe_dict()
    data["rpm_current"] = rpm_current
    data["rpm_limit_effective"] = rpm_limit_effective
    data["api_keys"] = [
        _to_cloud_key_response(provider.id, kdict, router) for kdict in data.get("api_keys", [])
    ]
    return CloudProviderResponse(**data)


def _to_cloud_model_response(
    model: CloudModelRecord,
    router: CloudRouter,
    *,
    reliability_stats: Mapping[str, Mapping[str, Any]] | None = None,
) -> CloudModelResponse:
    health_dict = router.get_model_health_dict(model.id)
    rel_dict = router.get_model_reliability_dict(
        model.id,
        model.quality_score,
        stats_by_slug=reliability_stats,
    )
    rpm_current, rpm_limit = router.get_provider_rpm_status(model.provider_id)
    data = model.to_dict()
    data.update(health_dict)
    data.update(rel_dict)
    data["rpm_current"] = rpm_current
    data["rpm_limit"] = rpm_limit
    return CloudModelResponse(**data)


def _build_cloud_today_usage(st: AppState) -> tuple[bool, CloudTodayUsageResponse]:
    within_budget, _, today_paid = st.cloud_router.check_paid_budget()
    budgets = st.cloud_registry.get_budgets()
    today_free = st.db.get_cloud_daily_totals(pool="free", utc_date=st.cloud_router._utc_date_fn())
    return within_budget, CloudTodayUsageResponse(
        utc_date=today_paid["utc_date"],
        free=CloudPoolTotalsResponse(**today_free),
        paid=CloudPoolTotalsResponse(**today_paid),
        remaining_paid_usd=round(
            max(0.0, budgets.daily_usd_cap - float(today_paid["total_cost_usd"])),
            6,
        ),
        remaining_paid_tokens=max(
            0,
            budgets.daily_token_cap - int(today_paid["total_tokens"]),
        ),
    )


def build_models_router(ctx: ApiContext) -> APIRouter:
    """Build APIRouter serving /models, /cloud/*, /web-llm/*, and /orchestrator/* endpoints."""
    router = APIRouter()
    _state = ctx.get_state
    require_bearer_auth = ctx.require_bearer_auth
    _broadcast_global_event = ctx.broadcast_global_event

    @router.get("/models", response_model=list[ModelProfileSummary])
    async def get_models() -> list[ModelProfileSummary]:
        st = _state()
        items = [
            ModelProfileSummary(
                name=name,
                model=profile.model,
                temperature=profile.temperature,
                top_p=profile.top_p,
                top_k=profile.top_k,
                min_p=profile.min_p,
                repeat_penalty=profile.repeat_penalty,
                presence_penalty=profile.presence_penalty,
                reasoning_effort=profile.reasoning_effort,
                enable_thinking=profile.enable_thinking,
                display_name=profile.display_name or name,
                parameter_size=profile.parameter_size,
                short_label=profile.short_label or (profile.display_name or name),
                supports_reasoning_effort=profile.supports_reasoning_effort,
                reasoning_efforts=list(profile.reasoning_efforts),
                supported_reasoning_efforts=list(profile.reasoning_efforts),
                default_reasoning_effort=profile.default_reasoning_effort,
                thinking_mode=profile.thinking_mode,
                thinking_options=list(profile.thinking_options),
                default_thinking=profile.default_thinking,
                context_window=profile.context_window,
                supports_vision=profile.supports_vision,
                supports_tools=profile.supports_tools,
                supports_parallel_tool_calls=profile.supports_parallel_tool_calls,
                resource_pool=profile.resource_pool,
                hidden_in_selector=profile.hidden_in_selector,
                is_cloud=False,
            )
            for name, profile in st.config.model_profiles.items()
        ]
        cloud_models = [
            cmodel
            for cmodel in st.cloud_registry.list_models(enabled_only=True)
            if cmodel.allow_in_chat
        ]
        reliability_stats = (
            st.db.get_cloud_model_reliability_stats(window_hours=24) if cloud_models else {}
        )
        for cmodel in cloud_models:
            health = st.cloud_router.get_model_health_dict(cmodel.id)
            rel = st.cloud_router.get_model_reliability_dict(
                cmodel.id,
                cmodel.quality_score,
                stats_by_slug=reliability_stats,
            )
            cprovider = st.cloud_registry.get_provider(cmodel.provider_id)
            thinking_cfg = resolve_cloud_thinking_config(cprovider, cmodel)
            items.append(
                ModelProfileSummary(
                    name=cmodel.id,
                    model=cmodel.model_id,
                    temperature=1.0,
                    top_p=1.0,
                    top_k=0,
                    min_p=0.0,
                    repeat_penalty=1.0,
                    presence_penalty=0.0,
                    display_name=cmodel.display_name,
                    parameter_size=cmodel.pool.upper(),
                    short_label=cmodel.display_name,
                    supports_reasoning_effort=thinking_cfg["supports_reasoning_effort"],
                    reasoning_efforts=list(thinking_cfg["reasoning_efforts"]),
                    supported_reasoning_efforts=list(
                        thinking_cfg.get("supported_reasoning_efforts", ())
                    ),
                    default_reasoning_effort=thinking_cfg["default_reasoning_effort"],
                    thinking_mode=thinking_cfg["thinking_mode"],
                    thinking_options=list(thinking_cfg["thinking_options"]),
                    default_thinking=thinking_cfg["default_thinking"],
                    context_window=cmodel.context_window,
                    supports_vision=cmodel.supports_vision,
                    supports_tools=cmodel.supports_tools,
                    supports_parallel_tool_calls=True,
                    resource_pool=f"cloud:{cmodel.provider_id}",
                    hidden_in_selector=False,
                    is_cloud=True,
                    provider_id=cmodel.provider_id,
                    pool=cmodel.pool,
                    health_status=str(health["health_status"]),
                    capability=cmodel.capability,
                    quality_score=cmodel.quality_score,
                    effective_quality_score=rel["effective_quality_score"],
                    reliability_penalty=rel["reliability_penalty"],
                    reliability_sample_count=rel["reliability_sample_count"],
                    reliability_success_rate=rel["reliability_success_rate"],
                    user_overridden_score=cmodel.user_overridden_score,
                    auto_quality_score=cmodel.auto_quality_score,
                    metadata_source=cmodel.metadata_source,
                    is_meta_router=cmodel.is_meta_router,
                    provider_may_log=cmodel.provider_may_log,
                    supports_reasoning=cmodel.supports_reasoning,
                    deprecated=cmodel.deprecated,
                    source=cmodel.source,
                )
            )
        return items

    @router.get(
        "/cloud/presets",
        response_model=CloudPresetsResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_cloud_presets() -> CloudPresetsResponse:
        st = _state()
        return CloudPresetsResponse(
            presets=[
                CloudProviderPresetResponse(**preset.to_dict())
                for preset in st.cloud_registry.list_presets()
            ]
        )

    @router.get(
        "/cloud/overview",
        response_model=CloudOverviewResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_cloud_overview() -> CloudOverviewResponse:
        st = _state()
        within_budget, today_usage = _build_cloud_today_usage(st)
        budgets = st.cloud_registry.get_budgets()
        sync_settings = st.cloud_registry.get_sync_settings()
        reliability_stats = st.db.get_cloud_model_reliability_stats(window_hours=24)
        cache_summary = st.cloud_discovery.get_models_dev_cache_summary()
        return CloudOverviewResponse(
            providers=[
                _to_cloud_provider_response(p, st.cloud_router)
                for p in st.cloud_registry.list_providers()
            ],
            models=[
                _to_cloud_model_response(m, st.cloud_router, reliability_stats=reliability_stats)
                for m in st.cloud_registry.list_models()
            ],
            budgets=CloudBudgetResponse(**budgets.to_dict()),
            sync_settings=CloudSyncSettingsResponse(**sync_settings.to_dict()),
            models_dev_cache=ModelsDevCacheSummaryResponse(**cache_summary.to_dict()),
            paid_within_budget=within_budget,
            today_usage=today_usage,
        )

    @router.post(
        "/cloud/providers",
        response_model=CloudProviderResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def create_cloud_provider(req: CreateCloudProviderRequest) -> CloudProviderResponse:
        st = _state()
        t0 = time.perf_counter()
        try:
            rec = st.cloud_registry.create_provider(
                preset=req.preset,
                name=req.name,
                provider_id=req.id,
                adapter=req.adapter,
                base_url=req.base_url,
                api_key=req.api_key,
                api_keys=(
                    [k.model_dump() for k in req.api_keys] if req.api_keys is not None else None
                ),
                enabled=req.enabled,
                rpm_limit_enabled=req.rpm_limit_enabled,
                rpm_limit=req.rpm_limit,
                rpd_limit_enabled=req.rpd_limit_enabled,
                rpd_limit=req.rpd_limit,
                redact_pii=req.redact_pii,
                anthropic_version=req.anthropic_version,
                extra_headers=req.extra_headers,
            )
        except CloudProviderAlreadyExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except CloudValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="cloud.provider_create",
            arguments={"provider_id": rec.id, "preset": rec.preset, "adapter": rec.adapter},
            policy_tier="tier_0_read_only",
            decision="auto_allow",
            approval_status="auto_allowed",
            result_summary=json.dumps({"ok": True, "provider_id": rec.id}),
            duration_ms=elapsed_ms,
            event_scope="system_ops",
            action_type="system",
            target_resource=rec.id,
        )
        return _to_cloud_provider_response(rec, st.cloud_router)

    @router.patch(
        "/cloud/providers/{provider_id}",
        response_model=CloudProviderResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def update_cloud_provider(
        provider_id: str,
        req: UpdateCloudProviderRequest,
    ) -> CloudProviderResponse:
        st = _state()
        t0 = time.perf_counter()
        try:
            rec = st.cloud_registry.update_provider(
                provider_id,
                name=req.name,
                adapter=req.adapter,
                base_url=req.base_url,
                api_key=req.api_key,
                enabled=req.enabled,
                rpm_limit_enabled=req.rpm_limit_enabled,
                rpm_limit=req.rpm_limit,
                rpd_limit_enabled=req.rpd_limit_enabled,
                rpd_limit=req.rpd_limit,
                clear_rpd_limit=req.clear_rpd_limit,
                redact_pii=req.redact_pii,
                anthropic_version=req.anthropic_version,
                extra_headers=req.extra_headers,
            )
        except CloudProviderNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except CloudValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="cloud.provider_update",
            arguments={"provider_id": rec.id, "enabled": rec.enabled},
            policy_tier="tier_0_read_only",
            decision="auto_allow",
            approval_status="auto_allowed",
            result_summary=json.dumps({"ok": True, "provider_id": rec.id}),
            duration_ms=elapsed_ms,
            event_scope="system_ops",
            action_type="system",
            target_resource=rec.id,
        )
        return _to_cloud_provider_response(rec, st.cloud_router)

    @router.delete(
        "/cloud/providers/{provider_id}",
        response_model=DeleteCloudProviderResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_cloud_provider(provider_id: str) -> DeleteCloudProviderResponse:
        st = _state()
        t0 = time.perf_counter()
        try:
            deleted, removed_models = st.cloud_registry.delete_provider(provider_id)
        except CloudProviderNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        st.cloud_router.remove_provider_state(provider_id, removed_models)
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="cloud.provider_delete",
            arguments={"provider_id": provider_id},
            policy_tier="tier_0_read_only",
            decision="auto_allow",
            approval_status="auto_allowed",
            result_summary=json.dumps({"deleted": deleted, "removed_models": removed_models}),
            duration_ms=elapsed_ms,
            event_scope="system_ops",
            action_type="system",
            target_resource=provider_id,
        )
        return DeleteCloudProviderResponse(
            deleted=deleted,
            provider_id=provider_id.strip().lower(),
            removed_models=removed_models,
        )

    @router.post(
        "/cloud/providers/{provider_id}/keys",
        response_model=CloudApiKeyResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def create_cloud_provider_key(
        provider_id: str,
        req: CreateCloudApiKeyRequest,
    ) -> CloudApiKeyResponse:
        st = _state()
        try:
            new_key, is_first_enabled = st.cloud_registry.add_provider_key(
                provider_id,
                api_key=req.api_key,
                label=req.label,
                key_id=req.id,
                enabled=req.enabled,
                rpm_limit_enabled=req.rpm_limit_enabled,
                rpm_limit=req.rpm_limit,
                rpd_limit_enabled=req.rpd_limit_enabled,
                rpd_limit=req.rpd_limit,
            )
        except CloudProviderNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except CloudValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        if is_first_enabled:
            with suppress(Exception):
                await st.cloud_discovery.sync_provider(provider_id)
                refreshed = st.cloud_registry.get_provider(provider_id).get_key(new_key.id)
                if refreshed is not None:
                    new_key = refreshed

        return _to_cloud_key_response(provider_id, new_key.to_safe_dict(), st.cloud_router)

    @router.patch(
        "/cloud/providers/{provider_id}/keys/{key_id}",
        response_model=CloudApiKeyResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def update_cloud_provider_key(
        provider_id: str,
        key_id: str,
        req: UpdateCloudApiKeyRequest,
    ) -> CloudApiKeyResponse:
        st = _state()
        try:
            patched = st.cloud_registry.update_provider_key(
                provider_id,
                key_id,
                label=req.label,
                api_key=req.api_key,
                enabled=req.enabled,
                rpm_limit_enabled=req.rpm_limit_enabled,
                rpm_limit=req.rpm_limit,
                rpd_limit_enabled=req.rpd_limit_enabled,
                rpd_limit=req.rpd_limit,
                clear_rpd_limit=req.clear_rpd_limit,
            )
        except (CloudProviderNotFoundError, CloudApiKeyNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except CloudValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _to_cloud_key_response(provider_id, patched.to_safe_dict(), st.cloud_router)

    @router.delete(
        "/cloud/providers/{provider_id}/keys/{key_id}",
        response_model=DeleteCloudApiKeyResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_cloud_provider_key(
        provider_id: str,
        key_id: str,
    ) -> DeleteCloudApiKeyResponse:
        st = _state()
        try:
            deleted = st.cloud_registry.delete_provider_key(provider_id, key_id)
        except (CloudProviderNotFoundError, CloudApiKeyNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        st.cloud_router.remove_key_state(provider_id, key_id)
        return DeleteCloudApiKeyResponse(
            deleted=deleted,
            provider_id=provider_id.strip().lower(),
            key_id=key_id.strip().lower(),
        )

    @router.post(
        "/cloud/providers/{provider_id}/keys/{key_id}/reset",
        response_model=ResetCloudApiKeyResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def reset_cloud_provider_key(
        provider_id: str,
        key_id: str,
    ) -> ResetCloudApiKeyResponse:
        st = _state()
        try:
            st.cloud_router.reset_key_health(provider_id, key_id)
            provider = st.cloud_registry.get_provider(provider_id)
            key = provider.get_key(key_id)
            if key is None:
                raise CloudApiKeyNotFoundError(f"Unknown key {key_id!r}")
        except (CloudProviderNotFoundError, CloudApiKeyNotFoundError, KeyError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return ResetCloudApiKeyResponse(
            ok=True,
            key=_to_cloud_key_response(provider.id, key.to_safe_dict(), st.cloud_router),
        )

    @router.post(
        "/cloud/providers/{provider_id}/sync",
        response_model=CloudSyncProviderResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def sync_cloud_provider(provider_id: str) -> CloudSyncProviderResponse:
        st = _state()
        try:
            res = await st.cloud_discovery.sync_provider(provider_id)
        except CloudProviderNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return CloudSyncProviderResponse(**res.to_dict())

    @router.post(
        "/cloud/sync",
        response_model=CloudSyncAllResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def sync_all_cloud_providers() -> CloudSyncAllResponse:
        st = _state()
        res = await st.cloud_discovery.sync_all()
        return CloudSyncAllResponse(
            results=[CloudSyncProviderResponse(**r.to_dict()) for r in res.results],
            total_added=res.total_added,
            total_updated=res.total_updated,
            total_deprecated=res.total_deprecated,
            last_sync_at=res.last_sync_at,
        )

    @router.patch(
        "/cloud/sync-settings",
        response_model=CloudSyncSettingsResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def update_cloud_sync_settings(
        req: UpdateCloudSyncSettingsRequest,
    ) -> CloudSyncSettingsResponse:
        st = _state()
        try:
            updated = st.cloud_registry.update_sync_settings(
                auto_sync_interval_hours=req.auto_sync_interval_hours
            )
        except CloudValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return CloudSyncSettingsResponse(**updated.to_dict())

    @router.post(
        "/cloud/models/prune-deprecated",
        response_model=PruneDeprecatedModelsResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def prune_deprecated_cloud_models() -> PruneDeprecatedModelsResponse:
        st = _state()
        pruned_slugs = st.cloud_registry.prune_deprecated_models()
        for slug in pruned_slugs:
            st.cloud_router.remove_model_state(slug)
        return PruneDeprecatedModelsResponse(
            pruned_count=len(pruned_slugs),
            pruned_slugs=pruned_slugs,
        )

    @router.post(
        "/cloud/models",
        response_model=CloudModelResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def create_cloud_model(req: CreateCloudModelRequest) -> CloudModelResponse:
        st = _state()
        try:
            rec = st.cloud_registry.create_model(
                provider_id=req.provider_id,
                model_id=req.model_id,
                display_name=req.display_name,
                model_key=req.model_key,
                pool=req.pool,
                priority=req.priority,
                enabled=req.enabled,
                context_window=req.context_window,
                max_output_tokens=req.max_output_tokens,
                input_cost_per_1m_usd=req.input_cost_per_1m_usd,
                output_cost_per_1m_usd=req.output_cost_per_1m_usd,
                supports_tools=req.supports_tools,
                supports_vision=req.supports_vision,
                allow_in_chat=req.allow_in_chat,
                allow_in_consult=req.allow_in_consult,
                capability=req.capability,
                supports_reasoning=req.supports_reasoning,
                quality_score=req.quality_score,
                temperature=req.temperature,
                top_p=req.top_p,
                top_k=req.top_k,
            )
        except CloudProviderNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except CloudValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _to_cloud_model_response(rec, st.cloud_router)

    @router.patch(
        "/cloud/models/{model_slug}",
        response_model=CloudModelResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def update_cloud_model(
        model_slug: str,
        req: UpdateCloudModelRequest,
    ) -> CloudModelResponse:
        st = _state()
        try:
            rec = st.cloud_registry.update_model(
                model_slug,
                display_name=req.display_name,
                model_id=req.model_id,
                pool=req.pool,
                priority=req.priority,
                enabled=req.enabled,
                context_window=req.context_window,
                max_output_tokens=req.max_output_tokens,
                input_cost_per_1m_usd=req.input_cost_per_1m_usd,
                output_cost_per_1m_usd=req.output_cost_per_1m_usd,
                supports_tools=req.supports_tools,
                supports_vision=req.supports_vision,
                allow_in_chat=req.allow_in_chat,
                allow_in_consult=req.allow_in_consult,
                capability=req.capability,
                supports_reasoning=req.supports_reasoning,
                quality_score=req.quality_score,
                reset_score_override=req.reset_score_override,
                temperature=req.temperature,
                top_p=req.top_p,
                top_k=req.top_k,
            )
        except CloudModelNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except CloudValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _to_cloud_model_response(rec, st.cloud_router)

    @router.delete(
        "/cloud/models/{model_slug}",
        response_model=DeleteCloudModelResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_cloud_model(model_slug: str) -> DeleteCloudModelResponse:
        st = _state()
        try:
            deleted = st.cloud_registry.delete_model(model_slug)
        except CloudModelNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        st.cloud_router.remove_model_state(model_slug)
        return DeleteCloudModelResponse(deleted=deleted, model_slug=model_slug.strip().lower())

    @router.post(
        "/cloud/models/{model_slug}/test",
        response_model=TestCloudModelResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def test_cloud_model(model_slug: str) -> TestCloudModelResponse:
        st = _state()
        try:
            probe, _ = await st.cloud_router.test_model(model_slug)
            model = st.cloud_registry.get_model(model_slug)
        except (CloudModelNotFoundError, CloudProviderNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return TestCloudModelResponse(
            ok=probe.ok,
            status_code=probe.status_code,
            latency_ms=probe.latency_ms,
            error=probe.error,
            model=_to_cloud_model_response(model, st.cloud_router),
        )

    @router.post(
        "/cloud/models/{model_slug}/reset",
        response_model=ResetCloudModelResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def reset_cloud_model(model_slug: str) -> ResetCloudModelResponse:
        st = _state()
        try:
            st.cloud_router.reset_model_health(model_slug)
            model = st.cloud_registry.get_model(model_slug)
        except CloudModelNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return ResetCloudModelResponse(
            ok=True,
            model=_to_cloud_model_response(model, st.cloud_router),
        )

    @router.patch(
        "/cloud/budgets",
        response_model=CloudBudgetResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def update_cloud_budgets(req: UpdateCloudBudgetRequest) -> CloudBudgetResponse:
        st = _state()
        try:
            updated = st.cloud_registry.update_budgets(
                daily_usd_cap=req.daily_usd_cap,
                daily_token_cap=req.daily_token_cap,
                auto_spillover_to_paid=req.auto_spillover_to_paid,
            )
        except CloudValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return CloudBudgetResponse(**updated.to_dict())

    @router.get(
        "/cloud/usage",
        response_model=CloudUsageResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_cloud_usage(
        days: int = Query(default=7, ge=1, le=90),
        limit: int = Query(default=200, ge=1, le=1000),
    ) -> CloudUsageResponse:
        st = _state()
        _, today_usage = _build_cloud_today_usage(st)
        summary = st.db.get_cloud_usage_summary(days=days)
        entries = st.db.list_cloud_usage(days=days, limit=limit)
        extra_secrets = tuple(
            list(st.memory_manager._extra_secrets()) + st.cloud_registry.get_extra_secrets()
        )
        return CloudUsageResponse(
            days=days,
            today=today_usage,
            daily_breakdown=[
                CloudDailyBreakdownItem(**item) for item in summary["daily_breakdown"]
            ],
            entries=[
                CloudUsageEntryResponse(
                    id=e.id,
                    created_at=e.created_at,
                    caller=e.caller,
                    session_id=e.session_id,
                    provider_id=e.provider_id,
                    model_slug=e.model_slug,
                    upstream_model_id=e.upstream_model_id,
                    pool=e.pool,
                    prompt_tokens=e.prompt_tokens,
                    completion_tokens=e.completion_tokens,
                    estimated_cost_usd=e.estimated_cost_usd,
                    status=e.status,
                    latency_ms=e.latency_ms,
                    pii_redacted=e.pii_redacted,
                    error_summary=(
                        redact_secrets(e.error_summary, extra_secrets=extra_secrets)
                        if e.error_summary
                        else None
                    ),
                    key_id=e.key_id,
                    key_label=e.key_label,
                )
                for e in entries
            ],
        )

    def _build_web_llm_status(st: AppState) -> WebLlmStatusResponse:
        snap = st.web_llm_driver.status_snapshot()
        providers_map: dict[str, WebLlmProviderStatusResponse] = {
            site: WebLlmProviderStatusResponse(**prov)
            for site, prov in dict(snap.get("providers") or {}).items()
        }
        return WebLlmStatusResponse(
            enabled=bool(snap["enabled"]),
            default_provider=snap["default_provider"],
            idle_close_seconds=int(snap["idle_close_seconds"]),
            max_concurrent_tabs=int(snap["max_concurrent_tabs"]),
            redact_pii=bool(snap["redact_pii"]),
            engine=str(snap.get("engine") or "agent-browser"),
            chrome_installed=bool(snap["chrome_installed"]),
            chrome_path=snap.get("chrome_path"),
            chrome_initialized=bool(snap["chrome_initialized"]),
            browser_open=bool(snap["browser_open"]),
            active_tabs=int(snap["active_tabs"]),
            profile_path=str(snap["profile_path"]),
            providers=providers_map,
        )

    @router.get(
        "/web-llm/status",
        response_model=WebLlmStatusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_web_llm_status() -> WebLlmStatusResponse:
        return _build_web_llm_status(_state())

    @router.patch(
        "/web-llm/settings",
        response_model=WebLlmStatusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def update_web_llm_settings(
        req: UpdateWebLlmSettingsRequest,
    ) -> WebLlmStatusResponse:
        st = _state()
        providers_patch = (
            {k: v.model_dump(exclude_none=True) for k, v in req.providers.items()}
            if req.providers is not None
            else None
        )
        try:
            st.web_llm_registry.update_settings(
                enabled=req.enabled,
                default_provider=req.default_provider,
                providers=providers_patch,
                idle_close_seconds=req.idle_close_seconds,
                max_concurrent_tabs=req.max_concurrent_tabs,
                redact_pii=req.redact_pii,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _build_web_llm_status(st)

    @router.post(
        "/web-llm/open-signin",
        response_model=WebLlmSignInResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def open_web_llm_sign_in(
        req: WebLlmOpenSignInRequest | None = None,
    ) -> WebLlmSignInResponse:
        st = _state()
        site = req.site if req is not None else None
        try:
            profile_dir = await st.web_llm_driver.open_sign_in_window(site=site)
        except WebLlmUnavailableError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        status_obj = _build_web_llm_status(st)
        return WebLlmSignInResponse(
            ok=True,
            message=f"Opened visible Chrome sign-in window on {profile_dir}",
            chrome_path=status_obj.chrome_path,
            status=status_obj,
        )

    @router.post(
        "/web-llm/focus",
        response_model=WebLlmFocusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def focus_web_llm_window() -> WebLlmFocusResponse:
        st = _state()
        focused = await st.web_llm_driver.focus_window()
        return WebLlmFocusResponse(
            ok=True,
            focused=focused,
            status=_build_web_llm_status(st),
        )

    @router.post(
        "/web-llm/close-browser",
        response_model=WebLlmCloseBrowserResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def close_web_llm_browser() -> WebLlmCloseBrowserResponse:
        st = _state()
        closed = await st.web_llm_driver.close_browser()
        return WebLlmCloseBrowserResponse(
            ok=True,
            closed=bool(closed),
            status=_build_web_llm_status(st),
        )

    @router.post(
        "/web-llm/test",
        response_model=WebLlmTestResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def run_web_llm_test_endpoint(
        req: WebLlmTestRequest | None = None,
    ) -> WebLlmTestResponse:
        st = _state()
        payload = req if req is not None else WebLlmTestRequest()
        prompt = "Reply with just the number: what is 2 + 2?"
        t0 = time.monotonic()
        ok = False
        site: str | None = None
        latency_ms = 0
        snippet = ""
        failover_attempts: list[str] = []
        error: str | None = None

        try:
            res = await st.web_llm_driver.query(prompt)
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            raw_content = " ".join((res.content or "").split())
            snippet = raw_content[:219].rstrip() + "…" if len(raw_content) > 220 else raw_content
            site = res.site
            latency_ms = max(0, int(getattr(res, "latency_ms", elapsed_ms)))
            failover_attempts = list(getattr(res, "failover_attempts", ()) or ())
            if not snippet:
                ok = False
                error = "Web-LLM returned an empty response."
            else:
                ok = True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            latency_ms = max(0, int((time.monotonic() - t0) * 1000))
            error = str(exc)
        finally:
            if (
                payload.close_browser_after
                and getattr(st.web_llm_driver, "active_tabs", 0) == 0
                and getattr(st.web_llm_driver, "is_browser_open", False)
            ):
                with suppress(Exception):
                    await st.web_llm_driver.close_browser()

        return WebLlmTestResponse(
            ok=ok,
            site=site,
            latency_ms=latency_ms,
            snippet=snippet,
            failover_attempts=failover_attempts,
            error=error,
            status=_build_web_llm_status(st),
        )

    @router.post(
        "/web-llm/providers/{site}/resume",
        response_model=WebLlmResumeProviderResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def resume_web_llm_provider(site: str) -> WebLlmResumeProviderResponse:
        st = _state()
        try:
            prov_dict = st.web_llm_driver.resume_site(site)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return WebLlmResumeProviderResponse(
            ok=True,
            provider=WebLlmProviderStatusResponse(**prov_dict),
            status=_build_web_llm_status(st),
        )

    @router.get(
        "/orchestrator/settings",
        response_model=OrchestratorSettingsResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_orchestrator_settings() -> OrchestratorSettingsResponse:
        cfg_orch = _state().orchestrator_policy_store.get()
        return OrchestratorSettingsResponse(**cfg_orch.model_dump(mode="json"))

    @router.patch(
        "/orchestrator/settings",
        response_model=OrchestratorSettingsResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def patch_orchestrator_settings(
        req: UpdateOrchestratorSettingsRequest,
    ) -> OrchestratorSettingsResponse:
        changes = req.model_dump(exclude_none=True)
        try:
            updated = _state().orchestrator_policy_store.update(**changes)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        payload = updated.model_dump(mode="json")
        await _broadcast_global_event("orchestrator_settings_updated", payload)
        return OrchestratorSettingsResponse(**payload)

    return router
