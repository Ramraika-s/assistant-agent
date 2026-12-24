"""WebSocket session event streaming APIRouter backed by EventBus."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

from assistant_agent.agent.orchestrator import TurnResult
from assistant_agent.agent.runs import ResourcePoolBusyError
from assistant_agent.llm import LocalLLMUnavailableError

from ..auth import extract_bearer_token, is_allowed_host, is_allowed_origin, verify_token
from ..context import ApiContext
from ..uds_auth import is_trusted_uds_scope
from .sessions import _resolve_session_run_pool


def build_ws_router(ctx: ApiContext) -> APIRouter:
    """Build APIRouter serving /ws/events and /ws/sessions/{session_id}."""
    router = APIRouter()
    _state = ctx.get_state

    @router.websocket("/ws/events")
    async def global_events_websocket(websocket: WebSocket) -> None:
        trusted_uds = is_trusted_uds_scope(websocket.scope)
        if (
            not trusted_uds and not is_allowed_host(websocket.headers.get("host"), ctx.daemon_port)
        ) or not is_allowed_origin(websocket.headers.get("origin"), ctx.daemon_port):
            await websocket.close(code=4403, reason="Forbidden host or origin")
            return
        if not trusted_uds:
            candidate_token = websocket.query_params.get("token") or extract_bearer_token(
                websocket.headers.get("authorization")
            )
            if not verify_token(candidate_token, ctx.api_token):
                await websocket.close(code=4401, reason="Unauthorized")
                return

        await websocket.accept()
        send_lock = asyncio.Lock()
        sub = ctx.event_bus.subscribe(global_events=True)

        async def _forward_bus() -> None:
            try:
                while True:
                    event = await sub.queue.get()
                    async with send_lock:
                        await websocket.send_json(event.to_wire_dict())
            except (asyncio.CancelledError, WebSocketDisconnect, RuntimeError):
                return

        forward_task = asyncio.create_task(_forward_bus(), name="ws-global-events")
        try:
            while True:
                raw_msg = await websocket.receive_text()
                with suppress(ValueError):
                    parsed = json.loads(raw_msg)
                    if isinstance(parsed, dict) and parsed.get("type") == "ping":
                        async with send_lock:
                            await websocket.send_json({"type": "pong"})
        except WebSocketDisconnect:
            return
        finally:
            sub.close()
            forward_task.cancel()
            with suppress(asyncio.CancelledError):
                await forward_task

    @router.websocket("/ws/sessions/{session_id}")
    async def session_websocket(websocket: WebSocket, session_id: str) -> None:
        trusted_uds = is_trusted_uds_scope(websocket.scope)
        if (
            not trusted_uds and not is_allowed_host(websocket.headers.get("host"), ctx.daemon_port)
        ) or not is_allowed_origin(websocket.headers.get("origin"), ctx.daemon_port):
            await websocket.close(code=4403, reason="Forbidden host or origin")
            return
        if not trusted_uds:
            candidate_token = websocket.query_params.get("token") or extract_bearer_token(
                websocket.headers.get("authorization")
            )
            if not verify_token(candidate_token, ctx.api_token):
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
            ctx.event_bus.publish(event_type, payload, session_id=target_sid)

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

        sub = ctx.event_bus.subscribe(global_events=True, session_ids={session_id})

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
                    await st.run_manager.stop_run(session_id, reason="user_stop")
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
                        "xhigh",
                        "off",
                        "on",
                    }:
                        await _send_event(
                            "error",
                            {
                                "detail": (
                                    "reasoning_effort must be 'low', 'medium', 'high', "
                                    "'xhigh', 'off', or 'on'"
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
                    raw_workspace_trusted = data.get("workspace_trusted")
                    if raw_workspace_trusted is not None and not isinstance(
                        raw_workspace_trusted, bool
                    ):
                        await _send_event(
                            "error",
                            {"detail": "workspace_trusted must be a boolean"},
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
                        _workspace_trusted: bool | None = raw_workspace_trusted,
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
                            workspace_trusted=_workspace_trusted,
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
                        from assistant_agent.storage import ApprovalStatus
                        from assistant_agent.utils import is_web_llm_model_id

                        ap = st.db.get_approval(approval_id)
                        use_run_manager = (
                            ap is not None
                            and ap.session_id is not None
                            and ap.status is ApprovalStatus.PENDING
                            and ap.consumed_at is None
                            and not ap.requires_send_pin
                            and decision
                            in {
                                "approved",
                                "approve",
                                "allow_once",
                                "always_allow",
                                "request_changes",
                            }
                        )
                        if use_run_manager and ap is not None and ap.session_id is not None:
                            req_model: str | None = None
                            with suppress(ValueError):
                                prev_obj = json.loads(ap.payload_preview_json or "{}")
                                if isinstance(prev_obj, dict) and isinstance(
                                    prev_obj.get("model_profile"), str
                                ):
                                    cand = prev_obj["model_profile"].strip()
                                    if cand:
                                        req_model = cand
                            if req_model is None:
                                sess = st.db.get_session(ap.session_id)
                                if sess is not None:
                                    if sess.last_model_id and not is_web_llm_model_id(
                                        sess.last_model_id
                                    ):
                                        req_model = sess.last_model_id
                                    else:
                                        req_model = sess.model_profile
                            res_pool: str | None = None
                            with suppress(HTTPException):
                                res_pool = _resolve_session_run_pool(st, ap.session_id, req_model)
                            if res_pool is not None:

                                async def _ap_runner(
                                    on_event: Callable[[str, dict[str, Any]], Awaitable[None]],
                                    *,
                                    _aid: str = approval_id,
                                    _dec: str = decision,
                                    _by: str = str(approved_by),
                                    _pin: str | None = raw_send_pin,
                                    _sha: str | None = raw_payload_sha256,
                                    _fb: str | None = raw_feedback,
                                ) -> Any:
                                    return await st.orchestrator.resolve_approval(
                                        _aid,
                                        _dec,
                                        approved_by=_by,
                                        send_pin=_pin,
                                        expected_payload_sha256=_sha,
                                        feedback=_fb,
                                        on_event=on_event,
                                    )

                                st.run_manager.check_available(ap.session_id, res_pool)
                                st.run_manager.start_run(
                                    session_id=ap.session_id,
                                    resource_pool=res_pool,
                                    runner=_ap_runner,
                                )
                                continue
                        await st.orchestrator.resolve_approval(
                            approval_id,
                            decision,
                            approved_by=str(approved_by),
                            send_pin=raw_send_pin,
                            expected_payload_sha256=raw_payload_sha256,
                            feedback=raw_feedback,
                            on_event=_bus_emit,
                        )
                    except ResourcePoolBusyError as exc:
                        await _send_event("error", exc.to_detail() | {"detail": exc.message})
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

    return router
