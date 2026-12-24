"""Multi-step DAG workflow executor with lane queuing and unattended approval policies."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from assistant_agent.agent.runs import RunLane, RunManager, resolve_run_lane
from assistant_agent.coding.policy_store import is_path_within_allowed_dirs, validate_workspace_path
from assistant_agent.storage import (
    ApprovalStatus,
    AutomationRecord,
    AutomationRunRecord,
    AutomationStepRunRecord,
    Database,
)

from .delivery import AutomationDeliveryService
from .schedule import render_step_prompt

if TYPE_CHECKING:
    from assistant_agent.api.event_bus import EventBus

logger = logging.getLogger(__name__)

MAX_STEP_OUTPUT_CHARS = 65536
MAX_RUN_SUMMARY_CHARS = 8192
MAX_CHAIN_DEPTH = 10

ChainTriggerCallback = Callable[[str, str, int], Awaitable[None]]


def _bound_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 24] + "\n... [output truncated]"


def _safe_parse_steps(steps_json: str) -> list[dict[str, Any]]:
    try:
        parsed = json.loads(steps_json or "[]")
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    return [dict(item) for item in parsed if isinstance(item, dict)]


def _extract_turn_output(turn: Any) -> str:
    msg = getattr(turn, "assistant_message", None)
    content = getattr(msg, "content", None)
    if isinstance(content, str):
        return content
    return ""


class AutomationWorkflowEngine:
    """Executes single-step tasks and multi-step DAG workflows via RunManager & Orchestrator."""

    def __init__(
        self,
        *,
        db: Database,
        orchestrator: Any,
        run_manager: RunManager,
        event_bus: EventBus,
        delivery: AutomationDeliveryService,
        coding_policy_store: Any | None = None,
        policy_engine: Any | None = None,
        retry_backoff_seconds: float = 2.0,
        chain_trigger: ChainTriggerCallback | None = None,
    ) -> None:
        self._db = db
        self._orchestrator = orchestrator
        self._run_manager = run_manager
        self._event_bus = event_bus
        self._delivery = delivery
        self._coding_policy_store = coding_policy_store
        self._policy_engine = policy_engine
        self._retry_backoff_seconds = max(0.0, float(retry_backoff_seconds))
        self._chain_trigger = chain_trigger
        # Track active session IDs and pending approvals per run_id for clean cancellation.
        self._active_sessions_by_run: dict[str, set[str]] = {}
        self._cancelled_runs: set[str] = set()

    def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        self._event_bus.publish(event_type, payload, scope="global")

    def _resolve_step_lane_and_model(
        self,
        automation: AutomationRecord,
        step: dict[str, Any],
    ) -> tuple[str, RunLane]:
        default_profile = getattr(
            getattr(self._orchestrator, "config", None), "default_profile", "primary"
        )
        model_id = (
            (step.get("model") or "").strip()
            or (automation.default_model or "").strip()
            or str(default_profile)
        )
        resource_pool = "local_gpu"
        try:
            profile, _ = self._orchestrator.resolve_model_profile(model_id)
            resource_pool = str(getattr(profile, "resource_pool", "local_gpu") or "local_gpu")
        except Exception:
            pass
        lane = resolve_run_lane(resource_pool, model_id=model_id)
        return model_id, lane

    def _resolve_effective_approval_policy(
        self,
        automation: AutomationRecord,
        *,
        coding_mode: str,
        workspace_path: str | None,
    ) -> Literal["read_only_safe", "pause_and_notify", "scoped_workspace_auto_apply"]:
        policy = automation.approval_policy
        if policy == "scoped_workspace_auto_apply":
            if coding_mode != "code" or not workspace_path or not workspace_path.strip():
                logger.warning(
                    "Downgrading automation %s approval_policy to read_only_safe: "
                    "requires coding_mode='code' and workspace_path",
                    automation.id,
                )
                return "read_only_safe"
            if self._coding_policy_store is not None:
                cfg = self._coding_policy_store.get()
                home_dir = getattr(self._policy_engine, "_home_dir", None)
                repo_root = getattr(self._policy_engine, "_repo_root", None)
                try:
                    resolved = validate_workspace_path(
                        workspace_path,
                        protected_dirs=cfg.protected_directories,
                        home_dir=home_dir,
                        repo_root=repo_root,
                    )
                except (PermissionError, ValueError):
                    logger.warning(
                        "Downgrading automation %s approval_policy to read_only_safe: "
                        "workspace_path %r is invalid or protected",
                        automation.id,
                        workspace_path,
                    )
                    return "read_only_safe"
                if not is_path_within_allowed_dirs(
                    Path(resolved),
                    cfg.allowed_directories,
                    protected_dirs=cfg.protected_directories,
                    home_dir=home_dir,
                    repo_root=repo_root,
                ):
                    logger.warning(
                        "Downgrading automation %s approval_policy to read_only_safe: "
                        "workspace_path %r is not in allowed_directories",
                        automation.id,
                        resolved,
                    )
                    return "read_only_safe"
            return "scoped_workspace_auto_apply"
        if policy == "pause_and_notify":
            return "pause_and_notify"
        return "read_only_safe"

    def _emit_step_updated(
        self, run: AutomationRunRecord, step_rec: AutomationStepRunRecord
    ) -> None:
        self._publish(
            "automation_step_updated",
            {
                "run_id": run.id,
                "automation_id": run.automation_id,
                "step_id": step_rec.step_id,
                "step_name": step_rec.step_name,
                "step_index": step_rec.step_index,
                "status": step_rec.status,
                "lane": step_rec.lane,
                "model_used": step_rec.model_used,
                "attempt": step_rec.attempt,
                "error": step_rec.error,
                "finished_at": step_rec.finished_at,
            },
        )

    def _record_run_summary_in_backing_session(
        self,
        *,
        automation: AutomationRecord,
        run: AutomationRunRecord,
        steps: list[dict[str, Any]],
        step_outputs: dict[str, str],
        step_errors: dict[str, str],
        status: str,
        multi_step: bool,
    ) -> None:
        if not run.session_id:
            return
        if not multi_step and len(self._db.get_messages(run.session_id)) > 0:
            # Single-step tasks execute directly inside the primary hidden session.
            return
        lines = [
            f"Automation: {automation.name}",
            f"Trigger: {run.trigger_type} | Status: {status}",
        ]
        for step in steps:
            sid = str(step.get("id") or "")
            sname = str(step.get("name") or sid)
            lines.append(f"\n### {sname} (`{sid}`)")
            if sid in step_outputs and step_outputs[sid].strip():
                lines.append(step_outputs[sid].strip())
            elif sid in step_errors:
                lines.append(f"Error: {step_errors[sid]}")
            else:
                lines.append("(no output)")
        content = _bound_text("\n".join(lines), MAX_STEP_OUTPUT_CHARS)
        with suppress(Exception):
            self._db.add_message(
                run.session_id,
                "assistant",
                content,
            )

    def _build_run_summary(
        self,
        steps: list[dict[str, Any]],
        step_outputs: dict[str, str],
        step_errors: dict[str, str],
        step_statuses: dict[str, str],
    ) -> str:
        # Prefer last completed step's output if non-empty; otherwise build compact rollup.
        for step in reversed(steps):
            sid = str(step.get("id") or "")
            if step_statuses.get(sid) == "completed" and step_outputs.get(sid, "").strip():
                return _bound_text(step_outputs[sid].strip(), MAX_RUN_SUMMARY_CHARS)
        parts: list[str] = []
        for step in steps:
            sid = str(step.get("id") or "")
            st = step_statuses.get(sid, "pending")
            if sid in step_errors:
                parts.append(f"{sid} ({st}): {step_errors[sid]}")
            else:
                parts.append(f"{sid} ({st})")
        return _bound_text("; ".join(parts), MAX_RUN_SUMMARY_CHARS)

    async def cancel_run_resources(self, run_id: str) -> None:
        """Stop active RunManager sub-runs and deny pending approvals for a cancelled run."""
        self._cancelled_runs.add(run_id)
        session_ids = list(self._active_sessions_by_run.get(run_id, ()))
        for sid in session_ids:
            with suppress(Exception):
                await self._run_manager.stop_run(
                    sid,
                    reason="automation_cancelled",
                    persist_partial=False,
                )
            for ap in self._db.list_pending_approvals(session_id=sid):
                with suppress(Exception):
                    resolved = self._db.resolve_approval(
                        ap.id,
                        ApprovalStatus.DENIED,
                        resolved_by="automation_cancelled",
                    )
                    self._publish(
                        "approval_resolved",
                        {
                            "approval_id": resolved.id,
                            "session_id": resolved.session_id,
                            "status": resolved.status.value,
                            "decision": "denied",
                            "tool_name": resolved.tool_name,
                        },
                    )

    async def _wait_for_approvals(
        self,
        *,
        automation: AutomationRecord,
        run: AutomationRunRecord,
        step_rec: AutomationStepRunRecord,
        step_session_id: str,
        pending_approvals: list[Any],
    ) -> tuple[str, str, str | None]:
        """Pause step until approval resolves or timeout_s expires.

        Returns (outcome, output_text, error_text) where outcome is:
          'completed' | 'failed' | 'timed_out' | 'cancelled'
        """
        timeout_s = max(1, int(automation.approval_timeout_s or 21600))
        deadline = time.monotonic() + float(timeout_s)
        current_pending = list(pending_approvals)

        while current_pending:
            ap = current_pending.pop(0)
            updated_step = self._db.update_automation_step_run(
                step_rec.id, status="awaiting_approval"
            )
            if updated_step is not None:
                self._emit_step_updated(run, updated_step)
            self._db.update_automation_run(run.id, status="awaiting_approval")

            preview_text = str(getattr(ap, "dry_run_preview", "") or "")
            tool_name = str(getattr(ap, "tool_name", "") or "tool")
            self._publish(
                "automation_approval_needed",
                {
                    "run_id": run.id,
                    "automation_id": automation.id,
                    "automation_name": automation.name,
                    "step_id": step_rec.step_id,
                    "step_name": step_rec.step_name,
                    "session_id": step_session_id,
                    "approval_id": ap.id,
                    "tool_name": tool_name,
                    "policy_tier": getattr(ap, "policy_tier", ""),
                    "dry_run_preview": preview_text,
                    "timeout_s": timeout_s,
                },
            )
            await self._delivery.notify_approval_needed(
                automation,
                run,
                step_name=step_rec.step_name,
                tool_name=tool_name,
                preview=preview_text,
            )

            sub = self._event_bus.subscribe(global_events=True, session_ids={step_session_id})
            try:
                resolved_event_status: str | None = None
                while True:
                    # Re-check DB in case approval resolved right before subscribing.
                    db_ap = self._db.get_approval(ap.id)
                    if db_ap is None:
                        resolved_event_status = "denied"
                        break
                    if db_ap.status is not ApprovalStatus.PENDING:
                        resolved_event_status = db_ap.status.value
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        resolved_event_status = "expired"
                        break
                    try:
                        ev = await asyncio.wait_for(sub.queue.get(), timeout=min(remaining, 1.0))
                    except TimeoutError:
                        continue
                    if (
                        ev.event_type == "approval_resolved"
                        and ev.payload.get("approval_id") == ap.id
                    ):
                        resolved_event_status = str(ev.payload.get("status") or "resolved")
                        break
            finally:
                sub.close()

            if run.id in self._cancelled_runs:
                return "cancelled", "", "Cancelled while awaiting approval"

            if resolved_event_status == "expired":
                with suppress(Exception):
                    still = self._db.get_approval(ap.id)
                    if still is not None and still.status is ApprovalStatus.PENDING:
                        expired = self._db.resolve_approval(
                            ap.id,
                            ApprovalStatus.EXPIRED,
                            resolved_by="automation_timeout",
                        )
                        self._publish(
                            "approval_resolved",
                            {
                                "approval_id": expired.id,
                                "session_id": expired.session_id,
                                "status": expired.status.value,
                                "decision": "expired",
                                "tool_name": expired.tool_name,
                            },
                        )
                return (
                    "timed_out",
                    "",
                    f"Approval {ap.id} timed out after {timeout_s}s",
                )

            if resolved_event_status in {"denied", "expired"}:
                return "failed", "", f"Approval {ap.id} was {resolved_event_status}"

            # Approved! Wait briefly for any RunManager resume task started by /approvals/resolve.
            active_run = self._run_manager.get_active_run(step_session_id)
            if active_run is not None:
                res = await self._run_manager.await_run(active_run)
                if res is not None:
                    next_pending = list(getattr(res, "pending_approvals", ()) or ())
                    if next_pending:
                        current_pending.extend(next_pending)
                        continue
                    out = _extract_turn_output(res)
                    if out:
                        return "completed", out, None

            # Check if any new pending approvals were created during resumption.
            more_pending = self._db.list_pending_approvals(session_id=step_session_id)
            if more_pending:
                current_pending.extend(more_pending)
                continue

        # Fall back to latest assistant message in the step session.
        msgs = self._db.get_messages(step_session_id)
        for msg in reversed(msgs):
            if msg.role == "assistant" and msg.content.strip():
                return "completed", msg.content, None
        return "completed", "", None

    async def _execute_single_step(
        self,
        *,
        automation: AutomationRecord,
        run: AutomationRunRecord,
        step: dict[str, Any],
        step_rec: AutomationStepRunRecord,
        step_outputs: dict[str, str],
        upstream_summary: str,
        multi_step: bool,
    ) -> tuple[str, str, str | None]:
        """Execute one step (with retry & lane queuing).

        Returns (final_status, output_text, error_text) where final_status is:
          'completed' | 'failed' | 'timed_out' | 'cancelled'
        """
        step_id = str(step.get("id") or "")
        step_name = str(step.get("name") or step_id)
        raw_prompt = str(step.get("prompt") or "")
        on_error = str(step.get("on_error") or "stop")
        max_retries = max(0, min(3, int(step.get("max_retries") or 0)))
        max_attempts = (1 + max_retries) if on_error == "retry" else 1

        model_id, lane = self._resolve_step_lane_and_model(automation, step)
        step_coding_mode = str(step.get("coding_mode") or automation.default_coding_mode or "ask")
        if step_coding_mode not in {"ask", "plan", "code"}:
            step_coding_mode = "ask"
        step_workspace = step.get("workspace_path")
        if not isinstance(step_workspace, str) or not step_workspace.strip():
            step_workspace = automation.default_workspace_path
        step_effort = str(
            step.get("reasoning_effort") or automation.default_reasoning_effort or "high"
        )
        if step_effort not in {"low", "medium", "high", "xhigh"}:
            step_effort = "high"
        step_mode_raw = str(step.get("mode") or automation.default_mode or "single")
        orch_mode: Literal["solo", "orchestrator"] = (
            "orchestrator" if step_mode_raw == "orchestrator" else "solo"
        )

        eff_policy = self._resolve_effective_approval_policy(
            automation,
            coding_mode=step_coding_mode,
            workspace_path=step_workspace,
        )
        perm_mode = "auto" if eff_policy == "scoped_workspace_auto_apply" else "request_review"
        auto_apply = eff_policy == "scoped_workspace_auto_apply"

        trigger_time_iso = datetime.fromtimestamp(run.started_at, tz=UTC).isoformat()
        rendered_prompt = render_step_prompt(
            raw_prompt,
            automation_name=automation.name,
            trigger_type=run.trigger_type,
            trigger_time_iso=trigger_time_iso,
            step_outputs=step_outputs,
            upstream_summary=upstream_summary,
        )

        use_temp_session = multi_step or not run.session_id
        step_session_id: str | None = None
        if use_temp_session:
            temp_sess = self._db.create_session(
                title=f"[Automation Step] {automation.name} / {step_name}"[:120],
                model_profile=model_id,
                last_model_id=model_id,
                mode=orch_mode,
                coding_mode=step_coding_mode,
                workspace_path=step_workspace,
                workspace_trusted=True,
                permission_mode=perm_mode,
                auto_apply_edits=auto_apply,
                reasoning_effort=step_effort,
                is_automation_hidden=True,
                automation_run_id=run.id,
            )
            step_session_id = temp_sess.id
        else:
            step_session_id = run.session_id
            assert step_session_id is not None
            self._db.update_session(
                step_session_id,
                model_profile=model_id,
                last_model_id=model_id,
                mode=orch_mode,
                coding_mode=step_coding_mode,
                workspace_path=step_workspace,
                workspace_trusted=True,
                permission_mode=perm_mode,
                auto_apply_edits=auto_apply,
                reasoning_effort=step_effort,
            )

        self._active_sessions_by_run.setdefault(run.id, set()).add(step_session_id)
        last_error: str | None = None

        try:
            for attempt in range(1, max_attempts + 1):
                if run.id in self._cancelled_runs:
                    return "cancelled", "", "Cancelled"

                queued_rec = self._db.update_automation_step_run(
                    step_rec.id,
                    status="queued",
                    lane=lane,
                    model_used=model_id,
                    attempt=attempt,
                    rendered_prompt=rendered_prompt,
                    error=None,
                )
                if queued_rec is not None:
                    self._emit_step_updated(run, queued_rec)

                try:
                    # Wait for lane capacity (local runs queue behind active interactive chat).
                    async def _step_runner(
                        on_event: Callable[[str, dict[str, Any]], Awaitable[None]],
                        _sid: str = step_session_id,
                        _prompt: str = rendered_prompt,
                        _model: str = model_id,
                        _effort: str = step_effort,
                        _orch_mode: Literal["solo", "orchestrator"] = orch_mode,
                        _policy: Literal[
                            "read_only_safe",
                            "pause_and_notify",
                            "scoped_workspace_auto_apply",
                        ] = eff_policy,
                        _step_rec_id: str = step_rec.id,
                    ) -> Any:
                        started_ts = time.time()
                        running_rec = self._db.update_automation_step_run(
                            _step_rec_id,
                            status="running",
                            started_at=started_ts,
                        )
                        if running_rec is not None:
                            self._emit_step_updated(run, running_rec)
                        if run.id not in self._cancelled_runs:
                            self._db.update_automation_run(run.id, status="running")
                        return await self._orchestrator.run_turn(
                            _sid,
                            _prompt,
                            model_profile=_model,
                            reasoning_effort=_effort,  # type: ignore[arg-type]
                            mode=_orch_mode,
                            automation_approval_policy=_policy,
                            on_event=on_event,
                        )

                    managed = await self._run_manager.start_run_with_lease(
                        session_id=step_session_id,
                        resource_pool="local_gpu" if lane == "local" else "cloud",
                        lane=lane,
                        wait_if_busy=True,
                        runner=_step_runner,
                    )
                    turn = await self._run_manager.await_run(managed)
                    if run.id in self._cancelled_runs or turn is None:
                        return "cancelled", "", "Cancelled"

                    turn_status = str(getattr(turn, "status", "completed"))
                    if turn_status == "awaiting_approval":
                        pending = list(getattr(turn, "pending_approvals", ()) or ())
                        outcome, out_text, err_text = await self._wait_for_approvals(
                            automation=automation,
                            run=run,
                            step_rec=step_rec,
                            step_session_id=step_session_id,
                            pending_approvals=pending,
                        )
                        if outcome == "completed":
                            return "completed", _bound_text(out_text, MAX_STEP_OUTPUT_CHARS), None
                        return outcome, "", err_text

                    output_text = _bound_text(_extract_turn_output(turn), MAX_STEP_OUTPUT_CHARS)
                    return "completed", output_text, None

                except asyncio.CancelledError:
                    return "cancelled", "", "Cancelled"
                except Exception as exc:
                    last_error = str(exc) or exc.__class__.__name__
                    logger.warning(
                        "Automation %s run %s step %s attempt %d/%d failed: %s",
                        automation.id,
                        run.id,
                        step_id,
                        attempt,
                        max_attempts,
                        last_error,
                    )
                    if attempt < max_attempts:
                        await asyncio.sleep(self._retry_backoff_seconds * attempt)
                        continue
            return "failed", "", last_error or "Step failed"
        finally:
            sids = self._active_sessions_by_run.get(run.id)
            if sids is not None:
                sids.discard(step_session_id)
                if not sids:
                    self._active_sessions_by_run.pop(run.id, None)
            if use_temp_session and step_session_id:
                with suppress(Exception):
                    self._db.delete_session(step_session_id)

    async def execute_run(
        self,
        automation: AutomationRecord,
        run: AutomationRunRecord,
        *,
        upstream_summary: str = "",
        chain_depth: int = 0,
    ) -> AutomationRunRecord:
        """Run all DAG steps for an already-created AutomationRunRecord."""
        steps = _safe_parse_steps(automation.steps_json)
        multi_step = len(steps) > 1

        # Create primary hidden backing session (kept 30d or promoted via Continue in Chat).
        backing_session_id: str | None = run.session_id
        if backing_session_id is None and automation.save_to_history:
            first_model, _ = (
                self._resolve_step_lane_and_model(automation, steps[0])
                if steps
                else (automation.default_model or "primary", "local")
            )
            sess = self._db.create_session(
                title=f"[Automation] {automation.name}"[:120],
                model_profile=first_model,
                last_model_id=first_model,
                mode="orchestrator" if automation.default_mode == "orchestrator" else "solo",
                coding_mode=automation.default_coding_mode,
                workspace_path=automation.default_workspace_path,
                workspace_trusted=True,
                permission_mode="request_review",
                auto_apply_edits=False,
                reasoning_effort=automation.default_reasoning_effort,
                is_automation_hidden=True,
                automation_run_id=run.id,
            )
            backing_session_id = sess.id
            run = self._db.update_automation_run(run.id, session_id=backing_session_id) or run

        step_recs: dict[str, AutomationStepRunRecord] = {}
        step_by_id: dict[str, dict[str, Any]] = {}
        for idx, step in enumerate(steps):
            sid = str(step.get("id") or f"step_{idx}")
            sname = str(step.get("name") or sid)
            step_by_id[sid] = step
            srec = self._db.create_automation_step_run(
                run_id=run.id,
                step_id=sid,
                step_name=sname,
                step_index=idx,
                status="pending",
            )
            step_recs[sid] = srec

        self._publish(
            "automation_run_started",
            {
                "run_id": run.id,
                "automation_id": automation.id,
                "automation_name": automation.name,
                "trigger_type": run.trigger_type,
                "status": "queued",
                "session_id": backing_session_id,
                "started_at": run.started_at,
            },
        )

        step_statuses: dict[str, str] = {sid: "pending" for sid in step_by_id}
        step_outputs: dict[str, str] = {}
        step_errors: dict[str, str] = {}
        final_run_status = "completed"
        run_error: str | None = None

        try:
            if not steps:
                final_run_status = "failed"
                run_error = "Automation has no steps"
            else:
                remaining = set(step_by_id.keys())
                while remaining:
                    if run.id in self._cancelled_runs:
                        final_run_status = "cancelled"
                        run_error = "Cancelled by user"
                        break

                    # Skip steps blocked by a failed dependency whose on_error != 'continue'.
                    progressed_skip = True
                    while progressed_skip:
                        progressed_skip = False
                        for sid in list(remaining):
                            deps = [str(d) for d in (step_by_id[sid].get("depends_on") or [])]
                            blocked = False
                            for dep in deps:
                                dep_st = step_statuses.get(dep)
                                dep_on_err = str(step_by_id[dep].get("on_error") or "stop")
                                if dep_st in {"skipped", "cancelled", "timed_out"}:
                                    blocked = True
                                    break
                                if dep_st == "failed" and dep_on_err != "continue":
                                    blocked = True
                                    break
                            if blocked:
                                remaining.discard(sid)
                                step_statuses[sid] = "skipped"
                                upd = self._db.update_automation_step_run(
                                    step_recs[sid].id,
                                    status="skipped",
                                    error="Upstream dependency failed or skipped",
                                    finished_at=time.time(),
                                )
                                if upd is not None:
                                    self._emit_step_updated(run, upd)
                                progressed_skip = True

                    if not remaining:
                        break

                    ready: list[str] = []
                    for sid in sorted(remaining, key=lambda k: step_recs[k].step_index):
                        deps = [str(d) for d in (step_by_id[sid].get("depends_on") or [])]
                        all_done = all(
                            step_statuses.get(dep) == "completed"
                            or (
                                step_statuses.get(dep) == "failed"
                                and str(step_by_id[dep].get("on_error") or "stop") == "continue"
                            )
                            for dep in deps
                        )
                        if all_done:
                            ready.append(sid)

                    if not ready:
                        final_run_status = "failed"
                        run_error = "Workflow deadlock: unresolved step dependencies"
                        break

                    # Split ready steps into parallelizable cloud batch and sequential local steps.
                    cloud_ready: list[str] = []
                    local_ready: list[str] = []
                    for sid in ready:
                        _, lane = self._resolve_step_lane_and_model(automation, step_by_id[sid])
                        if lane == "cloud":
                            cloud_ready.append(sid)
                        else:
                            local_ready.append(sid)

                    batch_to_run: list[str] = cloud_ready if cloud_ready else [local_ready[0]]
                    for sid in batch_to_run:
                        remaining.discard(sid)

                    async def _run_one(sid: str) -> tuple[str, str, str, str | None]:
                        st_res, out_txt, err_txt = await self._execute_single_step(
                            automation=automation,
                            run=run,
                            step=step_by_id[sid],
                            step_rec=step_recs[sid],
                            step_outputs=step_outputs,
                            upstream_summary=upstream_summary,
                            multi_step=multi_step,
                        )
                        return sid, st_res, out_txt, err_txt

                    if len(batch_to_run) > 1:
                        results = await asyncio.gather(*(_run_one(sid) for sid in batch_to_run))
                    else:
                        results = [await _run_one(batch_to_run[0])]

                    for sid, st_res, out_txt, err_txt in results:
                        step_db_status = "failed" if st_res == "timed_out" else st_res
                        step_statuses[sid] = step_db_status
                        if st_res == "completed":
                            step_outputs[sid] = out_txt
                        elif err_txt:
                            step_errors[sid] = err_txt
                        upd = self._db.update_automation_step_run(
                            step_recs[sid].id,
                            status=step_db_status,
                            output_text=out_txt if st_res == "completed" else "",
                            error=err_txt,
                            finished_at=time.time(),
                        )
                        if upd is not None:
                            self._emit_step_updated(run, upd)
                        if st_res == "timed_out":
                            final_run_status = "timed_out"
                            run_error = err_txt or f"Step {sid} timed out"
                        elif st_res == "cancelled":
                            final_run_status = "cancelled"
                            run_error = err_txt or "Cancelled"
                        elif (
                            st_res == "failed"
                            and str(step_by_id[sid].get("on_error") or "stop") != "continue"
                            and final_run_status == "completed"
                        ):
                            final_run_status = "failed"
                            run_error = err_txt or f"Step {sid} failed"

                    if final_run_status in {"cancelled", "timed_out"}:
                        for sid in list(remaining):
                            remaining.discard(sid)
                            step_statuses[sid] = (
                                "cancelled" if final_run_status == "cancelled" else "skipped"
                            )
                            upd = self._db.update_automation_step_run(
                                step_recs[sid].id,
                                status=step_statuses[sid],
                                error=run_error,
                                finished_at=time.time(),
                            )
                            if upd is not None:
                                self._emit_step_updated(run, upd)
                        break

        except asyncio.CancelledError:
            final_run_status = "cancelled"
            run_error = "Cancelled"
            await self.cancel_run_resources(run.id)
            for sid, st in list(step_statuses.items()):
                if st in {"pending", "queued", "running", "awaiting_approval"}:
                    step_statuses[sid] = "cancelled"
                    upd = self._db.update_automation_step_run(
                        step_recs[sid].id,
                        status="cancelled",
                        error=run_error,
                        finished_at=time.time(),
                    )
                    if upd is not None:
                        self._emit_step_updated(run, upd)
        finally:
            self._cancelled_runs.discard(run.id)

        finished_at = time.time()
        summary = self._build_run_summary(steps, step_outputs, step_errors, step_statuses)
        self._record_run_summary_in_backing_session(
            automation=automation,
            run=run,
            steps=steps,
            step_outputs=step_outputs,
            step_errors=step_errors,
            status=final_run_status,
            multi_step=multi_step,
        )
        updated_run = (
            self._db.update_automation_run(
                run.id,
                status=final_run_status,
                summary=summary,
                error=run_error,
                finished_at=finished_at,
            )
            or run
        )
        self._db.update_automation_schedule_state(
            automation.id,
            last_run_at=finished_at,
            last_status=final_run_status,
        )
        self._publish(
            "automation_run_finished",
            {
                "run_id": updated_run.id,
                "automation_id": automation.id,
                "automation_name": automation.name,
                "trigger_type": updated_run.trigger_type,
                "status": updated_run.status,
                "summary": updated_run.summary,
                "error": updated_run.error,
                "session_id": updated_run.session_id,
                "finished_at": updated_run.finished_at,
            },
        )
        await self._delivery.notify_run_finished(automation, updated_run)

        if (
            final_run_status == "completed"
            and automation.on_complete_automation_id
            and self._chain_trigger is not None
            and chain_depth < MAX_CHAIN_DEPTH
        ):
            target = self._db.get_automation(automation.on_complete_automation_id)
            if target is not None and target.enabled:
                with suppress(Exception):
                    await self._chain_trigger(target.id, summary, chain_depth + 1)

        return updated_run
