"""FastAPI application and WebSocket endpoints for assistant-agent daemon."""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from assistant_agent.agent import AgentOrchestrator
from assistant_agent.config import DaemonConfig
from assistant_agent.llm import LocalLLMClient, LocalLLMUnavailableError
from assistant_agent.mcp import MCPHub, default_server_specs, find_repo_root
from assistant_agent.policy import PolicyDecision, PolicyEngine
from assistant_agent.storage import ApprovalRecord, ApprovalStatus, Database, MessageRecord
from assistant_agent.vision import DEFAULT_VISION_PROMPT, VisionInspector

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
from .schemas import (
    ApprovalResponse,
    AuditEventResponse,
    ChatRequest,
    ChatResponse,
    CreateSessionRequest,
    DeleteSessionResponse,
    HealthResponse,
    MessageResponse,
    ModelProfileSummary,
    RenameSessionRequest,
    ResolveApprovalRequest,
    ResolveApprovalResponse,
    SessionResponse,
    ToolEventResponse,
    VisionInspectRequest,
    VisionInspectResponse,
)


@dataclass(slots=True)
class AppState:
    config: DaemonConfig
    db: Database
    policy: PolicyEngine
    llm_client: LocalLLMClient
    mcp_hub: MCPHub
    vision_inspector: VisionInspector
    orchestrator: AgentOrchestrator
    api_token: str


