"""Connectors, custom/Google/GitHub MCPs, and Browser governance APIRouter."""

from __future__ import annotations

import json
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from assistant_agent.browser import BrowserServiceUnavailableError
from assistant_agent.config import DaemonConfig
from assistant_agent.llm import LocalLLMUnavailableError
from assistant_agent.mcp.custom_registry import (
    CustomMcpAlreadyExistsError,
    CustomMcpNotFoundError,
    CustomMcpServerRecord,
    CustomMcpValidationError,
)
from assistant_agent.mcp.github_auth import (
    GitHubAccountAlreadyExistsError,
    GitHubAuthNotFoundError,
    GitHubAuthValidationError,
    GitHubCliUnavailableError,
    GitHubTokenVerificationError,
)
from assistant_agent.mcp.google_oauth import (
    GoogleOAuthConfigError,
    GoogleOAuthNotFoundError,
    GoogleOAuthValidationError,
)
from assistant_agent.mcp.hub import (
    custom_server_record_to_spec,
    resolve_github_credentials_dir,
    resolve_google_credentials_dir,
)

from ..context import ApiContext
from ..schemas import (
    BrowserCloseResponse,
    BrowserContinueRunRequest,
    BrowserDoctorRequest,
    BrowserDoctorResponse,
    BrowserDomainRequest,
    BrowserHistoryDeleteResponse,
    BrowserPolicyResponse,
    BrowserRunActionResponse,
    BrowserStatusResponse,
    BuiltinExternalMcpStatusResponse,
    ConnectorDescriptorResponse,
    ConnectorsListResponse,
    CreateCustomMcpRequest,
    CreateGitHubAccountRequest,
    CustomMcpListResponse,
    CustomMcpServerResponse,
    DeleteCustomMcpResponse,
    DeleteGitHubAccountResponse,
    DeleteGoogleAccountResponse,
    DeleteGoogleClientSecretResponse,
    GitHubAccountResponse,
    GitHubMcpStatusResponse,
    GoogleAccountResponse,
    GoogleMcpStatusResponse,
    GoogleOAuthStatusResponse,
    ImportGitHubGhAccountRequest,
    SlashCommandResponse,
    StartGoogleOAuthRequest,
    StartGoogleOAuthResponse,
    SwapGitHubTokenRequest,
    TestGitHubAccountResponse,
    TestGoogleAccountResponse,
    UpdateBrowserSettingsRequest,
    UpdateCustomMcpRequest,
    UpdateGitHubAccountRequest,
    UpdateGoogleAccountRequest,
)

if TYPE_CHECKING:
    from ..app import AppState


def _display_repo_rel_path(path: Path, repo_root: Path) -> str:
    resolved = path.resolve(strict=False)
    resolved_root = repo_root.resolve(strict=False)
    if resolved.is_relative_to(resolved_root):
        return resolved.relative_to(resolved_root).as_posix()
    return str(resolved)


def _to_custom_mcp_response(
    rec: CustomMcpServerRecord,
    mcp_hub: Any,
) -> CustomMcpServerResponse:
    status_fn = getattr(mcp_hub, "get_server_runtime_status", None)
    runtime_status = status_fn(rec.id) if callable(status_fn) else None
    if runtime_status is not None:
        connected = bool(runtime_status.connected)
        tool_count = int(runtime_status.tool_count)
        tools = list(runtime_status.tools)
        last_error = runtime_status.last_error
    else:
        connected_map = mcp_hub.list_connected_servers()
        connected = rec.id in connected_map
        tool_count = int(connected_map.get(rec.id, 0))
        tools = []
        last_error = None
    return CustomMcpServerResponse(
        id=rec.id,
        label=rec.label,
        description=rec.description,
        command=rec.command,
        args=list(rec.args),
        cwd=rec.cwd,
        env_keys=rec.env_keys,
        default_tier=rec.default_tier,
        untrusted_output=rec.untrusted_output,
        enabled=rec.enabled,
        connected=connected,
        tool_count=tool_count,
        tools=tools,
        last_error=last_error,
        updated_at=rec.updated_at,
    )


