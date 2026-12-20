"""Coding policy, history, staged diff, and doctor APIRouter."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import JSONResponse

from assistant_agent.coding import CodingDoctor

from ..context import ApiContext
from ..schemas import (
    CodingCacheClearResponse,
    CodingChangesListResponse,
    CodingCommandHistoryItemResponse,
    CodingHistoryDeleteResponse,
    CodingHistoryListResponse,
    CodingPolicyResponse,
    CodingRevertRequest,
    CodingStagedChangeResponse,
    UpdateCodingPolicyRequest,
    UpdateProtectedCodingPolicyRequest,
)
from ..uds_auth import resolve_ipc_socket_path


def build_coding_router(ctx: ApiContext) -> APIRouter:
    """Build APIRouter serving all /coding/* endpoints."""
    router = APIRouter()
    _state = ctx.get_state
    require_bearer_auth = ctx.require_bearer_auth
    _broadcast_global_event = ctx.broadcast_global_event
    resolved_root = ctx.resolved_root
    resolved_db_path = ctx.resolved_db_path

    @router.get(
        "/coding/policy",
        response_model=CodingPolicyResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_coding_policy() -> CodingPolicyResponse:
        return CodingPolicyResponse(**_state().coding_policy_store.get().model_dump(mode="json"))

    @router.patch(
        "/coding/policy",
        response_model=CodingPolicyResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def patch_coding_policy(req: UpdateCodingPolicyRequest) -> CodingPolicyResponse:
        changes = req.model_dump(exclude_unset=True)
        try:
            updated = _state().coding_policy_store.update(**changes)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return CodingPolicyResponse(**updated.model_dump(mode="json"))

    @router.patch(
        "/coding/policy/protected",
        response_model=CodingPolicyResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def patch_protected_coding_policy(
        req: UpdateProtectedCodingPolicyRequest,
    ) -> CodingPolicyResponse:
        if not req.confirm_protected_override:
            raise HTTPException(
                status_code=400,
                detail="confirm_protected_override must be true to modify protected settings.",
            )
        if not req.confirmation_text.strip():
            raise HTTPException(
                status_code=400,
                detail="confirmation_text must be non-empty.",
            )
        changes: dict[str, Any] = {}
        if req.protected_directories is not None:
            changes["protected_directories"] = req.protected_directories
        if req.block_git_hooks_write is not None:
            changes["block_git_hooks_write"] = req.block_git_hooks_write
        if not changes:
            raise HTTPException(
                status_code=400,
                detail="Specify protected_directories and/or block_git_hooks_write.",
            )
        try:
            updated = _state().coding_policy_store.update(
                confirm_protected_override=True,
                **changes,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return CodingPolicyResponse(**updated.model_dump(mode="json"))

    @router.get(
        "/coding/history",
        response_model=CodingHistoryListResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_coding_history(
        limit: int = Query(default=100, ge=1, le=1000),
    ) -> CodingHistoryListResponse:
        rows = _state().coding_history_store.list_recent(limit=limit)
        return CodingHistoryListResponse(
            entries=[
                CodingCommandHistoryItemResponse(
                    id=r.id,
                    command=r.command,
                    cwd=r.cwd,
                    exit_code=r.exit_code,
                    duration_ms=r.duration_ms,
                    decision=r.decision,
                    sandboxed=r.sandboxed,
                    created_at=r.created_at,
                )
                for r in rows
            ]
        )

    @router.delete(
        "/coding/history",
        response_model=CodingHistoryDeleteResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def clear_coding_history() -> CodingHistoryDeleteResponse:
        deleted = _state().coding_history_store.clear()
        return CodingHistoryDeleteResponse(ok=True, deleted=deleted)

    @router.get(
        "/coding/changes",
        response_model=CodingChangesListResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_coding_changes(
        session_id: str | None = Query(default=None),
    ) -> CodingChangesListResponse:
        changes = _state().coding_staging.list_changes(session_id=session_id)
        return CodingChangesListResponse(
            changes=[
                CodingStagedChangeResponse(
                    change_id=c.change_id,
                    run_id=c.run_id,
                    session_id=c.session_id,
                    path=c.path,
                    operation=c.operation,
                    existed_before=c.existed_before,
                    sha256_before=c.sha256_before,
                    sha256_after=c.sha256_after,
                    unified_diff=c.unified_diff,
                    created_at=c.created_at,
                )
                for c in changes
            ]
        )

    @router.post(
        "/coding/changes/accept-all",
        dependencies=[Depends(require_bearer_auth)],
    )
    async def accept_all_coding_changes(
        session_id: str | None = Query(default=None),
    ) -> dict[str, Any]:
        st = _state()
        res = st.coding_staging.accept_all(session_id=session_id)
        await _broadcast_global_event(
            "coding_pending_changes_updated",
            {
                "action": "accept_all",
                "session_id": session_id,
                "pending_count": len(st.coding_staging.list_changes()),
            },
        )
        return res

    @router.post(
        "/coding/changes/revert-all",
        dependencies=[Depends(require_bearer_auth)],
    )
    async def revert_all_coding_changes(
        req: Annotated[CodingRevertRequest | None, Body()] = None,
        session_id: str | None = Query(default=None),
    ) -> dict[str, Any]:
        st = _state()
        force = bool(req.force) if req is not None else False
        res = st.coding_staging.revert_all(session_id=session_id, force=force)
        await _broadcast_global_event(
            "coding_pending_changes_updated",
            {
                "action": "revert_all",
                "session_id": session_id,
                "pending_count": len(st.coding_staging.list_changes()),
            },
        )
        return res

    @router.post(
        "/coding/changes/{change_id}/accept",
        dependencies=[Depends(require_bearer_auth)],
    )
    async def accept_coding_change(change_id: str) -> dict[str, Any]:
        st = _state()
        res = st.coding_staging.accept(change_id)
        if not res.get("ok"):
            raise HTTPException(status_code=404, detail=res.get("error", "Change not found"))
        await _broadcast_global_event(
            "coding_pending_changes_updated",
            {
                "action": "accepted",
                "change_id": change_id,
                "pending_count": len(st.coding_staging.list_changes()),
            },
        )
        return res

    @router.post(
        "/coding/changes/{change_id}/revert",
        dependencies=[Depends(require_bearer_auth)],
    )
    async def revert_coding_change(
        change_id: str,
        req: Annotated[CodingRevertRequest | None, Body()] = None,
    ) -> JSONResponse:
        st = _state()
        force = bool(req.force) if req is not None else False
        res = st.coding_staging.revert(change_id, force=force)
        if res.get("conflict"):
            return JSONResponse(status_code=409, content=res)
        if not res.get("ok"):
            raise HTTPException(
                status_code=404,
                detail=str(res.get("error") or res.get("reason") or "Change not found"),
            )
        await _broadcast_global_event(
            "coding_pending_changes_updated",
            {
                "action": "reverted",
                "change_id": change_id,
                "pending_count": len(st.coding_staging.list_changes()),
            },
        )
        return JSONResponse(status_code=200, content=res)

    @router.get(
        "/coding/doctor",
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_coding_doctor() -> dict[str, Any]:
        st = _state()
        status_fn = getattr(st.mcp_hub, "get_server_runtime_status", None)
        coding_rt = status_fn("coding") if callable(status_fn) else None
        if coding_rt is not None:
            mcp_info: dict[str, Any] = {
                "connected": bool(coding_rt.connected),
                "tool_count": int(coding_rt.tool_count),
                "tools": list(coding_rt.tools),
                "last_error": coding_rt.last_error,
            }
        else:
            connected_map = st.mcp_hub.list_connected_servers()
            mcp_info = {
                "connected": "coding" in connected_map,
                "tool_count": int(connected_map.get("coding", 0)),
                "tools": [],
                "last_error": None,
            }
        report = CodingDoctor(
            repo_root=resolved_root,
            runtime_dir=resolved_db_path.parent,
            ipc_socket_path=resolve_ipc_socket_path(
                st.config.ipc_socket_path, repo_root=resolved_root
            ),
            coding_mcp_status=mcp_info,
        ).check()
        return report

    @router.post(
        "/coding/cache/clear",
        response_model=CodingCacheClearResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def clear_coding_sandbox_cache() -> CodingCacheClearResponse:
        removed = _state().coding_policy_store.clear_sandbox_cache()
        return CodingCacheClearResponse(ok=True, removed_entries=removed)

    return router
