"""Session CRUD, chat/run lifecycle, uploads, and workspace APIRouter."""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import JSONResponse

from assistant_agent.agent.orchestrator import TurnResult
from assistant_agent.agent.runs import ManagedRun, ResourcePoolBusyError
from assistant_agent.coding import (
    compute_rel_path,
    compute_unified_diff_stats,
    count_unified_diff_stats,
    decode_text_safe,
    is_path_within_protected_dirs,
    validate_workspace_path,
)
from assistant_agent.llm import LocalLLMUnavailableError
from assistant_agent.memory import MemoryValidationError
from assistant_agent.skills import SkillNotFoundError, SkillValidationError, validate_skill_slug
from assistant_agent.storage import Database, MessageRecord, SessionRecord
from assistant_agent.storage.db import (
    _UNSET,
    SessionAttachmentRecord,
    SubagentBatchRecord,
    SubagentRunRecord,
    TurnDiffSummaryRecord,
    UnreviewedFileChangeRecord,
    WorkspaceRepoRecord,
)
from assistant_agent.utils import (
    atomic_write_bytes,
    is_cloud_model_id,
    is_web_llm_model_id,
    parse_web_llm_site,
)
from assistant_agent.vision import (
    MAX_IMAGE_BYTES,
    SUPPORTED_IMAGE_MIME_TYPES,
    verify_image_magic_bytes,
)
from assistant_agent.workspace import (
    PrivateRepoAuthRequiredError,
    WorkspaceNotFoundError,
    WorkspaceOperationError,
    WorkspaceValidationError,
)

from ..context import ApiContext
from ..schemas import (
    ActiveRunResponse,
    ChatRequest,
    ChatResponse,
    CloneWorkspaceRepoRequest,
    CodingStagedChangeResponse,
    CompactionRecordResponse,
    CompactSessionRequest,
    CompactSessionResponse,
    ContextUsageResponse,
    CreateSessionRequest,
    DeleteSessionResponse,
    DeleteWorkspaceAttachmentResponse,
    DeleteWorkspaceRepoResponse,
    DetachSessionRepoResponse,
    EditImpactResponse,
    EditMessageRequest,
    MessageResponse,
    RegenerateMessageRequest,
    RenameSessionRequest,
    SessionChangeDiffResponse,
    SessionChangesActionRequest,
    SessionChangesActionResponse,
    SessionChangesResponse,
    SessionContextResponse,
    SessionDetailResponse,
    SessionResponse,
    SessionRunResponse,
    SessionSkillsResponse,
    SessionSubagentsResponse,
    SessionWorkspaceResponse,
    StopRunResponse,
    SubagentBatchResponse,
    SubagentRunResponse,
    SummarizeSessionResponse,
    ToolEventResponse,
    ToolTraceItem,
    TurnDiffFileItem,
    TurnDiffSummaryResponse,
    UnreviewedFileChangeResponse,
    UpdateSessionSkillsRequest,
    UploadImageRequest,
    UploadImageResponse,
    WorkspaceAttachmentResponse,
    WorkspaceAttachmentsListResponse,
    WorkspaceRepoResponse,
    WorkspaceReposListResponse,
)

if TYPE_CHECKING:
    from ..app import AppState


def _normalize_client_source(raw: Any) -> Literal["web", "ide", "telegram"]:
    if raw in {"ide", "zed"}:
        return "ide"
    if raw == "telegram":
        return "telegram"
    return "web"


def _is_model_id_available(st: AppState, model_id: str | None) -> bool:
    """Return True if a canonical local, cloud:*, or web_llm(:site) model ID is usable now."""
    if not isinstance(model_id, str):
        return False
    cleaned = model_id.strip()
    if not cleaned:
        return False
    if is_cloud_model_id(cleaned):
        try:
            cloud_model = st.cloud_registry.get_model(cleaned)
            provider = st.cloud_registry.get_provider(cloud_model.provider_id)
        except KeyError:
            return False
        return bool(provider.enabled and cloud_model.enabled and cloud_model.allow_in_chat)
    if is_web_llm_model_id(cleaned):
        cfg = st.web_llm_registry.get_config()
        if not cfg.enabled:
            return False
        if cleaned == "web_llm":
            return any(prov.enabled for prov in cfg.providers.values())
        site = parse_web_llm_site(cleaned)
        if site is None:
            return False
        prov = cfg.providers.get(site)  # type: ignore[arg-type]
        return bool(prov is not None and prov.enabled)
    return cleaned in st.config.model_profiles


def _validate_last_model_id(st: AppState, model_id: str) -> bool:
    """Validate an explicit last_model_id. Returns True if it is a web_llm target."""
    cleaned = model_id.strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="last_model_id must not be empty")
    if is_web_llm_model_id(cleaned):
        if not _is_model_id_available(st, cleaned):
            raise HTTPException(
                status_code=400,
                detail=f"Web-LLM target {cleaned!r} is disabled or unavailable.",
            )
        return True
    try:
        st.orchestrator.resolve_model_profile(cleaned)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return False


