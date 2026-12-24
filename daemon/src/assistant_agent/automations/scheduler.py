"""Background asyncio scheduler loop for automations with boot catch-up and overlap guard."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import suppress
from typing import Any

from assistant_agent.agent.runs import RunManager
from assistant_agent.storage import AutomationRecord, AutomationRunRecord, Database

from .delivery import AutomationDeliveryService
from .engine import AutomationWorkflowEngine
from .schedule import compute_boot_schedule_action, compute_next_run_at

logger = logging.getLogger(__name__)

DEFAULT_TICK_INTERVAL_SECONDS = 15.0


class AutomationScheduler:
    """Owns the daemon scheduler loop, startup recovery, overlap guard, and run lifecycle."""

    def __init__(
        self,
        *,
        db: Database,
        orchestrator: Any,
        run_manager: RunManager,
        event_bus: Any,
        telegram_service: Any | None = None,
        coding_policy_store: Any | None = None,
        policy_engine: Any | None = None,
        delivery: AutomationDeliveryService | None = None,
        tick_interval_seconds: float = DEFAULT_TICK_INTERVAL_SECONDS,
        retry_backoff_seconds: float = 2.0,
    ) -> None:
        self._db = db
        self._tick_interval_seconds = max(0.5, float(tick_interval_seconds))
        self.delivery = delivery or AutomationDeliveryService(telegram_service=telegram_service)
        self.engine = AutomationWorkflowEngine(
            db=db,
            orchestrator=orchestrator,
            run_manager=run_manager,
            event_bus=event_bus,
            delivery=self.delivery,
            coding_policy_store=coding_policy_store,
            policy_engine=policy_engine,
            retry_backoff_seconds=retry_backoff_seconds,
            chain_trigger=self._handle_chain_trigger,
        )
        self._tick_task: asyncio.Task[None] | None = None
        self._active_by_automation: dict[str, tuple[str, asyncio.Task[AutomationRunRecord]]] = {}
        self._active_by_run: dict[str, tuple[str, asyncio.Task[AutomationRunRecord]]] = {}

    async def _handle_chain_trigger(
        self,
        target_automation_id: str,
        upstream_summary: str,
        chain_depth: int,
    ) -> None:
        await self.trigger_run(
            target_automation_id,
            trigger_type="chain",
            wait=False,
            upstream_summary=upstream_summary,
            chain_depth=chain_depth,
        )

    def get_active_run_for_automation(self, automation_id: str) -> str | None:
        """Return active run_id for automation_id if one is currently running/queued."""
        entry = self._active_by_automation.get(automation_id)
        if entry is None:
            return None
        run_id, task = entry
        if task.done():
            self._active_by_automation.pop(automation_id, None)
            return None
        return run_id

    async def start(self) -> None:
        """Recover orphaned runs, reconcile missed schedules, and start the tick loop."""
        if self._tick_task is not None and not self._tick_task.done():
            return
        recovered = self._db.mark_orphaned_automation_runs_failed("Daemon restarted during run")
        if recovered:
            logger.warning("Marked %d orphaned automation run(s) as failed on boot.", recovered)

        now_ts = time.time()
        catch_up_ids: list[str] = []
        for auto in self._db.list_automations(enabled_only=True):
            try:
                action = compute_boot_schedule_action(auto, now_ts)
            except Exception as exc:
                logger.warning("Failed to reconcile schedule for automation %s: %s", auto.id, exc)
                continue
            self._db.update_automation_schedule_state(
                auto.id,
                next_run_at=action.next_run_at,
                enabled=False
                if (auto.schedule_type == "once" and action.next_run_at is None)
                else None,
            )
            if action.should_run_catch_up:
                catch_up_ids.append(auto.id)

        for aid in catch_up_ids:
            with suppress(Exception):
                await self.trigger_run(aid, trigger_type="catch_up", wait=False)

        self._tick_task = asyncio.create_task(self._tick_loop(), name="automation-scheduler-loop")

    async def stop(self) -> None:
        """Stop the background tick loop and cancel active automation run tasks cleanly."""
        task = self._tick_task
        self._tick_task = None
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

        for run_id, (_, run_task) in list(self._active_by_run.items()):
            if not run_task.done():
                await self.engine.cancel_run_resources(run_id)
                run_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await run_task
        self._active_by_automation.clear()
        self._active_by_run.clear()

    async def _tick_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(self._tick_interval_seconds)
                with suppress(Exception):
                    await self.run_due_once()
        except asyncio.CancelledError:
            return

    async def run_due_once(self, *, now_ts: float | None = None) -> list[str]:
        """Check all enabled automations due at <= now_ts and launch non-overlapping runs."""
        now = time.time() if now_ts is None else float(now_ts)
        launched: list[str] = []
        for auto in self._db.list_automations(enabled_only=True):
            if auto.next_run_at is None or auto.next_run_at > now:
                continue
            try:
                next_ts = (
                    None
                    if auto.schedule_type == "once"
                    else compute_next_run_at(
                        auto.schedule_type,
                        auto.schedule_expr,
                        auto.timezone,
                        after_ts=now,
                    )
                )
            except Exception as exc:
                logger.warning("Failed to compute next run for automation %s: %s", auto.id, exc)
                next_ts = None

            self._db.update_automation_schedule_state(
                auto.id,
                next_run_at=next_ts,
                enabled=False if (auto.schedule_type == "once" and next_ts is None) else None,
            )

            active_rid = self.get_active_run_for_automation(auto.id)
            if active_rid is not None:
                logger.info(
                    "Skipping overlapping schedule tick for automation %s (active run=%s)",
                    auto.id,
                    active_rid,
                )
                continue

            run = await self.trigger_run(auto.id, trigger_type="schedule", wait=False)
            launched.append(run.id)
        return launched

    async def trigger_run(
        self,
        automation_id: str,
        *,
        trigger_type: str = "manual",
        wait: bool = False,
        upstream_summary: str = "",
        chain_depth: int = 0,
    ) -> AutomationRunRecord:
        """Create and launch (or await) an automation run."""
        auto: AutomationRecord | None = self._db.get_automation(automation_id)
        if auto is None:
            raise KeyError(f"Automation not found: {automation_id!r}")

        active_rid = self.get_active_run_for_automation(automation_id)
        if active_rid is not None and trigger_type != "manual":
            existing = self._db.get_automation_run(active_rid)
            if existing is not None:
                return existing
        if active_rid is not None and trigger_type == "manual":
            raise RuntimeError(
                f"Automation {automation_id!r} already has an active run ({active_rid})"
            )

        run = self._db.create_automation_run(
            automation_id=auto.id,
            trigger_type=trigger_type,
            status="queued",
        )

        async def _execute() -> AutomationRunRecord:
            try:
                return await self.engine.execute_run(
                    auto,
                    run,
                    upstream_summary=upstream_summary,
                    chain_depth=chain_depth,
                )
            finally:
                cur_entry = self._active_by_automation.get(auto.id)
                if cur_entry is not None and cur_entry[0] == run.id:
                    self._active_by_automation.pop(auto.id, None)
                self._active_by_run.pop(run.id, None)

        task = asyncio.create_task(_execute(), name=f"automation-run-{run.id[:8]}")

        def _consume_exc(t: asyncio.Task[AutomationRunRecord]) -> None:
            if not t.cancelled():
                exc = t.exception()
                if exc is not None:
                    logger.error("Automation run %s crashed: %s", run.id, exc)

        task.add_done_callback(_consume_exc)
        self._active_by_automation[auto.id] = (run.id, task)
        self._active_by_run[run.id] = (auto.id, task)

        if wait:
            return await asyncio.shield(task)
        return run

    async def stop_run(self, run_id: str) -> bool:
        """Cancel an active or queued automation run cleanly."""
        entry = self._active_by_run.get(run_id)
        if entry is None:
            rec = self._db.get_automation_run(run_id)
            if rec is None:
                raise KeyError(f"Automation run not found: {run_id!r}")
            return False
        _, task = entry
        await self.engine.cancel_run_resources(run_id)
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
        return True

    async def stop_automation_runs(self, automation_id: str) -> None:
        """Cancel any active run belonging to automation_id (e.g. before DELETE)."""
        active_rid = self.get_active_run_for_automation(automation_id)
        if active_rid is not None:
            with suppress(KeyError):
                await self.stop_run(active_rid)
