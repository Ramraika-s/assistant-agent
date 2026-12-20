"""FastAPI application and WebSocket endpoints for assistant-agent daemon."""

from __future__ import annotations

import asyncio
import base64
import binascii
import csv
import io
import json
import os
import re
import sqlite3
import sys
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

import httpx
from fastapi import (
    Body,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from assistant_agent.agent import AgentOrchestrator
from assistant_agent.agent.orchestrator import (
    BROWSER_TOOL_SCHEMAS,
    CLOUD_TOOL_SCHEMAS,
    DATA_TOOL_SCHEMAS,
    MEMORY_TOOL_SCHEMAS,
    SKILL_TOOL_SCHEMAS,
    SUBAGENT_DELEGATE_TOOL_SCHEMA,
    VISION_INSPECT_TOOL_SCHEMA,
    TurnResult,
)
from assistant_agent.agent.prompts import PROMPT_SECTIONS, compose_system_prompt
from assistant_agent.agent.runs import ManagedRun, ResourcePoolBusyError, RunManager
from assistant_agent.browser import (
    BrowserPolicyStore,
    BrowserService,
    BrowserServiceUnavailableError,
)
from assistant_agent.cloud import (
    CloudModelNotFoundError,
    CloudModelRecord,
    CloudProviderAlreadyExistsError,
    CloudProviderNotFoundError,
    CloudProviderRecord,
    CloudProviderRegistry,
    CloudRouter,
    CloudValidationError,
)
from assistant_agent.cloud.discovery import CloudCatalogSyncService
from assistant_agent.cloud.registry import CloudApiKeyNotFoundError
from assistant_agent.coding import (
    CodingCommandHistoryStore,
    CodingDoctor,
    CodingPolicyStore,
    CodingStagingManager,
    OrchestratorPolicyStore,
)
from assistant_agent.config import DaemonConfig
from assistant_agent.connectors import ConnectorRegistry
from assistant_agent.data_vault import (
    DataFileRecord,
    DataVault,
    DataVaultNotFoundError,
    DataVaultValidationError,
)
from assistant_agent.llm import LocalLLMClient, LocalLLMUnavailableError
from assistant_agent.mcp import MCPHub, default_server_specs, find_repo_root, wire_to_canonical_name
from assistant_agent.mcp.custom_registry import (
    CustomMcpAlreadyExistsError,
    CustomMcpNotFoundError,
    CustomMcpRegistry,
    CustomMcpServerRecord,
    CustomMcpValidationError,
)
from assistant_agent.mcp.github_auth import (
    GitHubAccountAlreadyExistsError,
    GitHubAccountManager,
    GitHubAuthNotFoundError,
    GitHubAuthValidationError,
    GitHubCliUnavailableError,
    GitHubTokenVerificationError,
    gh_cli_available,
)
from assistant_agent.mcp.google_oauth import (
    GoogleOAuthConfigError,
    GoogleOAuthManager,
    GoogleOAuthNotFoundError,
    GoogleOAuthValidationError,
)
from assistant_agent.mcp.hub import (
    build_github_server_spec,
    build_google_server_spec,
    custom_server_record_to_spec,
    has_enabled_github_accounts,
    has_enabled_google_accounts,
    resolve_github_credentials_dir,
    resolve_google_credentials_dir,
)
from assistant_agent.memory import (
    MemoryManager,
    MemoryRecord,
    MemorySecretRejectedError,
    MemoryValidationError,
)
from assistant_agent.memory.dlp import redact_secrets, sync_credentials_dir_secrets
from assistant_agent.ops import AuditAlreadyRunningError, AuditJobState, OpsService
from assistant_agent.policy import PolicyDecision, PolicyEngine, PolicyTier
from assistant_agent.security import (
    MAX_SEND_PIN_ATTEMPTS,
    SEND_PIN_LOCKOUT_SECONDS,
    ExternalSendSecurityError,
    external_auth,
    hash_send_pin,
    is_polkit_available,
    validate_pin_format,
    verify_send_pin,
)
from assistant_agent.skills import (
    SkillAlreadyExistsError,
    SkillDetail,
    SkillNotFoundError,
    SkillRegistry,
    SkillSummary,
    SkillValidationError,
    validate_skill_slug,
)
from assistant_agent.storage import ApprovalRecord, ApprovalStatus, Database, MessageRecord
from assistant_agent.storage.db import (
    ActivityRecord,
    ExternalSendSecurityState,
    SessionAttachmentRecord,
    SessionRecord,
    SubagentBatchRecord,
    SubagentRunRecord,
    WorkspaceRepoRecord,
)
from assistant_agent.vision import (
    DEFAULT_VISION_PROMPT,
    MAX_IMAGE_BYTES,
    VisionInspector,
    verify_image_magic_bytes,
)
from assistant_agent.vision.inspector import SUPPORTED_IMAGE_MIME_TYPES
from assistant_agent.web_llm import (
    BrowserProfileManager,
    WebLlmDriver,
    WebLlmRegistry,
    WebLlmUnavailableError,
)
from assistant_agent.workspace import (
    PrivateRepoAuthRequiredError,
    WorkspaceAssetsService,
    WorkspaceNotFoundError,
    WorkspaceOperationError,
    WorkspaceValidationError,
)

from .auth import (
    SECURITY_HEADERS,
    allowed_origins,
    extract_bearer_token,
    inject_token_meta,
    is_allowed_host,
    is_allowed_origin,
    load_or_create_token,
    verify_token,
)
from .event_bus import GLOBAL_EVENT_TYPES, EventBus
from .schemas import (
    ActiveRunResponse,
    ActivityItemResponse,
    ActivityListResponse,
    ActivitySessionOption,
    ApprovalResponse,
    AuditEventResponse,
    AuditJobResponse,
    BackupListResponse,
    BrowserCloseResponse,
    BrowserContinueRunRequest,
    BrowserDoctorRequest,
    BrowserDoctorResponse,
    BrowserDomainRequest,
    BrowserHistoryDeleteResponse,
    BrowserPolicyResponse,
    BrowserProfileItemResponse,
    BrowserProfilesListResponse,
    BrowserRunActionResponse,
    BrowserStatusResponse,
    BuiltinExternalMcpStatusResponse,
    ChatRequest,
    ChatResponse,
    CleanupApplyRequest,
    CleanupResponse,
    ClearBrowserProfileCacheResponse,
    CloneWorkspaceRepoRequest,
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
    CodingCacheClearResponse,
    CodingChangesListResponse,
    CodingCommandHistoryItemResponse,
    CodingHistoryDeleteResponse,
    CodingHistoryListResponse,
    CodingPolicyResponse,
    CodingRevertRequest,
    CodingStagedChangeResponse,
    CompactionRecordResponse,
    CompactSessionRequest,
    CompactSessionResponse,
    ConnectorDescriptorResponse,
    ConnectorsListResponse,
    ContextUsageResponse,
    CreateBackupRequest,
    CreateBackupResponse,
    CreateCloudApiKeyRequest,
    CreateCloudModelRequest,
    CreateCloudProviderRequest,
    CreateCustomMcpRequest,
    CreateGitHubAccountRequest,
    CreateMemoryRequest,
    CreateSessionRequest,
    CreateSkillRequest,
    CustomMcpListResponse,
    CustomMcpServerResponse,
    DataDeleteResponse,
    DataFileItemResponse,
    DataFilesListResponse,
    DataReindexResponse,
    DataSearchHitResponse,
    DataSearchResponse,
    DeleteActivityBulkResponse,
    DeleteActivityEntryResponse,
    DeleteBackupResponse,
    DeleteCloudApiKeyResponse,
    DeleteCloudModelResponse,
    DeleteCloudProviderResponse,
    DeleteCustomMcpResponse,
    DeleteGitHubAccountResponse,
    DeleteGoogleAccountResponse,
    DeleteGoogleClientSecretResponse,
    DeleteMemoryResponse,
    DeleteSessionResponse,
    DeleteSkillResponse,
    DeleteWorkspaceAttachmentResponse,
    DeleteWorkspaceRepoResponse,
    DetachSessionRepoResponse,
    EditImpactResponse,
    EditMessageRequest,
    ExternalSendSecurityResponse,
    GitHubAccountResponse,
    GitHubMcpStatusResponse,
    GoogleAccountResponse,
    GoogleMcpStatusResponse,
    GoogleOAuthStatusResponse,
    HealthResponse,
    ImportGitHubGhAccountRequest,
    MemoryItemResponse,
    MemoryListResponse,
    MessageResponse,
    ModelProfileSummary,
    ModelsDevCacheSummaryResponse,
    OpsDoctorResponse,
    OpsStatusResponse,
    OrchestratorSettingsResponse,
    PolkitResetSendPinRequest,
    PromptSectionResponse,
    PromptSettingsResponse,
    PruneDeprecatedModelsResponse,
    RegenerateMessageRequest,
    RenameSessionRequest,
    ResetBrowserProfileDataResponse,
    ResetCloudApiKeyResponse,
    ResetCloudModelResponse,
    ResetPromptSettingsRequest,
    ResolveApprovalRequest,
    ResolveApprovalResponse,
    ServiceLogsResponse,
    SessionContextResponse,
    SessionDetailResponse,
    SessionResponse,
    SessionRunResponse,
    SessionSkillsResponse,
    SessionSubagentsResponse,
    SessionWorkspaceResponse,
    SetSendPinRequest,
    SkillDetailResponse,
    SkillListResponse,
    SkillSummaryResponse,
    SlashCommandResponse,
    SqliteCheckpointResponse,
    StartGoogleOAuthRequest,
    StartGoogleOAuthResponse,
    StopRunResponse,
    SubagentBatchResponse,
    SubagentRunResponse,
    SummarizeSessionResponse,
    SwapGitHubTokenRequest,
    SystemToolItem,
    SystemToolServerGroup,
    SystemToolsResponse,
    TestCloudModelResponse,
    TestGitHubAccountResponse,
    TestGoogleAccountResponse,
    ToggleExternalSendRequest,
    ToggleSkillRequest,
    ToolEventResponse,
    ToolTraceItem,
    UpdateBrowserSettingsRequest,
    UpdateCloudApiKeyRequest,
    UpdateCloudBudgetRequest,
    UpdateCloudModelRequest,
    UpdateCloudProviderRequest,
    UpdateCloudSyncSettingsRequest,
    UpdateCodingPolicyRequest,
    UpdateCustomMcpRequest,
    UpdateGitHubAccountRequest,
    UpdateGoogleAccountRequest,
    UpdateMemoryRequest,
    UpdateOrchestratorSettingsRequest,
    UpdatePromptSettingsRequest,
    UpdateProtectedCodingPolicyRequest,
    UpdateSessionSkillsRequest,
    UpdateSkillRequest,
    UpdateUserProfileRequest,
    UpdateWebLlmSettingsRequest,
    UploadImageRequest,
    UploadImageResponse,
    UserProfileResponse,
    VerifyBackupResponse,
    VisionInspectRequest,
    VisionInspectResponse,
    WebLlmFocusResponse,
    WebLlmOpenSignInRequest,
    WebLlmProviderStatusResponse,
    WebLlmResumeProviderResponse,
    WebLlmSignInResponse,
    WebLlmStatusResponse,
    WebLlmTestRequest,
    WebLlmTestResponse,
    WorkspaceAttachmentResponse,
    WorkspaceAttachmentsListResponse,
    WorkspaceRepoResponse,
    WorkspaceReposListResponse,
)
from .uds_auth import is_trusted_uds_scope, resolve_ipc_socket_path


class WebLlmCloseBrowserResponse(BaseModel):
    ok: bool = True
    closed: bool
    status: WebLlmStatusResponse


@dataclass(slots=True)
class AppState:
    config: DaemonConfig
    db: Database
    policy: PolicyEngine
    llm_client: LocalLLMClient
    mcp_hub: MCPHub
    vision_inspector: VisionInspector
    memory_manager: MemoryManager
    skill_registry: SkillRegistry
    data_vault: DataVault
    workspace_assets: WorkspaceAssetsService
    connector_registry: ConnectorRegistry
    custom_mcp_registry: CustomMcpRegistry
    google_oauth: GoogleOAuthManager
    github_auth: GitHubAccountManager
    cloud_registry: CloudProviderRegistry
    cloud_router: CloudRouter
    cloud_discovery: CloudCatalogSyncService
    web_llm_registry: WebLlmRegistry
    web_llm_driver: WebLlmDriver
    browser_profile_manager: BrowserProfileManager
    browser_service: BrowserService
    coding_policy_store: CodingPolicyStore
    coding_staging: CodingStagingManager
    coding_history_store: CodingCommandHistoryStore
    orchestrator_policy_store: OrchestratorPolicyStore
    orchestrator: AgentOrchestrator
    run_manager: RunManager
    event_bus: EventBus
    ops_service: OpsService
    api_token: str
    sync_google_mcp: Callable[[], Awaitable[None]] | None = None
    sync_github_mcp: Callable[[], Awaitable[None]] | None = None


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


def _normalize_client_source(raw: Any) -> Literal["web", "ide", "telegram"]:
    if raw in {"ide", "zed"}:
        return "ide"
    if raw == "telegram":
        return "telegram"
    return "web"


_SPA_ASSET_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".js",
        ".mjs",
        ".css",
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".gif",
        ".svg",
        ".ico",
        ".map",
        ".json",
        ".woff",
        ".woff2",
        ".ttf",
        ".eot",
        ".wasm",
        ".xml",
        ".txt",
    }
)
_SPA_COLLIDING_API_PATHS: frozenset[str] = frozenset({"/activity", "/settings/prompts"})
_NON_SPA_PREFIXES: tuple[str, ...] = ("assets", "api", "ws")