def _validate_session_workspace(st: AppState, raw_path: str) -> str:
    cfg_policy = st.coding_policy_store.get()
    try:
        return validate_workspace_path(
            raw_path,
            protected_dirs=cfg_policy.protected_directories,
            home_dir=st.policy._home_dir,
            repo_root=st.policy._repo_root,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _compute_workspace_exists(workspace_path: str | None) -> bool | None:
    if not isinstance(workspace_path, str) or not workspace_path.strip():
        return None
    try:
        return Path(workspace_path).expanduser().is_dir()
    except OSError:
        return False


def _to_session_response(rec: SessionRecord, st: AppState | None = None) -> SessionResponse:
    raw_mode = getattr(rec, "mode", "solo")
    mode: Literal["solo", "orchestrator"] = "orchestrator" if raw_mode == "orchestrator" else "solo"
    raw_coding_mode = getattr(rec, "coding_mode", None)
    coding_mode = raw_coding_mode if raw_coding_mode in {"plan", "ask", "code"} else None
    raw_perm = getattr(rec, "permission_mode", "request_review")
    permission_mode: Literal["request_review", "auto", "turbo"] = (
        raw_perm if raw_perm in {"request_review", "auto", "turbo"} else "request_review"
    )
    client_source = _normalize_client_source(getattr(rec, "client_source", "web"))
    last_model_id = getattr(rec, "last_model_id", None)
    effective_model_id = last_model_id or rec.model_profile
    last_model_available = (
        _is_model_id_available(st, effective_model_id) if st is not None else False
    )
    ws_path = getattr(rec, "workspace_path", None)
    return SessionResponse(
        id=rec.id,
        title=rec.title,
        model_profile=rec.model_profile,
        last_model_id=last_model_id,
        last_model_available=last_model_available,
        mode=mode,
        coding_mode=coding_mode,  # type: ignore[arg-type]
        client_source=client_source,
        workspace_path=ws_path,
        workspace_exists=_compute_workspace_exists(ws_path),
        workspace_trusted=bool(getattr(rec, "workspace_trusted", True)),
        permission_mode=permission_mode,
        auto_apply_edits=bool(getattr(rec, "auto_apply_edits", False)),
        reasoning_effort=(
            raw_eff
            if (raw_eff := getattr(rec, "reasoning_effort", "high"))
            in {"low", "medium", "high", "xhigh"}
            else "high"
        ),  # type: ignore[arg-type]
        pinned_skills=Database.parse_pinned_skills_json(rec.pinned_skills_json),
        created_at=rec.created_at,
        updated_at=rec.updated_at,
    )


def _normalize_session_mode(
    mode: str | None,
    execution_mode: str | None,
    *,
    default: Literal["solo", "orchestrator"] | None = None,
) -> Literal["solo", "orchestrator"] | None:
    if mode is not None:
        return "orchestrator" if mode == "orchestrator" else "solo"
    if execution_mode is not None:
        return "orchestrator" if execution_mode == "orchestrator" else "solo"
    return default


def _to_workspace_attachment_response(
    rec: SessionAttachmentRecord,
) -> WorkspaceAttachmentResponse:
    preview = (rec.extracted_text or "")[:360]
    return WorkspaceAttachmentResponse(
        id=rec.id,
        session_id=rec.session_id,
        session_title=rec.session_title,
        filename=rec.filename,
        rel_path=rec.rel_path,
        abs_path=rec.abs_path,
        file_type=rec.file_type,
        is_image=rec.is_image,
        size_bytes=rec.size_bytes,
        char_count=rec.char_count,
        extracted_preview=preview,
        parse_error=rec.parse_error,
        created_at=rec.created_at,
    )


def _to_workspace_repo_response(rec: WorkspaceRepoRecord) -> WorkspaceRepoResponse:
    return WorkspaceRepoResponse(
        id=rec.id,
        owner=rec.owner,
        repo=rec.repo,
        slug=rec.slug,
        repo_url=rec.repo_url,
        local_path=rec.local_path,
        branch=rec.branch,
        is_full_clone=rec.is_full_clone,
        used_private_auth=rec.used_private_auth,
        file_count=rec.file_count,
        dir_count=rec.dir_count,
        size_bytes=rec.size_bytes,
        tree_text=rec.tree_text,
        tree_truncated=rec.tree_truncated,
        linked_session_ids=list(rec.linked_session_ids),
        created_at=rec.created_at,
        updated_at=rec.updated_at,
    )


def _parse_tool_trace(raw: str | None) -> list[ToolTraceItem]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    items: list[ToolTraceItem] = []
    for entry in parsed:
        if isinstance(entry, dict):
            items.append(ToolTraceItem(**entry))
    return items


def _parse_attachments(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if isinstance(item, str) and item.strip()]


def _to_subagent_run_response(run: SubagentRunRecord) -> SubagentRunResponse:
    try:
        raw_conns = json.loads(run.connectors_json or "[]")
        connectors = (
            [str(c) for c in raw_conns if isinstance(c, str)] if isinstance(raw_conns, list) else []
        )
    except ValueError:
        connectors = []
    return SubagentRunResponse(
        id=run.id,
        batch_id=run.batch_id,
        session_id=run.session_id,
        slot_index=run.slot_index,
        role=run.role,
        goal=run.goal,
        connectors=connectors,
        model_profile=run.model_profile,
        provider_id=run.provider_id,
        key_id=run.key_id,
        key_label=run.key_label,
        status=run.status,
        pending_approval_id=run.pending_approval_id,
        tool_trace=_parse_tool_trace(run.tool_trace_json),
        summary=run.summary,
        error=run.error,
        duration_ms=run.duration_ms,
        created_at=run.created_at,
        updated_at=run.updated_at,
    )


def _to_subagent_batch_response(
    batch: SubagentBatchRecord,
    runs: list[SubagentRunRecord] | tuple[SubagentRunRecord, ...],
) -> SubagentBatchResponse:
    return SubagentBatchResponse(
        id=batch.id,
        session_id=batch.session_id,
        parent_turn_user_message_id=batch.parent_turn_user_message_id,
        coordinator_tool_call_id=batch.coordinator_tool_call_id,
        coordinator_model_profile=batch.coordinator_model_profile,
        status=batch.status,
        runs=[_to_subagent_run_response(r) for r in sorted(runs, key=lambda x: x.slot_index)],
        created_at=batch.created_at,
        updated_at=batch.updated_at,
    )


def _load_session_subagent_batches(db: Database, session_id: str) -> list[SubagentBatchResponse]:
    batches = db.list_subagent_batches(session_id)
    if not batches:
        return []
    runs = db.list_session_subagent_runs(session_id)
    runs_by_batch: dict[str, list[SubagentRunRecord]] = {}
    for run in runs:
        runs_by_batch.setdefault(run.batch_id, []).append(run)
    return [_to_subagent_batch_response(b, runs_by_batch.get(b.id, [])) for b in batches]


def _attach_subagent_batches_to_messages(
    msgs: list[MessageRecord],
    batches: list[SubagentBatchResponse],
) -> list[MessageResponse]:
    responses = [_to_message_response(m) for m in msgs]
    if not batches or not responses:
        return responses

    # Map each message index to its enclosing turn's user_message_id
    turn_user_id_by_idx: list[str | None] = []
    current_user_id: str | None = None
    for m in msgs:
        if m.role == "user":
            current_user_id = m.id
        turn_user_id_by_idx.append(current_user_id)

    for batch in batches:
        target_idx: int | None = None
        if batch.parent_turn_user_message_id:
            # Prefer final assistant message in that user turn
            for idx in range(len(msgs) - 1, -1, -1):
                if (
                    turn_user_id_by_idx[idx] == batch.parent_turn_user_message_id
                    and msgs[idx].role == "assistant"
                ):
                    target_idx = idx
                    break
        if target_idx is None:
            for idx, m in enumerate(msgs):
                if (
                    m.role == "assistant"
                    and m.tool_calls_json
                    and batch.coordinator_tool_call_id in m.tool_calls_json
                ):
                    target_idx = idx
                    # Advance to final assistant message of same turn if present
                    turn_uid = turn_user_id_by_idx[idx]
                    for later_idx in range(len(msgs) - 1, idx, -1):
                        if (
                            turn_user_id_by_idx[later_idx] == turn_uid
                            and msgs[later_idx].role == "assistant"
                        ):
                            target_idx = later_idx
                            break
                    break
        if target_idx is not None:
            responses[target_idx].subagent_batches.append(batch)

    return responses


def _to_unreviewed_file_change_response(
    rec: UnreviewedFileChangeRecord,
) -> UnreviewedFileChangeResponse:
    return UnreviewedFileChangeResponse(
        session_id=rec.session_id,
        path=rec.canonical_path,
        canonical_path=rec.canonical_path,
        rel_path=rec.rel_path,
        status=rec.status,
        existed_before=rec.existed_before,
        sha256_before=rec.sha256_before,
        additions=rec.additions,
        deletions=rec.deletions,
        first_turn_id=rec.first_turn_id,
        last_turn_id=rec.last_turn_id,
        updated_at=rec.updated_at,
    )


def _to_turn_diff_summary_response(rec: TurnDiffSummaryRecord) -> TurnDiffSummaryResponse:
    try:
        raw_files = json.loads(rec.files_json or "[]")
    except ValueError:
        raw_files = []
    files: list[TurnDiffFileItem] = []
    if isinstance(raw_files, list):
        for item in raw_files:
            if not isinstance(item, dict):
                continue
            status_val = str(item.get("status") or "modified")
            if status_val not in {"created", "modified", "deleted"}:
                status_val = "modified"
            files.append(
                TurnDiffFileItem(
                    path=str(item.get("path") or ""),
                    rel_path=str(item.get("rel_path") or ""),
                    status=status_val,  # type: ignore[arg-type]
                    additions=int(item.get("additions") or 0),
                    deletions=int(item.get("deletions") or 0),
                    diff_preview=str(item.get("diff_preview") or ""),
                )
            )
    return TurnDiffSummaryResponse(
        id=rec.id,
        session_id=rec.session_id,
        message_id=rec.message_id,
        turn_id=rec.turn_id,
        total_files=rec.total_files,
        total_additions=rec.total_additions,
        total_deletions=rec.total_deletions,
        files=files,
        created_at=rec.created_at,
        expires_at=rec.expires_at,
    )


def _to_message_response(msg: MessageRecord) -> MessageResponse:
    return MessageResponse(
        id=msg.id,
        session_id=msg.session_id,
        role=msg.role,
        content=msg.content,
        reasoning_content=msg.reasoning_content,
        tool_calls_json=msg.tool_calls_json,
        tool_trace=_parse_tool_trace(msg.tool_trace_json),
        attachments=_parse_attachments(msg.attachments_json),
        stopped=msg.stopped,
        duration_ms=msg.duration_ms,
        created_at=msg.created_at,
    )


def _turn_result_to_chat_response(turn: TurnResult) -> ChatResponse:
    from .approvals import _to_approval_response

    return ChatResponse(
        session_id=turn.session_id,
        status=turn.status,
        pause_reason=turn.pause_reason,
        assistant_message=(
            _to_message_response(turn.assistant_message)
            if turn.assistant_message is not None
            else None
        ),
        tool_events=[ToolEventResponse(**asdict(ev)) for ev in turn.tool_events],
        pending_approvals=[_to_approval_response(ap) for ap in turn.pending_approvals],
        tool_trace=[ToolTraceItem(**entry) for entry in turn.tool_trace],
        subagent_batches=[_to_subagent_batch_response(b, rs) for b, rs in turn.subagent_batches],
        compaction=(
            CompactSessionResponse(
                session_id=turn.session_id,
                compacted=turn.compaction.compacted,
                reason=turn.compaction.reason,
                compaction=(
                    CompactionRecordResponse(**asdict(turn.compaction.compaction))
                    if turn.compaction.compaction is not None
                    else None
                ),
                context_usage=ContextUsageResponse(**asdict(turn.compaction.context_usage)),
                tokens_before=turn.compaction.tokens_before,
                tokens_after=turn.compaction.tokens_after,
                messages_compacted=turn.compaction.messages_compacted,
                tool_outputs_pruned=turn.compaction.tool_outputs_pruned,
            )
            if turn.compaction is not None
            else None
        ),
        connector_warnings=list(turn.connector_warnings),
    )


def _run_to_session_run_response(session_id: str, run: ManagedRun | None) -> SessionRunResponse:
    if run is None:
        return SessionRunResponse(active=False, session_id=session_id, status="idle")
    return SessionRunResponse(
        active=run.status == "running",
        run_id=run.run_id,
        session_id=run.session_id,
        session_title=run.session_title,
        resource_pool=run.resource_pool,
        lane=run.lane,
        workspace_path=run.workspace_path,
        status=run.status,
        started_at=run.started_at,
        finished_at=run.finished_at,
        phase=run.phase,
        phase_detail=run.phase_detail,
        pause_reason=run.pause_reason,
        partial_content=run.partial_content,
        partial_reasoning=run.partial_reasoning,
        tool_trace=[ToolTraceItem(**entry) for entry in run.tool_trace],
        subagent_batches=list(run.subagent_batches),
        events=list(run.events),
    )


def _resolve_session_run_pool(st: AppState, session_id: str, requested_profile: str | None) -> str:
    session = st.db.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
    profile_key = requested_profile or session.model_profile
    try:
        profile, _ = st.orchestrator.resolve_model_profile(profile_key)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return profile.resource_pool


_UPLOAD_FILENAME_RE = re.compile(r"^[a-f0-9-]{36}\.(png|jpg|jpeg|webp)$")
_MIME_TO_EXT: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}