def _load_google_accounts_safe(google_dir: Path, repo_root: Path) -> list[Any]:
    repo_str = str(repo_root)
    if repo_str not in sys.path:
        sys.path.insert(0, repo_str)
    from mcp_servers.google_workspace.accounts import GoogleAccountError, load_accounts

    try:
        return load_accounts(google_dir)
    except GoogleAccountError:
        return []


def _to_google_account_response(acct: Any) -> GoogleAccountResponse:
    return GoogleAccountResponse(**acct.to_public_dict())


def _load_github_accounts_safe(github_dir: Path, repo_root: Path) -> list[Any]:
    repo_str = str(repo_root)
    if repo_str not in sys.path:
        sys.path.insert(0, repo_str)
    from mcp_servers.github_mcp.accounts import GitHubAccountError, load_accounts

    try:
        return load_accounts(github_dir)
    except GitHubAccountError:
        return []


def _to_github_account_response(acct: Any) -> GitHubAccountResponse:
    return GitHubAccountResponse(**acct.to_public_dict())


def _build_builtin_external_statuses(
    cfg: DaemonConfig,
    repo_root: Path,
    mcp_hub: Any,
) -> list[BuiltinExternalMcpStatusResponse]:
    connected_map = mcp_hub.list_connected_servers()
    google_dir = resolve_google_credentials_dir(repo_root, cfg.google_credentials_dir)
    google_accounts_file = google_dir / "google_accounts.json"
    google_token = google_dir / "google_token.json"
    google_accounts = (
        _load_google_accounts_safe(google_dir, repo_root) if google_accounts_file.is_file() else []
    )
    google_account_count = len(google_accounts)
    google_configured = google_account_count > 0 or google_token.is_file()
    google_creds_display = _display_repo_rel_path(
        google_accounts_file if google_accounts_file.is_file() else google_token,
        repo_root,
    )

    github_dir = resolve_github_credentials_dir(repo_root, cfg.github_credentials_dir)
    github_accounts_file = github_dir / "github_accounts.json"
    github_token = github_dir / "github_token"
    github_accounts = (
        _load_github_accounts_safe(github_dir, repo_root) if github_accounts_file.is_file() else []
    )
    github_account_count = len(github_accounts)
    github_configured = github_account_count > 0 or github_token.is_file()
    github_creds_display = _display_repo_rel_path(
        github_accounts_file if github_accounts_file.is_file() else github_token,
        repo_root,
    )

    return [
        BuiltinExternalMcpStatusResponse(
            id="google",
            label="Google Workspace",
            configured=google_configured,
            connected="google" in connected_map,
            tool_count=int(connected_map.get("google", 0)),
            account_count=google_account_count,
            credentials_path=google_creds_display,
            setup_command="daemon/.venv/bin/python scripts/setup_google_oauth.py",
        ),
        BuiltinExternalMcpStatusResponse(
            id="github",
            label="GitHub",
            configured=github_configured,
            connected="github" in connected_map,
            tool_count=int(connected_map.get("github", 0)),
            account_count=github_account_count,
            credentials_path=github_creds_display,
            setup_command="daemon/.venv/bin/python scripts/setup_github_auth.py",
        ),
    ]


async def _sync_custom_mcp_live(st: AppState, rec: CustomMcpServerRecord) -> None:
    if rec.enabled:
        reload_fn = getattr(st.mcp_hub, "reload_spec", None)
        if callable(reload_fn):
            rt = await reload_fn(custom_server_record_to_spec(rec))
            if rt.connected:
                st.policy.register_custom_server_tools(rec.id, rt.tools, rec.default_tier)
            else:
                st.policy.unregister_custom_server_tools(rec.id)
        return
    disconnect_fn = getattr(st.mcp_hub, "disconnect_server", None)
    if callable(disconnect_fn):
        await disconnect_fn(rec.id)
    st.policy.unregister_custom_server_tools(rec.id)