def _is_web_llm_model_id(model_id: str) -> bool:
    return model_id == "web_llm" or model_id.startswith("web_llm:")


def _is_model_id_available(st: AppState, model_id: str | None) -> bool:
    """Return True if a canonical local, cloud:*, or web_llm(:site) model ID is usable now."""
    if not isinstance(model_id, str):
        return False
    cleaned = model_id.strip()
    if not cleaned:
        return False
    if cleaned.startswith("cloud:"):
        try:
            cloud_model = st.cloud_registry.get_model(cleaned)
            provider = st.cloud_registry.get_provider(cloud_model.provider_id)
        except KeyError:
            return False
        return bool(provider.enabled and cloud_model.enabled and cloud_model.allow_in_chat)
    if _is_web_llm_model_id(cleaned):
        cfg = st.web_llm_registry.get_config()
        if not cfg.enabled:
            return False
        if cleaned == "web_llm":
            return any(prov.enabled for prov in cfg.providers.values())
        site = cleaned.split(":", 1)[1].strip().lower()
        prov = cfg.providers.get(site)  # type: ignore[arg-type]
        return bool(prov is not None and prov.enabled)
    return cleaned in st.config.model_profiles


def _validate_last_model_id(st: AppState, model_id: str) -> bool:
    """Validate an explicit last_model_id. Returns True if it is a web_llm target."""
    cleaned = model_id.strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="last_model_id must not be empty")
    if _is_web_llm_model_id(cleaned):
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


def _is_spa_navigation_request(request: Request) -> bool:
    """True for browser HTML navigations targeting paths that also serve JSON APIs."""
    if request.method != "GET":
        return False
    if request.headers.get("authorization"):
        return False
    if request.query_params:
        return False
    accept = (request.headers.get("accept") or "").lower()
    return "text/html" in accept


