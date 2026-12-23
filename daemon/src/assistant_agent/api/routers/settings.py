"""Settings, prompts, profile, tools, memory, skills, data vault, vision, and ops APIRouter."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status

from assistant_agent.agent.orchestrator import (
    BROWSER_TOOL_SCHEMAS,
    CLOUD_TOOL_SCHEMAS,
    DATA_TOOL_SCHEMAS,
    MEMORY_TOOL_SCHEMAS,
    SKILL_TOOL_SCHEMAS,
    SUBAGENT_DELEGATE_TOOL_SCHEMA,
    VISION_INSPECT_TOOL_SCHEMA,
)
from assistant_agent.agent.prompt_registry import PROMPT_GROUPS, PromptRegistry
from assistant_agent.agent.prompts import (
    PromptTarget,
    compose_system_prompt_from_registry,
    format_runtime_context_block,
)
from assistant_agent.data_vault import (
    DataFileRecord,
    DataVaultNotFoundError,
    DataVaultValidationError,
)
from assistant_agent.llm import LocalLLMUnavailableError
from assistant_agent.mcp import wire_to_canonical_name
from assistant_agent.memory import (
    MemoryRecord,
    MemorySecretRejectedError,
    MemoryValidationError,
)
from assistant_agent.ops import AuditAlreadyRunningError, AuditJobState
from assistant_agent.policy import PolicyDecision, PolicyTier
from assistant_agent.skills import (
    AgentsMdSnapshot,
    SkillAlreadyExistsError,
    SkillDetail,
    SkillNotFoundError,
    SkillRegistry,
    SkillSummary,
    SkillValidationError,
    WorkspaceSkillWarning,
)
from assistant_agent.storage import ApprovalStatus, Database
from assistant_agent.vision import DEFAULT_VISION_PROMPT

from ..context import ApiContext
from ..schemas import (
    AgentsMdSummaryResponse,
    AuditJobResponse,
    BackupListResponse,
    BrowserProfileItemResponse,
    BrowserProfilesListResponse,
    CleanupApplyRequest,
    CleanupResponse,
    ClearBrowserProfileCacheResponse,
    CreateBackupRequest,
    CreateBackupResponse,
    CreateMemoryRequest,
    CreateSkillRequest,
    DataDeleteResponse,
    DataFileItemResponse,
    DataFilesListResponse,
    DataReindexResponse,
    DataSearchHitResponse,
    DataSearchResponse,
    DeleteBackupResponse,
    DeleteMemoryResponse,
    DeleteSkillResponse,
    MemoryItemResponse,
    MemoryListResponse,
    OpsDoctorResponse,
    OpsStatusResponse,
    PromptPreviewResponse,
    PromptSectionResponse,
    PromptSettingsResponse,
    ResetBrowserProfileDataResponse,
    ResetPromptSettingsRequest,
    ServiceLogsResponse,
    SkillDetailResponse,
    SkillListResponse,
    SkillSummaryResponse,
    SkillWarningResponse,
    SqliteCheckpointResponse,
    SystemToolItem,
    SystemToolServerGroup,
    SystemToolsResponse,
    ToggleSkillRequest,
    UpdateMemoryRequest,
    UpdatePromptSettingsRequest,
    UpdateSkillRequest,
    UpdateUserProfileRequest,
    UserProfileResponse,
    VerifyBackupResponse,
    VisionInspectRequest,
    VisionInspectResponse,
)


def _to_data_file_response(rec: DataFileRecord) -> DataFileItemResponse:
    return DataFileItemResponse(
        rel_path=rec.rel_path,
        category=rec.category,
        file_type=rec.file_type,
        is_image=rec.is_image,
        size_bytes=rec.size_bytes,
        mtime_ns=rec.mtime_ns,
        sha256=rec.sha256,
        chunk_count=rec.chunk_count,
        char_count=rec.char_count,
        metadata=dict(rec.metadata),
        parse_error=rec.parse_error,
        indexed_at=rec.indexed_at,
    )


def _to_skill_warning(warning: WorkspaceSkillWarning) -> SkillWarningResponse:
    return SkillWarningResponse(
        code=warning.code,
        message=warning.message,
        skill_name=warning.skill_name,
        path=warning.path,
    )


def _to_agents_md_summary(snapshot: AgentsMdSnapshot | None) -> AgentsMdSummaryResponse | None:
    if snapshot is None:
        return None
    return AgentsMdSummaryResponse(
        exists=snapshot.exists,
        path=snapshot.path,
        status=snapshot.status,
        mode=snapshot.mode,
        chars=snapshot.chars,
        lines=snapshot.lines,
        est_tokens=snapshot.est_tokens,
        budget_compact=snapshot.budget_compact,
        budget_full=snapshot.budget_full,
        headings_count=snapshot.headings_count,
        warning=_to_skill_warning(snapshot.warning) if snapshot.warning is not None else None,
    )


def _to_skill_summary(summary: SkillSummary) -> SkillSummaryResponse:
    resources = list(summary.resources) if summary.resources else list(summary.references)
    return SkillSummaryResponse(
        slug=summary.slug,
        name=summary.name,
        description=summary.description,
        tags=list(summary.tags),
        enabled=summary.enabled,
        path=summary.path,
        references=list(summary.references),
        resources=resources,
        source=summary.source,
        updated_at=summary.updated_at,
        line_count=summary.line_count,
        char_count=summary.char_count,
        argument_hint=summary.argument_hint,
        license=summary.license,
        compatibility=summary.compatibility,
        parse_error=summary.parse_error,
        revision=summary.revision,
    )


def _to_skill_detail(detail: SkillDetail) -> SkillDetailResponse:
    base = _to_skill_summary(detail.summary)
    return SkillDetailResponse(
        **base.model_dump(),
        body=detail.body,
        frontmatter=dict(detail.frontmatter),
    )


def _build_skill_list_response(
    registry: SkillRegistry,
    *,
    force_reload: bool = False,
    workspace_path: str | None = None,
    workspace_trusted: bool = True,
    protected_dirs: tuple[str, ...] = (),
    home_dir: Path | None = None,
    repo_root: Path | None = None,
) -> SkillListResponse:
    if workspace_path is not None and workspace_path.strip():
        view = registry.resolve_for_workspace(
            workspace_path,
            workspace_trusted=workspace_trusted,
            protected_dirs=protected_dirs,
            home_dir=home_dir,
            repo_root=repo_root,
            force_reload=force_reload,
        )
        summaries = view.list_skills(include_disabled=True)
        enabled_count = sum(1 for s in summaries if s.enabled and s.parse_error is None)
        return SkillListResponse(
            skills=[_to_skill_summary(s) for s in summaries],
            skills_dir=registry.display_skills_dir(),
            revision=registry.revision,
            total=len(summaries),
            enabled_count=enabled_count,
            warnings=[_to_skill_warning(w) for w in view.warnings],
            agents_md=_to_agents_md_summary(view.agents_md),
        )
    summaries = registry.reload() if force_reload else registry.list_skills(include_disabled=True)
    enabled_count = sum(1 for s in summaries if s.enabled and s.parse_error is None)
    return SkillListResponse(
        skills=[_to_skill_summary(s) for s in summaries],
        skills_dir=registry.display_skills_dir(),
        revision=registry.revision,
        total=len(summaries),
        enabled_count=enabled_count,
        warnings=[],
        agents_md=None,
    )


def _to_memory_response(rec: MemoryRecord) -> MemoryItemResponse:
    return MemoryItemResponse(
        id=rec.id,
        memory_type=rec.memory_type,  # type: ignore[arg-type]
        content=rec.content,
        tags=list(rec.tags),
        source=rec.source,
        session_id=rec.session_id,
        importance=rec.importance,
        has_embedding=rec.has_embedding,
        created_at=rec.created_at,
        updated_at=rec.updated_at,
        last_accessed_at=rec.last_accessed_at,
        score=rec.score,
        retrieval_mode=rec.retrieval_mode,
    )


def _summarize_tool_parameters(schema: dict[str, Any]) -> str:
    props = schema.get("properties")
    if not isinstance(props, dict) or not props:
        return "none"
    required = set(schema.get("required") or [])
    parts: list[str] = []
    for key, meta in props.items():
        ptype = meta.get("type", "any") if isinstance(meta, dict) else "any"
        suffix = "*" if key in required else ""
        parts.append(f"{key}{suffix}: {ptype}")
    return ", ".join(parts)


def _categorize_rule(rule: Any) -> tuple[str, str, bool, str]:
    if rule is None:
        return ("unregistered", PolicyDecision.DENY.value, False, "Denied")
    if rule.tier is PolicyTier.TIER_0_READ_ONLY:
        return (
            rule.tier.value,
            PolicyDecision.AUTO_ALLOW.value,
            rule.requires_dry_run,
            "Read-Only",
        )
    if rule.tier is PolicyTier.TIER_1_LOCAL_WRITE:
        return (
            rule.tier.value,
            PolicyDecision.REQUIRE_APPROVAL.value,
            True,
            "Local Write / Sensitive Read",
        )
    if rule.tier is PolicyTier.TIER_3_EXTERNAL_SEND_WRITE:
        return (
            rule.tier.value,
            PolicyDecision.REQUIRE_APPROVAL.value,
            True,
            "External Send / Write (PIN)",
        )
    if rule.tier is PolicyTier.TIER_4_FORBIDDEN:
        return (
            rule.tier.value,
            PolicyDecision.DENY.value,
            False,
            "Forbidden",
        )
    return (
        rule.tier.value,
        PolicyDecision.REQUIRE_APPROVAL_AND_PKEXEC.value,
        rule.requires_dry_run,
        "Privileged (pkexec)",
    )


def _build_prompt_settings_response(
    db: Database,
    prompt_registry: PromptRegistry,
) -> PromptSettingsResponse:
    overrides = db.get_prompt_overrides()
    user_profile = db.get_user_profile()
    display_name = str(user_profile.get("display_name") or "")
    specs = prompt_registry.list_specs()
    items: list[PromptSectionResponse] = []
    groups: dict[str, list[PromptSectionResponse]] = {grp: [] for grp in PROMPT_GROUPS}
    for spec in specs:
        tier_ovr = overrides.get(spec.key, {})
        ovr_full = tier_ovr.get("full")
        ovr_compact = tier_ovr.get("compact")
        full_content = (ovr_full if isinstance(ovr_full, str) else spec.full)[: spec.max_length]
        compact_content = (ovr_compact if isinstance(ovr_compact, str) else spec.compact)[
            : spec.max_length
        ]
        is_ovr_full = full_content != spec.full
        is_ovr_compact = compact_content != spec.compact
        item = PromptSectionResponse(
            key=spec.key,
            title=spec.title,
            description=spec.description,
            content=full_content,
            default_content=spec.full,
            warn_on_edit=spec.warn_on_edit,
            is_customized=is_ovr_full,
            is_overridden=is_ovr_full,
            group=spec.group,
            max_length=spec.max_length,
            full_content=full_content,
            compact_content=compact_content,
            default_full=spec.full,
            default_compact=spec.compact,
            is_overridden_full=is_ovr_full,
            is_overridden_compact=is_ovr_compact,
            source_path=spec.source_path,
        )
        items.append(item)
        groups.setdefault(spec.group, []).append(item)

    _, _, composed_preview = compose_system_prompt_from_registry(
        registry=prompt_registry,
        overrides=overrides,
        target=PromptTarget(
            tier="full",
            family="markdown",
            supports_parallel_tool_calls=True,
            supports_vision=False,
            thinking_mode="none",
        ),
        user_display_name=display_name,
    )
    return PromptSettingsResponse(
        sections=items,
        groups=groups,
        total=len(items),
        composed_preview=composed_preview,
    )


def build_settings_router(ctx: ApiContext) -> APIRouter:
    """Build APIRouter for settings, profile, tools, memories, skills, data, vision, and ops."""
    router = APIRouter()
    _state = ctx.get_state
    require_bearer_auth = ctx.require_bearer_auth

    @router.post(
        "/vision/inspect",
        response_model=VisionInspectResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def inspect_vision(req: VisionInspectRequest) -> VisionInspectResponse:
        st = _state()
        prompt = (
            req.prompt
            if req.prompt is not None and req.prompt.strip()
            else (
                st.vision_inspector.default_prompt()
                if hasattr(st.vision_inspector, "default_prompt")
                else DEFAULT_VISION_PROMPT
            )
        )
        args = {"path": req.path, "prompt": prompt}
        evaluation = st.policy.evaluate("vision.inspect_image", args)
        tier_label = evaluation.tier.value if evaluation.tier is not None else "unregistered"

        if evaluation.decision is PolicyDecision.DENY:
            st.db.record_audit_event(
                session_id=None,
                tool_name="vision.inspect_image",
                arguments=args,
                policy_tier=tier_label,
                decision=evaluation.decision.value,
                approval_status="denied",
                error_text=evaluation.reason,
            )
            raise HTTPException(status_code=403, detail=evaluation.reason)

        if evaluation.decision is PolicyDecision.REQUIRE_APPROVAL:
            try:
                preview = await st.vision_inspector.inspect_image(
                    path=req.path,
                    prompt=prompt,
                    dry_run=True,
                )
            except FileNotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

            st.db.record_audit_event(
                session_id=None,
                tool_name="vision.inspect_image",
                arguments=args,
                policy_tier=tier_label,
                decision=evaluation.decision.value,
                dry_run_preview=json.dumps(preview),
                approval_status=ApprovalStatus.PENDING.value,
            )
            return VisionInspectResponse(
                ok=True,
                status="approval_required",
                policy_tier=tier_label,
                decision=evaluation.decision.value,
                path=preview["path"],
                mime_type=preview["mime_type"],
                size_bytes=preview["size_bytes"],
                message=preview.get("message"),
            )

        audit = st.db.record_audit_event(
            session_id=None,
            tool_name="vision.inspect_image",
            arguments=args,
            policy_tier=tier_label,
            decision=evaluation.decision.value,
            approval_status="auto_allowed",
        )
        t0 = time.monotonic()
        try:
            result = await st.vision_inspector.inspect_image(
                path=req.path,
                prompt=prompt,
                dry_run=req.dry_run,
            )
        except FileNotFoundError as exc:
            st.db.update_audit_result(audit.id, error_text=str(exc))
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            st.db.update_audit_result(audit.id, error_text=str(exc))
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LocalLLMUnavailableError as exc:
            st.db.update_audit_result(audit.id, error_text=str(exc))
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.update_audit_result(
            audit.id,
            result_summary=json.dumps(result)[:1000],
            duration_ms=elapsed_ms,
        )
        return VisionInspectResponse(
            ok=True,
            status="preview" if req.dry_run else "completed",
            policy_tier=tier_label,
            decision=evaluation.decision.value,
            path=result["path"],
            mime_type=result["mime_type"],
            size_bytes=result["size_bytes"],
            model_profile=result.get("model_profile"),
            analysis=result.get("analysis"),
            usage=result.get("usage") or {},
            message=result.get("message"),
        )

    @router.get(
        "/settings/prompts",
        response_model=PromptSettingsResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_prompt_settings() -> PromptSettingsResponse:
        st = _state()
        return _build_prompt_settings_response(st.db, st.prompt_registry)

    @router.put(
        "/settings/prompts",
        response_model=PromptSettingsResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def update_prompt_settings(req: UpdatePromptSettingsRequest) -> PromptSettingsResponse:
        st = _state()
        try:
            st.db.update_prompt_sections(
                req.updates or {},
                tier=req.tier,
                registry=st.prompt_registry,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _build_prompt_settings_response(st.db, st.prompt_registry)

    @router.post(
        "/settings/prompts/reset",
        response_model=PromptSettingsResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def reset_prompt_settings(req: ResetPromptSettingsRequest) -> PromptSettingsResponse:
        st = _state()
        try:
            st.db.reset_prompt_sections(
                req.resolved_section_key(),
                tier=req.tier,
                registry=st.prompt_registry,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _build_prompt_settings_response(st.db, st.prompt_registry)

    @router.get(
        "/settings/prompts/preview",
        response_model=PromptPreviewResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def preview_prompt_settings(
        tier: Literal["full", "compact"] = Query(default="full"),
        family: Literal["flat", "markdown", "xml"] = Query(default="markdown"),
        coding_mode: Literal["ask", "plan", "code"] = Query(default="ask"),
        supports_parallel_tool_calls: bool = Query(default=True),
    ) -> PromptPreviewResponse:
        st = _state()
        overrides = st.db.get_prompt_overrides()
        user_profile = st.db.get_user_profile()
        display_name = str(user_profile.get("display_name") or "")
        core_block = ""
        if user_profile.get("memory_enabled", True):
            with suppress(Exception):
                core_block = st.memory_manager.format_core_memories_block()
        skills_body = ""
        with suppress(Exception):
            skills_body = st.orchestrator._format_skills_index_body()
        coding_cfg = st.coding_policy_store.get()
        runtime_ctx = format_runtime_context_block(
            workspace_path=None,
            coding_mode=coding_mode,
            permission_mode=coding_cfg.default_permission_mode,
            sandbox_network_enabled=bool(coding_cfg.sandbox_network_enabled),
        )
        static_core, dynamic_suffix, composed_prompt = compose_system_prompt_from_registry(
            registry=st.prompt_registry,
            overrides=overrides,
            target=PromptTarget(
                tier=tier,
                family=family,
                supports_parallel_tool_calls=supports_parallel_tool_calls,
                supports_vision=False,
                thinking_mode="none",
            ),
            user_display_name=display_name,
            core_memories_body=core_block,
            skills_index_body=skills_body,
            coding_mode=coding_mode,
            runtime_context_body=runtime_ctx,
        )
        core_chars = len(static_core)
        return PromptPreviewResponse(
            tier=tier,
            family=family,
            coding_mode=coding_mode,
            static_core=static_core,
            dynamic_suffix=dynamic_suffix,
            composed_prompt=composed_prompt,
            static_core_chars=core_chars,
            static_core_estimated_tokens=round(core_chars / 4),
        )

    @router.get(
        "/profile",
        response_model=UserProfileResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_profile() -> UserProfileResponse:
        return UserProfileResponse(**_state().db.get_user_profile())

    @router.put(
        "/profile",
        response_model=UserProfileResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def update_profile(req: UpdateUserProfileRequest) -> UserProfileResponse:
        st = _state()
        if req.preferred_model is not None:
            try:
                st.orchestrator.resolve_model_profile(req.preferred_model)
            except (KeyError, ValueError) as exc:
                raise HTTPException(
                    status_code=422,
                    detail=f"Unknown or disabled preferred_model: {req.preferred_model!r}",
                ) from exc
        try:
            updated = st.db.update_user_profile(
                display_name=req.display_name,
                preferred_model=req.preferred_model,
                default_reasoning_effort=req.default_reasoning_effort,
                auto_episodic_summary=req.auto_episodic_summary,
                memory_enabled=req.memory_enabled,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return UserProfileResponse(**updated)

    @router.get(
        "/profile/browser-profiles",
        response_model=BrowserProfilesListResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_browser_profiles() -> BrowserProfilesListResponse:
        st = _state()
        profiles = st.browser_profile_manager.list_profiles()
        return BrowserProfilesListResponse(
            profiles=[BrowserProfileItemResponse(**p.to_dict()) for p in profiles]
        )

    @router.post(
        "/profile/browser-profiles/{profile_id}/clear-cache",
        response_model=ClearBrowserProfileCacheResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def clear_browser_profile_cache(
        profile_id: str,
    ) -> ClearBrowserProfileCacheResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            res = await st.browser_profile_manager.clear_cache(profile_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="profile.browser_clear_cache",
            arguments={"profile_id": profile_id},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps(res),
            duration_ms=elapsed_ms,
            event_scope="system_ops",
            action_type="system",
        )
        return ClearBrowserProfileCacheResponse(**res)

    @router.post(
        "/profile/browser-profiles/{profile_id}/reset-data",
        response_model=ResetBrowserProfileDataResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def reset_browser_profile_data(
        profile_id: str,
    ) -> ResetBrowserProfileDataResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            res = await st.browser_profile_manager.reset_data(profile_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="profile.browser_reset_data",
            arguments={"profile_id": profile_id},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps(res),
            duration_ms=elapsed_ms,
            event_scope="system_ops",
            action_type="system",
        )
        return ResetBrowserProfileDataResponse(**res)

    @router.get(
        "/system/tools",
        response_model=SystemToolsResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_system_tools() -> SystemToolsResponse:
        st = _state()
        grouped: dict[str, list[SystemToolItem]] = {
            server: [] for server in st.mcp_hub.list_connected_servers()
        }

        raw_tools = list(st.mcp_hub.list_openai_tools())
        if "browser" not in grouped:
            raw_tools.extend(BROWSER_TOOL_SCHEMAS)
            grouped["browser"] = []
        raw_tools.append(VISION_INSPECT_TOOL_SCHEMA)
        raw_tools.extend(MEMORY_TOOL_SCHEMAS)
        raw_tools.extend(SKILL_TOOL_SCHEMAS)
        raw_tools.extend(DATA_TOOL_SCHEMAS)
        raw_tools.extend(CLOUD_TOOL_SCHEMAS)
        raw_tools.append(SUBAGENT_DELEGATE_TOOL_SCHEMA)

        tier_counts: dict[str, int] = {}
        for entry in raw_tools:
            fn = entry.get("function") if isinstance(entry, dict) else None
            if not isinstance(fn, dict):
                continue
            wire_name = fn.get("name")
            if not isinstance(wire_name, str) or not wire_name:
                continue
            try:
                canonical = wire_to_canonical_name(wire_name)
                server_name, short_name = canonical.split(".", 1)
            except ValueError:
                canonical = wire_name
                server_name = "unknown"
                short_name = wire_name

            rule = st.policy.get_rule(canonical)
            tier, decision, requires_dry_run, category = _categorize_rule(rule)
            tier_counts[tier] = tier_counts.get(tier, 0) + 1
            params_schema = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {}

            item = SystemToolItem(
                canonical_name=canonical,
                short_name=short_name,
                server=server_name,
                description=str(fn.get("description") or (rule.description if rule else "")),
                tier=tier,
                decision=decision,
                requires_dry_run=requires_dry_run,
                category=category,
                parameters_summary=_summarize_tool_parameters(params_schema),
            )
            grouped.setdefault(server_name, []).append(item)

        server_groups = [
            SystemToolServerGroup(
                server=server_name,
                tool_count=len(tools_list),
                tools=tools_list,
            )
            for server_name, tools_list in grouped.items()
        ]
        total_tools = sum(group.tool_count for group in server_groups)
        return SystemToolsResponse(
            servers=server_groups,
            total_tools=total_tools,
            tier_counts=tier_counts,
        )

    @router.get(
        "/memories",
        response_model=MemoryListResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_memories(
        memory_type: Literal["core", "semantic", "episodic", "procedural"] | None = Query(
            default=None
        ),
        q: str | None = Query(default=None, max_length=300),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> MemoryListResponse:
        st = _state()
        all_items, counts_by_type, total = st.memory_manager.list_memories(
            memory_type=memory_type,
            limit=limit,
        )
        if q is not None and q.strip():
            hits = await st.memory_manager.search_memories(
                q.strip(),
                memory_type=memory_type,
                limit=limit,
            )
            items = [_to_memory_response(m) for m in hits]
        else:
            items = [_to_memory_response(m) for m in all_items]
        return MemoryListResponse(
            memories=items,
            counts_by_type=counts_by_type,
            total=total,
        )

    @router.post(
        "/memories",
        response_model=MemoryItemResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def create_memory(req: CreateMemoryRequest) -> MemoryItemResponse:
        st = _state()
        try:
            rec = await st.memory_manager.save_memory(
                memory_type=req.memory_type,
                content=req.content,
                tags=req.tags,
                source="user",
                importance=req.importance,
            )
        except (MemorySecretRejectedError, MemoryValidationError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _to_memory_response(rec)

    @router.patch(
        "/memories/{memory_id}",
        response_model=MemoryItemResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def update_memory(memory_id: str, req: UpdateMemoryRequest) -> MemoryItemResponse:
        st = _state()
        try:
            updated = await st.memory_manager.update_memory(
                memory_id,
                content=req.content,
                memory_type=req.memory_type,
                tags=req.tags,
                importance=req.importance,
            )
        except (MemorySecretRejectedError, MemoryValidationError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Memory not found: {memory_id!r}")
        return _to_memory_response(updated)

    @router.delete(
        "/memories/{memory_id}",
        response_model=DeleteMemoryResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_memory(memory_id: str) -> DeleteMemoryResponse:
        st = _state()
        deleted = st.memory_manager.delete_memory(memory_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Memory not found: {memory_id!r}")
        return DeleteMemoryResponse(deleted=True, memory_id=memory_id)

    @router.get(
        "/skills",
        response_model=SkillListResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_skills(
        workspace_path: str | None = Query(default=None),
        workspace_trusted: bool = Query(default=True),
    ) -> SkillListResponse:
        st = _state()
        cfg_policy = st.coding_policy_store.get()
        return _build_skill_list_response(
            st.skill_registry,
            force_reload=False,
            workspace_path=workspace_path,
            workspace_trusted=workspace_trusted,
            protected_dirs=tuple(cfg_policy.protected_directories),
            home_dir=st.policy._home_dir,
            repo_root=st.policy._repo_root,
        )

    @router.post(
        "/skills/reload",
        response_model=SkillListResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def reload_skills() -> SkillListResponse:
        return _build_skill_list_response(_state().skill_registry, force_reload=True)

    @router.post(
        "/skills",
        response_model=SkillDetailResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def create_skill(req: CreateSkillRequest) -> SkillDetailResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            detail = st.skill_registry.create_skill(
                slug=req.slug,
                description=req.description,
                body=req.body,
                tags=req.tags,
                enabled=req.enabled,
                argument_hint=req.argument_hint,
            )
        except SkillAlreadyExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except SkillValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="skills.create",
            arguments={"slug": detail.summary.slug, "enabled": detail.summary.enabled},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps({"slug": detail.summary.slug, "path": detail.summary.path}),
            duration_ms=elapsed_ms,
        )
        return _to_skill_detail(detail)

    @router.get(
        "/skills/{slug}",
        response_model=SkillDetailResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_skill(
        slug: str,
        workspace_path: str | None = Query(default=None),
        workspace_trusted: bool = Query(default=True),
    ) -> SkillDetailResponse:
        st = _state()
        try:
            if workspace_path is not None and workspace_path.strip():
                cfg_policy = st.coding_policy_store.get()
                view = st.skill_registry.resolve_for_workspace(
                    workspace_path,
                    workspace_trusted=workspace_trusted,
                    protected_dirs=cfg_policy.protected_directories,
                    home_dir=st.policy._home_dir,
                    repo_root=st.policy._repo_root,
                )
                detail = view.get_skill(slug)
            else:
                detail = st.skill_registry.get_skill(slug)
        except SkillValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except SkillNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return _to_skill_detail(detail)

    @router.put(
        "/skills/{slug}",
        response_model=SkillDetailResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def update_skill(slug: str, req: UpdateSkillRequest) -> SkillDetailResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            detail = st.skill_registry.update_skill(
                slug,
                description=req.description,
                body=req.body,
                tags=req.tags,
                enabled=req.enabled,
                argument_hint=req.argument_hint,
            )
        except SkillValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except SkillNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="skills.update",
            arguments={"slug": detail.summary.slug, "enabled": detail.summary.enabled},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps({"slug": detail.summary.slug, "path": detail.summary.path}),
            duration_ms=elapsed_ms,
        )
        return _to_skill_detail(detail)

    @router.patch(
        "/skills/{slug}/toggle",
        response_model=SkillDetailResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def toggle_skill(slug: str, req: ToggleSkillRequest) -> SkillDetailResponse:
        try:
            detail = _state().skill_registry.update_skill(slug, enabled=req.enabled)
        except SkillValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except SkillNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return _to_skill_detail(detail)

    @router.delete(
        "/skills/{slug}",
        response_model=DeleteSkillResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_skill(slug: str) -> DeleteSkillResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            st.skill_registry.delete_skill(slug)
        except SkillValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except SkillNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="skills.delete",
            arguments={"slug": slug},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps({"deleted": True, "slug": slug}),
            duration_ms=elapsed_ms,
        )
        return DeleteSkillResponse(deleted=True, slug=slug)

    @router.get(
        "/data/files",
        response_model=DataFilesListResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_data_files(
        category: str | None = Query(default=None),
        q: str | None = Query(default=None, max_length=300),
    ) -> DataFilesListResponse:
        st = _state()
        files, counts, total, total_bytes = await st.data_vault.list_files(
            category=category,
            query=q,
        )
        return DataFilesListResponse(
            data_dir=st.data_vault.display_data_dir(),
            total=total,
            total_bytes=total_bytes,
            counts_by_category=counts,
            files=[_to_data_file_response(f) for f in files],
        )

    @router.get(
        "/data/search",
        response_model=DataSearchResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def search_data_files(
        q: str = Query(min_length=1, max_length=500),
        category: str | None = Query(default=None),
        limit: int = Query(default=6, ge=1, le=30),
    ) -> DataSearchResponse:
        st = _state()
        hits, mode = await st.data_vault.search(q, category=category, limit=limit)
        return DataSearchResponse(
            query=q,
            retrieval_mode=mode,
            hits=[DataSearchHitResponse(**asdict(h)) for h in hits],
        )

    @router.post(
        "/data/reindex",
        response_model=DataReindexResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def reindex_data_files() -> DataReindexResponse:
        st = _state()
        t0 = time.monotonic()
        summary = await st.data_vault.sync(force=True)
        files, counts, total, total_bytes = await st.data_vault.list_files()
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="data.reindex",
            arguments={"force": True},
            policy_tier="tier_0_read_only",
            decision="auto_allow",
            approval_status="auto_allowed",
            result_summary=json.dumps(asdict(summary)),
            duration_ms=elapsed_ms,
        )
        return DataReindexResponse(
            data_dir=st.data_vault.display_data_dir(),
            indexed=summary.indexed,
            skipped=summary.skipped,
            removed=summary.removed,
            errors=summary.errors,
            total=total,
            total_bytes=total_bytes,
            counts_by_category=counts,
            files=[_to_data_file_response(f) for f in files],
        )

    @router.post(
        "/data/upload",
        response_model=DataFileItemResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def upload_data_file(
        file: Annotated[UploadFile, File(...)],
        folder: Annotated[str, Form()] = "files",
    ) -> DataFileItemResponse:
        st = _state()
        t0 = time.monotonic()
        content = await file.read()
        try:
            rec = await st.data_vault.save_upload(
                file.filename or "upload.txt",
                content,
                folder=folder,
            )
        except DataVaultValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="data.upload",
            arguments={"rel_path": rec.rel_path, "size_bytes": rec.size_bytes},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps({"rel_path": rec.rel_path, "chunks": rec.chunk_count}),
            duration_ms=elapsed_ms,
        )
        return _to_data_file_response(rec)

    @router.delete(
        "/data/files/{rel_path:path}",
        response_model=DataDeleteResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_data_file(rel_path: str) -> DataDeleteResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            await st.data_vault.delete_file(rel_path)
        except DataVaultValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except DataVaultNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="data.delete",
            arguments={"rel_path": rel_path},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps({"deleted": True, "rel_path": rel_path}),
            duration_ms=elapsed_ms,
        )
        return DataDeleteResponse(deleted=True, rel_path=rel_path)

    @router.get(
        "/ops/status",
        response_model=OpsStatusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_ops_status() -> OpsStatusResponse:
        return OpsStatusResponse(**(await _state().ops_service.get_status()))

    @router.post(
        "/ops/doctor",
        response_model=OpsDoctorResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def run_ops_doctor() -> OpsDoctorResponse:
        return OpsDoctorResponse(**(await _state().ops_service.run_doctor()))

    @router.get(
        "/ops/backups",
        response_model=BackupListResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_ops_backups() -> BackupListResponse:
        backups = await _state().ops_service.list_backups()
        return BackupListResponse(count=len(backups), backups=backups)

    @router.post(
        "/ops/backups",
        response_model=CreateBackupResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def create_ops_backup(
        req: CreateBackupRequest | None = None,
    ) -> CreateBackupResponse:
        st = _state()
        keep = req.keep if req is not None else 7
        t0 = time.monotonic()
        try:
            res = await st.ops_service.create_backup(keep=keep)
        except (FileNotFoundError, ValueError, RuntimeError, sqlite3.Error) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="ops.backup_create",
            arguments={"keep": keep},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps(
                {
                    "backup_dir": Path(res["backup_dir"]).name,
                    "kept_backups": len(res.get("kept_backups") or []),
                    "pruned_backups": len(res.get("pruned_backups") or []),
                }
            ),
            duration_ms=elapsed_ms,
        )
        return CreateBackupResponse(**res)

    @router.post(
        "/ops/backups/{backup_name}/verify",
        response_model=VerifyBackupResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def verify_ops_backup(backup_name: str) -> VerifyBackupResponse:
        try:
            res = await _state().ops_service.verify_backup(backup_name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return VerifyBackupResponse(**res)

    @router.delete(
        "/ops/backups/{backup_name}",
        response_model=DeleteBackupResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_ops_backup(backup_name: str) -> DeleteBackupResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            res = await st.ops_service.delete_backup(backup_name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="ops.backup_delete",
            arguments={"backup_name": backup_name},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps(
                {
                    "deleted": True,
                    "name": res["name"],
                    "reclaimed_bytes": res["reclaimed_bytes"],
                }
            ),
            duration_ms=elapsed_ms,
        )
        return DeleteBackupResponse(**res)

    @router.get(
        "/ops/cleanup/preview",
        response_model=CleanupResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def preview_ops_cleanup(
        days: int = Query(default=7, ge=0, le=365),
    ) -> CleanupResponse:
        res = await _state().ops_service.preview_cleanup(days=days)
        return CleanupResponse(**res)

    @router.post(
        "/ops/cleanup/apply",
        response_model=CleanupResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def apply_ops_cleanup(
        req: CleanupApplyRequest | None = None,
    ) -> CleanupResponse:
        st = _state()
        days = req.days if req is not None else 7
        t0 = time.monotonic()
        res = await st.ops_service.apply_cleanup(days=days)
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="ops.cleanup_apply",
            arguments={"days": days},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps(
                {
                    "count": res["count"],
                    "reclaimed_bytes": res["reclaimed_bytes"],
                    "skipped_referenced_uploads": res["skipped_referenced_uploads"],
                }
            ),
            duration_ms=elapsed_ms,
        )
        return CleanupResponse(**res)

    @router.post(
        "/ops/sqlite/checkpoint",
        response_model=SqliteCheckpointResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def checkpoint_ops_sqlite() -> SqliteCheckpointResponse:
        st = _state()
        t0 = time.monotonic()
        res = await st.ops_service.checkpoint_sqlite()
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="ops.sqlite_checkpoint",
            arguments={},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps(res),
            duration_ms=elapsed_ms,
        )
        return SqliteCheckpointResponse(**res)

    @router.get(
        "/ops/logs/{service}",
        response_model=ServiceLogsResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_ops_logs(
        service: str,
        lines: int = Query(default=80),
    ) -> ServiceLogsResponse:
        try:
            res = await _state().ops_service.get_service_logs(service, lines=lines)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return ServiceLogsResponse(**res)

    @router.post(
        "/ops/audit/run",
        response_model=AuditJobResponse,
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def run_ops_audit() -> AuditJobResponse:
        st = _state()

        def _record_audit_outcome(state: AuditJobState) -> None:
            with suppress(sqlite3.Error):
                st.db.record_audit_event(
                    session_id=None,
                    tool_name="ops.audit_run",
                    arguments={"job_id": state.job_id},
                    policy_tier="tier_0_read_only",
                    decision="auto_allow",
                    approval_status="auto_allowed",
                    result_summary=json.dumps(
                        {
                            "status": state.status,
                            "exit_code": state.exit_code,
                            "job_id": state.job_id,
                        }
                    ),
                    duration_ms=state.duration_ms,
                )

        try:
            res = await st.ops_service.start_audit(on_complete=_record_audit_outcome)
        except AuditAlreadyRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return AuditJobResponse(**res)

    @router.get(
        "/ops/audit/status",
        response_model=AuditJobResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_ops_audit_status() -> AuditJobResponse:
        return AuditJobResponse(**_state().ops_service.get_audit_status())

    return router
