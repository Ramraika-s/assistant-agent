"""FastAPI application and WebSocket endpoints for assistant-agent daemon."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from fastapi import (
    FastAPI,
    HTTPException,
    Request,
    Response,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from assistant_agent.agent import AgentOrchestrator
from assistant_agent.agent.orchestrator import (
    BROWSER_TOOL_SCHEMAS,
)
from assistant_agent.agent.prompt_registry import PromptRegistry, resolve_default_prompts_dir
from assistant_agent.agent.runs import RunManager
from assistant_agent.automations import AutomationScheduler
from assistant_agent.browser import (
    BrowserPolicyStore,
    BrowserService,
)
from assistant_agent.cloud import (
    CloudProviderRegistry,
    CloudRouter,
)
from assistant_agent.cloud.discovery import CloudCatalogSyncService
from assistant_agent.coding import (
    CheckpointStore,
    CodingCommandHistoryStore,
    CodingPolicyStore,
    CodingStagingManager,
    OrchestratorPolicyStore,
)
from assistant_agent.config import DaemonConfig
from assistant_agent.connectors import ConnectorRegistry
from assistant_agent.data_vault import (
    DataVault,
)
from assistant_agent.llm import LocalLLMClient
from assistant_agent.mcp import MCPHub, default_server_specs, find_repo_root
from assistant_agent.mcp.custom_registry import (
    CustomMcpRegistry,
    CustomMcpValidationError,
)
from assistant_agent.mcp.github_auth import (
    GitHubAccountManager,
    gh_cli_available,
)
from assistant_agent.mcp.google_oauth import (
    GoogleOAuthManager,
)
from assistant_agent.mcp.hub import (
    build_github_server_spec,
    build_google_server_spec,
    has_enabled_github_accounts,
    has_enabled_google_accounts,
    resolve_github_credentials_dir,
    resolve_google_credentials_dir,
)
from assistant_agent.memory import (
    MemoryManager,
)
from assistant_agent.memory.dlp import sync_credentials_dir_secrets
from assistant_agent.ops import OpsService
from assistant_agent.policy import PolicyEngine
from assistant_agent.skills import (
    SkillRegistry,
)
from assistant_agent.storage import Database
from assistant_agent.telegram import TelegramBotService, TelegramConfigStore
from assistant_agent.vision import (
    VisionInspector,
)
from assistant_agent.web_llm import (
    BrowserProfileManager,
    WebLlmDriver,
    WebLlmRegistry,
)
from assistant_agent.workspace import (
    WorkspaceAssetsService,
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
from .context import ApiContext
from .event_bus import GLOBAL_EVENT_TYPES, EventBus
from .routers import (
    build_approvals_router,
    build_automations_router,
    build_coding_router,
    build_connectors_router,
    build_models_router,
    build_sessions_router,
    build_settings_router,
    build_telegram_router,
    build_ws_router,
)
from .routers.sessions import _to_session_response
from .schemas import (
    HealthResponse,
)
from .uds_auth import is_trusted_uds_scope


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
    prompt_registry: PromptRegistry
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
    coding_checkpoints: CheckpointStore
    coding_history_store: CodingCommandHistoryStore
    orchestrator_policy_store: OrchestratorPolicyStore
    orchestrator: AgentOrchestrator
    run_manager: RunManager
    event_bus: EventBus
    telegram_store: TelegramConfigStore
    telegram_service: TelegramBotService
    automation_scheduler: AutomationScheduler
    ops_service: OpsService
    api_token: str
    sync_google_mcp: Callable[[], Awaitable[None]] | None = None
    sync_github_mcp: Callable[[], Awaitable[None]] | None = None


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
_SPA_COLLIDING_API_PATHS: frozenset[str] = frozenset(
    {"/activity", "/automations", "/settings/prompts"}
)
_NON_SPA_PREFIXES: tuple[str, ...] = ("assets", "api", "ws")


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
    prompt_registry: PromptRegistry | None = None,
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
    telegram_store: TelegramConfigStore | None = None,
    telegram_service: TelegramBotService | None = None,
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
    resolved_prompts = (
        prompt_registry
        if prompt_registry is not None
        else PromptRegistry(
            resolve_default_prompts_dir(cfg.prompts_dir, repo_root=resolved_root),
            repo_root=resolved_root,
        )
    )
    resolved_vision = (
        vision_inspector
        if vision_inspector is not None
        else VisionInspector(
            llm_client=resolved_llm,
            config=cfg,
            repo_root=resolved_policy._repo_root,
            home_dir=resolved_policy._home_dir,
            prompt_registry=resolved_prompts,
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
        with suppress(Exception):
            db.run_sqlite_hygiene(ttl_days=30)
        if getattr(resolved_vision, "db", None) is None:
            resolved_vision.db = db
        if getattr(resolved_vision, "prompt_registry", None) is None:
            resolved_vision.prompt_registry = resolved_prompts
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
            prompt_registry=resolved_prompts,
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
                prompt_registry=resolved_prompts,
            )
        )
        if resolved_browser_service.db is None:
            resolved_browser_service.db = db
        if getattr(resolved_browser_service, "prompt_registry", None) is None:
            resolved_browser_service.prompt_registry = resolved_prompts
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
            prompt_registry=resolved_prompts,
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
        coding_checkpoints = CheckpointStore(coding_policy_store.checkpoints_dir)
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
            prompt_registry=resolved_prompts,
            data_vault=data_vault,
            connector_registry=resolved_connectors,
            custom_mcp_registry=resolved_custom_registry,
            cloud_router=resolved_cloud_router,
            browser_service=resolved_browser_service,
            coding_policy_store=coding_policy_store,
            coding_staging=coding_staging,
            coding_checkpoints=coding_checkpoints,
            coding_history_store=coding_history_store,
            orchestrator_policy_store=orchestrator_policy_store,
            global_event_callback=_broadcast_global_event,
            session_updated_callback=_emit_session_updated,
        )
        run_manager = RunManager(db, event_bus=event_bus)
        resolved_telegram_path = (
            resolved_db_path.parent / "credentials" / "telegram.json"
        ).resolve(strict=False)
        resolved_telegram_store = (
            telegram_store
            if telegram_store is not None
            else TelegramConfigStore(resolved_telegram_path)
        )
        resolved_telegram_service = (
            telegram_service
            if telegram_service is not None
            else TelegramBotService(
                store=resolved_telegram_store,
                get_state=_state,
                event_bus=event_bus,
            )
        )
        automation_scheduler = AutomationScheduler(
            db=db,
            orchestrator=orchestrator,
            run_manager=run_manager,
            event_bus=event_bus,
            telegram_service=resolved_telegram_service,
            coding_policy_store=coding_policy_store,
            policy_engine=resolved_policy,
        )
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
            prompt_registry=resolved_prompts,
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
            coding_checkpoints=coding_checkpoints,
            coding_history_store=coding_history_store,
            orchestrator_policy_store=orchestrator_policy_store,
            orchestrator=orchestrator,
            run_manager=run_manager,
            event_bus=event_bus,
            telegram_store=resolved_telegram_store,
            telegram_service=resolved_telegram_service,
            automation_scheduler=automation_scheduler,
            ops_service=resolved_ops,
            api_token=resolved_token,
            sync_google_mcp=sync_google_mcp,
            sync_github_mcp=sync_github_mcp,
        )
        if enable_cloud_auto_sync:
            resolved_cloud_discovery.start_auto_sync_loop()
        await resolved_telegram_service.start_if_enabled()
        await automation_scheduler.start()

        async def _periodic_sqlite_hygiene() -> None:
            try:
                while True:
                    await asyncio.sleep(6 * 3600)
                    if not run_manager.get_active_runs():
                        with suppress(Exception):
                            db.run_sqlite_hygiene(ttl_days=30)
            except asyncio.CancelledError:
                return

        hygiene_task = asyncio.create_task(_periodic_sqlite_hygiene(), name="sqlite-hygiene-loop")
        try:
            yield
        finally:
            hygiene_task.cancel()
            with suppress(asyncio.CancelledError):
                await hygiene_task
            await automation_scheduler.stop()
            await resolved_telegram_service.stop()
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

    api_ctx = ApiContext(
        get_state=_state,
        require_bearer_auth=require_bearer_auth,
        broadcast_global_event=_broadcast_global_event,
        event_bus=event_bus,
        daemon_port=cfg.daemon_port,
        api_token=resolved_token,
        resolved_root=resolved_root,
        resolved_db_path=resolved_db_path,
        gh_cli_available=lambda: gh_cli_available(),
        prompt_registry=resolved_prompts,
    )
    app.include_router(build_models_router(api_ctx))
    app.include_router(build_connectors_router(api_ctx))
    app.include_router(build_coding_router(api_ctx))
    app.include_router(build_sessions_router(api_ctx))
    app.include_router(build_automations_router(api_ctx))
    app.include_router(build_approvals_router(api_ctx))
    app.include_router(build_settings_router(api_ctx))
    app.include_router(build_telegram_router(api_ctx))
    app.include_router(build_ws_router(api_ctx))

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