def _to_message_response(msg: MessageRecord) -> MessageResponse:
    return MessageResponse(
        id=msg.id,
        session_id=msg.session_id,
        role=msg.role,
        content=msg.content,
        reasoning_content=msg.reasoning_content,
        tool_calls_json=msg.tool_calls_json,
        created_at=msg.created_at,
    )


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
    resolved_hub = (
        mcp_hub if mcp_hub is not None else MCPHub(default_server_specs(repo_root=resolved_root))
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

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(cfg.db_path)
        await resolved_hub.start()
        orchestrator = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=resolved_policy,
            llm_client=resolved_llm,
            mcp_hub=resolved_hub,
            vision_inspector=resolved_vision,
        )
        app.state.daemon = AppState(
            config=cfg,
            db=db,
            policy=resolved_policy,
            llm_client=resolved_llm,
            mcp_hub=resolved_hub,
            vision_inspector=resolved_vision,
            orchestrator=orchestrator,
            api_token=resolved_token,
        )
        try:
            yield
        finally:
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

    @app.middleware("http")
    async def loopback_security_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if not is_allowed_host(request.headers.get("host"), cfg.daemon_port):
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
        return HealthResponse(
            status="ok",
            daemon_host=st.config.daemon_host,
            daemon_port=st.config.daemon_port,
            db_path=str(st.config.db_path),
            llm_base_url=st.config.llm_base_url,
            llm_reachable=llm_ok,
            mcp_servers=st.mcp_hub.list_connected_servers(),
        )

    @app.get("/models", response_model=list[ModelProfileSummary])
    async def get_models() -> list[ModelProfileSummary]:
        st = _state()
        return [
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
            )
            for name, profile in st.config.model_profiles.items()
        ]

    @app.post(
        "/sessions",
        response_model=SessionResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def create_session(req: CreateSessionRequest) -> SessionResponse:
        st = _state()
        profile_name = req.model_profile or st.config.default_profile
        try:
            st.config.get_profile(profile_name)
        except KeyError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        rec = st.db.create_session(title=req.title, model_profile=profile_name)
        return SessionResponse(
            id=rec.id,
            title=rec.title,
            model_profile=rec.model_profile,
            created_at=rec.created_at,
            updated_at=rec.updated_at,
        )

    @app.get(
        "/sessions",
        response_model=list[SessionResponse],
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_sessions(limit: int = Query(default=100, ge=1, le=500)) -> list[SessionResponse]:
        st = _state()
        return [
            SessionResponse(
                id=s.id,
                title=s.title,
                model_profile=s.model_profile,
                created_at=s.created_at,
                updated_at=s.updated_at,
            )
            for s in st.db.list_sessions(limit=limit)
        ]

    @app.patch(
        "/sessions/{session_id}",
        response_model=SessionResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def rename_session(session_id: str, req: RenameSessionRequest) -> SessionResponse:
        st = _state()
        updated = st.db.rename_session(session_id, req.title)
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
        return SessionResponse(
            id=updated.id,
            title=updated.title,
            model_profile=updated.model_profile,
            created_at=updated.created_at,
            updated_at=updated.updated_at,
        )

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
        "/sessions/{session_id}/messages",
        response_model=list[MessageResponse],
        dependencies=[Depends(require_bearer_auth)],
    )
    async def list_session_messages(session_id: str) -> list[MessageResponse]:
        st = _state()
        sessions = {s.id for s in st.db.list_sessions(limit=1000)}
        if session_id not in sessions:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id!r}")
        return [_to_message_response(m) for m in st.db.get_messages(session_id)]

    @app.post(
        "/sessions/{session_id}/chat",
        response_model=ChatResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def chat_in_session(session_id: str, req: ChatRequest) -> ChatResponse:
        st = _state()
        try:
            turn = await st.orchestrator.run_turn(
                session_id,
                req.content,
                model_profile=req.model_profile,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except LocalLLMUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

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
        )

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

        clauses: list[str] = []
        params: list[Any] = []
        if approval_status is not None:
            clauses.append("status = ?")
            params.append(approval_status)
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = st.db.connection.execute(
            f"""
            SELECT id, audit_id, session_id, tool_name, arguments_json,
                   policy_tier, dry_run_preview, status, created_at, resolved_at
            FROM approvals
            {where_sql}
            ORDER BY created_at DESC, rowid DESC
            LIMIT 200
            """,
            params,
        ).fetchall()
        return [_to_approval_response(st.db._row_to_approval(r)) for r in rows]

    @app.post(
        "/approvals/{approval_id}/resolve",
        response_model=ResolveApprovalResponse,
        dependencies=[Depends(require_bearer_auth)],
    )
    async def resolve_approval(
        approval_id: str,
        req: ResolveApprovalRequest,
    ) -> ResolveApprovalResponse:
        st = _state()
        try:
            res = await st.orchestrator.resolve_approval(
                approval_id,
                req.decision,
                approved_by=req.approved_by,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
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

    @app.websocket("/ws/sessions/{session_id}")
    async def session_websocket(websocket: WebSocket, session_id: str) -> None:
        if not is_allowed_host(
            websocket.headers.get("host"), cfg.daemon_port
        ) or not is_allowed_origin(websocket.headers.get("origin"), cfg.daemon_port):
            await websocket.close(code=4403, reason="Forbidden host or origin")
            return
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

        async def _send_event(event_type: str, payload: dict[str, Any]) -> None:
            await websocket.send_json({"type": event_type, **payload})

        try:
            while True:
                data = await websocket.receive_json()
                msg_type = data.get("type")
                if msg_type == "chat":
                    content = data.get("content")
                    if not isinstance(content, str) or not content.strip():
                        await _send_event("error", {"detail": "content must be non-empty"})
                        continue
                    model_profile = data.get("model_profile")
                    try:
                        await st.orchestrator.run_turn(
                            session_id,
                            content,
                            model_profile=model_profile,
                            on_event=_send_event,
                        )
                    except (KeyError, ValueError, LocalLLMUnavailableError) as exc:
                        await _send_event("error", {"detail": str(exc)})
                elif msg_type == "resolve_approval":
                    approval_id = data.get("approval_id")
                    decision = data.get("decision")
                    approved_by = data.get("approved_by", "user")
                    if not isinstance(approval_id, str) or decision not in {"approved", "denied"}:
                        await _send_event(
                            "error",
                            {"detail": "resolve_approval requires approval_id and decision"},
                        )
                        continue
                    try:
                        await st.orchestrator.resolve_approval(
                            approval_id,
                            decision,
                            approved_by=str(approved_by),
                            on_event=_send_event,
                        )
                    except (KeyError, ValueError, LocalLLMUnavailableError) as exc:
                        await _send_event("error", {"detail": str(exc)})
                else:
                    await _send_event(
                        "error", {"detail": f"Unsupported message type: {msg_type!r}"}
                    )
        except WebSocketDisconnect:
            return

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Response:
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    resolved_static_dir = static_dir if static_dir is not None else resolved_root / "web" / "dist"
    index_file = resolved_static_dir / "index.html"
    if index_file.is_file():
        assets_dir = resolved_static_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/", include_in_schema=False)
        async def serve_spa_root() -> HTMLResponse:
            raw_html = index_file.read_text(encoding="utf-8")
            injected_html = inject_token_meta(raw_html, resolved_token)
            return HTMLResponse(
                content=injected_html,
                headers={"Cache-Control": "no-store"},
            )

    return app