def _is_non_spa_path(full_path: str) -> bool:
    """Return True when a GET path targets assets, explicit API/WS prefixes, or asset files."""
    normalized = full_path.lstrip("/")
    if not normalized:
        return False
    first_segment = normalized.split("/", 1)[0].lower()
    if first_segment in _NON_SPA_PREFIXES:
        return True
    last_segment = normalized.rsplit("/", 1)[-1]
    dot_idx = last_segment.rfind(".")
    if dot_idx > 0:
        ext = last_segment[dot_idx:].lower()
        if ext in _SPA_ASSET_EXTENSIONS:
            return True
    return False


def _to_session_response(rec: SessionRecord, st: AppState | None = None) -> SessionResponse:
    raw_mode = getattr(rec, "mode", "solo")
    mode: Literal["solo", "orchestrator"] = "orchestrator" if raw_mode == "orchestrator" else "solo"
    raw_coding_mode = getattr(rec, "coding_mode", None)
    coding_mode = raw_coding_mode if raw_coding_mode in {"plan", "ask", "code"} else None
    client_source = _normalize_client_source(getattr(rec, "client_source", "web"))
    last_model_id = getattr(rec, "last_model_id", None)
    last_model_available = _is_model_id_available(st, last_model_id) if st is not None else False
    return SessionResponse(
        id=rec.id,
        title=rec.title,
        model_profile=rec.model_profile,
        last_model_id=last_model_id,
        last_model_available=last_model_available,
        mode=mode,
        coding_mode=coding_mode,  # type: ignore[arg-type]
        client_source=client_source,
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


def _maybe_update_active_workspace(st: AppState, cwd: str | None) -> None:
    """Update coding_policy_store.active_workspace only when cwd is allowed and non-protected."""
    if not cwd or not cwd.strip():
        return
    candidate = Path(cwd.strip()).expanduser().resolve(strict=False)
    if not candidate.is_dir():
        return
    cfg_policy = st.coding_policy_store.get()
    allowed_roots = [
        Path(p).expanduser().resolve(strict=False) for p in cfg_policy.allowed_directories
    ]
    protected_roots = [
        Path(p).expanduser().resolve(strict=False) for p in cfg_policy.protected_directories
    ]

    def _within(target: Path, parent: Path) -> bool:
        try:
            target.relative_to(parent)
            return True
        except ValueError:
            return False

    if not any(_within(candidate, root) for root in allowed_roots):
        return
    if any(_within(candidate, root) for root in protected_roots):
        return
    if cfg_policy.active_workspace != str(candidate):
        st.coding_policy_store.update(active_workspace=str(candidate))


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


def _to_skill_summary(summary: SkillSummary) -> SkillSummaryResponse:
    return SkillSummaryResponse(
        slug=summary.slug,
        name=summary.name,
        description=summary.description,
        tags=list(summary.tags),
        enabled=summary.enabled,
        path=summary.path,
        references=list(summary.references),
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
    registry: SkillRegistry, *, force_reload: bool = False
) -> SkillListResponse:
    summaries = registry.reload() if force_reload else registry.list_skills(include_disabled=True)
    enabled_count = sum(1 for s in summaries if s.enabled and s.parse_error is None)
    return SkillListResponse(
        skills=[_to_skill_summary(s) for s in summaries],
        skills_dir=registry.display_skills_dir(),
        revision=registry.revision,
        total=len(summaries),
        enabled_count=enabled_count,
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
        created_at=msg.created_at,
    )


def _turn_result_to_chat_response(turn: TurnResult) -> ChatResponse:
    return ChatResponse(
        session_id=turn.session_id,
        status=turn.status,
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
        resource_pool=run.resource_pool,
        status=run.status,
        started_at=run.started_at,
        finished_at=run.finished_at,
        partial_content=run.partial_content,
        partial_reasoning=run.partial_reasoning,
        tool_trace=[ToolTraceItem(**entry) for entry in run.tool_trace],
        subagent_batches=list(run.subagent_batches),
        events=list(run.events),
    )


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


def _build_prompt_settings_response(db: Database) -> PromptSettingsResponse:
    sections_map = db.get_prompt_sections()
    user_profile = db.get_user_profile()
    display_name = str(user_profile.get("display_name") or "")
    items = [
        PromptSectionResponse(
            key=spec.key,
            title=spec.title,
            description=spec.description,
            content=sections_map.get(spec.key, spec.default_content),
            default_content=spec.default_content,
            warn_on_edit=spec.warn_on_edit,
            is_customized=(
                sections_map.get(spec.key, spec.default_content) != spec.default_content
            ),
        )
        for spec in PROMPT_SECTIONS
    ]
    return PromptSettingsResponse(
        sections=items,
        composed_preview=compose_system_prompt(sections_map, user_display_name=display_name),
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


def create_app(
    *,
    config: DaemonConfig | None = None,
    repo_root: Path | None = None,
    static_dir: Path | None = None,
    llm_client: LocalLLMClient | None = None,
    mcp_hub: MCPHub | None = None,
    policy: PolicyEngine | None = None,
    vision_inspector: VisionInspector | None = None,
    skill_registry: SkillRegistry | None = None,
    ops_service: OpsService | None = None,
    workspace_assets: WorkspaceAssetsService | None = None,
    connector_registry: ConnectorRegistry | None = None,
    custom_mcp_registry: CustomMcpRegistry | None = None,
    google_oauth_manager: GoogleOAuthManager | None = None,
    github_auth_manager: GitHubAccountManager | None = None,
    cloud_registry: CloudProviderRegistry | None = None,
    cloud_transport: httpx.AsyncBaseTransport | None = None,
    web_llm_registry: WebLlmRegistry | None = None,
    web_llm_driver: WebLlmDriver | None = None,
    browser_profile_manager: BrowserProfileManager | None = None,
    browser_service: BrowserService | None = None,
    enable_cloud_auto_sync: bool = True,
    api_token: str | None = None,
) -> FastAPI:
    """Create the FastAPI daemon app with injected or default local components."""
    cfg = config if config is not None else DaemonConfig()
    resolved_root = (repo_root if repo_root is not None else find_repo_root()).resolve(strict=False)
    if api_token is not None:
        resolved_token = api_token.strip()
        if not resolved_token:
            raise ValueError("api_token must be non-empty")
    else:
        token_file = (
            cfg.token_path if cfg.token_path.is_absolute() else (resolved_root / cfg.token_path)
        )
        resolved_token = load_or_create_token(token_file)
    owns_llm = llm_client is None
    owns_hub = mcp_hub is None
    resolved_llm = llm_client if llm_client is not None else LocalLLMClient(cfg.llm_base_url)
    resolved_custom_registry = (
        custom_mcp_registry
        if custom_mcp_registry is not None
        else CustomMcpRegistry(cfg.custom_mcps_path, repo_root=resolved_root)
    )
    resolved_hub = (
        mcp_hub
        if mcp_hub is not None
        else MCPHub(
            default_server_specs(
                repo_root=resolved_root,
                google_credentials_dir=cfg.google_credentials_dir,
                google_mcp_enabled=cfg.google_mcp_enabled,
                github_credentials_dir=cfg.github_credentials_dir,
                github_mcp_enabled=cfg.github_mcp_enabled,
            ),
            custom_registry=resolved_custom_registry,
        )
    )
    resolved_policy = policy if policy is not None else PolicyEngine(repo_root=resolved_root)
    resolved_vision = (
        vision_inspector
        if vision_inspector is not None
        else VisionInspector(
            llm_client=resolved_llm,
            config=cfg,
            repo_root=resolved_policy._repo_root,
            home_dir=resolved_policy._home_dir,
        )
    )

    resolved_db_path = (
        cfg.db_path if cfg.db_path.is_absolute() else (resolved_root / cfg.db_path)
    ).resolve(strict=False)
    resolved_token_file = (
        cfg.token_path if cfg.token_path.is_absolute() else (resolved_root / cfg.token_path)
    ).resolve(strict=False)
    google_creds_dir = resolve_google_credentials_dir(resolved_root, cfg.google_credentials_dir)
    github_creds_dir = resolve_github_credentials_dir(resolved_root, cfg.github_credentials_dir)
    resolved_skills = (
        skill_registry
        if skill_registry is not None
        else SkillRegistry(cfg.skills_dir, repo_root=resolved_root)
    )
    resolved_ops = (
        ops_service
        if ops_service is not None
        else OpsService(
            repo_root=resolved_root,
            runtime_dir=resolved_db_path.parent,
            db_path=resolved_db_path,
            token_path=resolved_token_file,
            api_token=resolved_token,
        )
    )
    event_bus = EventBus()

    async def _broadcast_global_event(
        event_type: str,
        payload: dict[str, Any],
        *,
        exclude: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        if getattr(exclude, "_publishes_to_event_bus", False):
            return
        raw_sid = payload.get("session_id")
        target_sid = raw_sid if isinstance(raw_sid, str) and raw_sid else None
        event_bus.publish(
            event_type,
            payload,
            session_id=target_sid,
            scope="both" if target_sid and event_type in GLOBAL_EVENT_TYPES else "global",
        )

    async def _emit_session_updated(session_id: str) -> None:
        st = getattr(app.state, "daemon", None)
        if st is None:
            return
        rec = st.db.get_session(session_id)
        if rec is None:
            return
        resp = _to_session_response(rec, st)
        event_bus.publish(
            "session_updated",
            {"session": resp.model_dump(mode="json")},
            session_id=session_id,
            scope="global",
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(cfg.db_path)
        if not getattr(resolved_policy, "_has_custom_external_send_provider", False):

            def _policy_external_send_state() -> tuple[bool, bool]:
                sec = db.get_external_send_security()
                return sec.external_send_enabled, sec.pin_configured

            resolved_policy.set_external_send_state_provider(_policy_external_send_state)
        await resolved_hub.start()
        with suppress(CustomMcpValidationError):
            for rec in resolved_custom_registry.list_servers():
                if not rec.enabled:
                    continue
                status_fn = getattr(resolved_hub, "get_server_runtime_status", None)
                rt = status_fn(rec.id) if callable(status_fn) else None
                if rt is not None and rt.connected and rt.tools:
                    resolved_policy.register_custom_server_tools(rec.id, rt.tools, rec.default_tier)
        token_file = resolved_token_file
        memory_manager = MemoryManager(
            db=db,
            llm_client=resolved_llm,
            token_path=token_file,
            api_token=resolved_token,
            config=cfg,
        )
        data_vault = DataVault(
            db=db,
            llm_client=resolved_llm,
            data_dir=cfg.data_dir,
            repo_root=resolved_root,
        )
        resolved_workspace_assets = (
            workspace_assets
            if workspace_assets is not None
            else WorkspaceAssetsService(
                db=db,
                runtime_dir=resolved_db_path.parent,
                repo_root=resolved_root,
            )
        )
        resolved_browser_service = (
            browser_service
            if browser_service is not None
            else BrowserService(
                policy_store=BrowserPolicyStore(
                    (resolved_db_path.parent / "browser_policy.json").resolve(strict=False)
                ),
                db=db,
                llm_client=resolved_llm,
                vision_inspector=resolved_vision,
                repo_root=resolved_root,
                runtime_dir=resolved_db_path.parent,
                default_profile=cfg.get_profile(cfg.default_profile),
            )
        )
        if resolved_browser_service.db is None:
            resolved_browser_service.db = db
        if (
            resolved_browser_service._client is not None
            and resolved_browser_service._client.db is None
        ):
            resolved_browser_service._client.db = db
        resolved_connectors = (
            connector_registry
            if connector_registry is not None
            else ConnectorRegistry(
                db=db,
                policy=resolved_policy,
                mcp_hub=resolved_hub,
                vision_inspector=resolved_vision,
                browser_service=resolved_browser_service,
                data_dir=cfg.data_dir,
                runtime_dir=resolved_db_path.parent,
                repo_root=resolved_root,
                extra_secrets_provider=memory_manager._extra_secrets,
            )
        )
        sync_credentials_dir_secrets(google_creds_dir, token_path=resolved_token_file)
        if github_creds_dir != google_creds_dir:
            sync_credentials_dir_secrets(github_creds_dir)
        resolved_cloud_vault_path = (
            resolved_db_path.parent / "credentials" / "cloud_providers.json"
        ).resolve(strict=False)
        resolved_cloud_registry = (
            cloud_registry
            if cloud_registry is not None
            else CloudProviderRegistry(resolved_cloud_vault_path)
        )
        resolved_cloud_registry.sync_dlp_secrets()
        resolved_web_llm_vault_path = (
            resolved_db_path.parent / "credentials" / "web_llm.json"
        ).resolve(strict=False)
        resolved_web_llm_registry = (
            web_llm_registry
            if web_llm_registry is not None
            else WebLlmRegistry(resolved_web_llm_vault_path)
        )
        resolved_web_llm_driver = (
            web_llm_driver
            if web_llm_driver is not None
            else WebLlmDriver(
                runtime_dir=resolved_db_path.parent,
                registry=resolved_web_llm_registry,
                policy_store=resolved_browser_service.policy_store,
                db=db,
                llm_client=resolved_llm,
                vision_inspector=resolved_vision,
                default_profile=cfg.get_profile(
                    "fast" if "fast" in cfg.model_profiles else cfg.default_profile
                ),
                repo_root=resolved_root,
            )
        )
        resolved_browser_profiles = (
            browser_profile_manager
            if browser_profile_manager is not None
            else BrowserProfileManager(
                repo_root=resolved_root,
                runtime_dir=resolved_db_path.parent,
                registry=resolved_web_llm_registry,
                driver=resolved_web_llm_driver,
                mcp_hub=resolved_hub,
                browser_service=resolved_browser_service,
            )
        )
        resolved_cloud_router = CloudRouter(
            registry=resolved_cloud_registry,
            db=db,
            transport=cloud_transport,
            extra_secrets_provider=memory_manager._extra_secrets,
            web_llm_driver=resolved_web_llm_driver,
        )
        resolved_cloud_discovery = CloudCatalogSyncService(
            registry=resolved_cloud_registry,
            transport=cloud_transport,
        )

        async def sync_google_mcp() -> None:
            should_connect = bool(cfg.google_mcp_enabled) or has_enabled_google_accounts(
                google_creds_dir
            )
            connected_map = resolved_hub.list_connected_servers()
            is_connected = "google" in connected_map
            if should_connect:
                if not is_connected:
                    connect_fn = getattr(resolved_hub, "connect_spec", None)
                    if callable(connect_fn):
                        await connect_fn(
                            build_google_server_spec(
                                resolved_root,
                                google_credentials_dir=google_creds_dir,
                            )
                        )
            else:
                status_fn = getattr(resolved_hub, "get_server_runtime_status", None)
                has_status = callable(status_fn) and status_fn("google") is not None
                if is_connected or has_status:
                    disconnect_fn = getattr(resolved_hub, "disconnect_server", None)
                    if callable(disconnect_fn):
                        try:
                            await disconnect_fn("google", clear_status=True)
                        except TypeError:
                            await disconnect_fn("google")

        resolved_google_oauth = (
            google_oauth_manager
            if google_oauth_manager is not None
            else GoogleOAuthManager(
                credentials_dir=google_creds_dir,
                sync_callback=sync_google_mcp,
            )
        )
        if google_oauth_manager is not None and google_oauth_manager._sync_callback is None:
            google_oauth_manager._sync_callback = sync_google_mcp

        async def sync_github_mcp() -> None:
            should_connect = bool(cfg.github_mcp_enabled) or has_enabled_github_accounts(
                github_creds_dir
            )
            connected_map = resolved_hub.list_connected_servers()
            is_connected = "github" in connected_map
            if should_connect:
                if not is_connected:
                    connect_fn = getattr(resolved_hub, "connect_spec", None)
                    if callable(connect_fn):
                        await connect_fn(
                            build_github_server_spec(
                                resolved_root,
                                github_credentials_dir=github_creds_dir,
                            )
                        )
            else:
                status_fn = getattr(resolved_hub, "get_server_runtime_status", None)
                has_status = callable(status_fn) and status_fn("github") is not None
                if is_connected or has_status:
                    disconnect_fn = getattr(resolved_hub, "disconnect_server", None)
                    if callable(disconnect_fn):
                        try:
                            await disconnect_fn("github", clear_status=True)
                        except TypeError:
                            await disconnect_fn("github")

        resolved_github_auth = (
            github_auth_manager
            if github_auth_manager is not None
            else GitHubAccountManager(
                credentials_dir=github_creds_dir,
                sync_callback=sync_github_mcp,
            )
        )
        if github_auth_manager is not None and github_auth_manager._sync_callback is None:
            github_auth_manager._sync_callback = sync_github_mcp

        coding_policy_store = CodingPolicyStore(
            repo_root=resolved_root,
            runtime_dir=resolved_db_path.parent,
            home_dir=resolved_policy._home_dir,
        )
        coding_staging = CodingStagingManager(coding_policy_store.staging_dir, db=db)
        coding_history_store = CodingCommandHistoryStore(db)
        orchestrator_policy_store = OrchestratorPolicyStore(runtime_dir=resolved_db_path.parent)

        orchestrator = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=resolved_policy,
            llm_client=resolved_llm,
            mcp_hub=resolved_hub,
            vision_inspector=resolved_vision,
            memory_manager=memory_manager,
            skill_registry=resolved_skills,
            data_vault=data_vault,
            connector_registry=resolved_connectors,
            custom_mcp_registry=resolved_custom_registry,
            cloud_router=resolved_cloud_router,
            browser_service=resolved_browser_service,
            coding_policy_store=coding_policy_store,
            coding_staging=coding_staging,
            coding_history_store=coding_history_store,
            orchestrator_policy_store=orchestrator_policy_store,
            global_event_callback=_broadcast_global_event,
            session_updated_callback=_emit_session_updated,
        )
        run_manager = RunManager(db, event_bus=event_bus)
        app.state.sync_google_mcp = sync_google_mcp
        app.state.sync_github_mcp = sync_github_mcp
        app.state.daemon = AppState(
            config=cfg,
            db=db,
            policy=resolved_policy,
            llm_client=resolved_llm,
            mcp_hub=resolved_hub,
            vision_inspector=resolved_vision,
            memory_manager=memory_manager,
            skill_registry=resolved_skills,
            data_vault=data_vault,
            workspace_assets=resolved_workspace_assets,
            connector_registry=resolved_connectors,
            custom_mcp_registry=resolved_custom_registry,
            google_oauth=resolved_google_oauth,
            github_auth=resolved_github_auth,
            cloud_registry=resolved_cloud_registry,
            cloud_router=resolved_cloud_router,
            cloud_discovery=resolved_cloud_discovery,
            web_llm_registry=resolved_web_llm_registry,
            web_llm_driver=resolved_web_llm_driver,
            browser_profile_manager=resolved_browser_profiles,
            browser_service=resolved_browser_service,
            coding_policy_store=coding_policy_store,
            coding_staging=coding_staging,
            coding_history_store=coding_history_store,
            orchestrator_policy_store=orchestrator_policy_store,
            orchestrator=orchestrator,
            run_manager=run_manager,
            event_bus=event_bus,
            ops_service=resolved_ops,
            api_token=resolved_token,
            sync_google_mcp=sync_google_mcp,
            sync_github_mcp=sync_github_mcp,
        )
        if enable_cloud_auto_sync:
            resolved_cloud_discovery.start_auto_sync_loop()
        try:
            yield
        finally:
            await resolved_cloud_discovery.stop_auto_sync_loop()
            await resolved_cloud_router.aclose()
            await resolved_web_llm_driver.aclose()
            await resolved_browser_service.aclose()
            await run_manager.shutdown()
            await resolved_google_oauth.aclose()
            await resolved_ops.aclose()
            if owns_hub:
                await resolved_hub.stop()
            if owns_llm:
                await resolved_llm.aclose()
            db.close()

    app = FastAPI(
        title="assistant-agent daemon",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.api_token = resolved_token
    app.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(allowed_origins(cfg.daemon_port)),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    resolved_static_dir = static_dir if static_dir is not None else resolved_root / "web" / "dist"
    index_file = resolved_static_dir / "index.html"

    def _render_spa_index(cache_control: str) -> HTMLResponse:
        raw_html = index_file.read_text(encoding="utf-8")
        injected_html = inject_token_meta(raw_html, resolved_token)
        return HTMLResponse(
            content=injected_html,
            headers={"Cache-Control": cache_control},
        )

    @app.middleware("http")
    async def spa_navigation_collision_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if (
            index_file.is_file()
            and request.url.path in _SPA_COLLIDING_API_PATHS
            and _is_spa_navigation_request(request)
        ):
            return _render_spa_index("no-store, no-cache")
        return await call_next(request)

    @app.middleware("http")
    async def loopback_security_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        trusted_uds = is_trusted_uds_scope(request.scope)
        if not trusted_uds and not is_allowed_host(request.headers.get("host"), cfg.daemon_port):
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={"detail": "Forbidden Host header"},
                headers=SECURITY_HEADERS,
            )
        if not is_allowed_origin(request.headers.get("origin"), cfg.daemon_port):
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={"detail": "Forbidden Origin header"},
                headers=SECURITY_HEADERS,
            )
        response = await call_next(request)
        for header_name, header_value in SECURITY_HEADERS.items():
            response.headers[header_name] = header_value
        return response

    def require_bearer_auth(request: Request) -> None:
        if is_trusted_uds_scope(request.scope):
            return
        token = extract_bearer_token(request.headers.get("authorization"))
        if not verify_token(token, resolved_token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or invalid bearer token",
                headers={"WWW-Authenticate": "Bearer"},
            )

    def _state() -> AppState:
        return app.state.daemon

    @app.get("/health", response_model=HealthResponse)
    async def get_health() -> HealthResponse:
        st = _state()
        llm_ok = await st.llm_client.health_check()
        servers = dict(st.mcp_hub.list_connected_servers())
        if (
            "browser" not in servers
            and (owns_hub or browser_service is not None)
            and st.browser_service.is_ready
        ):
            servers["browser"] = len(BROWSER_TOOL_SCHEMAS)
        return HealthResponse(
            status="ok",
            daemon_host=st.config.daemon_host,
            daemon_port=st.config.daemon_port,
            db_path=str(st.config.db_path),
            llm_base_url=st.config.llm_base_url,
            llm_reachable=llm_ok,
            mcp_servers=servers,
        )

    @app.get("/models", response_model=list[ModelProfileSummary])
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
                    supports_reasoning_effort=False,
                    reasoning_efforts=[],
                    thinking_mode="none",
                    thinking_options=[],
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

    @app.post(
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
        if req.cwd is not None:
            _maybe_update_active_workspace(st, req.cwd)
        rec = st.db.create_session(
            title=req.title,
            model_profile=profile_name,
            last_model_id=last_model_id,
            mode=resolved_mode,
            coding_mode=req.coding_mode,
            client_source=req.client_source,
        )
        resp = _to_session_response(rec, st)
        await _broadcast_global_event("session_created", {"session": resp.model_dump(mode="json")})
        return resp

    @app.get(
        "/sessions",
        response_model=list[SessionResponse],
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_sessions(limit: int = Query(default=100, ge=1, le=500)) -> list[SessionResponse]:
        st = _state()
        return [_to_session_response(s, st) for s in st.db.list_sessions(limit=limit)]

    @app.patch(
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
        updated = st.db.update_session(
            session_id,
            title=req.title,
            mode=next_mode,
            coding_mode=req.coding_mode,
            model_profile=next_profile,
            last_model_id=next_last_model_id,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
        resp = _to_session_response(updated, st)
        await _broadcast_global_event("session_updated", {"session": resp.model_dump(mode="json")})
        return resp

    @app.patch(
        "/sessions/{session_id}/skills",
        response_model=SessionSkillsResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def update_session_skills(
        session_id: str,
        req: UpdateSessionSkillsRequest,
    ) -> SessionSkillsResponse:
        st = _state()
        if st.db.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")

        cleaned: list[str] = []
        seen: set[str] = set()
        for raw_slug in req.pinned_skills:
            try:
                slug = validate_skill_slug(raw_slug)
                st.skill_registry.get_skill(slug)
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

    @app.delete(
        "/sessions/{session_id}",
        response_model=DeleteSessionResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_session(session_id: str) -> DeleteSessionResponse:
        st = _state()
        deleted = st.db.delete_session(session_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
        return DeleteSessionResponse(deleted=True, session_id=session_id)

    @app.get(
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
        client_source = _normalize_client_source(getattr(rec, "client_source", "web"))
        last_model_id = getattr(rec, "last_model_id", None)
        return SessionDetailResponse(
            id=rec.id,
            title=rec.title,
            model_profile=rec.model_profile,
            last_model_id=last_model_id,
            last_model_available=_is_model_id_available(st, last_model_id),
            mode=mode,
            coding_mode=coding_mode,  # type: ignore[arg-type]
            client_source=client_source,
            pinned_skills=Database.parse_pinned_skills_json(rec.pinned_skills_json),
            created_at=rec.created_at,
            updated_at=rec.updated_at,
            context_usage=ContextUsageResponse(**asdict(usage)),
            compactions=[CompactionRecordResponse(**asdict(c)) for c in compactions],
            subagent_batches=batches,
        )

    @app.get(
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

    @app.post(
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

    @app.get(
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
        return _attach_subagent_batches_to_messages(msgs, batches)

    @app.get(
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

    @app.get(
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
                resource_pool=r.resource_pool,
                status=r.status,
                started_at=r.started_at,
                partial_content=r.partial_content,
                partial_reasoning=r.partial_reasoning,
                tool_trace=[ToolTraceItem(**entry) for entry in r.tool_trace],
            )
            for r in st.run_manager.get_active_runs()
        ]

    @app.get(
        "/sessions/{session_id}/run",
        response_model=SessionRunResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_session_run(session_id: str) -> SessionRunResponse:
        st = _state()
        if st.db.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
        return _run_to_session_run_response(session_id, st.run_manager.get_latest_run(session_id))

    @app.post(
        "/sessions/{session_id}/stop",
        response_model=StopRunResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def stop_session_run(session_id: str) -> StopRunResponse:
        st = _state()
        if st.db.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
        stopped, run = await st.run_manager.stop_run(session_id)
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

    @app.post(
        "/sessions/{session_id}/chat",
        response_model=ChatResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def chat_in_session(session_id: str, req: ChatRequest) -> ChatResponse:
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
                on_event=on_event,
            )

        try:
            run = st.run_manager.start_run(
                session_id=session_id,
                resource_pool=resource_pool,
                runner=_runner,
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

    @app.get(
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

    @app.post(
        "/sessions/{session_id}/messages/{message_id}/edit",
        response_model=ChatResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def edit_session_message(
        session_id: str,
        message_id: str,
        req: EditMessageRequest,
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

    @app.post(
        "/sessions/{session_id}/messages/{message_id}/regenerate",
        response_model=ChatResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def regenerate_session_message(
        session_id: str,
        message_id: str,
        req: RegenerateMessageRequest | None = None,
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

    @app.post(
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

    @app.get(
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

    @app.post(
        "/approvals/{approval_id}/resolve",
        response_model=ResolveApprovalResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def resolve_approval(
        approval_id: str,
        req: ResolveApprovalRequest,
    ) -> Response | ResolveApprovalResponse:
        st = _state()
        try:
            res = await st.orchestrator.resolve_approval(
                approval_id,
                req.decision,
                approved_by=req.approved_by,
                send_pin=req.send_pin,
                expected_payload_sha256=req.payload_sha256,
                feedback=req.feedback,
            )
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

    @app.get(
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

    @app.get(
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

    @app.get(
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

    @app.delete(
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

    @app.delete(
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

    @app.post(
        "/vision/inspect",
        response_model=VisionInspectResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def inspect_vision(req: VisionInspectRequest) -> VisionInspectResponse:
        st = _state()
        prompt = req.prompt if req.prompt is not None else DEFAULT_VISION_PROMPT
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

    @app.get(
        "/security/external-send",
        response_model=ExternalSendSecurityResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_external_send_security() -> ExternalSendSecurityResponse:
        return _to_external_send_security_response(_state().db.get_external_send_security())

    @app.put(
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

    @app.post(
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

    @app.post(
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

    @app.get(
        "/settings/prompts",
        response_model=PromptSettingsResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_prompt_settings() -> PromptSettingsResponse:
        return _build_prompt_settings_response(_state().db)

    @app.put(
        "/settings/prompts",
        response_model=PromptSettingsResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def update_prompt_settings(req: UpdatePromptSettingsRequest) -> PromptSettingsResponse:
        st = _state()
        try:
            st.db.update_prompt_sections(req.sections)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _build_prompt_settings_response(st.db)

    @app.post(
        "/settings/prompts/reset",
        response_model=PromptSettingsResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def reset_prompt_settings(req: ResetPromptSettingsRequest) -> PromptSettingsResponse:
        st = _state()
        try:
            st.db.reset_prompt_sections(req.section)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _build_prompt_settings_response(st.db)

    @app.get(
        "/profile",
        response_model=UserProfileResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_profile() -> UserProfileResponse:
        return UserProfileResponse(**_state().db.get_user_profile())

    @app.put(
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

    @app.get(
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

    @app.post(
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

    @app.post(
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

    @app.get(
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

    @app.get(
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

    @app.get(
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

    @app.post(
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

    @app.put(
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

    @app.post(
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

    @app.delete(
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

    @app.get(
        "/mcps/google",
        response_model=GoogleMcpStatusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_google_mcp_status() -> GoogleMcpStatusResponse:
        return _build_google_status_response(_state())

    @app.post(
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

    @app.delete(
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

    @app.post(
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

    @app.get(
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

    @app.patch(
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

    @app.post(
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

    @app.delete(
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

    @app.get(
        "/mcps/github",
        response_model=GitHubMcpStatusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_github_mcp_status() -> GitHubMcpStatusResponse:
        return _build_github_status_response(_state())

    @app.post(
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

    @app.post(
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

    @app.patch(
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

    @app.post(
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

    @app.post(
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

    @app.delete(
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

    @app.get(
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

    @app.get(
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

    @app.post(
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

    @app.patch(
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

    @app.delete(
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

    @app.post(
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

    @app.patch(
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

    @app.delete(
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

    @app.post(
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

    @app.post(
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

    @app.post(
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

    @app.patch(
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

    @app.post(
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

    @app.post(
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

    @app.patch(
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

    @app.delete(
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

    @app.post(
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

    @app.post(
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

    @app.patch(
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

    @app.get(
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

    @app.get(
        "/web-llm/status",
        response_model=WebLlmStatusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_web_llm_status() -> WebLlmStatusResponse:
        return _build_web_llm_status(_state())

    @app.patch(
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

    @app.post(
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

    @app.post(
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

    @app.post(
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

    @app.post(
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

    @app.post(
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

    @app.get(
        "/browser/status",
        response_model=BrowserStatusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_browser_status() -> BrowserStatusResponse:
        return BrowserStatusResponse(**_state().browser_service.get_status())

    @app.patch(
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

    @app.get(
        "/browser/policy",
        response_model=BrowserPolicyResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_browser_policy() -> BrowserPolicyResponse:
        return BrowserPolicyResponse(**_state().browser_service.get_policy())

    @app.post(
        "/browser/policy/allowlist",
        response_model=BrowserPolicyResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def add_browser_allowlist(req: BrowserDomainRequest) -> BrowserPolicyResponse:
        try:
            return BrowserPolicyResponse(**_state().browser_service.add_allowlist(req.domain))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.delete(
        "/browser/policy/allowlist/{domain}",
        response_model=BrowserPolicyResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_browser_allowlist(domain: str) -> BrowserPolicyResponse:
        try:
            return BrowserPolicyResponse(**_state().browser_service.remove_allowlist(domain))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post(
        "/browser/policy/blocklist",
        response_model=BrowserPolicyResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def add_browser_blocklist(req: BrowserDomainRequest) -> BrowserPolicyResponse:
        try:
            return BrowserPolicyResponse(**_state().browser_service.add_blocklist(req.domain))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.delete(
        "/browser/policy/blocklist/{domain}",
        response_model=BrowserPolicyResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def delete_browser_blocklist(domain: str) -> BrowserPolicyResponse:
        try:
            return BrowserPolicyResponse(**_state().browser_service.remove_blocklist(domain))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.delete(
        "/browser/history",
        response_model=BrowserHistoryDeleteResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def clear_browser_history() -> BrowserHistoryDeleteResponse:
        count = _state().browser_service.clear_history()
        return BrowserHistoryDeleteResponse(ok=True, deleted_count=count)

    @app.delete(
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

    @app.post(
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

    @app.post(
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

    @app.post(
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

    @app.post(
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

    @app.get(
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

    @app.post(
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

    @app.patch(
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

    @app.delete(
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

    @app.post(
        "/sessions/{session_id}/summarize",
        response_model=SummarizeSessionResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def summarize_session(session_id: str) -> SummarizeSessionResponse:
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

    @app.post(
        "/uploads/image",
        response_model=UploadImageResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def upload_image(req: UploadImageRequest) -> UploadImageResponse:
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

    @app.get(
        "/uploads/image/{filename}",
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_uploaded_image(filename: str) -> Response:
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

    @app.get(
        "/skills",
        response_model=SkillListResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_skills() -> SkillListResponse:
        return _build_skill_list_response(_state().skill_registry, force_reload=False)

    @app.post(
        "/skills/reload",
        response_model=SkillListResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def reload_skills() -> SkillListResponse:
        return _build_skill_list_response(_state().skill_registry, force_reload=True)

    @app.post(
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

    @app.get(
        "/skills/{slug}",
        response_model=SkillDetailResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_skill(slug: str) -> SkillDetailResponse:
        try:
            detail = _state().skill_registry.get_skill(slug)
        except SkillValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except SkillNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return _to_skill_detail(detail)

    @app.put(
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

    @app.patch(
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

    @app.delete(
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

    @app.get(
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

    @app.get(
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

    @app.post(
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

    @app.post(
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

    @app.delete(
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

    @app.get(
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

    @app.post(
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

    @app.delete(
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

    @app.get(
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

    @app.delete(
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

    @app.get(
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

    @app.post(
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

    @app.post(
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

    @app.delete(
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

    @app.delete(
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

    @app.get(
        "/ops/status",
        response_model=OpsStatusResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_ops_status() -> OpsStatusResponse:
        return OpsStatusResponse(**(await _state().ops_service.get_status()))

    @app.post(
        "/ops/doctor",
        response_model=OpsDoctorResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def run_ops_doctor() -> OpsDoctorResponse:
        return OpsDoctorResponse(**(await _state().ops_service.run_doctor()))

    @app.get(
        "/ops/backups",
        response_model=BackupListResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_ops_backups() -> BackupListResponse:
        backups = await _state().ops_service.list_backups()
        return BackupListResponse(count=len(backups), backups=backups)

    @app.post(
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

    @app.post(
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

    @app.delete(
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

    @app.get(
        "/ops/cleanup/preview",
        response_model=CleanupResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def preview_ops_cleanup(
        days: int = Query(default=7, ge=0, le=365),
    ) -> CleanupResponse:
        res = await _state().ops_service.preview_cleanup(days=days)
        return CleanupResponse(**res)

    @app.post(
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

    @app.post(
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

    @app.get(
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

    @app.post(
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

    @app.get(
        "/ops/audit/status",
        response_model=AuditJobResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_ops_audit_status() -> AuditJobResponse:
        return AuditJobResponse(**_state().ops_service.get_audit_status())

    # ------------------------------------------------------------------
    # Phase 14B: Coding Engine & Orchestrator Settings Endpoints
    # ------------------------------------------------------------------

    @app.get(
        "/coding/policy",
        response_model=CodingPolicyResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_coding_policy() -> CodingPolicyResponse:
        return CodingPolicyResponse(**_state().coding_policy_store.get().model_dump(mode="json"))

    @app.patch(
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

    @app.patch(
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

    @app.get(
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

    @app.delete(
        "/coding/history",
        response_model=CodingHistoryDeleteResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def clear_coding_history() -> CodingHistoryDeleteResponse:
        deleted = _state().coding_history_store.clear()
        return CodingHistoryDeleteResponse(ok=True, deleted=deleted)

    @app.get(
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

    @app.post(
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

    @app.post(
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

    @app.post(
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

    @app.post(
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

    @app.get(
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

    @app.post(
        "/coding/cache/clear",
        response_model=CodingCacheClearResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def clear_coding_sandbox_cache() -> CodingCacheClearResponse:
        removed = _state().coding_policy_store.clear_sandbox_cache()
        return CodingCacheClearResponse(ok=True, removed_entries=removed)

    @app.get(
        "/orchestrator/settings",
        response_model=OrchestratorSettingsResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def get_orchestrator_settings() -> OrchestratorSettingsResponse:
        cfg_orch = _state().orchestrator_policy_store.get()
        return OrchestratorSettingsResponse(**cfg_orch.model_dump(mode="json"))

    @app.patch(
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

    @app.websocket("/ws/sessions/{session_id}")
    async def session_websocket(websocket: WebSocket, session_id: str) -> None:
        trusted_uds = is_trusted_uds_scope(websocket.scope)
        if (
            not trusted_uds and not is_allowed_host(websocket.headers.get("host"), cfg.daemon_port)
        ) or not is_allowed_origin(websocket.headers.get("origin"), cfg.daemon_port):
            await websocket.close(code=4403, reason="Forbidden host or origin")
            return
        if not trusted_uds:
            candidate_token = websocket.query_params.get("token") or extract_bearer_token(
                websocket.headers.get("authorization")
            )
            if not verify_token(candidate_token, resolved_token):
                await websocket.close(code=4401, reason="Unauthorized")
                return

        st = _state()
        sessions = {s.id for s in st.db.list_sessions(limit=1000)}
        if session_id not in sessions:
            await websocket.close(code=4404, reason=f"Session not found: {session_id!r}")
            return

        await websocket.accept()
        send_lock = asyncio.Lock()
        replayed_event_ids: set[int] = set()

        async def _send_event(event_type: str, payload: dict[str, Any]) -> None:
            async with send_lock:
                await websocket.send_json({"type": event_type, **payload})

        async def _bus_emit(event_type: str, payload: dict[str, Any]) -> None:
            raw_sid = payload.get("session_id")
            target_sid = raw_sid if isinstance(raw_sid, str) and raw_sid else session_id
            event_bus.publish(event_type, payload, session_id=target_sid)

        _bus_emit._publishes_to_event_bus = True  # type: ignore[attr-defined]

        # Reattach atomically before subscribing to live events so no event is missed or doubled.
        existing_run = st.run_manager.get_active_run(session_id)
        initial_snapshot: dict[str, Any] | None = None
        if existing_run is not None:
            initial_snapshot = existing_run.snapshot(include_events=True)
            for ev in initial_snapshot.get("events", ()):
                ev_id = ev.get("event_id")
                if isinstance(ev_id, int):
                    replayed_event_ids.add(ev_id)

        sub = event_bus.subscribe(global_events=True, session_ids={session_id})

        async def _forward_bus() -> None:
            try:
                while True:
                    event = await sub.queue.get()
                    if replayed_event_ids and event.seq in replayed_event_ids:
                        replayed_event_ids.discard(event.seq)
                        continue
                    async with send_lock:
                        await websocket.send_json(event.to_wire_dict())
            except (asyncio.CancelledError, WebSocketDisconnect, RuntimeError):
                return

        if initial_snapshot is not None:
            await _send_event("run_snapshot", initial_snapshot)

        forward_task = asyncio.create_task(_forward_bus(), name=f"ws-event-bus-{session_id[:8]}")

        try:
            while True:
                data = await websocket.receive_json()
                msg_type = data.get("type")
                if msg_type == "stop":
                    await st.run_manager.stop_run(session_id)
                    continue
                if msg_type in {"chat", "user_message"}:
                    content = data.get("content")
                    if not isinstance(content, str) or not content.strip():
                        await _send_event("error", {"detail": "content must be non-empty"})
                        continue
                    model_profile = data.get("model_profile")
                    reasoning_effort = data.get("reasoning_effort")
                    ws_mode = data.get("mode")
                    if ws_mode is not None and ws_mode not in {"solo", "orchestrator"}:
                        await _send_event(
                            "error",
                            {"detail": "mode must be 'solo' or 'orchestrator'"},
                        )
                        continue
                    if reasoning_effort is not None and reasoning_effort not in {
                        "low",
                        "medium",
                        "high",
                        "off",
                        "on",
                    }:
                        await _send_event(
                            "error",
                            {
                                "detail": (
                                    "reasoning_effort must be 'low', 'medium', 'high', "
                                    "'off', or 'on'"
                                )
                            },
                        )
                        continue
                    raw_attachments = data.get("attachments")
                    if raw_attachments is not None and (
                        not isinstance(raw_attachments, list)
                        or len(raw_attachments) > 4
                        or not all(isinstance(a, str) for a in raw_attachments)
                    ):
                        await _send_event(
                            "error",
                            {"detail": "attachments must be a list of at most 4 string paths"},
                        )
                        continue
                    raw_active_skills = data.get("active_skills")
                    if raw_active_skills is not None and (
                        not isinstance(raw_active_skills, list)
                        or len(raw_active_skills) > 6
                        or not all(isinstance(s, str) for s in raw_active_skills)
                    ):
                        await _send_event(
                            "error",
                            {"detail": "active_skills must be a list of at most 6 skill slugs"},
                        )
                        continue
                    raw_connectors = data.get("connectors")
                    if raw_connectors is not None and (
                        not isinstance(raw_connectors, list)
                        or len(raw_connectors) > 8
                        or not all(isinstance(c, str) for c in raw_connectors)
                    ):
                        await _send_event(
                            "error",
                            {"detail": "connectors must be a list of at most 8 strings"},
                        )
                        continue

                    try:
                        resource_pool = _resolve_session_run_pool(st, session_id, model_profile)
                    except HTTPException as exc:
                        await _send_event("error", {"detail": exc.detail})
                        continue

                    async def _ws_runner(
                        on_event: Callable[[str, dict[str, Any]], Awaitable[None]],
                        *,
                        _content: str = content,
                        _model_profile: Any = model_profile,
                        _reasoning_effort: Any = reasoning_effort,
                        _mode: Any = ws_mode,
                        _attachments: Any = raw_attachments,
                        _active_skills: Any = raw_active_skills,
                        _connectors: Any = raw_connectors,
                    ) -> TurnResult:
                        return await st.orchestrator.run_turn(
                            session_id,
                            _content,
                            model_profile=_model_profile,
                            reasoning_effort=_reasoning_effort,
                            mode=_mode,
                            attachments=_attachments,
                            active_skills=_active_skills,
                            connectors=_connectors,
                            on_event=on_event,
                        )

                    try:
                        st.run_manager.check_available(session_id, resource_pool)
                        replayed_event_ids.clear()
                        st.run_manager.start_run(
                            session_id=session_id,
                            resource_pool=resource_pool,
                            runner=_ws_runner,
                        )
                    except ResourcePoolBusyError as exc:
                        await _send_event("error", exc.to_detail() | {"detail": exc.message})
                    except (KeyError, ValueError, LocalLLMUnavailableError) as exc:
                        await _send_event("error", {"detail": str(exc)})
                elif msg_type == "resolve_approval":
                    approval_id = data.get("approval_id")
                    decision = data.get("decision")
                    approved_by = data.get("approved_by", "user")
                    raw_send_pin = data.get("send_pin")
                    raw_payload_sha256 = data.get("payload_sha256")
                    raw_feedback = data.get("feedback")
                    if not isinstance(approval_id, str) or decision not in {
                        "approved",
                        "denied",
                        "approve",
                        "deny",
                        "request_changes",
                        "allow_once",
                        "always_allow",
                        "deny_once",
                        "block",
                    }:
                        await _send_event(
                            "error",
                            {"detail": "resolve_approval requires approval_id and decision"},
                        )
                        continue
                    if raw_send_pin is not None and not isinstance(raw_send_pin, str):
                        await _send_event("error", {"detail": "send_pin must be a string"})
                        continue
                    if raw_payload_sha256 is not None and not isinstance(raw_payload_sha256, str):
                        await _send_event("error", {"detail": "payload_sha256 must be a string"})
                        continue
                    if raw_feedback is not None and not isinstance(raw_feedback, str):
                        await _send_event("error", {"detail": "feedback must be a string"})
                        continue
                    try:
                        await st.orchestrator.resolve_approval(
                            approval_id,
                            decision,
                            approved_by=str(approved_by),
                            send_pin=raw_send_pin,
                            expected_payload_sha256=raw_payload_sha256,
                            feedback=raw_feedback,
                            on_event=_bus_emit,
                        )
                    except (KeyError, ValueError, LocalLLMUnavailableError) as exc:
                        await _send_event("error", {"detail": str(exc)})
                else:
                    await _send_event(
                        "error", {"detail": f"Unsupported message type: {msg_type!r}"}
                    )
        except WebSocketDisconnect:
            return
        finally:
            sub.close()
            forward_task.cancel()
            with suppress(asyncio.CancelledError):
                await forward_task

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Response:
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    if index_file.is_file():
        assets_dir = resolved_static_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/", include_in_schema=False)
        async def serve_spa_root() -> HTMLResponse:
            return _render_spa_index("no-store")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa_fallback(full_path: str) -> HTMLResponse:
            if _is_non_spa_path(full_path):
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
            return _render_spa_index("no-store, no-cache")

    return app
