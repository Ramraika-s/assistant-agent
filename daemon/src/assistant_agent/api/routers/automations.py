"""REST APIRouter for scheduled tasks & multi-step agentic workflows (Task 22A)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status

from assistant_agent.automations import (
    compute_next_run_at,
    get_automation_templates,
    validate_chain_acyclic,
    validate_schedule,
    validate_steps_dag,
)
from assistant_agent.coding.policy_store import is_path_within_allowed_dirs, validate_workspace_path
from assistant_agent.storage import AutomationRecord, AutomationRunRecord, AutomationStepRunRecord
from assistant_agent.storage.db import _UNSET

from ..context import ApiContext
from ..schemas import (
    AutomationDetailResponse,
    AutomationResponse,
    AutomationRunResponse,
    AutomationStepRunResponse,
    AutomationTemplateResponse,
    ContinueInChatResponse,
    CreateAutomationRequest,
    DeleteAutomationResponse,
    StopAutomationRunResponse,
    TriggerAutomationRunResponse,
    UpdateAutomationRequest,
)
from .sessions import _to_session_response

if TYPE_CHECKING:
    from ..app import AppState


def _parse_steps_list(raw: str) -> list[dict[str, Any]]:
    try:
        parsed = json.loads(raw or "[]")
    except ValueError:
        return []
    return (
        [dict(item) for item in parsed if isinstance(item, dict)]
        if isinstance(parsed, list)
        else []
    )


def _to_step_run_response(rec: AutomationStepRunRecord) -> AutomationStepRunResponse:
    return AutomationStepRunResponse(
        id=rec.id,
        run_id=rec.run_id,
        step_id=rec.step_id,
        step_name=rec.step_name,
        step_index=rec.step_index,
        status=rec.status,
        lane=rec.lane,
        model_used=rec.model_used,
        attempt=rec.attempt,
        rendered_prompt=rec.rendered_prompt,
        output_text=rec.output_text,
        error=rec.error,
        started_at=rec.started_at,
        finished_at=rec.finished_at,
        expires_at=rec.expires_at,
    )


def _to_run_response(
    rec: AutomationRunRecord,
    *,
    steps: list[AutomationStepRunRecord] | None = None,
) -> AutomationRunResponse:
    return AutomationRunResponse(
        id=rec.id,
        automation_id=rec.automation_id,
        trigger_type=rec.trigger_type,
        status=rec.status,
        session_id=rec.session_id,
        promoted_to_chat=rec.promoted_to_chat,
        summary=rec.summary,
        error=rec.error,
        started_at=rec.started_at,
        finished_at=rec.finished_at,
        expires_at=rec.expires_at,
        steps=[_to_step_run_response(s) for s in (steps or ())],
    )


def _to_automation_response(rec: AutomationRecord, st: AppState) -> AutomationResponse:
    scheduler = getattr(st, "automation_scheduler", None)
    active_run_id = (
        scheduler.get_active_run_for_automation(rec.id) if scheduler is not None else None
    )
    return AutomationResponse(
        id=rec.id,
        name=rec.name,
        description=rec.description,
        kind=rec.kind,  # type: ignore[arg-type]
        enabled=rec.enabled,
        schedule_type=rec.schedule_type,  # type: ignore[arg-type]
        schedule_expr=rec.schedule_expr,
        timezone=rec.timezone,
        catch_up_missed=rec.catch_up_missed,
        approval_policy=rec.approval_policy,  # type: ignore[arg-type]
        approval_timeout_s=rec.approval_timeout_s,
        default_model=rec.default_model,
        default_reasoning_effort=rec.default_reasoning_effort,  # type: ignore[arg-type]
        default_mode=rec.default_mode,  # type: ignore[arg-type]
        default_coding_mode=rec.default_coding_mode,  # type: ignore[arg-type]
        default_workspace_path=rec.default_workspace_path,
        steps=_parse_steps_list(rec.steps_json),
        save_to_history=rec.save_to_history,
        notify_telegram=rec.notify_telegram,
        notify_desktop=rec.notify_desktop,
        on_complete_automation_id=rec.on_complete_automation_id,
        next_run_at=rec.next_run_at,
        last_run_at=rec.last_run_at,
        last_status=rec.last_status,
        active_run_id=active_run_id,
        created_at=rec.created_at,
        updated_at=rec.updated_at,
    )


def _validate_workspace_and_policy(
    st: AppState,
    *,
    approval_policy: str,
    default_coding_mode: str,
    default_workspace_path: str | None,
    steps: list[dict[str, Any]],
) -> str | None:
    cfg = st.coding_policy_store.get()
    home_dir = st.policy._home_dir
    repo_root = st.policy._repo_root

    resolved_default_ws: str | None = None
    if default_workspace_path is not None and default_workspace_path.strip():
        try:
            resolved_default_ws = validate_workspace_path(
                default_workspace_path,
                protected_dirs=cfg.protected_directories,
                home_dir=home_dir,
                repo_root=repo_root,
            )
        except (PermissionError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    if approval_policy == "scoped_workspace_auto_apply":
        # Every step (or the automation default) must target an existing, trusted workspace
        # inside allowed_directories with effective coding_mode == 'code'.
        for idx, step in enumerate(steps):
            eff_mode = str(step.get("coding_mode") or default_coding_mode or "ask")
            if eff_mode != "code":
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"scoped_workspace_auto_apply requires coding_mode='code' "
                        f"(step[{idx}] has {eff_mode!r})"
                    ),
                )
            raw_ws = step.get("workspace_path")
            eff_ws = (
                raw_ws.strip()
                if isinstance(raw_ws, str) and raw_ws.strip()
                else (resolved_default_ws or "")
            )
            if not eff_ws:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "scoped_workspace_auto_apply requires a valid workspace_path "
                        f"(missing for step[{idx}])"
                    ),
                )
            try:
                resolved_step_ws = validate_workspace_path(
                    eff_ws,
                    protected_dirs=cfg.protected_directories,
                    home_dir=home_dir,
                    repo_root=repo_root,
                )
            except (PermissionError, ValueError) as exc:
                raise HTTPException(
                    status_code=422,
                    detail=f"Invalid workspace_path for scoped_workspace_auto_apply: {exc}",
                ) from exc
            if not is_path_within_allowed_dirs(
                Path(resolved_step_ws),
                cfg.allowed_directories,
                protected_dirs=cfg.protected_directories,
                home_dir=home_dir,
                repo_root=repo_root,
            ):
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"workspace_path {resolved_step_ws!r} is not inside trusted "
                        "allowed_directories for scoped_workspace_auto_apply"
                    ),
                )
    return resolved_default_ws


def _existing_chain_links(st: AppState) -> dict[str, str | None]:
    return {rec.id: rec.on_complete_automation_id for rec in st.db.list_automations()}


def build_automations_router(ctx: ApiContext) -> APIRouter:
    """Build APIRouter serving /automations* endpoints (Task 22A)."""
    router = APIRouter()
    _state = ctx.get_state
    require_bearer_auth = ctx.require_bearer_auth
    _broadcast_global_event = ctx.broadcast_global_event

    # Static & sub-resource routes MUST precede /automations/{automation_id}.

    @router.get(
        "/automations/templates",
        response_model=list[AutomationTemplateResponse],
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_templates() -> list[AutomationTemplateResponse]:
        return [AutomationTemplateResponse(**tpl) for tpl in get_automation_templates()]

    @router.get(
        "/automations/runs",
        response_model=list[AutomationRunResponse],
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_runs(
        automation_id: str | None = Query(default=None),
        run_status: str | None = Query(default=None, alias="status"),
        limit: int = Query(default=50, ge=1, le=500),
    ) -> list[AutomationRunResponse]:
        st = _state()
        runs = st.db.list_automation_runs(
            automation_id=automation_id,
            status=run_status,
            limit=limit,
        )
        return [_to_run_response(r, steps=st.db.list_automation_step_runs(r.id)) for r in runs]

    @router.get(
        "/automations/runs/{run_id}",
        response_model=AutomationRunResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_run_detail(run_id: str) -> AutomationRunResponse:
        st = _state()
        run = st.db.get_automation_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"Automation run not found: {run_id!r}")
        steps = st.db.list_automation_step_runs(run_id)
        return _to_run_response(run, steps=steps)

    @router.post(
        "/automations/runs/{run_id}/stop",
        response_model=StopAutomationRunResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def stop_run(run_id: str) -> StopAutomationRunResponse:
        st = _state()
        try:
            stopped = await st.automation_scheduler.stop_run(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        refreshed = st.db.get_automation_run(run_id)
        final_status = refreshed.status if refreshed is not None else "cancelled"
        return StopAutomationRunResponse(stopped=stopped, run_id=run_id, status=final_status)

    @router.post(
        "/automations/runs/{run_id}/continue-in-chat",
        response_model=ContinueInChatResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def continue_in_chat(run_id: str) -> ContinueInChatResponse:
        st = _state()
        run = st.db.get_automation_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"Automation run not found: {run_id!r}")
        promoted = st.db.promote_automation_run_session(run_id)
        if promoted is None:
            raise HTTPException(
                status_code=404,
                detail=f"Automation run {run_id!r} has no backing session to promote",
            )
        resp = _to_session_response(promoted, st)
        await _broadcast_global_event("session_created", {"session": resp.model_dump(mode="json")})
        return ContinueInChatResponse(session_id=promoted.id, session=resp)

    @router.get(
        "/automations",
        response_model=list[AutomationResponse],
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_automations() -> list[AutomationResponse]:
        st = _state()
        return [_to_automation_response(rec, st) for rec in st.db.list_automations()]

    @router.post(
        "/automations",
        response_model=AutomationResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def create_automation(req: CreateAutomationRequest) -> AutomationResponse:
        st = _state()
        steps_list = [s.model_dump(mode="json") for s in req.steps]
        try:
            norm_expr = validate_schedule(req.schedule_type, req.schedule_expr, req.timezone)
            validate_steps_dag(steps_list)
            validate_chain_acyclic(None, req.on_complete_automation_id, _existing_chain_links(st))
            next_run_at = (
                compute_next_run_at(
                    req.schedule_type, norm_expr, req.timezone, after_ts=time.time()
                )
                if req.enabled
                else None
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        resolved_ws = _validate_workspace_and_policy(
            st,
            approval_policy=req.approval_policy,
            default_coding_mode=req.default_coding_mode,
            default_workspace_path=req.default_workspace_path,
            steps=steps_list,
        )
        rec = st.db.create_automation(
            name=req.name.strip(),
            description=req.description,
            kind=req.kind,
            enabled=req.enabled,
            schedule_type=req.schedule_type,
            schedule_expr=norm_expr,
            timezone=req.timezone,
            catch_up_missed=req.catch_up_missed,
            approval_policy=req.approval_policy,
            approval_timeout_s=req.approval_timeout_s,
            default_model=req.default_model,
            default_reasoning_effort=req.default_reasoning_effort,
            default_mode=req.default_mode,
            default_coding_mode=req.default_coding_mode,
            default_workspace_path=resolved_ws,
            steps_json=json.dumps(steps_list, separators=(",", ":")),
            save_to_history=req.save_to_history,
            notify_telegram=req.notify_telegram,
            notify_desktop=req.notify_desktop,
            on_complete_automation_id=req.on_complete_automation_id,
            next_run_at=next_run_at,
        )
        return _to_automation_response(rec, st)

    @router.get(
        "/automations/{automation_id}",
        response_model=AutomationDetailResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_automation(automation_id: str) -> AutomationDetailResponse:
        st = _state()
        rec = st.db.get_automation(automation_id)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Automation not found: {automation_id!r}")
        runs = st.db.list_automation_runs(automation_id=automation_id, limit=25)
        return AutomationDetailResponse(
            automation=_to_automation_response(rec, st),
            recent_runs=[
                _to_run_response(r, steps=st.db.list_automation_step_runs(r.id)) for r in runs
            ],
        )

    @router.patch(
        "/automations/{automation_id}",
        response_model=AutomationResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def update_automation(
        automation_id: str,
        req: UpdateAutomationRequest,
    ) -> AutomationResponse:
        st = _state()
        existing = st.db.get_automation(automation_id)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Automation not found: {automation_id!r}")

        fields = req.model_fields_set
        eff_enabled = (
            req.enabled if ("enabled" in fields and req.enabled is not None) else existing.enabled
        )
        eff_sched_type = (
            req.schedule_type
            if ("schedule_type" in fields and req.schedule_type is not None)
            else existing.schedule_type
        )
        eff_sched_expr = req.schedule_expr if "schedule_expr" in fields else existing.schedule_expr
        eff_tz = (
            req.timezone
            if ("timezone" in fields and req.timezone is not None)
            else existing.timezone
        )
        eff_policy = (
            req.approval_policy
            if ("approval_policy" in fields and req.approval_policy is not None)
            else existing.approval_policy
        )
        eff_coding_mode = (
            req.default_coding_mode
            if ("default_coding_mode" in fields and req.default_coding_mode is not None)
            else existing.default_coding_mode
        )
        eff_ws = (
            req.default_workspace_path
            if "default_workspace_path" in fields
            else existing.default_workspace_path
        )
        eff_steps = (
            [s.model_dump(mode="json") for s in req.steps]
            if ("steps" in fields and req.steps is not None)
            else _parse_steps_list(existing.steps_json)
        )
        eff_chain = (
            req.on_complete_automation_id
            if "on_complete_automation_id" in fields
            else existing.on_complete_automation_id
        )

        try:
            norm_expr = validate_schedule(eff_sched_type, eff_sched_expr, eff_tz)
            validate_steps_dag(eff_steps)
            validate_chain_acyclic(automation_id, eff_chain, _existing_chain_links(st))
            next_run_at = (
                compute_next_run_at(eff_sched_type, norm_expr, eff_tz, after_ts=time.time())
                if eff_enabled
                else None
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        resolved_ws = _validate_workspace_and_policy(
            st,
            approval_policy=eff_policy,
            default_coding_mode=eff_coding_mode,
            default_workspace_path=eff_ws,
            steps=eff_steps,
        )
        updated = st.db.update_automation(
            automation_id,
            name=req.name.strip() if req.name is not None else None,
            description=req.description if "description" in fields else None,
            kind=req.kind if ("kind" in fields and req.kind is not None) else None,
            enabled=eff_enabled if "enabled" in fields else None,
            schedule_type=eff_sched_type if "schedule_type" in fields else None,
            schedule_expr=norm_expr,
            timezone=eff_tz if "timezone" in fields else None,
            catch_up_missed=req.catch_up_missed if "catch_up_missed" in fields else None,
            approval_policy=eff_policy if "approval_policy" in fields else None,
            approval_timeout_s=req.approval_timeout_s if "approval_timeout_s" in fields else None,
            default_model=req.default_model if "default_model" in fields else _UNSET,
            default_reasoning_effort=(
                req.default_reasoning_effort if "default_reasoning_effort" in fields else None
            ),
            default_mode=req.default_mode if "default_mode" in fields else None,
            default_coding_mode=eff_coding_mode if "default_coding_mode" in fields else None,
            default_workspace_path=(resolved_ws if "default_workspace_path" in fields else _UNSET),
            steps_json=(
                json.dumps(eff_steps, separators=(",", ":")) if "steps" in fields else None
            ),
            save_to_history=req.save_to_history if "save_to_history" in fields else None,
            notify_telegram=req.notify_telegram if "notify_telegram" in fields else None,
            notify_desktop=req.notify_desktop if "notify_desktop" in fields else None,
            on_complete_automation_id=(
                eff_chain if "on_complete_automation_id" in fields else _UNSET
            ),
            next_run_at=next_run_at,
        )
        assert updated is not None
        return _to_automation_response(updated, st)

    @router.delete(
        "/automations/{automation_id}",
        response_model=DeleteAutomationResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_automation(automation_id: str) -> DeleteAutomationResponse:
        st = _state()
        if st.db.get_automation(automation_id) is None:
            raise HTTPException(status_code=404, detail=f"Automation not found: {automation_id!r}")
        await st.automation_scheduler.stop_automation_runs(automation_id)
        deleted = st.db.delete_automation(automation_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Automation not found: {automation_id!r}")
        return DeleteAutomationResponse(deleted=True, automation_id=automation_id)

    @router.post(
        "/automations/{automation_id}/run",
        response_model=TriggerAutomationRunResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def trigger_automation_run(
        automation_id: str,
        wait: bool = Query(default=False),
    ) -> TriggerAutomationRunResponse:
        st = _state()
        try:
            run = await st.automation_scheduler.trigger_run(
                automation_id,
                trigger_type="manual",
                wait=wait,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return TriggerAutomationRunResponse(
            run_id=run.id,
            automation_id=run.automation_id,
            status=run.status,
            session_id=run.session_id,
        )

    return router
