"""Approvals, audit log, activity ledger, and external-send security APIRouter."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse

from assistant_agent.agent.runs import ResourcePoolBusyError
from assistant_agent.llm import LocalLLMUnavailableError
from assistant_agent.memory.dlp import redact_secrets
from assistant_agent.security import external_auth
from assistant_agent.security.external_auth import (
    MAX_SEND_PIN_ATTEMPTS,
    SEND_PIN_LOCKOUT_SECONDS,
    ExternalSendSecurityError,
    hash_send_pin,
    is_polkit_available,
    validate_pin_format,
    verify_send_pin,
)
from assistant_agent.storage import ApprovalRecord, ApprovalStatus
from assistant_agent.storage.db import ActivityRecord, ExternalSendSecurityState
from assistant_agent.utils import is_web_llm_model_id

from ..context import ApiContext
from ..schemas import (
    ActivityItemResponse,
    ActivityListResponse,
    ActivitySessionOption,
    ApprovalResponse,
    AuditEventResponse,
    DeleteActivityBulkResponse,
    DeleteActivityEntryResponse,
    ExternalSendSecurityResponse,
    PolkitResetSendPinRequest,
    ResolveApprovalRequest,
    ResolveApprovalResponse,
    SetSendPinRequest,
    ToggleExternalSendRequest,
    ToolTraceItem,
)


def _parse_payload_preview_json(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _to_approval_response(rec: ApprovalRecord) -> ApprovalResponse:
    return ApprovalResponse(
        id=rec.id,
        audit_id=rec.audit_id,
        session_id=rec.session_id,
        tool_name=rec.tool_name,
        arguments_json=rec.arguments_json,
        policy_tier=rec.policy_tier,
        dry_run_preview=rec.dry_run_preview,
        status=rec.status.value,
        created_at=rec.created_at,
        resolved_at=rec.resolved_at,
        payload_sha256=rec.payload_sha256,
        payload_preview=_parse_payload_preview_json(rec.payload_preview_json),
        requires_send_pin=rec.requires_send_pin,
        consumed_at=rec.consumed_at,
        batch_id=rec.batch_id,
        subagent_id=rec.subagent_id,
        subagent_role=rec.subagent_role,
        subagent_model=rec.subagent_model,
    )


def _to_external_send_security_response(
    sec: ExternalSendSecurityState,
) -> ExternalSendSecurityResponse:
    return ExternalSendSecurityResponse(
        external_send_enabled=sec.external_send_enabled,
        pin_configured=sec.pin_configured,
        pin_updated_at=sec.pin_updated_at,
        failed_pin_attempts=sec.failed_pin_attempts,
        is_locked=sec.is_locked,
        locked_until=sec.locked_until,
        retry_after_seconds=sec.retry_after_seconds,
        polkit_available=is_polkit_available(),
    )


_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_activity_date(
    raw: str | None,
    *,
    is_end: bool,
) -> tuple[str | None, datetime | None]:
    if raw is None:
        return None, None
    cleaned = raw.strip()
    if not cleaned:
        return None, None
    if _DATE_ONLY_RE.fullmatch(cleaned):
        try:
            d = date.fromisoformat(cleaned)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid ISO date: {raw!r}") from exc
        if is_end:
            dt = datetime(d.year, d.month, d.day, 23, 59, 59, 999999, tzinfo=UTC)
        else:
            dt = datetime(d.year, d.month, d.day, 0, 0, 0, 0, tzinfo=UTC)
        return dt.isoformat(), dt
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid ISO date/datetime: {raw!r}") from exc
    dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    return dt.isoformat(), dt


def _parse_activity_date_range(
    from_date: str | None,
    to_date: str | None,
) -> tuple[str | None, str | None]:
    norm_from, dt_from = _parse_activity_date(from_date, is_end=False)
    norm_to, dt_to = _parse_activity_date(to_date, is_end=True)
    if dt_from is not None and dt_to is not None and dt_from > dt_to:
        raise HTTPException(status_code=400, detail="from_date must not be after to_date")
    return norm_from, norm_to


def _csv_safe_cell(value: Any, *, extra_secrets: tuple[str, ...] = ()) -> str:
    if value is None:
        return ""
    text = redact_secrets(str(value), extra_secrets=extra_secrets)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{text}"
    return text


def _to_activity_item_response(
    rec: ActivityRecord,
    *,
    redact: bool = False,
    extra_secrets: tuple[str, ...] = (),
) -> ActivityItemResponse:
    def _maybe_scrub(val: str | None) -> str | None:
        if val is None or not redact:
            return val
        return redact_secrets(val, extra_secrets=extra_secrets)

    return ActivityItemResponse(
        id=rec.id,
        session_id=rec.session_id,
        session_title=rec.session_title,
        event_scope=rec.event_scope,
        action_type=rec.action_type,
        tool_name=rec.tool_name,
        target_resource=_maybe_scrub(rec.target_resource) or "",
        arguments_json=_maybe_scrub(rec.arguments_json) or "",
        policy_tier=rec.policy_tier,
        decision=rec.decision,
        status=rec.status,
        dry_run_preview=_maybe_scrub(rec.dry_run_preview),
        approval_status=rec.approval_status,
        approved_by=rec.approved_by,
        result_summary=_maybe_scrub(rec.result_summary),
        error_text=_maybe_scrub(rec.error_text),
        duration_ms=rec.duration_ms,
        model_profile=rec.model_profile,
        created_at=rec.created_at,
    )


def build_approvals_router(ctx: ApiContext) -> APIRouter:
    """Build APIRouter serving /approvals*, /audit, /activity*, and /security/*."""
    router = APIRouter()
    _state = ctx.get_state
    require_bearer_auth = ctx.require_bearer_auth

    @router.get(
        "/approvals",
        response_model=list[ApprovalResponse],
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_approvals(
        approval_status: Literal["pending", "approved", "denied", "expired"] | None = Query(
            default=None, alias="status"
        ),
        session_id: str | None = Query(default=None),
    ) -> list[ApprovalResponse]:
        st = _state()
        if approval_status == ApprovalStatus.PENDING.value:
            records = st.db.list_pending_approvals(session_id=session_id)
            return [_to_approval_response(r) for r in records]
        records = st.db.list_approvals(status=approval_status, session_id=session_id, limit=200)
        return [_to_approval_response(r) for r in records]

    @router.post(
        "/approvals/{approval_id}/resolve",
        response_model=ResolveApprovalResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def resolve_approval(
        approval_id: str,
        req: ResolveApprovalRequest,
        wait: bool = Query(default=True),
    ) -> Response | ResolveApprovalResponse:
        from .sessions import (
            _resolve_session_run_pool,
            _to_message_response,
            _to_subagent_batch_response,
        )

        st = _state()
        ap = st.db.get_approval(approval_id)
        use_run_manager = (
            ap is not None
            and ap.session_id is not None
            and ap.status is ApprovalStatus.PENDING
            and ap.consumed_at is None
            and not ap.requires_send_pin
            and req.decision
            in {"approved", "approve", "allow_once", "always_allow", "request_changes"}
        )

        async def _bus_emit(event_type: str, payload: dict[str, Any]) -> None:
            raw_sid = payload.get("session_id")
            target_sid = (
                raw_sid
                if isinstance(raw_sid, str) and raw_sid
                else (ap.session_id if ap is not None else None)
            )
            ctx.event_bus.publish(event_type, payload, session_id=target_sid)

        _bus_emit._publishes_to_event_bus = True  # type: ignore[attr-defined]

        res = None
        stopped_run = None
        try:
            if use_run_manager and ap is not None and ap.session_id is not None:
                preview = _parse_payload_preview_json(ap.payload_preview_json)
                raw_model = preview.get("model_profile")
                requested_model: str | None = (
                    raw_model.strip() if isinstance(raw_model, str) and raw_model.strip() else None
                )
                if requested_model is None:
                    sess = st.db.get_session(ap.session_id)
                    if sess is not None:
                        if sess.last_model_id and not is_web_llm_model_id(sess.last_model_id):
                            requested_model = sess.last_model_id
                        else:
                            requested_model = sess.model_profile
                resource_pool: str | None = None
                try:
                    resource_pool = _resolve_session_run_pool(st, ap.session_id, requested_model)
                except HTTPException:
                    resource_pool = None
                if resource_pool is not None:

                    async def _runner(
                        on_event: Callable[[str, dict[str, Any]], Awaitable[None]],
                    ) -> Any:
                        return await st.orchestrator.resolve_approval(
                            approval_id,
                            req.decision,
                            approved_by=req.approved_by,
                            send_pin=req.send_pin,
                            expected_payload_sha256=req.payload_sha256,
                            feedback=req.feedback,
                            on_event=on_event,
                        )

                    run = st.run_manager.start_run(
                        session_id=ap.session_id,
                        resource_pool=resource_pool,
                        runner=_runner,
                    )
                    if not wait:
                        return ResolveApprovalResponse(
                            approval=_to_approval_response(ap),
                            assistant_message=None,
                            result_summary=None,
                            error_text=None,
                            duration_ms=None,
                            status="running",
                            run_id=run.run_id,
                            pending_approvals=[],
                            tool_trace=[],
                        )
                    res = await st.run_manager.await_run(run)
                    if res is None:
                        stopped_run = run
                else:
                    res = await st.orchestrator.resolve_approval(
                        approval_id,
                        req.decision,
                        approved_by=req.approved_by,
                        send_pin=req.send_pin,
                        expected_payload_sha256=req.payload_sha256,
                        feedback=req.feedback,
                        on_event=_bus_emit,
                    )
            else:
                res = await st.orchestrator.resolve_approval(
                    approval_id,
                    req.decision,
                    approved_by=req.approved_by,
                    send_pin=req.send_pin,
                    expected_payload_sha256=req.payload_sha256,
                    feedback=req.feedback,
                    on_event=_bus_emit,
                )
        except ResourcePoolBusyError as exc:
            raise HTTPException(status_code=409, detail=exc.to_detail()) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ExternalSendSecurityError as exc:
            headers: dict[str, str] | None = None
            if exc.status_code == 429 and "retry_after_seconds" in exc.extra:
                headers = {"Retry-After": str(exc.extra["retry_after_seconds"])}
            return JSONResponse(
                status_code=exc.status_code,
                content={"detail": exc.detail, "code": exc.code, **exc.extra},
                headers=headers,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except LocalLLMUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        if stopped_run is not None:
            reloaded = st.db.get_approval(approval_id) or ap
            assert reloaded is not None
            return ResolveApprovalResponse(
                approval=_to_approval_response(reloaded),
                assistant_message=(
                    _to_message_response(stopped_run.stopped_message)
                    if stopped_run.stopped_message is not None
                    else None
                ),
                status="completed",
                pending_approvals=[],
                tool_trace=[ToolTraceItem(**entry) for entry in stopped_run.tool_trace],
            )

        assert res is not None
        return ResolveApprovalResponse(
            approval=_to_approval_response(res.approval),
            assistant_message=(
                _to_message_response(res.assistant_message)
                if res.assistant_message is not None
                else None
            ),
            result_summary=res.result_summary,
            error_text=res.error_text,
            duration_ms=res.duration_ms,
            status=res.status,
            pending_approvals=[_to_approval_response(ap) for ap in res.pending_approvals],
            tool_trace=[ToolTraceItem(**entry) for entry in res.tool_trace],
            batch_id=res.batch_id,
            batch_status=res.batch_status,
            batch_remaining_approvals=res.batch_remaining_approvals,
            subagent_batches=[_to_subagent_batch_response(b, rs) for b, rs in res.subagent_batches],
        )

    @router.get(
        "/audit",
        response_model=list[AuditEventResponse],
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_audit(
        session_id: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=500),
    ) -> list[AuditEventResponse]:
        st = _state()
        events = st.db.list_audit_events(session_id=session_id, limit=limit)
        return [
            AuditEventResponse(
                id=e.id,
                session_id=e.session_id,
                tool_name=e.tool_name,
                arguments_json=e.arguments_json,
                policy_tier=e.policy_tier,
                decision=e.decision,
                dry_run_preview=e.dry_run_preview,
                approval_status=e.approval_status,
                approved_by=e.approved_by,
                result_summary=e.result_summary,
                error_text=e.error_text,
                duration_ms=e.duration_ms,
                created_at=e.created_at,
            )
            for e in events
        ]

    @router.get(
        "/activity",
        response_model=ActivityListResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_activity(
        scope: Literal["all", "agent_chat", "system_ops"] = Query(default="agent_chat"),
        action_type: Literal["read", "local_write", "external_send", "privileged", "system"]
        | None = Query(default=None),
        session_id: str | None = Query(default=None),
        tool_name: str | None = Query(default=None),
        activity_status: Literal[
            "completed",
            "error",
            "denied",
            "pending",
            "expired",
            "auto_allowed",
            "approved",
            "awaiting_approval",
        ]
        | None = Query(default=None, alias="status"),
        q: str | None = Query(default=None, max_length=300),
        from_date: str | None = Query(default=None),
        to_date: str | None = Query(default=None),
        sort_by: Literal[
            "created_at",
            "action_type",
            "tool_name",
            "session_title",
            "status",
            "duration_ms",
        ] = Query(default="created_at"),
        sort_dir: Literal["asc", "desc"] = Query(default="desc"),
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> ActivityListResponse:
        st = _state()
        norm_from, norm_to = _parse_activity_date_range(from_date, to_date)
        result = st.db.query_activity(
            scope=scope,
            action_type=action_type,
            session_id=session_id,
            tool_name=tool_name,
            status=activity_status,
            q=q,
            from_date=norm_from,
            to_date=norm_to,
            sort_by=sort_by,
            sort_dir=sort_dir,
            limit=limit,
            offset=offset,
        )
        return ActivityListResponse(
            items=[_to_activity_item_response(item) for item in result.items],
            total=result.total,
            limit=limit,
            offset=offset,
            scope=scope,
            counts_by_action=result.counts_by_action,
            counts_by_scope=result.counts_by_scope,
            sessions=[ActivitySessionOption(id=s.id, title=s.title) for s in result.sessions],
        )

    @router.get(
        "/activity/export",
        dependencies=[Depends(require_bearer_auth)],
    )
    async def export_activity(
        export_format: Literal["json", "csv"] = Query(default="json", alias="format"),
        scope: Literal["all", "agent_chat", "system_ops"] = Query(default="agent_chat"),
        action_type: Literal["read", "local_write", "external_send", "privileged", "system"]
        | None = Query(default=None),
        session_id: str | None = Query(default=None),
        tool_name: str | None = Query(default=None),
        activity_status: Literal[
            "completed",
            "error",
            "denied",
            "pending",
            "expired",
            "auto_allowed",
            "approved",
            "awaiting_approval",
        ]
        | None = Query(default=None, alias="status"),
        q: str | None = Query(default=None, max_length=300),
        from_date: str | None = Query(default=None),
        to_date: str | None = Query(default=None),
        sort_by: Literal[
            "created_at",
            "action_type",
            "tool_name",
            "session_title",
            "status",
            "duration_ms",
        ] = Query(default="created_at"),
        sort_dir: Literal["asc", "desc"] = Query(default="desc"),
        limit: int = Query(default=5000, ge=1, le=20000),
    ) -> Response:
        st = _state()
        norm_from, norm_to = _parse_activity_date_range(from_date, to_date)
        result = st.db.query_activity(
            scope=scope,
            action_type=action_type,
            session_id=session_id,
            tool_name=tool_name,
            status=activity_status,
            q=q,
            from_date=norm_from,
            to_date=norm_to,
            sort_by=sort_by,
            sort_dir=sort_dir,
            limit=limit,
            offset=0,
        )
        extra_secrets = tuple(st.memory_manager._extra_secrets())
        scrubbed_items = [
            _to_activity_item_response(item, redact=True, extra_secrets=extra_secrets)
            for item in result.items
        ]

        if export_format == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(
                [
                    "id",
                    "created_at",
                    "event_scope",
                    "action_type",
                    "tool_name",
                    "target_resource",
                    "status",
                    "approval_status",
                    "approved_by",
                    "policy_tier",
                    "decision",
                    "duration_ms",
                    "model_profile",
                    "session_id",
                    "session_title",
                    "arguments_json",
                    "result_summary",
                    "error_text",
                ]
            )
            for item in scrubbed_items:
                writer.writerow(
                    [
                        _csv_safe_cell(item.id, extra_secrets=extra_secrets),
                        _csv_safe_cell(item.created_at, extra_secrets=extra_secrets),
                        _csv_safe_cell(item.event_scope, extra_secrets=extra_secrets),
                        _csv_safe_cell(item.action_type, extra_secrets=extra_secrets),
                        _csv_safe_cell(item.tool_name, extra_secrets=extra_secrets),
                        _csv_safe_cell(item.target_resource, extra_secrets=extra_secrets),
                        _csv_safe_cell(item.status, extra_secrets=extra_secrets),
                        _csv_safe_cell(item.approval_status, extra_secrets=extra_secrets),
                        _csv_safe_cell(item.approved_by, extra_secrets=extra_secrets),
                        _csv_safe_cell(item.policy_tier, extra_secrets=extra_secrets),
                        _csv_safe_cell(item.decision, extra_secrets=extra_secrets),
                        "" if item.duration_ms is None else str(item.duration_ms),
                        _csv_safe_cell(item.model_profile, extra_secrets=extra_secrets),
                        _csv_safe_cell(item.session_id, extra_secrets=extra_secrets),
                        _csv_safe_cell(item.session_title, extra_secrets=extra_secrets),
                        _csv_safe_cell(item.arguments_json, extra_secrets=extra_secrets),
                        _csv_safe_cell(item.result_summary, extra_secrets=extra_secrets),
                        _csv_safe_cell(item.error_text, extra_secrets=extra_secrets),
                    ]
                )
            return Response(
                content=buf.getvalue(),
                media_type="text/csv; charset=utf-8",
                headers={
                    "Content-Disposition": 'attachment; filename="assistant-activity.csv"',
                    "Cache-Control": "no-store",
                },
            )

        payload = {
            "exported_at": datetime.now(UTC).isoformat(),
            "scope": scope,
            "count": len(scrubbed_items),
            "total_matching": result.total,
            "items": [item.model_dump() for item in scrubbed_items],
        }
        return Response(
            content=json.dumps(payload, indent=2),
            media_type="application/json",
            headers={
                "Content-Disposition": 'attachment; filename="assistant-activity.json"',
                "Cache-Control": "no-store",
            },
        )

    @router.delete(
        "/activity/{entry_id}",
        response_model=DeleteActivityEntryResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_activity_entry(entry_id: str) -> DeleteActivityEntryResponse:
        st = _state()
        deleted = st.db.delete_activity_entry(entry_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Activity entry not found: {entry_id!r}")
        return DeleteActivityEntryResponse(deleted=True, id=entry_id)

    @router.delete(
        "/activity",
        response_model=DeleteActivityBulkResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_activity_bulk(
        from_date: str | None = Query(default=None),
        to_date: str | None = Query(default=None),
        older_than_days: int | None = Query(default=None),
        scope: Literal["all", "agent_chat", "system_ops"] = Query(default="all"),
    ) -> DeleteActivityBulkResponse:
        st = _state()
        cleaned_from = (
            from_date.strip() if isinstance(from_date, str) and from_date.strip() else None
        )
        cleaned_to = to_date.strip() if isinstance(to_date, str) and to_date.strip() else None
        has_range = cleaned_from is not None or cleaned_to is not None
        has_retention = older_than_days is not None

        if not has_range and not has_retention:
            raise HTTPException(
                status_code=400,
                detail="Specify either a date range (from_date/to_date) or older_than_days.",
            )
        if has_range and has_retention:
            raise HTTPException(
                status_code=400,
                detail="Cannot combine date range (from_date/to_date) with older_than_days.",
            )

        if has_retention:
            assert older_than_days is not None
            if older_than_days < 1:
                raise HTTPException(
                    status_code=400,
                    detail="older_than_days must be >= 1.",
                )
            deleted_count, cutoff_iso = st.db.delete_activity_older_than(
                older_than_days=older_than_days,
                scope=scope,
            )
            return DeleteActivityBulkResponse(
                deleted_count=deleted_count,
                mode="older_than_days",
                scope=scope,
                older_than_days=older_than_days,
                cutoff_iso=cutoff_iso,
            )

        norm_from, norm_to = _parse_activity_date_range(cleaned_from, cleaned_to)
        deleted_count = st.db.delete_activity_range(
            from_date=norm_from,
            to_date=norm_to,
            scope=scope,
        )
        return DeleteActivityBulkResponse(
            deleted_count=deleted_count,
            mode="range",
            scope=scope,
            from_date=norm_from,
            to_date=norm_to,
        )

    @router.get(
        "/security/external-send",
        response_model=ExternalSendSecurityResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_external_send_security() -> ExternalSendSecurityResponse:
        return _to_external_send_security_response(_state().db.get_external_send_security())

    @router.put(
        "/security/external-send/toggle",
        response_model=ExternalSendSecurityResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def toggle_external_send(req: ToggleExternalSendRequest) -> ExternalSendSecurityResponse:
        st = _state()
        t0 = time.monotonic()
        updated = st.db.set_external_send_enabled(req.enabled)
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="security.external_send_toggle",
            arguments={"enabled": req.enabled},
            policy_tier="tier_2_privileged",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps({"external_send_enabled": updated.external_send_enabled}),
            duration_ms=elapsed_ms,
            event_scope="system_ops",
            action_type="system",
        )
        return _to_external_send_security_response(updated)

    @router.post(
        "/security/send-pin",
        response_model=ExternalSendSecurityResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def set_or_change_send_pin(
        req: SetSendPinRequest,
    ) -> Response | ExternalSendSecurityResponse:
        st = _state()
        sec = st.db.get_external_send_security()
        stored_hash = st.db.get_send_pin_hash()

        if sec.pin_configured and stored_hash is not None:
            if sec.is_locked:
                return JSONResponse(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    content={
                        "detail": (
                            f"Send PIN verification is locked for {sec.retry_after_seconds}s."
                        ),
                        "code": "send_pin_locked",
                        "retry_after_seconds": sec.retry_after_seconds,
                    },
                    headers={"Retry-After": str(sec.retry_after_seconds)},
                )

            current_pin = req.current_pin or ""
            if not current_pin or not verify_send_pin(current_pin, stored_hash):
                updated_sec = st.db.record_failed_pin_attempt(
                    max_attempts=MAX_SEND_PIN_ATTEMPTS,
                    lockout_seconds=SEND_PIN_LOCKOUT_SECONDS,
                )
                st.db.record_audit_event(
                    session_id=None,
                    tool_name="security.send_pin_change_failed",
                    arguments={"failed_attempts": updated_sec.failed_pin_attempts},
                    policy_tier="tier_2_privileged",
                    decision="deny",
                    approval_status="denied",
                    error_text="Current Send PIN verification failed",
                    event_scope="system_ops",
                    action_type="system",
                )
                if updated_sec.is_locked:
                    return JSONResponse(
                        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                        content={
                            "detail": (
                                "Too many failed Send PIN attempts. Locked for "
                                f"{updated_sec.retry_after_seconds}s."
                            ),
                            "code": "send_pin_locked",
                            "retry_after_seconds": updated_sec.retry_after_seconds,
                        },
                        headers={"Retry-After": str(updated_sec.retry_after_seconds)},
                    )
                remaining = max(0, MAX_SEND_PIN_ATTEMPTS - updated_sec.failed_pin_attempts)
                return JSONResponse(
                    status_code=status.HTTP_403_FORBIDDEN,
                    content={
                        "detail": (f"Invalid current Send PIN ({remaining} attempt(s) remaining)."),
                        "code": "invalid_send_pin",
                        "remaining_attempts": remaining,
                    },
                )

            audit_tool = "security.send_pin_changed"
        else:
            audit_tool = "security.send_pin_set"

        try:
            validate_pin_format(req.new_pin)
            new_hash = hash_send_pin(req.new_pin)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        updated = st.db.set_send_pin_hash(new_hash)
        st.db.record_audit_event(
            session_id=None,
            tool_name=audit_tool,
            arguments={"pin_configured": True},
            policy_tier="tier_2_privileged",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps({"pin_configured": True}),
            event_scope="system_ops",
            action_type="system",
        )
        return _to_external_send_security_response(updated)

    @router.post(
        "/security/send-pin/reset-polkit",
        response_model=ExternalSendSecurityResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def reset_send_pin_via_polkit(
        req: PolkitResetSendPinRequest | None = None,
    ) -> Response | ExternalSendSecurityResponse:
        st = _state()
        new_pin = req.new_pin if req is not None else None
        if new_pin is not None:
            try:
                validate_pin_format(new_pin)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

        authorized, reason = await asyncio.to_thread(
            external_auth.verify_polkit_reset_authorization
        )
        if not authorized:
            st.db.record_audit_event(
                session_id=None,
                tool_name="security.send_pin_polkit_reset_denied",
                arguments={"reason": reason},
                policy_tier="tier_2_privileged",
                decision="deny",
                approval_status="denied",
                error_text=reason,
                event_scope="system_ops",
                action_type="system",
            )
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={"detail": reason, "code": "polkit_auth_failed"},
            )

        new_hash = hash_send_pin(new_pin) if new_pin is not None else None
        updated = st.db.set_send_pin_hash(new_hash)
        st.db.record_audit_event(
            session_id=None,
            tool_name="security.send_pin_polkit_reset",
            arguments={"mode": "replaced" if new_hash is not None else "cleared"},
            policy_tier="tier_2_privileged",
            decision="auto_allow",
            approval_status="approved",
            approved_by="polkit",
            result_summary=json.dumps({"pin_configured": updated.pin_configured}),
            event_scope="system_ops",
            action_type="system",
        )
        return _to_external_send_security_response(updated)

    return router