def _record_custom_mcp_audit(
    st: AppState,
    *,
    tool_name: str,
    rec: CustomMcpServerRecord,
    resp: CustomMcpServerResponse,
    elapsed_ms: int,
) -> None:
    st.db.record_audit_event(
        session_id=None,
        tool_name=tool_name,
        arguments=rec.to_safe_metadata(),
        policy_tier="tier_1_local_write",
        decision="auto_allow",
        approval_status="approved",
        approved_by="operator",
        result_summary=json.dumps(
            {
                "id": resp.id,
                "connected": resp.connected,
                "tool_count": resp.tool_count,
                "tools": resp.tools,
                "last_error": resp.last_error,
            }
        ),
        error_text=resp.last_error,
        duration_ms=elapsed_ms,
        event_scope="system_ops",
        action_type="system",
    )


def build_connectors_router(ctx: ApiContext) -> APIRouter:
    """Build APIRouter serving /connectors, /mcps/*, and /browser/* endpoints."""
    router = APIRouter()
    _state = ctx.get_state
    require_bearer_auth = ctx.require_bearer_auth
    resolved_root = ctx.resolved_root
    gh_cli_available = ctx.gh_cli_available

    @router.get(
        "/connectors",
        response_model=ConnectorsListResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_connectors() -> ConnectorsListResponse:
        st = _state()
        items = st.connector_registry.list_connectors()
        cmds = st.connector_registry.list_commands()
        mcp_count = sum(1 for item in items if item.kind == "mcp")
        builtin_count = sum(1 for item in items if item.kind == "builtin")
        return ConnectorsListResponse(
            connectors=[ConnectorDescriptorResponse(**asdict(item)) for item in items],
            commands=[SlashCommandResponse(**asdict(cmd)) for cmd in cmds],
            total=len(items),
            mcp_count=mcp_count,
            builtin_count=builtin_count,
        )

    @router.get(
        "/mcps/custom",
        response_model=CustomMcpListResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_custom_mcps() -> CustomMcpListResponse:
        st = _state()
        try:
            records = st.custom_mcp_registry.list_servers()
        except CustomMcpValidationError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return CustomMcpListResponse(
            servers=[_to_custom_mcp_response(rec, st.mcp_hub) for rec in records],
            builtin_external=_build_builtin_external_statuses(st.config, resolved_root, st.mcp_hub),
        )

    @router.post(
        "/mcps/custom",
        response_model=CustomMcpServerResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def create_custom_mcp(req: CreateCustomMcpRequest) -> CustomMcpServerResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            rec = st.custom_mcp_registry.create_server(
                server_id=req.id,
                label=req.label,
                description=req.description,
                command=req.command,
                args=req.args,
                cwd=req.cwd,
                env=req.env,
                default_tier=req.default_tier,
                untrusted_output=req.untrusted_output,
                enabled=req.enabled,
            )
        except CustomMcpAlreadyExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except CustomMcpValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        await _sync_custom_mcp_live(st, rec)
        resp = _to_custom_mcp_response(rec, st.mcp_hub)
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        _record_custom_mcp_audit(
            st,
            tool_name="custom_mcp.create",
            rec=rec,
            resp=resp,
            elapsed_ms=elapsed_ms,
        )
        return resp

    @router.put(
        "/mcps/custom/{server_id}",
        response_model=CustomMcpServerResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def update_custom_mcp(
        server_id: str,
        req: UpdateCustomMcpRequest,
    ) -> CustomMcpServerResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            rec = st.custom_mcp_registry.update_server(
                server_id,
                label=req.label,
                description=req.description,
                command=req.command,
                args=req.args,
                cwd=req.cwd,
                clear_cwd=req.clear_cwd,
                env=req.env,
                replace_env=req.replace_env,
                clear_env_keys=req.clear_env_keys,
                default_tier=req.default_tier,
                untrusted_output=req.untrusted_output,
                enabled=req.enabled,
            )
        except CustomMcpNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except CustomMcpValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        await _sync_custom_mcp_live(st, rec)
        resp = _to_custom_mcp_response(rec, st.mcp_hub)
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        _record_custom_mcp_audit(
            st,
            tool_name="custom_mcp.update",
            rec=rec,
            resp=resp,
            elapsed_ms=elapsed_ms,
        )
        return resp

    @router.post(
        "/mcps/custom/{server_id}/reload",
        response_model=CustomMcpServerResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def reload_custom_mcp(server_id: str) -> CustomMcpServerResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            rec = st.custom_mcp_registry.get_server(server_id)
        except CustomMcpValidationError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        if rec is None:
            raise HTTPException(
                status_code=404, detail=f"Custom MCP server not found: {server_id!r}"
            )

        await _sync_custom_mcp_live(st, rec)
        resp = _to_custom_mcp_response(rec, st.mcp_hub)
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        _record_custom_mcp_audit(
            st,
            tool_name="custom_mcp.reload",
            rec=rec,
            resp=resp,
            elapsed_ms=elapsed_ms,
        )
        return resp

    @router.delete(
        "/mcps/custom/{server_id}",
        response_model=DeleteCustomMcpResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_custom_mcp(server_id: str) -> DeleteCustomMcpResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            existing = st.custom_mcp_registry.get_server(server_id)
        except CustomMcpValidationError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        if existing is None:
            raise HTTPException(
                status_code=404, detail=f"Custom MCP server not found: {server_id!r}"
            )

        disconnect_fn = getattr(st.mcp_hub, "disconnect_server", None)
        if callable(disconnect_fn):
            try:
                await disconnect_fn(server_id, clear_status=True)
            except TypeError:
                await disconnect_fn(server_id)
        st.policy.unregister_custom_server_tools(server_id)
        st.custom_mcp_registry.delete_server(server_id)
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="custom_mcp.delete",
            arguments={"id": server_id},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps({"deleted": True, "id": server_id}),
            duration_ms=elapsed_ms,
            event_scope="system_ops",
            action_type="system",
        )
        return DeleteCustomMcpResponse(deleted=True, id=server_id)

    def _build_google_status_response(st: AppState) -> GoogleMcpStatusResponse:
        configured, hint = st.google_oauth.get_client_secret_status()
        connected_map = st.mcp_hub.list_connected_servers()
        accounts = _load_google_accounts_safe(st.google_oauth.credentials_dir, resolved_root)
        return GoogleMcpStatusResponse(
            client_secret_configured=configured,
            client_id_hint=hint,
            connected="google" in connected_map,
            tool_count=int(connected_map.get("google", 0)),
            accounts=[_to_google_account_response(acct) for acct in accounts],
        )

    @router.get(
        "/mcps/google",
        response_model=GoogleMcpStatusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_google_mcp_status() -> GoogleMcpStatusResponse:
        return _build_google_status_response(_state())

    @router.post(
        "/mcps/google/client-secret",
        response_model=GoogleMcpStatusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def upload_google_client_secret(request: Request) -> GoogleMcpStatusResponse:
        st = _state()
        t0 = time.monotonic()
        content_type = (request.headers.get("content-type") or "").lower()
        payload_data: Any

        if "multipart/form-data" in content_type:
            form = await request.form()
            uploaded = form.get("file")
            if uploaded is None or not hasattr(uploaded, "read"):
                raise HTTPException(
                    status_code=422,
                    detail="Multipart upload must include a 'file' field.",
                )
            raw_bytes = await uploaded.read()
            payload_data = raw_bytes
        else:
            raw_bytes = await request.body()
            if len(raw_bytes) > 128 * 1024:
                raise HTTPException(
                    status_code=422,
                    detail="Client secret payload exceeds 128 KiB.",
                )
            try:
                parsed_body = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail="Invalid JSON payload.") from exc
            if isinstance(parsed_body, dict) and "client_secret_json" in parsed_body:
                payload_data = parsed_body["client_secret_json"]
            elif isinstance(parsed_body, dict) and "raw_json" in parsed_body:
                payload_data = parsed_body["raw_json"]
            else:
                payload_data = parsed_body

        try:
            _, client_id_hint = st.google_oauth.save_client_secret(payload_data)
        except GoogleOAuthValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="google.client_secret_updated",
            arguments={"client_id_hint": client_id_hint},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps(
                {"client_secret_configured": True, "client_id_hint": client_id_hint}
            ),
            duration_ms=elapsed_ms,
            event_scope="system_ops",
            action_type="system",
        )
        return _build_google_status_response(st)

    @router.delete(
        "/mcps/google/client-secret",
        response_model=DeleteGoogleClientSecretResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_google_client_secret() -> DeleteGoogleClientSecretResponse:
        st = _state()
        t0 = time.monotonic()
        deleted = st.google_oauth.delete_client_secret()
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="google.client_secret_deleted",
            arguments={"deleted": deleted},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps({"deleted": deleted}),
            duration_ms=elapsed_ms,
            event_scope="system_ops",
            action_type="system",
        )
        return DeleteGoogleClientSecretResponse(
            deleted=deleted,
            client_secret_configured=False,
            client_id_hint=None,
        )

    @router.post(
        "/mcps/google/oauth/start",
        response_model=StartGoogleOAuthResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def start_google_oauth(req: StartGoogleOAuthRequest) -> StartGoogleOAuthResponse:
        st = _state()
        try:
            started = await st.google_oauth.start_oauth_session(
                account_id=req.account_id or req.id,
                name=req.name,
                services=req.services,
            )
        except GoogleOAuthConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except GoogleOAuthValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return StartGoogleOAuthResponse(**started)

    @router.get(
        "/mcps/google/oauth/status/{session_id}",
        response_model=GoogleOAuthStatusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_google_oauth_status(session_id: str) -> GoogleOAuthStatusResponse:
        st = _state()
        try:
            snap = await st.google_oauth.get_session_status(session_id)
        except GoogleOAuthNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        acct_data = snap.get("account")
        return GoogleOAuthStatusResponse(
            session_id=snap["session_id"],
            status=snap["status"],
            account_id=snap.get("account_id"),
            account=GoogleAccountResponse(**acct_data) if isinstance(acct_data, dict) else None,
            error=snap.get("error"),
            expires_at=snap["expires_at"],
        )

    @router.patch(
        "/mcps/google/accounts/{account_id}",
        response_model=GoogleAccountResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def update_google_account(
        account_id: str,
        req: UpdateGoogleAccountRequest,
    ) -> GoogleAccountResponse:
        st = _state()
        t0 = time.monotonic()
        if str(resolved_root) not in sys.path:
            sys.path.insert(0, str(resolved_root))
        from mcp_servers.google_workspace.accounts import (
            GoogleAccountNotFoundError,
            GoogleAccountValidationError,
            update_account,
        )

        try:
            updated = update_account(
                st.google_oauth.credentials_dir,
                account_id,
                name=req.name,
                is_default=req.is_default,
                enabled=req.enabled,
                allow_writes=req.allow_writes,
                services=req.services,
            )
        except GoogleAccountNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except GoogleAccountValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        if st.sync_google_mcp is not None:
            await st.sync_google_mcp()

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        safe_changes = {k: v for k, v in req.model_dump(exclude_none=True).items()}
        st.db.record_audit_event(
            session_id=None,
            tool_name="google.account_updated",
            arguments={"account_id": updated.id, **safe_changes},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps(
                {
                    "id": updated.id,
                    "enabled": updated.enabled,
                    "is_default": updated.is_default,
                    "allow_writes": updated.allow_writes,
                    "services": updated.services,
                    "needs_reauth": updated.needs_reauth,
                }
            ),
            duration_ms=elapsed_ms,
            event_scope="system_ops",
            action_type="system",
        )
        return _to_google_account_response(updated)

    @router.post(
        "/mcps/google/accounts/{account_id}/test",
        response_model=TestGoogleAccountResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def test_google_account(account_id: str) -> TestGoogleAccountResponse:
        st = _state()
        try:
            ok, message, updated = await st.google_oauth.test_account_connection(account_id)
        except GoogleOAuthNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except GoogleOAuthValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return TestGoogleAccountResponse(
            ok=ok,
            message=message,
            account=_to_google_account_response(updated),
        )

    @router.delete(
        "/mcps/google/accounts/{account_id}",
        response_model=DeleteGoogleAccountResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_google_account(
        account_id: str,
        revoke: bool = Query(default=True),
    ) -> DeleteGoogleAccountResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            removed, revoked = await st.google_oauth.revoke_and_delete_account(
                account_id,
                revoke=revoke,
            )
        except GoogleOAuthNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except GoogleOAuthValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        connected = "google" in st.mcp_hub.list_connected_servers()
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="google.account_deleted",
            arguments={"account_id": removed.id, "revoke": revoke},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps(
                {
                    "deleted": True,
                    "account_id": removed.id,
                    "revoked": revoked,
                    "connected": connected,
                }
            ),
            duration_ms=elapsed_ms,
            event_scope="system_ops",
            action_type="system",
        )
        return DeleteGoogleAccountResponse(
            deleted=True,
            account_id=removed.id,
            revoked=revoked,
            connected=connected,
        )

    def _build_github_status_response(st: AppState) -> GitHubMcpStatusResponse:
        connected_map = st.mcp_hub.list_connected_servers()
        accounts = _load_github_accounts_safe(st.github_auth.credentials_dir, resolved_root)
        return GitHubMcpStatusResponse(
            connected="github" in connected_map,
            tool_count=int(connected_map.get("github", 0)),
            gh_cli_available=gh_cli_available(),
            accounts=[_to_github_account_response(acct) for acct in accounts],
        )

    @router.get(
        "/mcps/github",
        response_model=GitHubMcpStatusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_github_mcp_status() -> GitHubMcpStatusResponse:
        return _build_github_status_response(_state())

    @router.post(
        "/mcps/github/accounts",
        response_model=GitHubAccountResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def create_github_account(req: CreateGitHubAccountRequest) -> GitHubAccountResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            acct = await st.github_auth.connect_pat(
                account_id=req.id,
                name=req.name,
                token=req.token,
            )
        except GitHubAccountAlreadyExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except GitHubAuthValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except GitHubTokenVerificationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="github.account_created",
            arguments={
                "account_id": acct.id,
                "name": acct.name,
                "username": acct.username,
                "token_type": acct.token_type,
            },
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps(
                {
                    "id": acct.id,
                    "username": acct.username,
                    "is_default": acct.is_default,
                    "allow_writes": acct.allow_writes,
                    "token_type": acct.token_type,
                }
            ),
            duration_ms=elapsed_ms,
            event_scope="system_ops",
            action_type="system",
        )
        return _to_github_account_response(acct)

    @router.post(
        "/mcps/github/accounts/import-gh",
        response_model=GitHubAccountResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def import_github_account_from_gh(
        req: ImportGitHubGhAccountRequest,
    ) -> GitHubAccountResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            acct = await st.github_auth.import_from_gh_cli(
                account_id=req.id,
                name=req.name,
            )
        except GitHubAccountAlreadyExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except GitHubCliUnavailableError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except GitHubAuthValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except GitHubTokenVerificationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="github.account_imported_gh",
            arguments={
                "account_id": acct.id,
                "name": acct.name,
                "username": acct.username,
            },
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps(
                {
                    "id": acct.id,
                    "username": acct.username,
                    "is_default": acct.is_default,
                    "allow_writes": acct.allow_writes,
                    "token_type": acct.token_type,
                }
            ),
            duration_ms=elapsed_ms,
            event_scope="system_ops",
            action_type="system",
        )
        return _to_github_account_response(acct)

    @router.patch(
        "/mcps/github/accounts/{account_id}",
        response_model=GitHubAccountResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def update_github_account(
        account_id: str,
        req: UpdateGitHubAccountRequest,
    ) -> GitHubAccountResponse:
        st = _state()
        t0 = time.monotonic()
        if str(resolved_root) not in sys.path:
            sys.path.insert(0, str(resolved_root))
        from mcp_servers.github_mcp.accounts import (
            GitHubAccountNotFoundError,
            GitHubAccountValidationError,
            update_account,
        )

        try:
            updated = update_account(
                st.github_auth.credentials_dir,
                account_id,
                name=req.name,
                is_default=req.is_default,
                enabled=req.enabled,
                allow_writes=req.allow_writes,
            )
        except GitHubAccountNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except GitHubAccountValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        if st.sync_github_mcp is not None:
            await st.sync_github_mcp()

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        safe_changes = {k: v for k, v in req.model_dump(exclude_none=True).items()}
        st.db.record_audit_event(
            session_id=None,
            tool_name="github.account_updated",
            arguments={"account_id": updated.id, **safe_changes},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps(
                {
                    "id": updated.id,
                    "enabled": updated.enabled,
                    "is_default": updated.is_default,
                    "allow_writes": updated.allow_writes,
                }
            ),
            duration_ms=elapsed_ms,
            event_scope="system_ops",
            action_type="system",
        )
        return _to_github_account_response(updated)

    @router.post(
        "/mcps/github/accounts/{account_id}/token",
        response_model=GitHubAccountResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def swap_github_account_token(
        account_id: str,
        req: SwapGitHubTokenRequest,
    ) -> GitHubAccountResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            updated = await st.github_auth.swap_token(
                account_id,
                token=req.token,
                from_gh=req.from_gh,
            )
        except GitHubAuthNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except GitHubCliUnavailableError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except GitHubAuthValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except GitHubTokenVerificationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="github.account_token_swapped",
            arguments={"account_id": updated.id, "from_gh": req.from_gh},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps(
                {
                    "id": updated.id,
                    "username": updated.username,
                    "token_type": updated.token_type,
                    "health": updated.health,
                }
            ),
            duration_ms=elapsed_ms,
            event_scope="system_ops",
            action_type="system",
        )
        return _to_github_account_response(updated)

    @router.post(
        "/mcps/github/accounts/{account_id}/test",
        response_model=TestGitHubAccountResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def test_github_account(account_id: str) -> TestGitHubAccountResponse:
        st = _state()
        try:
            ok, message, updated = await st.github_auth.test_account(account_id)
        except GitHubAuthNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except GitHubAuthValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return TestGitHubAccountResponse(
            ok=ok,
            message=message,
            account=_to_github_account_response(updated),
        )

    @router.delete(
        "/mcps/github/accounts/{account_id}",
        response_model=DeleteGitHubAccountResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_github_account(account_id: str) -> DeleteGitHubAccountResponse:
        st = _state()
        t0 = time.monotonic()
        try:
            removed = await st.github_auth.delete_account(account_id)
        except GitHubAuthNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except GitHubAuthValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        connected = "github" in st.mcp_hub.list_connected_servers()
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        st.db.record_audit_event(
            session_id=None,
            tool_name="github.account_deleted",
            arguments={"account_id": removed.id},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps(
                {
                    "deleted": True,
                    "account_id": removed.id,
                    "connected": connected,
                }
            ),
            duration_ms=elapsed_ms,
            event_scope="system_ops",
            action_type="system",
        )
        return DeleteGitHubAccountResponse(
            deleted=True,
            account_id=removed.id,
            connected=connected,
        )

    @router.get(
        "/browser/status",
        response_model=BrowserStatusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_browser_status() -> BrowserStatusResponse:
        return BrowserStatusResponse(**_state().browser_service.get_status())

    @router.patch(
        "/browser/settings",
        response_model=BrowserStatusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def update_browser_settings(
        req: UpdateBrowserSettingsRequest,
    ) -> BrowserStatusResponse:
        st = _state()
        guardrails_patch = (
            req.action_guardrails.model_dump(exclude_none=True)
            if req.action_guardrails is not None
            else None
        )
        try:
            updated = st.browser_service.update_settings(
                headless=req.headless,
                profile_mode=req.profile_mode,
                idle_close_seconds=req.idle_close_seconds,
                step_checkpoint=req.step_checkpoint,
                max_identical_failures=req.max_identical_failures,
                action_guardrails=guardrails_patch,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return BrowserStatusResponse(**updated)

    @router.get(
        "/browser/policy",
        response_model=BrowserPolicyResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_browser_policy() -> BrowserPolicyResponse:
        return BrowserPolicyResponse(**_state().browser_service.get_policy())

    @router.post(
        "/browser/policy/allowlist",
        response_model=BrowserPolicyResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def add_browser_allowlist(req: BrowserDomainRequest) -> BrowserPolicyResponse:
        try:
            return BrowserPolicyResponse(**_state().browser_service.add_allowlist(req.domain))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.delete(
        "/browser/policy/allowlist/{domain}",
        response_model=BrowserPolicyResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_browser_allowlist(domain: str) -> BrowserPolicyResponse:
        try:
            return BrowserPolicyResponse(**_state().browser_service.remove_allowlist(domain))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post(
        "/browser/policy/blocklist",
        response_model=BrowserPolicyResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def add_browser_blocklist(req: BrowserDomainRequest) -> BrowserPolicyResponse:
        try:
            return BrowserPolicyResponse(**_state().browser_service.add_blocklist(req.domain))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.delete(
        "/browser/policy/blocklist/{domain}",
        response_model=BrowserPolicyResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_browser_blocklist(domain: str) -> BrowserPolicyResponse:
        try:
            return BrowserPolicyResponse(**_state().browser_service.remove_blocklist(domain))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.delete(
        "/browser/history",
        response_model=BrowserHistoryDeleteResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def clear_browser_history() -> BrowserHistoryDeleteResponse:
        count = _state().browser_service.clear_history()
        return BrowserHistoryDeleteResponse(ok=True, deleted_count=count)

    @router.delete(
        "/browser/history/{domain}",
        response_model=BrowserHistoryDeleteResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_browser_history_entry(domain: str) -> BrowserHistoryDeleteResponse:
        try:
            norm, deleted = _state().browser_service.delete_history_entry(domain)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return BrowserHistoryDeleteResponse(ok=True, deleted=deleted, domain=norm)

    @router.post(
        "/browser/close",
        response_model=BrowserCloseResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def close_browser_session() -> BrowserCloseResponse:
        st = _state()
        try:
            closed = await st.browser_service.close_browser()
        except BrowserServiceUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return BrowserCloseResponse(
            ok=True,
            closed=bool(closed),
            status=BrowserStatusResponse(**st.browser_service.get_status()),
        )

    @router.post(
        "/browser/doctor",
        response_model=BrowserDoctorResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def run_browser_doctor_endpoint(
        req: BrowserDoctorRequest | None = None,
    ) -> BrowserDoctorResponse:
        st = _state()
        run_live = True if req is None else bool(req.run_live_check)
        report = await st.browser_service.run_doctor(run_live_check=run_live)
        return BrowserDoctorResponse(
            ok=bool(report.get("ok")),
            binary_check=dict(report.get("binary_check") or {}),
            chrome_check=dict(report.get("chrome_check") or {}),
            live_snapshot_check=dict(report.get("live_snapshot_check") or {}),
            status=BrowserStatusResponse(**st.browser_service.get_status()),
        )

    @router.post(
        "/browser/runs/{run_id}/continue",
        response_model=BrowserRunActionResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def continue_browser_run(
        run_id: str,
        req: BrowserContinueRunRequest | None = None,
    ) -> BrowserRunActionResponse:
        st = _state()
        extra_steps = req.extra_steps if req is not None else None
        try:
            res = await st.browser_service.continue_run(run_id, extra_steps=extra_steps)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except LocalLLMUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return BrowserRunActionResponse(
            ok=res.status in {"completed", "checkpoint_reached", "takeover_requested"},
            run_id=res.run_id,
            status=res.status,
            steps_completed=res.steps_completed,
            step_limit=res.step_limit,
            current_url=res.current_url,
            summary=res.summary,
            error=res.error,
            repeated_failure=res.repeated_failure,
            run_allowed_domains=list(res.run_allowed_domains),
        )

    @router.post(
        "/browser/runs/{run_id}/takeover",
        response_model=BrowserRunActionResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def takeover_browser_run(run_id: str) -> BrowserRunActionResponse:
        st = _state()
        try:
            res = st.browser_service.takeover_run(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return BrowserRunActionResponse(
            ok=True,
            run_id=res.run_id,
            status=res.status,
            steps_completed=res.steps_completed,
            step_limit=res.step_limit,
            current_url=res.current_url,
            summary=res.summary,
            error=res.error,
            repeated_failure=res.repeated_failure,
            run_allowed_domains=list(res.run_allowed_domains),
        )

    return router
