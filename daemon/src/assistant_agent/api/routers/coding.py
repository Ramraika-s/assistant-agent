"""Coding policy, history, staged diff, and doctor APIRouter."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import JSONResponse

from assistant_agent.agent.prompts import resolve_prompt_target, resolve_worker_system_prompt
from assistant_agent.cloud import CloudUnavailableError
from assistant_agent.coding import (
    CodingDoctor,
    compute_rel_path,
    count_unified_diff_stats,
    is_path_within_protected_dirs,
    validate_workspace_path,
)
from assistant_agent.llm import LocalLLMUnavailableError
from assistant_agent.utils import is_cloud_model_id, is_web_llm_model_id

from ..context import ApiContext
from ..schemas import (
    CodingCacheClearResponse,
    CodingChangesListResponse,
    CodingCheckpointFileResponse,
    CodingCheckpointResponse,
    CodingCheckpointRestoreRequest,
    CodingCheckpointRestoreResponse,
    CodingCheckpointsListResponse,
    CodingCommandHistoryItemResponse,
    CodingHistoryDeleteResponse,
    CodingHistoryListResponse,
    CodingPolicyResponse,
    CodingRevertRequest,
    CodingStagedChangeResponse,
    GenerateCommitMessageRequest,
    GenerateCommitMessageResponse,
    UpdateCodingPolicyRequest,
    UpdateProtectedCodingPolicyRequest,
)
from ..uds_auth import resolve_ipc_socket_path

_MAX_COMMIT_DIFF_BYTES = 16 * 1024
_COMMIT_DIFF_EXCLUDES: tuple[str, ...] = (
    ":(exclude)pnpm-lock.yaml",
    ":(exclude)package-lock.json",
    ":(exclude)yarn.lock",
    ":(exclude)uv.lock",
    ":(exclude)Cargo.lock",
    ":(exclude)*.lock",
    ":(exclude)*.min.js",
    ":(exclude)*.min.css",
)
_FENCE_RE = re.compile(r"^```[a-zA-Z0-9_-]*\s*\n(.*?)\n?```$", re.DOTALL)


def _clean_commit_message(raw: str) -> str:
    text = (raw or "").strip()
    match = _FENCE_RE.fullmatch(text)
    if match:
        text = match.group(1).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'"}:
        text = text[1:-1].strip()
    return text


def _run_git(
    repo_dir: Path,
    args: list[str],
    *,
    timeout: float = 10.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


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
        st = _state()
        changes = st.coding_staging.list_changes(session_id=session_id)
        ws_cache: dict[str, str | None] = {}
        items: list[CodingStagedChangeResponse] = []
        for c in changes:
            ws_path: str | None = None
            if c.session_id:
                if c.session_id not in ws_cache:
                    sess = st.db.get_session(c.session_id)
                    ws_cache[c.session_id] = getattr(sess, "workspace_path", None) if sess else None
                ws_path = ws_cache[c.session_id]
            adds, dels = count_unified_diff_stats(c.unified_diff)
            items.append(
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
        return CodingChangesListResponse(changes=items)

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
        if int(res.get("reverted") or 0) > 0:
            st.orchestrator.clear_read_files(session_id)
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
        reverted_path = res.get("path")
        st.orchestrator.clear_read_files(
            None,
            paths=[str(reverted_path)] if reverted_path else None,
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

    @router.get(
        "/coding/checkpoints",
        response_model=CodingCheckpointsListResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_coding_checkpoints(
        session_id: str | None = Query(default=None),
    ) -> CodingCheckpointsListResponse:
        records = _state().coding_checkpoints.list_checkpoints(session_id=session_id)
        return CodingCheckpointsListResponse(
            checkpoints=[
                CodingCheckpointResponse(
                    turn_id=rec.turn_id,
                    session_id=rec.session_id,
                    created_at=rec.created_at,
                    restored_at=rec.restored_at,
                    files=[
                        CodingCheckpointFileResponse(
                            path=f.path,
                            existed=f.existed,
                            pre_sha256=f.pre_sha256,
                            post_sha256=f.post_sha256,
                        )
                        for f in rec.files
                    ],
                )
                for rec in records
            ]
        )

    @router.post(
        "/coding/checkpoints/{turn_id}/restore",
        response_model=CodingCheckpointRestoreResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def restore_coding_checkpoint(
        turn_id: str,
        req: CodingCheckpointRestoreRequest,
    ) -> CodingCheckpointRestoreResponse:
        st = _state()
        cfg = st.coding_policy_store.get()

        def _is_protected(target: Path) -> bool:
            return is_path_within_protected_dirs(
                target,
                cfg.protected_directories,
                home_dir=st.policy._home_dir,
                repo_root=st.policy._repo_root,
            )

        res = st.coding_checkpoints.restore(
            session_id=req.session_id,
            turn_id=turn_id,
            force=req.force,
            is_protected_path=_is_protected,
        )
        if res.get("not_found"):
            raise HTTPException(
                status_code=404,
                detail=str(res.get("error") or "Checkpoint not found"),
            )
        if res.get("protected"):
            raise HTTPException(
                status_code=403,
                detail=str(res.get("error") or "Protected path cannot be restored"),
            )
        if res.get("conflict"):
            raise HTTPException(
                status_code=409,
                detail={
                    "message": str(res.get("message") or "Checkpoint restore conflict"),
                    "drifted_files": list(res.get("drifted_files") or []),
                },
            )
        if not res.get("ok"):
            raise HTTPException(
                status_code=500,
                detail=str(res.get("error") or "Checkpoint restore failed"),
            )
        st.orchestrator.clear_read_files(req.session_id)
        await _broadcast_global_event(
            "checkpoint_restored",
            {
                "session_id": req.session_id,
                "turn_id": turn_id,
                "restored_at": res.get("restored_at"),
                "restored_files": list(res.get("restored_files") or []),
                "removed_files": list(res.get("removed_files") or []),
            },
        )
        return CodingCheckpointRestoreResponse(
            ok=True,
            turn_id=str(res["turn_id"]),
            restored_files=list(res.get("restored_files") or []),
            removed_files=list(res.get("removed_files") or []),
        )

    @router.post(
        "/coding/generate-commit-message",
        response_model=GenerateCommitMessageResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def generate_commit_message(
        req: GenerateCommitMessageRequest,
    ) -> GenerateCommitMessageResponse:
        st = _state()
        cfg = st.coding_policy_store.get()

        session = st.db.get_session(req.session_id) if req.session_id else None
        raw_repo = req.repo_path or (session.workspace_path if session is not None else None)
        if not raw_repo or not raw_repo.strip():
            raise HTTPException(
                status_code=400,
                detail="No repository path provided and no session workspace is set.",
            )
        try:
            validated_repo = validate_workspace_path(
                raw_repo,
                protected_dirs=cfg.protected_directories,
                home_dir=st.policy._home_dir,
                repo_root=st.policy._repo_root,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        repo_dir = Path(validated_repo)
        try:
            top_proc = _run_git(repo_dir, ["rev-parse", "--show-toplevel"])
        except (OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(status_code=400, detail=f"Git check failed: {exc}") from exc
        if top_proc.returncode != 0 or not top_proc.stdout.strip():
            raise HTTPException(
                status_code=400,
                detail=f"Path {validated_repo!r} is not inside a valid Git repository.",
            )
        toplevel_raw = top_proc.stdout.strip()
        try:
            toplevel = validate_workspace_path(
                toplevel_raw,
                protected_dirs=cfg.protected_directories,
                home_dir=st.policy._home_dir,
                repo_root=st.policy._repo_root,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        toplevel_dir = Path(toplevel)

        try:
            names_proc = _run_git(toplevel_dir, ["diff", "--staged", "--name-only"])
            if names_proc.returncode != 0:
                raise HTTPException(
                    status_code=400,
                    detail=names_proc.stderr.strip() or "Failed to inspect staged files.",
                )
            staged_files = [line.strip() for line in names_proc.stdout.splitlines() if line.strip()]
            if not staged_files:
                raise HTTPException(status_code=400, detail="No staged changes to summarize.")

            stat_proc = _run_git(toplevel_dir, ["diff", "--staged", "--stat"])
            diff_proc = _run_git(
                toplevel_dir,
                ["diff", "--staged", "--", ".", *_COMMIT_DIFF_EXCLUDES],
            )
            log_proc = _run_git(toplevel_dir, ["log", "-n", "10", "--pretty=format:%s"])
        except HTTPException:
            raise
        except (OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(status_code=400, detail=f"Git diff failed: {exc}") from exc

        raw_diff = diff_proc.stdout or ""
        diff_bytes = raw_diff.encode("utf-8", errors="replace")
        truncated = len(diff_bytes) > _MAX_COMMIT_DIFF_BYTES
        bounded_diff = diff_bytes[:_MAX_COMMIT_DIFF_BYTES].decode("utf-8", errors="ignore")
        if truncated:
            bounded_diff += "\n... (diff truncated at 16 KB)"
        recent_subjects = (
            [s.strip() for s in log_proc.stdout.splitlines() if s.strip()]
            if log_proc.returncode == 0
            else []
        )

        # Strict model resolution — fail closed with ZERO silent fallback.
        candidate_model_id = (
            req.model_id.strip()
            if isinstance(req.model_id, str) and req.model_id.strip()
            else (
                session.last_model_id.strip()
                if session is not None
                and isinstance(session.last_model_id, str)
                and session.last_model_id.strip()
                else st.config.default_profile
            )
        )
        if is_web_llm_model_id(candidate_model_id):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Model {candidate_model_id!r} cannot be used for commit message generation."
                ),
            )
        try:
            profile, _ = st.orchestrator.resolve_model_profile(candidate_model_id)
        except (KeyError, ValueError) as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Requested model {candidate_model_id!r} is disabled or unavailable: {exc}",
            ) from exc

        prompt_parts = [
            "Write a concise Git commit message matching the repository's recent style.",
            "Return ONLY the commit message text (no markdown fences, no surrounding quotes).",
            "",
        ]
        if recent_subjects:
            prompt_parts.append("Recent commit subjects:")
            prompt_parts.extend(f"- {subj}" for subj in recent_subjects)
            prompt_parts.append("")
        prompt_parts.append(f"Staged files ({len(staged_files)}):")
        prompt_parts.extend(f"- {f}" for f in staged_files)
        if stat_proc.stdout.strip():
            prompt_parts.extend(["", "Diff stat:", stat_proc.stdout.strip()])
        prompt_parts.extend(["", "Staged diff (lockfiles/minified assets excluded):"])
        prompt_parts.append(bounded_diff.strip() or "(only excluded lockfile/asset changes staged)")

        cloud_provider = None
        cloud_model = None
        if is_cloud_model_id(candidate_model_id):
            try:
                cloud_model = st.cloud_router.registry.get_model(candidate_model_id)
                cloud_provider = st.cloud_router.registry.get_provider(cloud_model.provider_id)
            except KeyError:
                cloud_provider = None
                cloud_model = None
        target = resolve_prompt_target(
            candidate_model_id,
            st.config.model_profiles,
            cloud_provider,
            model_profile=profile,
            cloud_model_record=cloud_model,
        )
        sys_commit_prompt = resolve_worker_system_prompt(
            "commit_message",
            registry=st.prompt_registry,
            db=st.db,
            target=target,
            fallback_text=(
                "You write crisp, accurate Git commit messages based strictly on staged diffs."
            ),
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": sys_commit_prompt},
            {"role": "user", "content": "\n".join(prompt_parts)},
        ]
        try:
            llm_resp = await st.orchestrator._call_chat_completion(
                profile,
                messages,
                tools=None,
                reasoning_effort=None,
                session_id=req.session_id,
            )
        except (LocalLLMUnavailableError, CloudUnavailableError) as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Model {candidate_model_id!r} is unreachable or unavailable: {exc}",
            ) from exc

        cleaned = _clean_commit_message(llm_resp.content)
        if not cleaned:
            raise HTTPException(
                status_code=503,
                detail=f"Model {candidate_model_id!r} returned an empty commit message.",
            )
        return GenerateCommitMessageResponse(
            message=cleaned,
            model_id=candidate_model_id,
            staged_files=staged_files,
            repo_path=toplevel,
        )

    return router
