"""Background chat run manager with resource-pool locking, cancellation, and live event replay."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from assistant_agent.llm import LocalLLMUnavailableError
from assistant_agent.storage import Database, MessageRecord
from assistant_agent.utils import utc_now_iso as _utc_now_iso

if TYPE_CHECKING:
    from assistant_agent.api.event_bus import EventBus

RunLane = Literal["local", "cloud"]
RunStatus = Literal["running", "completed", "awaiting_approval", "paused", "stopped", "error"]
DEFAULT_MAX_CONCURRENT_LOCAL_RUNS = 1
DEFAULT_MAX_CONCURRENT_CLOUD_RUNS = 8


def resolve_run_lane(resource_pool: str | None = None, *, model_id: str | None = None) -> RunLane:
    """Deterministically map a model ID or resource pool to 'local' or 'cloud' lane."""
    if isinstance(model_id, str):
        cleaned_model = model_id.strip()
        if cleaned_model.startswith("cloud:") or cleaned_model.startswith("web_llm"):
            return "cloud"
    cleaned_pool = (resource_pool or "").strip().lower()
    if cleaned_pool in {"", "local_gpu", "local"}:
        return "local"
    return "cloud"


RunPhase = Literal[
    "thinking",
    "reading_file",
    "editing_file",
    "running_command",
    "running_tool",
    "awaiting_approval",
]

DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 15.0

_READING_TOOLS = frozenset(
    {
        "coding.code_read",
        "coding.code_glob",
        "coding.code_grep",
        "coding__code_read",
        "coding__code_glob",
        "coding__code_grep",
    }
)
_EDITING_TOOLS = frozenset(
    {
        "coding.code_write",
        "coding.code_edit",
        "coding.code_mkdir",
        "coding__code_write",
        "coding__code_edit",
        "coding__code_mkdir",
        "files_rag.write_or_edit_file",
    }
)
_COMMAND_TOOLS = frozenset(
    {
        "coding.code_run",
        "coding.code_bg_start",
        "coding.code_bg_status",
        "coding.code_bg_stop",
        "coding__code_run",
        "coding__code_bg_start",
        "coding__code_bg_status",
        "coding__code_bg_stop",
    }
)


def classify_tool_phase(tool_name: str) -> RunPhase:
    """Map a tool name to an activity-aware heartbeat phase label."""
    norm = (tool_name or "").strip().lower()
    if norm in _READING_TOOLS or (norm.startswith("files_rag.") and "read" in norm):
        return "reading_file"
    if norm in _EDITING_TOOLS or (
        norm.startswith("files_rag.") and ("write" in norm or "edit" in norm)
    ):
        return "editing_file"
    if norm in _COMMAND_TOOLS:
        return "running_command"
    return "running_tool"


def _extract_phase_detail(tool_name: str, arguments: Any) -> str:
    """Extract a concise human-readable detail string for heartbeat status."""
    clean_name = (tool_name or "").strip()
    if isinstance(arguments, Mapping):
        for key in ("path", "file_path", "command", "pattern"):
            val = arguments.get(key)
            if isinstance(val, str) and val.strip():
                snippet = " ".join(val.strip().split())
                if len(snippet) > 80:
                    snippet = snippet[:77] + "..."
                return f"{clean_name}: {snippet}" if clean_name else snippet
    return clean_name


class ResourcePoolBusyError(RuntimeError):
    """Raised when a session or shared resource pool/lane already has an active run."""

    def __init__(
        self,
        *,
        code: str,
        active_session_id: str,
        active_run_id: str,
        resource_pool: str,
        message: str,
        active_session_title: str | None = None,
        lane: RunLane = "local",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.active_session_id = active_session_id
        self.active_session_title = active_session_title
        self.active_run_id = active_run_id
        self.resource_pool = resource_pool
        self.lane = lane
        self.message = message

    def to_detail(self) -> dict[str, Any]:
        """Return structured HTTP 409 conflict payload."""
        return {
            "code": self.code,
            "active_session_id": self.active_session_id,
            "active_session_title": self.active_session_title,
            "active_run_id": self.active_run_id,
            "resource_pool": self.resource_pool,
            "lane": self.lane,
            "message": self.message,
        }


class LocalLaneBusyError(ResourcePoolBusyError):
    """Raised when a second session requests the exclusive local GPU lane."""

    def __init__(
        self,
        *,
        active_session_id: str,
        active_session_title: str | None,
        active_run_id: str,
        resource_pool: str = "local_gpu",
        message: str | None = None,
    ) -> None:
        title = (active_session_title or "").strip() or active_session_id
        resolved_msg = message or (
            f"A local model run is already active in '{title}'. Please wait for it to finish "
            "before starting another local run, or switch this chat to a cloud model."
        )
        super().__init__(
            code="local_lane_busy",
            active_session_id=active_session_id,
            active_session_title=active_session_title,
            active_run_id=active_run_id,
            resource_pool=resource_pool,
            lane="local",
            message=resolved_msg,
        )


@dataclass(slots=True)
class ManagedRun:
    """In-memory state and live event buffer for an active or recently finished turn."""

    run_id: str
    session_id: str
    resource_pool: str
    lane: RunLane = "local"
    session_title: str | None = None
    workspace_path: str | None = None
    status: RunStatus = "running"
    started_at: str = field(default_factory=_utc_now_iso)
    finished_at: str | None = None
    partial_content: str = ""
    partial_reasoning: str = ""
    tool_trace: list[dict[str, Any]] = field(default_factory=list)
    subagent_batches: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    task: asyncio.Task[Any] | None = None
    cancel_requested: bool = False
    _persist_partial: bool = True
    phase: RunPhase = "thinking"
    phase_detail: str = ""
    pause_reason: str | None = None
    stop_reason: str | None = None
    started_monotonic: float = field(default_factory=time.monotonic)
    last_activity_monotonic: float = field(default_factory=time.monotonic)
    _heartbeat_task: asyncio.Task[None] | None = None
    result: Any | None = None
    stopped_message: MessageRecord | None = None
    error_detail: str | None = None
    error_status_code: int | None = None
    _error_exc: BaseException | None = None
    _last_reasoning_step: int | None = None
    _subscribers: set[asyncio.Queue[dict[str, Any] | None]] = field(default_factory=set)

    def snapshot(self, *, include_events: bool = False) -> dict[str, Any]:
        """Return a serializable snapshot of the run state."""
        data: dict[str, Any] = {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "session_title": self.session_title,
            "resource_pool": self.resource_pool,
            "lane": self.lane,
            "workspace_path": self.workspace_path,
            "status": self.status,
            "phase": self.phase,
            "phase_detail": self.phase_detail,
            "pause_reason": self.pause_reason,
            "elapsed_ms": max(0, int((time.monotonic() - self.started_monotonic) * 1000)),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "partial_content": self.partial_content,
            "partial_reasoning": self.partial_reasoning,
            "tool_trace": list(self.tool_trace),
            "subagent_batches": list(self.subagent_batches),
        }
        if include_events:
            data["events"] = list(self.events)
        return data

    def handle_event(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        event_id: int | None = None,
    ) -> None:
        """Buffer an orchestrator lifecycle event and fan out to live subscribers."""
        event: dict[str, Any] = {"type": event_type}
        if event_id is not None:
            event["event_id"] = event_id
        event.update(payload)
        if event_type != "run_heartbeat":
            self.events.append(event)

        if event_type in {
            "turn_started",
            "reasoning_chunk",
            "content_chunk",
            "tool_call_started",
            "tool_call_finished",
            "subagent_status",
            "browser_subagent_step",
            "run_activity",
        }:
            self.last_activity_monotonic = time.monotonic()

        if event_type == "turn_started":
            self.phase = "thinking"
            self.phase_detail = ""
        elif event_type == "reasoning_done":
            rc = payload.get("reasoning_content")
            if isinstance(rc, str):
                self.partial_reasoning = rc
        elif event_type == "reasoning_chunk":
            self.phase = "thinking"
            self.phase_detail = ""
            txt = payload.get("text")
            if isinstance(txt, str) and txt:
                raw_step = payload.get("step")
                step = (
                    raw_step
                    if isinstance(raw_step, int) and not isinstance(raw_step, bool)
                    else None
                )
                if not self.partial_reasoning:
                    self.partial_reasoning = txt
                elif (
                    step is not None
                    and self._last_reasoning_step is not None
                    and step != self._last_reasoning_step
                ):
                    self.partial_reasoning = f"{self.partial_reasoning}\n\n{txt}"
                else:
                    self.partial_reasoning += txt
                if step is not None:
                    self._last_reasoning_step = step
        elif event_type == "content_chunk":
            self.phase = "thinking"
            self.phase_detail = ""
            txt = payload.get("text")
            if isinstance(txt, str):
                self.partial_content += txt
        elif event_type == "assistant_message":
            content = payload.get("content")
            if isinstance(content, str):
                self.partial_content = content
            rc = payload.get("reasoning_content")
            if isinstance(rc, str) and rc:
                self.partial_reasoning = rc
            tt = payload.get("tool_trace")
            if isinstance(tt, list):
                self.tool_trace = list(tt)
        elif event_type == "tool_call_started":
            call_id = str(payload.get("call_id") or "")
            tool_name = str(payload.get("tool_name") or "")
            self.phase = classify_tool_phase(tool_name)
            self.phase_detail = _extract_phase_detail(tool_name, payload.get("arguments"))
            entry = {
                "call_id": call_id,
                "tool_name": tool_name,
                "arguments": payload.get("arguments"),
                "output": None,
                "tier": "pending",
                "decision": "pending",
                "duration_ms": None,
                "status": "running",
            }
            self.tool_trace.append(entry)
        elif event_type == "tool_call_finished":
            self.phase = "thinking"
            self.phase_detail = ""
            call_id = str(payload.get("call_id") or "")
            finished_entry = {
                "call_id": call_id,
                "tool_name": str(payload.get("tool_name") or ""),
                "arguments": payload.get("arguments"),
                "output": payload.get("output"),
                "tier": str(payload.get("tier") or "unknown"),
                "decision": str(payload.get("decision") or "unknown"),
                "duration_ms": payload.get("duration_ms"),
                "status": str(payload.get("status") or "completed"),
            }
            replaced = False
            for idx, existing in enumerate(self.tool_trace):
                if call_id and existing.get("call_id") == call_id:
                    self.tool_trace[idx] = finished_entry
                    replaced = True
                    break
            if not replaced:
                self.tool_trace.append(finished_entry)
        elif event_type == "subagent_batch_started":
            batch_id = str(payload.get("batch_id") or "")
            raw_tasks = payload.get("tasks")
            runs_list = (
                [dict(item) for item in raw_tasks if isinstance(item, dict)]
                if isinstance(raw_tasks, list)
                else []
            )
            self.subagent_batches.append(
                {
                    "batch_id": batch_id,
                    "status": "running",
                    "runs": runs_list,
                }
            )
        elif event_type == "subagent_status":
            batch_id = str(payload.get("batch_id") or "")
            subagent_id = str(payload.get("subagent_id") or "")
            for batch in self.subagent_batches:
                if batch.get("batch_id") != batch_id:
                    continue
                runs = batch.setdefault("runs", [])
                updated_run = {
                    "subagent_id": subagent_id,
                    "slot_index": payload.get("slot_index"),
                    "role": payload.get("role"),
                    "status": payload.get("status"),
                    "model": payload.get("model"),
                    "provider_id": payload.get("provider_id"),
                    "key_id": payload.get("key_id"),
                    "key_label": payload.get("key_label"),
                    "pending_approval_id": payload.get("pending_approval_id"),
                    "summary": payload.get("summary"),
                    "error": payload.get("error"),
                    "duration_ms": payload.get("duration_ms"),
                }
                replaced = False
                for idx, existing in enumerate(runs):
                    if subagent_id and existing.get("subagent_id") == subagent_id:
                        merged = dict(existing)
                        merged.update({k: v for k, v in updated_run.items() if v is not None})
                        runs[idx] = merged
                        replaced = True
                        break
                if not replaced:
                    runs.append(updated_run)
                break
        elif event_type == "approval_required":
            self.phase = "awaiting_approval"
            self.phase_detail = str(payload.get("tool_name") or "")
        elif event_type == "run_paused":
            raw_reason = payload.get("reason")
            self.pause_reason = str(raw_reason) if raw_reason else self.pause_reason
        elif event_type == "subagent_batch_completed":
            batch_id = str(payload.get("batch_id") or "")
            for batch in self.subagent_batches:
                if batch.get("batch_id") == batch_id:
                    batch["status"] = str(payload.get("status") or "completed")
                    break

        for queue in list(self._subscribers):
            queue.put_nowait(event)

    def finish_subscribers(self) -> None:
        """Signal end-of-stream to all currently attached subscribers."""
        for queue in list(self._subscribers):
            queue.put_nowait(None)


class RunManager:
    """Manages decoupled background chat runs with lane-based locking and live reattach."""

    def __init__(
        self,
        db: Database,
        *,
        event_bus: EventBus | None = None,
        heartbeat_interval_seconds: float = DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
        max_concurrent_local_runs: int = DEFAULT_MAX_CONCURRENT_LOCAL_RUNS,
        max_concurrent_cloud_runs: int = DEFAULT_MAX_CONCURRENT_CLOUD_RUNS,
    ) -> None:
        self._db = db
        self._event_bus = event_bus
        self._heartbeat_interval_seconds = max(0.01, float(heartbeat_interval_seconds))
        self._max_concurrent_local_runs = max(1, int(max_concurrent_local_runs))
        self._max_concurrent_cloud_runs = max(1, int(max_concurrent_cloud_runs))
        self._active_by_session: dict[str, ManagedRun] = {}
        self._active_by_lane: dict[RunLane, set[str]] = {"local": set(), "cloud": set()}
        self._lane_waiters: dict[RunLane, list[asyncio.Future[None]]] = {"local": [], "cloud": []}
        self._latest_by_session: dict[str, ManagedRun] = {}

    def get_active_runs(self) -> list[ManagedRun]:
        """Return all currently running ManagedRun instances."""
        return [run for run in self._active_by_session.values() if run.status == "running"]

    def get_active_run(self, session_id: str) -> ManagedRun | None:
        """Return the currently running ManagedRun for a session, if any."""
        run = self._active_by_session.get(session_id)
        if run is not None and run.status == "running":
            return run
        return None

    def get_latest_run(self, session_id: str) -> ManagedRun | None:
        """Return the active or most recent ManagedRun for a session, if any."""
        return self._active_by_session.get(session_id) or self._latest_by_session.get(session_id)

    def _wake_next_waiter(self, lane: RunLane) -> None:
        waiters = self._lane_waiters[lane]
        while waiters:
            fut = waiters.pop(0)
            if not fut.done():
                fut.set_result(None)
                return

    def _lookup_session_meta(self, session_id: str) -> tuple[str | None, str | None]:
        with suppress(Exception):
            sess = self._db.get_session(session_id)
            if sess is not None:
                return getattr(sess, "title", None), getattr(sess, "workspace_path", None)
        return None, None

    def check_available(
        self,
        session_id: str,
        resource_pool: str,
        *,
        lane: RunLane | None = None,
    ) -> None:
        """Raise ResourcePoolBusyError if the session or target lane cannot start a run."""
        eff_lane: RunLane = lane or resolve_run_lane(resource_pool)
        active_sess = self.get_active_run(session_id)
        if active_sess is not None:
            raise ResourcePoolBusyError(
                code="session_run_active",
                active_session_id=active_sess.session_id,
                active_session_title=active_sess.session_title,
                active_run_id=active_sess.run_id,
                resource_pool=active_sess.resource_pool,
                lane=active_sess.lane,
                message=f"Session {session_id} already has an active run ({active_sess.run_id}).",
            )

        active_lane_sids = [
            sid
            for sid in self._active_by_lane[eff_lane]
            if (r := self._active_by_session.get(sid)) is not None and r.status == "running"
        ]
        if eff_lane == "local" and len(active_lane_sids) >= self._max_concurrent_local_runs:
            owner = self._active_by_session[active_lane_sids[0]]
            raise LocalLaneBusyError(
                active_session_id=owner.session_id,
                active_session_title=owner.session_title,
                active_run_id=owner.run_id,
                resource_pool=owner.resource_pool,
            )
        if eff_lane == "cloud" and len(active_lane_sids) >= self._max_concurrent_cloud_runs:
            owner = self._active_by_session[active_lane_sids[0]]
            raise ResourcePoolBusyError(
                code="cloud_lane_busy",
                active_session_id=owner.session_id,
                active_session_title=owner.session_title,
                active_run_id=owner.run_id,
                resource_pool=owner.resource_pool,
                lane="cloud",
                message=(
                    f"Maximum concurrent cloud runs ({self._max_concurrent_cloud_runs}) reached. "
                    "Please wait for an active cloud run to finish."
                ),
            )

    async def acquire_lane(
        self,
        *,
        session_id: str,
        resource_pool: str,
        lane: RunLane | None = None,
        wait_if_busy: bool = False,
        timeout: float | None = None,
    ) -> RunLane:
        """Check or wait for lane capacity (used by Phase 22 scheduled tasks when wait_if_busy)."""
        eff_lane: RunLane = lane or resolve_run_lane(resource_pool)
        deadline = (time.monotonic() + timeout) if timeout is not None else None
        while True:
            try:
                self.check_available(session_id, resource_pool, lane=eff_lane)
                return eff_lane
            except ResourcePoolBusyError as exc:
                if not wait_if_busy or exc.code == "session_run_active":
                    raise
                loop = asyncio.get_running_loop()
                waiter: asyncio.Future[None] = loop.create_future()
                self._lane_waiters[eff_lane].append(waiter)
                try:
                    if deadline is None:
                        await waiter
                    else:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError(f"Timed out waiting for {eff_lane} lane") from exc
                        await asyncio.wait_for(waiter, timeout=remaining)
                finally:
                    if waiter in self._lane_waiters[eff_lane]:
                        self._lane_waiters[eff_lane].remove(waiter)

    async def start_run_with_lease(
        self,
        *,
        session_id: str,
        resource_pool: str,
        runner: Callable[[Callable[[str, dict[str, Any]], Awaitable[None]]], Awaitable[Any]],
        lane: RunLane | None = None,
        wait_if_busy: bool = False,
        timeout: float | None = None,
        session_title: str | None = None,
        workspace_path: str | None = None,
    ) -> ManagedRun:
        """Acquire a lane lease (optionally waiting) and start a background run."""
        eff_lane = await self.acquire_lane(
            session_id=session_id,
            resource_pool=resource_pool,
            lane=lane,
            wait_if_busy=wait_if_busy,
            timeout=timeout,
        )
        return self.start_run(
            session_id=session_id,
            resource_pool=resource_pool,
            runner=runner,
            lane=eff_lane,
            session_title=session_title,
            workspace_path=workspace_path,
        )

    def start_run(
        self,
        *,
        session_id: str,
        resource_pool: str,
        runner: Callable[[Callable[[str, dict[str, Any]], Awaitable[None]]], Awaitable[Any]],
        lane: RunLane | None = None,
        session_title: str | None = None,
        workspace_path: str | None = None,
    ) -> ManagedRun:
        """Acquire lane/session locks and launch a background asyncio.Task for the run."""
        eff_lane: RunLane = lane or resolve_run_lane(resource_pool)
        self.check_available(session_id, resource_pool, lane=eff_lane)

        if session_title is None or workspace_path is None:
            db_title, db_ws = self._lookup_session_meta(session_id)
            if session_title is None:
                session_title = db_title
            if workspace_path is None:
                workspace_path = db_ws

        run = ManagedRun(
            run_id=str(uuid.uuid4()),
            session_id=session_id,
            resource_pool=resource_pool,
            lane=eff_lane,
            session_title=session_title,
            workspace_path=workspace_path,
        )
        self._active_by_session[session_id] = run
        self._latest_by_session[session_id] = run
        self._active_by_lane[eff_lane].add(session_id)

        if self._event_bus is not None:
            self._event_bus.publish(
                "run_started",
                {
                    "session_id": session_id,
                    "session_title": run.session_title,
                    "run_id": run.run_id,
                    "lane": run.lane,
                    "resource_pool": run.resource_pool,
                    "workspace_path": run.workspace_path,
                    "status": "running",
                    "started_at": run.started_at,
                },
                session_id=session_id,
            )

        async def _on_event(event_type: str, payload: dict[str, Any]) -> None:
            event_id: int | None = None
            if self._event_bus is not None:
                bus_ev = self._event_bus.publish(
                    event_type,
                    payload,
                    session_id=session_id,
                )
                event_id = bus_ev.seq
            run.handle_event(event_type, payload, event_id=event_id)

        if self._event_bus is not None:
            _on_event._publishes_to_event_bus = True  # type: ignore[attr-defined]

        async def _heartbeat_loop() -> None:
            try:
                while run.status == "running":
                    await asyncio.sleep(self._heartbeat_interval_seconds)
                    if run.status != "running":
                        break
                    await _on_event(
                        "run_heartbeat",
                        {
                            "session_id": session_id,
                            "run_id": run.run_id,
                            "phase": run.phase,
                            "detail": run.phase_detail,
                            "elapsed_ms": max(
                                0, int((time.monotonic() - run.started_monotonic) * 1000)
                            ),
                        },
                    )
            except asyncio.CancelledError:
                return

        async def _execute() -> Any:
            run._heartbeat_task = asyncio.create_task(
                _heartbeat_loop(),
                name=f"chat-run-hb-{run.run_id[:8]}",
            )
            try:
                result = await runner(_on_event)
                run.result = result
                run.status = getattr(result, "status", "completed")
                pause_reason = getattr(result, "pause_reason", None)
                if pause_reason:
                    run.pause_reason = str(pause_reason)
                if run.status == "paused":
                    run.stopped_message = getattr(result, "assistant_message", None)
                run.finished_at = _utc_now_iso()
                return result
            except asyncio.CancelledError:
                run.status = "stopped"
                run.finished_at = _utc_now_iso()
                stop_reason = run.stop_reason or "user_stop"
                stop_message = "Stopped by user — send a message to continue."
                has_partial = bool(
                    run.partial_content.strip() or run.partial_reasoning.strip() or run.tool_trace
                )
                if has_partial and run._persist_partial:
                    persisted_content = (
                        run.partial_content
                        if run.partial_content.strip()
                        else ("[Stopped by user]" if run.cancel_requested else "[Paused]")
                    )
                    persisted_reasoning = run.partial_reasoning.strip() or None
                    msg = self._db.add_message(
                        session_id,
                        "assistant",
                        persisted_content,
                        reasoning_content=persisted_reasoning,
                        tool_trace=run.tool_trace or None,
                        stopped=True,
                    )
                    run.stopped_message = msg
                    await _on_event(
                        "run_stopped",
                        {
                            "session_id": session_id,
                            "run_id": run.run_id,
                            "message_id": msg.id,
                            "content": msg.content,
                            "reasoning_content": msg.reasoning_content,
                            "tool_trace": list(run.tool_trace),
                            "reason": stop_reason,
                            "message": stop_message,
                            "stopped": True,
                        },
                    )
                elif run._persist_partial:
                    await _on_event(
                        "run_stopped",
                        {
                            "session_id": session_id,
                            "run_id": run.run_id,
                            "message_id": None,
                            "reason": stop_reason,
                            "message": stop_message,
                            "stopped": True,
                        },
                    )
                raise
            except LocalLLMUnavailableError as exc:
                run.status = "error"
                run.error_detail = str(exc)
                run.error_status_code = 503
                run._error_exc = exc
                run.finished_at = _utc_now_iso()
                await _on_event("error", {"session_id": session_id, "detail": str(exc)})
                raise
            except KeyError as exc:
                run.status = "error"
                run.error_detail = str(exc)
                run.error_status_code = 404
                run._error_exc = exc
                run.finished_at = _utc_now_iso()
                await _on_event("error", {"session_id": session_id, "detail": str(exc)})
                raise
            except ValueError as exc:
                run.status = "error"
                run.error_detail = str(exc)
                run.error_status_code = 400
                run._error_exc = exc
                run.finished_at = _utc_now_iso()
                await _on_event("error", {"session_id": session_id, "detail": str(exc)})
                raise
            except Exception as exc:
                run.status = "error"
                run.error_detail = str(exc)
                run.error_status_code = 500
                run._error_exc = exc
                run.finished_at = _utc_now_iso()
                await _on_event("error", {"session_id": session_id, "detail": str(exc)})
                raise
            finally:
                hb_task = run._heartbeat_task
                run._heartbeat_task = None
                if hb_task is not None and not hb_task.done():
                    hb_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await hb_task
                if self._active_by_session.get(session_id) is run:
                    del self._active_by_session[session_id]
                self._active_by_lane[eff_lane].discard(session_id)
                if self._event_bus is not None:
                    self._event_bus.publish(
                        "run_finished",
                        {
                            "session_id": session_id,
                            "session_title": run.session_title,
                            "run_id": run.run_id,
                            "lane": run.lane,
                            "resource_pool": run.resource_pool,
                            "workspace_path": run.workspace_path,
                            "status": run.status,
                            "finished_at": run.finished_at,
                        },
                        session_id=session_id,
                    )
                self._wake_next_waiter(eff_lane)
                run.finish_subscribers()

        run.task = asyncio.create_task(_execute(), name=f"chat-run-{run.run_id}")

        def _consume_unretrieved_exc(task: asyncio.Task[Any]) -> None:
            if not task.cancelled():
                task.exception()

        run.task.add_done_callback(_consume_unretrieved_exc)
        return run

    def subscribe(
        self, session_id: str
    ) -> tuple[ManagedRun, list[dict[str, Any]], asyncio.Queue[dict[str, Any] | None]] | None:
        """Attach a live subscriber queue to an active run and return buffered replay events."""
        run = self.get_active_run(session_id)
        if run is None:
            return None
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        replay = list(run.events)
        run._subscribers.add(queue)
        return run, replay, queue

    def subscribe_run(
        self, run: ManagedRun
    ) -> tuple[list[dict[str, Any]], asyncio.Queue[dict[str, Any] | None]]:
        """Attach a live subscriber queue to a specific ManagedRun instance."""
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        replay = list(run.events)
        if run.status == "running":
            run._subscribers.add(queue)
        else:
            queue.put_nowait(None)
        return replay, queue

    @staticmethod
    def unsubscribe(run: ManagedRun, queue: asyncio.Queue[dict[str, Any] | None]) -> None:
        """Detach a subscriber queue without affecting the background task."""
        run._subscribers.discard(queue)

    async def await_run(self, run: ManagedRun) -> Any:
        """Await run completion via asyncio.shield so client disconnect does not cancel it."""
        if run.task is None:
            return run.result
        try:
            return await asyncio.shield(run.task)
        except asyncio.CancelledError:
            if run.cancel_requested or run.status == "stopped":
                return None
            raise

    async def stop_run(
        self,
        session_id: str,
        *,
        reason: str = "user_stop",
        persist_partial: bool = True,
    ) -> tuple[bool, ManagedRun | None]:
        """Cancel the active run for session_id idempotently and wait for lock release."""
        run = self.get_active_run(session_id)
        if run is None or run.task is None:
            return False, self.get_latest_run(session_id)

        run.cancel_requested = True
        run.stop_reason = reason
        run._persist_partial = persist_partial
        run.task.cancel()
        try:
            await run.task
        except asyncio.CancelledError:
            pass
        except Exception:
            pass
        return True, run

    async def shutdown(self) -> None:
        """Cancel all active background runs cleanly on daemon shutdown."""
        for sid in list(self._active_by_session.keys()):
            await self.stop_run(sid)