def build_sessions_router(ctx: ApiContext) -> APIRouter:
    """Build APIRouter serving /sessions*, /runs/active, /uploads/image*, and /workspace/*."""
    router = APIRouter()
    _state = ctx.get_state
    require_bearer_auth = ctx.require_bearer_auth
    _broadcast_global_event = ctx.broadcast_global_event
    resolved_root = ctx.resolved_root

    @router.post(
        "/sessions",
        response_model=SessionResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def create_session(req: CreateSessionRequest) -> SessionResponse:
        st = _state()
        explicit_last_model_id = (
            req.last_model_id.strip() if isinstance(req.last_model_id, str) else None
        )
        explicit_profile = req.model_profile or req.model
        if explicit_last_model_id is not None:
            is_web_llm = _validate_last_model_id(st, explicit_last_model_id)
            profile_name = explicit_profile or (
                st.config.default_profile if is_web_llm else explicit_last_model_id
            )
            try:
                st.orchestrator.resolve_model_profile(profile_name)
            except (KeyError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            last_model_id = explicit_last_model_id
        else:
            profile_name = explicit_profile or st.config.default_profile
            try:
                st.orchestrator.resolve_model_profile(profile_name)
            except (KeyError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            last_model_id = profile_name
        resolved_mode = _normalize_session_mode(req.mode, req.execution_mode, default="solo")
        assert resolved_mode is not None
        validated_workspace: str | None = None
        if req.workspace_path is not None:
            validated_workspace = _validate_session_workspace(st, req.workspace_path)
        elif req.cwd is not None and req.cwd.strip():
            with suppress(HTTPException):
                validated_workspace = _validate_session_workspace(st, req.cwd)
        rec = st.db.create_session(
            title=req.title,
            model_profile=profile_name,
            last_model_id=last_model_id,
            mode=resolved_mode,
            coding_mode=req.coding_mode,
            client_source=req.client_source,
            workspace_path=validated_workspace,
            workspace_trusted=req.workspace_trusted,
            permission_mode=req.permission_mode,
            auto_apply_edits=req.auto_apply_edits,
            reasoning_effort=req.reasoning_effort,
        )
        resp = _to_session_response(rec, st)
        await _broadcast_global_event("session_created", {"session": resp.model_dump(mode="json")})
        return resp

    @router.get(
        "/sessions",
        response_model=list[SessionResponse],
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_sessions(
        limit: int = Query(default=100, ge=1, le=500),
        include_automation: bool = Query(default=False),
    ) -> list[SessionResponse]:
        st = _state()
        return [
            _to_session_response(s, st)
            for s in st.db.list_sessions(limit=limit, include_automation=include_automation)
        ]

    @router.patch(
        "/sessions/{session_id}",
        response_model=SessionResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def rename_session(session_id: str, req: RenameSessionRequest) -> SessionResponse:
        st = _state()
        next_mode = _normalize_session_mode(req.mode, req.execution_mode, default=None)
        explicit_profile = req.model_profile or req.model
        explicit_last_model_id = (
            req.last_model_id.strip() if isinstance(req.last_model_id, str) else None
        )
        next_profile = explicit_profile
        next_last_model_id = explicit_last_model_id
        if explicit_last_model_id is not None:
            is_web_llm = _validate_last_model_id(st, explicit_last_model_id)
            if not is_web_llm and next_profile is None:
                next_profile = explicit_last_model_id
        if next_profile is not None:
            try:
                st.orchestrator.resolve_model_profile(next_profile)
            except (KeyError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if next_last_model_id is None:
                next_last_model_id = next_profile
        next_workspace: Any = _UNSET
        if "workspace_path" in req.model_fields_set:
            if req.workspace_path is None:
                next_workspace = None
            else:
                next_workspace = _validate_session_workspace(st, req.workspace_path)
        updated = st.db.update_session(
            session_id,
            title=req.title,
            mode=next_mode,
            coding_mode=req.coding_mode,
            model_profile=next_profile,
            last_model_id=next_last_model_id,
            workspace_path=next_workspace,
            workspace_trusted=req.workspace_trusted,
            permission_mode=req.permission_mode,
            auto_apply_edits=req.auto_apply_edits,
            reasoning_effort=req.reasoning_effort,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
        resp = _to_session_response(updated, st)
        await _broadcast_global_event("session_updated", {"session": resp.model_dump(mode="json")})
        return resp

    @router.patch(
        "/sessions/{session_id}/skills",
        response_model=SessionSkillsResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def update_session_skills(
        session_id: str,
        req: UpdateSessionSkillsRequest,
    ) -> SessionSkillsResponse:
        st = _state()
        sess = st.db.get_session(session_id)
        if sess is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")

        cfg_policy = st.coding_policy_store.get()
        skills_view = st.skill_registry.resolve_for_workspace(
            getattr(sess, "workspace_path", None),
            workspace_trusted=bool(getattr(sess, "workspace_trusted", True)),
            protected_dirs=cfg_policy.protected_directories,
            home_dir=st.policy._home_dir,
            repo_root=st.policy._repo_root,
        )
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw_slug in req.pinned_skills:
            try:
                slug = validate_skill_slug(raw_slug)
                skills_view.get_skill(slug)
            except (SkillValidationError, SkillNotFoundError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if slug not in seen:
                seen.add(slug)
                cleaned.append(slug)

        t0 = time.monotonic()
        st.db.update_session_pinned_skills(session_id, cleaned)
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=session_id,
            tool_name="session.pinned_skills_update",
            arguments={"pinned_skills": cleaned},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps({"pinned_skills": cleaned}),
            duration_ms=elapsed_ms,
        )
        return SessionSkillsResponse(session_id=session_id, pinned_skills=cleaned)

    @router.delete(
        "/sessions/{session_id}",
        response_model=DeleteSessionResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_session(session_id: str) -> DeleteSessionResponse:
        st = _state()
        if st.db.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
        if st.run_manager.get_active_run(session_id) is not None:
            await st.run_manager.stop_run(
                session_id,
                reason="session_deleted",
                persist_partial=False,
            )
        deleted = st.db.delete_session(session_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
        if hasattr(st.browser_service, "clear_session_runs"):
            st.browser_service.clear_session_runs(session_id)
        if hasattr(st.coding_staging, "discard_session"):
            with suppress(Exception):
                st.coding_staging.discard_session(session_id)
        if hasattr(st.coding_checkpoints, "delete_session"):
            with suppress(Exception):
                st.coding_checkpoints.delete_session(session_id)
        await _broadcast_global_event("session_deleted", {"session_id": session_id})
        return DeleteSessionResponse(deleted=True, session_id=session_id)

    @router.get(
        "/sessions/{session_id}",
        response_model=SessionDetailResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_session_detail(session_id: str) -> SessionDetailResponse:
        st = _state()
        rec = st.db.get_session(session_id)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
        usage, compactions = st.orchestrator.get_session_context(session_id)
        batches = _load_session_subagent_batches(st.db, session_id)
        raw_mode = getattr(rec, "mode", "solo")
        mode: Literal["solo", "orchestrator"] = (
            "orchestrator" if raw_mode == "orchestrator" else "solo"
        )
        raw_coding_mode = getattr(rec, "coding_mode", None)
        coding_mode = raw_coding_mode if raw_coding_mode in {"plan", "ask", "code"} else None
        raw_perm = getattr(rec, "permission_mode", "request_review")
        permission_mode: Literal["request_review", "auto", "turbo"] = (
            raw_perm if raw_perm in {"request_review", "auto", "turbo"} else "request_review"
        )
        client_source = _normalize_client_source(getattr(rec, "client_source", "web"))
        last_model_id = getattr(rec, "last_model_id", None)
        ws_path = getattr(rec, "workspace_path", None)
        return SessionDetailResponse(
            id=rec.id,
            title=rec.title,
            model_profile=rec.model_profile,
            last_model_id=last_model_id,
            last_model_available=_is_model_id_available(st, last_model_id),
            mode=mode,
            coding_mode=coding_mode,  # type: ignore[arg-type]
            client_source=client_source,
            workspace_path=ws_path,
            workspace_exists=_compute_workspace_exists(ws_path),
            workspace_trusted=bool(getattr(rec, "workspace_trusted", True)),
            permission_mode=permission_mode,
            auto_apply_edits=bool(getattr(rec, "auto_apply_edits", False)),
            reasoning_effort=(
                raw_eff
                if (raw_eff := getattr(rec, "reasoning_effort", "high"))
                in {"low", "medium", "high", "xhigh"}
                else "high"
            ),  # type: ignore[arg-type]
            pinned_skills=Database.parse_pinned_skills_json(rec.pinned_skills_json),
            created_at=rec.created_at,
            updated_at=rec.updated_at,
            context_usage=ContextUsageResponse(**asdict(usage)),
            compactions=[CompactionRecordResponse(**asdict(c)) for c in compactions],
            subagent_batches=batches,
        )

    @router.get(
        "/sessions/{session_id}/context",
        response_model=SessionContextResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_session_context(
        session_id: str,
        model_profile: str | None = Query(default=None),
        reasoning_effort: str | None = Query(default=None),
    ) -> SessionContextResponse:
        st = _state()
        try:
            usage, compactions = st.orchestrator.get_session_context(
                session_id,
                model_profile=model_profile,
                reasoning_effort=reasoning_effort,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return SessionContextResponse(
            session_id=session_id,
            context_usage=ContextUsageResponse(**asdict(usage)),
            compactions=[CompactionRecordResponse(**asdict(c)) for c in compactions],
        )

    @router.post(
        "/sessions/{session_id}/compact",
        response_model=CompactSessionResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def compact_session_endpoint(
        session_id: str,
        req: CompactSessionRequest | None = None,
    ) -> CompactSessionResponse:
        st = _state()
        payload = req if req is not None else CompactSessionRequest()
        try:
            outcome = await st.orchestrator.compact_session_now(
                session_id,
                focus=payload.focus,
                keep_recent_turns=payload.keep_recent_turns,
                trigger="manual",
                model_profile=payload.model_profile,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except LocalLLMUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return CompactSessionResponse(
            session_id=session_id,
            compacted=outcome.compacted,
            reason=outcome.reason,
            compaction=(
                CompactionRecordResponse(**asdict(outcome.compaction))
                if outcome.compaction is not None
                else None
            ),
            context_usage=ContextUsageResponse(**asdict(outcome.context_usage)),
            tokens_before=outcome.tokens_before,
            tokens_after=outcome.tokens_after,
            messages_compacted=outcome.messages_compacted,
            tool_outputs_pruned=outcome.tool_outputs_pruned,
        )

    @router.get(
        "/sessions/{session_id}/messages",
        response_model=list[MessageResponse],
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_session_messages(session_id: str) -> list[MessageResponse]:
        st = _state()
        if st.db.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
        msgs = st.db.get_messages(session_id)
        batches = _load_session_subagent_batches(st.db, session_id)
        responses = _attach_subagent_batches_to_messages(msgs, batches)
        summaries = st.db.list_turn_diff_summaries(session_id)
        if summaries:
            by_msg_id = {
                s.message_id: _to_turn_diff_summary_response(s) for s in summaries if s.message_id
            }
            for resp in responses:
                if resp.id in by_msg_id:
                    resp.turn_diff_summary = by_msg_id[resp.id]
        return responses

    @router.get(
        "/sessions/{session_id}/subagents",
        response_model=SessionSubagentsResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_session_subagents(session_id: str) -> SessionSubagentsResponse:
        st = _state()
        if st.db.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
        return SessionSubagentsResponse(
            session_id=session_id,
            batches=_load_session_subagent_batches(st.db, session_id),
        )

    @router.get(
        "/runs/active",
        response_model=list[ActiveRunResponse],
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_active_runs() -> list[ActiveRunResponse]:
        st = _state()
        return [
            ActiveRunResponse(
                run_id=r.run_id,
                session_id=r.session_id,
                session_title=r.session_title,
                resource_pool=r.resource_pool,
                lane=r.lane,
                workspace_path=r.workspace_path,
                status=r.status,
                started_at=r.started_at,
                phase=r.phase,
                phase_detail=r.phase_detail,
                pause_reason=r.pause_reason,
                partial_content=r.partial_content,
                partial_reasoning=r.partial_reasoning,
                tool_trace=[ToolTraceItem(**entry) for entry in r.tool_trace],
            )
            for r in st.run_manager.get_active_runs()
        ]

    @router.get(
        "/sessions/{session_id}/run",
        response_model=SessionRunResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_session_run(session_id: str) -> SessionRunResponse:
        st = _state()
        if st.db.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
        return _run_to_session_run_response(session_id, st.run_manager.get_latest_run(session_id))

    @router.post(
        "/sessions/{session_id}/stop",
        response_model=StopRunResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def stop_session_run(session_id: str) -> StopRunResponse:
        st = _state()
        if st.db.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
        stopped, run = await st.run_manager.stop_run(session_id, reason="user_stop")
        return StopRunResponse(
            ok=True,
            session_id=session_id,
            stopped=stopped,
            status=run.status if run is not None else "idle",
            run_id=run.run_id if run is not None else None,
            assistant_message=(
                _to_message_response(run.stopped_message)
                if run is not None and run.stopped_message is not None
                else None
            ),
        )

    @router.post(
        "/sessions/{session_id}/chat",
        response_model=ChatResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def chat_in_session(
        session_id: str,
        req: ChatRequest,
        wait: bool = Query(default=True),
    ) -> ChatResponse:
        st = _state()
        resource_pool = _resolve_session_run_pool(st, session_id, req.model_profile)

        async def _runner(on_event: Callable[[str, dict[str, Any]], Awaitable[None]]) -> TurnResult:
            return await st.orchestrator.run_turn(
                session_id,
                req.content,
                model_profile=req.model_profile,
                reasoning_effort=req.reasoning_effort,
                mode=req.mode,
                attachments=req.attachments,
                active_skills=req.active_skills,
                connectors=req.connectors,
                workspace_trusted=req.workspace_trusted,
                on_event=on_event,
            )

        try:
            run = st.run_manager.start_run(
                session_id=session_id,
                resource_pool=resource_pool,
                runner=_runner,
            )
            if not wait:
                return ChatResponse(
                    session_id=session_id,
                    status="running",
                    run_id=run.run_id,
                    assistant_message=None,
                    tool_events=[],
                    pending_approvals=[],
                    tool_trace=[],
                )
            turn = await st.run_manager.await_run(run)
        except ResourcePoolBusyError as exc:
            raise HTTPException(status_code=409, detail=exc.to_detail()) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except LocalLLMUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        if turn is None:
            return ChatResponse(
                session_id=session_id,
                status="completed",
                assistant_message=(
                    _to_message_response(run.stopped_message)
                    if run.stopped_message is not None
                    else None
                ),
                tool_events=[],
                pending_approvals=[],
                tool_trace=[ToolTraceItem(**entry) for entry in run.tool_trace],
            )
        return _turn_result_to_chat_response(turn)

    @router.get(
        "/sessions/{session_id}/messages/{message_id}/edit-impact",
        response_model=EditImpactResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_message_edit_impact(session_id: str, message_id: str) -> EditImpactResponse:
        st = _state()
        try:
            impact = st.db.get_edit_impact(session_id, message_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return EditImpactResponse(session_id=session_id, message_id=message_id, **impact)

    @router.post(
        "/sessions/{session_id}/messages/{message_id}/edit",
        response_model=ChatResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def edit_session_message(
        session_id: str,
        message_id: str,
        req: EditMessageRequest,
        wait: bool = Query(default=True),
    ) -> ChatResponse:
        st = _state()
        try:
            st.db.get_edit_impact(session_id, message_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        resource_pool = _resolve_session_run_pool(st, session_id, req.model_profile)
        try:
            st.run_manager.check_available(session_id, resource_pool)
        except ResourcePoolBusyError as exc:
            raise HTTPException(status_code=409, detail=exc.to_detail()) from exc

        st.db.truncate_session_from_message(session_id, message_id, include_target=True)

        async def _runner(on_event: Callable[[str, dict[str, Any]], Awaitable[None]]) -> TurnResult:
            return await st.orchestrator.run_turn(
                session_id,
                req.content,
                model_profile=req.model_profile,
                reasoning_effort=req.reasoning_effort,
                mode=req.mode,
                connectors=req.connectors,
                on_event=on_event,
            )

        try:
            run = st.run_manager.start_run(
                session_id=session_id,
                resource_pool=resource_pool,
                runner=_runner,
            )
            if not wait:
                return ChatResponse(
                    session_id=session_id,
                    status="running",
                    run_id=run.run_id,
                    assistant_message=None,
                    tool_events=[],
                    pending_approvals=[],
                    tool_trace=[],
                )
            turn = await st.run_manager.await_run(run)
        except ResourcePoolBusyError as exc:
            raise HTTPException(status_code=409, detail=exc.to_detail()) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except LocalLLMUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        if turn is None:
            return ChatResponse(
                session_id=session_id,
                status="completed",
                assistant_message=(
                    _to_message_response(run.stopped_message)
                    if run.stopped_message is not None
                    else None
                ),
                tool_events=[],
                pending_approvals=[],
                tool_trace=[ToolTraceItem(**entry) for entry in run.tool_trace],
            )
        return _turn_result_to_chat_response(turn)

    @router.post(
        "/sessions/{session_id}/messages/{message_id}/regenerate",
        response_model=ChatResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def regenerate_session_message(
        session_id: str,
        message_id: str,
        req: RegenerateMessageRequest | None = None,
        wait: bool = Query(default=True),
    ) -> ChatResponse:
        st = _state()
        payload = req if req is not None else RegenerateMessageRequest()
        try:
            user_msg = st.db.get_preceding_user_message(session_id, message_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        resource_pool = _resolve_session_run_pool(st, session_id, payload.model_profile)
        try:
            st.run_manager.check_available(session_id, resource_pool)
        except ResourcePoolBusyError as exc:
            raise HTTPException(status_code=409, detail=exc.to_detail()) from exc

        st.db.truncate_session_from_message(session_id, user_msg.id, include_target=False)

        async def _runner(on_event: Callable[[str, dict[str, Any]], Awaitable[None]]) -> TurnResult:
            return await st.orchestrator.run_turn(
                session_id,
                user_msg.content,
                model_profile=payload.model_profile,
                reasoning_effort=payload.reasoning_effort,
                mode=payload.mode,
                on_event=on_event,
                skip_user_message_append=True,
            )

        try:
            run = st.run_manager.start_run(
                session_id=session_id,
                resource_pool=resource_pool,
                runner=_runner,
            )
            if not wait:
                return ChatResponse(
                    session_id=session_id,
                    status="running",
                    run_id=run.run_id,
                    assistant_message=None,
                    tool_events=[],
                    pending_approvals=[],
                    tool_trace=[],
                )
            turn = await st.run_manager.await_run(run)
        except ResourcePoolBusyError as exc:
            raise HTTPException(status_code=409, detail=exc.to_detail()) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except LocalLLMUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        if turn is None:
            return ChatResponse(
                session_id=session_id,
                status="completed",
                assistant_message=(
                    _to_message_response(run.stopped_message)
                    if run.stopped_message is not None
                    else None
                ),
                tool_events=[],
                pending_approvals=[],
                tool_trace=[ToolTraceItem(**entry) for entry in run.tool_trace],
            )
        return _turn_result_to_chat_response(turn)

    @router.post(
        "/sessions/{session_id}/messages/{message_id}/branch",
        response_model=SessionResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def branch_session_message(session_id: str, message_id: str) -> SessionResponse:
        st = _state()
        try:
            branched = st.db.branch_session_from_message(session_id, message_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _to_session_response(branched, st)

    @router.post(
        "/sessions/{session_id}/summarize",
        response_model=SummarizeSessionResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def summarize_session(session_id: str) -> SummarizeSessionResponse:
        from .settings import _to_memory_response

        st = _state()
        try:
            rec = await st.memory_manager.summarize_session(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except MemoryValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LocalLLMUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return SummarizeSessionResponse(
            session_id=session_id,
            memory=_to_memory_response(rec),
        )

    @router.post(
        "/uploads/image",
        response_model=UploadImageResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def upload_image(req: UploadImageRequest) -> UploadImageResponse:
        cfg = _state().config
        raw_b64 = req.data_base64.strip()
        if raw_b64.startswith("data:") and "," in raw_b64:
            raw_b64 = raw_b64.split(",", 1)[1].strip()
        try:
            decoded = base64.b64decode(raw_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(
                status_code=422, detail=f"Invalid base64 image data: {exc}"
            ) from exc

        if len(decoded) == 0:
            raise HTTPException(status_code=422, detail="Uploaded image cannot be empty")
        if len(decoded) > MAX_IMAGE_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Uploaded image exceeds 10 MiB limit ({len(decoded)} > {MAX_IMAGE_BYTES})",
            )
        if not verify_image_magic_bytes(decoded, req.mime_type):
            raise HTTPException(
                status_code=422,
                detail=f"Image magic bytes do not match declared mime_type {req.mime_type!r}",
            )

        uploads_root = (
            cfg.uploads_dir if cfg.uploads_dir.is_absolute() else (resolved_root / cfg.uploads_dir)
        ).resolve(strict=False)
        uploads_root.mkdir(parents=True, exist_ok=True)
        os.chmod(uploads_root, 0o700)

        ext = _MIME_TO_EXT[req.mime_type]
        stored_name = f"{uuid.uuid4()}{ext}"
        dest = (uploads_root / stored_name).resolve(strict=False)
        if not dest.is_relative_to(uploads_root):
            raise HTTPException(status_code=400, detail="Invalid upload destination")
        dest.write_bytes(decoded)
        os.chmod(dest, 0o600)

        try:
            rel_path = dest.relative_to(resolved_root).as_posix()
        except ValueError:
            rel_path = str(dest)

        return UploadImageResponse(
            filename=stored_name,
            path=rel_path,
            mime_type=req.mime_type,
            size_bytes=len(decoded),
            url=f"/uploads/image/{stored_name}",
        )

    @router.get(
        "/uploads/image/{filename}",
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_uploaded_image(filename: str) -> Response:
        cfg = _state().config
        if not _UPLOAD_FILENAME_RE.fullmatch(filename):
            raise HTTPException(status_code=400, detail="Invalid uploaded image filename")
        uploads_root = (
            cfg.uploads_dir if cfg.uploads_dir.is_absolute() else (resolved_root / cfg.uploads_dir)
        ).resolve(strict=False)
        target = (uploads_root / filename).resolve(strict=False)
        if not target.is_relative_to(uploads_root) or not target.is_file():
            raise HTTPException(status_code=404, detail="Uploaded image not found")
        mime_type = SUPPORTED_IMAGE_MIME_TYPES.get(
            target.suffix.lower(), "application/octet-stream"
        )
        return Response(content=target.read_bytes(), media_type=mime_type)

    @router.get(
        "/sessions/{session_id}/workspace",
        response_model=SessionWorkspaceResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_session_workspace(session_id: str) -> SessionWorkspaceResponse:
        st = _state()
        if st.db.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
        attachments = st.db.list_session_attachments(session_id)
        repos = st.db.list_session_repos(session_id)
        return SessionWorkspaceResponse(
            session_id=session_id,
            attachments=[_to_workspace_attachment_response(a) for a in attachments],
            repos=[_to_workspace_repo_response(r) for r in repos],
        )

    @router.post(
        "/sessions/{session_id}/attachments/file",
        response_model=WorkspaceAttachmentResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def upload_session_workspace_file(
        session_id: str,
        file: Annotated[UploadFile, File(...)],
    ) -> WorkspaceAttachmentResponse:
        st = _state()
        t0 = time.monotonic()
        content = await file.read()
        try:
            rec = st.workspace_assets.upload_session_attachment(
                session_id,
                file.filename or "attachment.bin",
                content,
            )
        except WorkspaceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except WorkspaceValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=session_id,
            tool_name="workspace.attachment_upload",
            arguments={"filename": rec.filename, "size_bytes": rec.size_bytes},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps({"id": rec.id, "rel_path": rec.rel_path}),
            duration_ms=elapsed_ms,
        )
        return _to_workspace_attachment_response(rec)

    @router.delete(
        "/sessions/{session_id}/attachments/{attachment_id}",
        response_model=DeleteWorkspaceAttachmentResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_session_workspace_attachment(
        session_id: str,
        attachment_id: str,
    ) -> DeleteWorkspaceAttachmentResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            rec = st.workspace_assets.delete_attachment(attachment_id, session_id=session_id)
        except WorkspaceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except WorkspaceValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=session_id,
            tool_name="workspace.attachment_delete",
            arguments={"attachment_id": attachment_id},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps({"deleted": True, "filename": rec.filename}),
            duration_ms=elapsed_ms,
        )
        return DeleteWorkspaceAttachmentResponse(
            deleted=True,
            attachment_id=rec.id,
            session_id=rec.session_id,
            filename=rec.filename,
        )

    @router.get(
        "/workspace/attachments",
        response_model=WorkspaceAttachmentsListResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_all_workspace_attachments() -> WorkspaceAttachmentsListResponse:
        st = _state()
        records = st.db.list_all_session_attachments()
        total_bytes = sum(r.size_bytes for r in records)
        return WorkspaceAttachmentsListResponse(
            attachments=[_to_workspace_attachment_response(r) for r in records],
            total=len(records),
            total_bytes=total_bytes,
        )

    @router.delete(
        "/workspace/attachments/{attachment_id}",
        response_model=DeleteWorkspaceAttachmentResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_workspace_attachment(
        attachment_id: str,
    ) -> DeleteWorkspaceAttachmentResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            rec = st.workspace_assets.delete_attachment(attachment_id)
        except WorkspaceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except WorkspaceValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=rec.session_id,
            tool_name="workspace.attachment_delete",
            arguments={"attachment_id": attachment_id},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps({"deleted": True, "filename": rec.filename}),
            duration_ms=elapsed_ms,
        )
        return DeleteWorkspaceAttachmentResponse(
            deleted=True,
            attachment_id=rec.id,
            session_id=rec.session_id,
            filename=rec.filename,
        )

    @router.get(
        "/workspace/repos",
        response_model=WorkspaceReposListResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_workspace_repos() -> WorkspaceReposListResponse:
        st = _state()
        repos = st.db.list_workspace_repos()
        total_bytes = sum(r.size_bytes for r in repos)
        return WorkspaceReposListResponse(
            repos=[_to_workspace_repo_response(r) for r in repos],
            total=len(repos),
            total_bytes=total_bytes,
        )

    @router.post(
        "/workspace/repos/clone",
        response_model=WorkspaceRepoResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def clone_workspace_repo(
        req: CloneWorkspaceRepoRequest,
    ) -> Response | WorkspaceRepoResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            rec = await st.workspace_assets.clone_github_repo(
                repo_url=req.repo_url,
                session_id=req.session_id,
                full_clone=req.full_clone,
                allow_private_auth=req.allow_private_auth,
                branch=req.branch,
            )
        except WorkspaceValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except PrivateRepoAuthRequiredError as exc:
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={"detail": str(exc), "code": exc.code},
            )
        except WorkspaceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except WorkspaceOperationError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=req.session_id,
            tool_name="workspace.repo_clone",
            arguments={
                "repo_url": req.repo_url,
                "full_clone": req.full_clone,
                "allow_private_auth": req.allow_private_auth,
                "branch": req.branch,
            },
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps({"repo_id": rec.id, "slug": rec.slug}),
            duration_ms=elapsed_ms,
        )
        return _to_workspace_repo_response(rec)

    @router.post(
        "/workspace/repos/{repo_id}/unshallow",
        response_model=WorkspaceRepoResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def unshallow_workspace_repo(repo_id: str) -> Response | WorkspaceRepoResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            rec = await st.workspace_assets.unshallow_repo(repo_id)
        except WorkspaceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except WorkspaceValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except PrivateRepoAuthRequiredError as exc:
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={"detail": str(exc), "code": exc.code},
            )
        except WorkspaceOperationError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="workspace.repo_unshallow",
            arguments={"repo_id": repo_id},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps({"repo_id": rec.id, "is_full_clone": rec.is_full_clone}),
            duration_ms=elapsed_ms,
        )
        return _to_workspace_repo_response(rec)

    @router.delete(
        "/sessions/{session_id}/repos/{repo_id}",
        response_model=DetachSessionRepoResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def detach_session_workspace_repo(
        session_id: str,
        repo_id: str,
    ) -> DetachSessionRepoResponse:
        st = _state()
        try:
            detached = st.workspace_assets.detach_session_repo(session_id, repo_id)
        except WorkspaceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return DetachSessionRepoResponse(
            detached=detached,
            session_id=session_id,
            repo_id=repo_id,
        )

    @router.delete(
        "/workspace/repos/{repo_id}",
        response_model=DeleteWorkspaceRepoResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_workspace_repo(repo_id: str) -> DeleteWorkspaceRepoResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            rec = st.workspace_assets.delete_repo(repo_id)
        except WorkspaceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except WorkspaceValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="workspace.repo_delete",
            arguments={"repo_id": repo_id},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps({"deleted": True, "slug": rec.slug}),
            duration_ms=elapsed_ms,
        )
        return DeleteWorkspaceRepoResponse(deleted=True, repo_id=rec.id, slug=rec.slug)

    @router.get(
        "/sessions/{session_id}/changes",
        response_model=SessionChangesResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_session_changes(session_id: str) -> SessionChangesResponse:
        st = _state()
        sess = st.db.get_session(session_id)
        if sess is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
        ws_path = getattr(sess, "workspace_path", None)
        unreviewed = [
            _to_unreviewed_file_change_response(r)
            for r in st.db.list_unreviewed_file_changes(session_id)
        ]
        staged_raw = st.coding_staging.list_changes(session_id=session_id)
        staged = []
        for c in staged_raw:
            adds, dels = count_unified_diff_stats(c.unified_diff)
            staged.append(
                CodingStagedChangeResponse(
                    change_id=c.change_id,
                    run_id=c.run_id,
                    session_id=c.session_id,
                    path=c.path,
                    rel_path=compute_rel_path(c.path, ws_path),
                    operation=c.operation,
                    existed_before=c.existed_before,
                    sha256_before=c.sha256_before,
                    sha256_after=c.sha256_after,
                    unified_diff=c.unified_diff,
                    additions=adds,
                    deletions=dels,
                    created_at=c.created_at,
                )
            )
        summaries = [
            _to_turn_diff_summary_response(s) for s in st.db.list_turn_diff_summaries(session_id)
        ]
        return SessionChangesResponse(
            session_id=session_id,
            unreviewed_files=unreviewed,
            staged_changes=staged,
            turn_summaries=summaries,
        )

    @router.get(
        "/sessions/{session_id}/changes/diff",
        response_model=SessionChangeDiffResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_session_change_diff(
        session_id: str,
        path: str = Query(min_length=1),
    ) -> SessionChangeDiffResponse:
        st = _state()
        sess = st.db.get_session(session_id)
        if sess is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
        ws_path = getattr(sess, "workspace_path", None)
        query_path = path.strip()

        # 1. Check Tier 1 unreviewed earliest-baseline tray first.
        unrev = st.db.get_unreviewed_file_change(session_id, query_path)
        if unrev is not None:
            target = Path(unrev.canonical_path)
            after_text: str | None = None
            if target.is_file() and not target.is_symlink():
                with suppress(OSError):
                    after_text = decode_text_safe(target.read_bytes())
            before_text = unrev.content_before if unrev.existed_before else None
            diff_text, adds, dels = compute_unified_diff_stats(
                before_text, after_text, unrev.rel_path, max_diff_chars=0
            )
            return SessionChangeDiffResponse(
                session_id=session_id,
                path=unrev.canonical_path,
                rel_path=unrev.rel_path,
                source="unreviewed",
                status=unrev.status,
                existed_before=unrev.existed_before,
                content_before=before_text,
                content_after=after_text,
                unified_diff=diff_text,
                additions=adds,
                deletions=dels,
            )

        # 2. Check Request Review staged changes.
        for sc in reversed(st.coding_staging.list_changes(session_id=session_id)):
            rel = compute_rel_path(sc.path, ws_path)
            if sc.path == query_path or rel == query_path:
                target = Path(sc.path)
                after_text = None
                if target.is_file() and not target.is_symlink():
                    with suppress(OSError):
                        after_text = decode_text_safe(target.read_bytes())
                before_text = None
                if sc.existed_before and sc.backup_path and Path(sc.backup_path).is_file():
                    with suppress(OSError):
                        before_text = decode_text_safe(Path(sc.backup_path).read_bytes())
                diff_text, adds, dels = (
                    compute_unified_diff_stats(before_text, after_text, rel, max_diff_chars=0)
                    if (before_text is not None or after_text is not None)
                    else (sc.unified_diff, *count_unified_diff_stats(sc.unified_diff))
                )
                op_status: Literal["created", "modified", "deleted"] = (
                    "created" if (sc.operation == "create" or not sc.existed_before) else "modified"
                )
                return SessionChangeDiffResponse(
                    session_id=session_id,
                    path=sc.path,
                    rel_path=rel,
                    source="staged",
                    status=op_status,
                    existed_before=sc.existed_before,
                    content_before=before_text,
                    content_after=after_text,
                    unified_diff=diff_text,
                    additions=adds,
                    deletions=dels,
                )

        # 3. Fallback to Tier 2 30-day TTL inline turn_diff_summaries after Keep All.
        for summary in reversed(st.db.list_turn_diff_summaries(session_id)):
            try:
                raw_files = json.loads(summary.files_json or "[]")
            except ValueError:
                continue
            if not isinstance(raw_files, list):
                continue
            for item in raw_files:
                if not isinstance(item, dict):
                    continue
                ip = str(item.get("path") or "")
                ir = str(item.get("rel_path") or "")
                if ip == query_path or ir == query_path:
                    status_val = str(item.get("status") or "modified")
                    if status_val not in {"created", "modified", "deleted"}:
                        status_val = "modified"
                    return SessionChangeDiffResponse(
                        session_id=session_id,
                        path=ip,
                        rel_path=ir or compute_rel_path(ip, ws_path),
                        source="summary",
                        status=status_val,  # type: ignore[arg-type]
                        existed_before=status_val != "created",
                        content_before=None,
                        content_after=None,
                        unified_diff=str(item.get("diff_preview") or ""),
                        additions=int(item.get("additions") or 0),
                        deletions=int(item.get("deletions") or 0),
                    )

        raise HTTPException(status_code=404, detail=f"Change diff not found for path: {path!r}")

    @router.post(
        "/sessions/{session_id}/changes/keep",
        response_model=SessionChangesActionResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def keep_session_changes(
        session_id: str,
        req: SessionChangesActionRequest | None = None,
    ) -> SessionChangesActionResponse:
        st = _state()
        if st.db.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
        paths = req.paths if (req is not None and req.paths) else None
        deleted = st.db.delete_unreviewed_file_changes(session_id, paths=paths)
        remaining = len(st.db.list_unreviewed_file_changes(session_id))
        affected = [r.canonical_path for r in deleted]
        await _broadcast_global_event(
            "session_changes_updated",
            {
                "session_id": session_id,
                "action": "keep",
                "affected_paths": affected,
                "unreviewed_count": remaining,
            },
        )
        return SessionChangesActionResponse(
            ok=True,
            action="keep",
            affected_paths=affected,
            remaining_count=remaining,
        )

    @router.post(
        "/sessions/{session_id}/changes/undo",
        response_model=SessionChangesActionResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def undo_session_changes(
        session_id: str,
        req: SessionChangesActionRequest | None = None,
    ) -> SessionChangesActionResponse:
        st = _state()
        sess = st.db.get_session(session_id)
        if sess is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
        all_rows = st.db.list_unreviewed_file_changes(session_id)
        if req is not None and req.paths:
            wanted = {p.strip() for p in req.paths if p and p.strip()}
            targets = [r for r in all_rows if r.canonical_path in wanted or r.rel_path in wanted]
        else:
            targets = all_rows

        cfg = st.coding_policy_store.get()
        ws_path = getattr(sess, "workspace_path", None)
        ws_resolved = Path(ws_path).expanduser().resolve(strict=False) if ws_path else None

        # Pre-validate ALL target paths against Protected Blocklist & workspace containment.
        for rec in targets:
            target = Path(rec.canonical_path).expanduser().resolve(strict=False)
            if is_path_within_protected_dirs(
                target,
                cfg.protected_directories,
                home_dir=st.policy._home_dir,
                repo_root=st.policy._repo_root,
            ):
                raise HTTPException(
                    status_code=403,
                    detail=f"Refusing to undo protected path: {rec.canonical_path}",
                )
            if ws_resolved is not None:
                try:
                    target.relative_to(ws_resolved)
                except ValueError as exc:
                    raise HTTPException(
                        status_code=403,
                        detail=f"Refusing to undo path outside session workspace: {rec.rel_path}",
                    ) from exc

        restored_paths: list[str] = []
        removed_paths: list[str] = []
        for rec in targets:
            target = Path(rec.canonical_path)
            if rec.existed_before:
                if rec.content_before is not None:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    atomic_write_bytes(
                        target,
                        rec.content_before.encode("utf-8"),
                        preserve_mode=True,
                    )
                    restored_paths.append(rec.canonical_path)
            else:
                if target.exists() or target.is_symlink():
                    target.unlink(missing_ok=True)
                removed_paths.append(rec.canonical_path)

        affected = [r.canonical_path for r in targets]
        if affected:
            st.db.delete_unreviewed_file_changes(session_id, paths=affected)
            st.orchestrator.clear_read_files(session_id, paths=affected)
        remaining = len(st.db.list_unreviewed_file_changes(session_id))
        await _broadcast_global_event(
            "session_changes_updated",
            {
                "session_id": session_id,
                "action": "undo",
                "affected_paths": affected,
                "restored_paths": restored_paths,
                "removed_paths": removed_paths,
                "unreviewed_count": remaining,
            },
        )
        return SessionChangesActionResponse(
            ok=True,
            action="undo",
            affected_paths=affected,
            restored_paths=restored_paths,
            removed_paths=removed_paths,
            remaining_count=remaining,
        )

    return router
