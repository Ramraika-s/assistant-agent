"""Comprehensive hermetic test suite for Task 22A — Scheduled Tasks & Workflows Backend."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from assistant_agent.agent.orchestrator import AgentOrchestrator, TurnResult
from assistant_agent.agent.runs import RunManager
from assistant_agent.api.app import create_app
from assistant_agent.api.event_bus import EventBus
from assistant_agent.automations import (
    DEFAULT_TIMEZONE,
    AutomationDeliveryService,
    AutomationScheduler,
    CronSchedule,
    compute_boot_schedule_action,
    compute_next_run_at,
    parse_interval_seconds,
    render_step_prompt,
    validate_chain_acyclic,
    validate_steps_dag,
)
from assistant_agent.coding import (
    CheckpointStore,
    CodingCommandHistoryStore,
    CodingPolicyStore,
    CodingStagingManager,
)
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse, LLMToolCall
from assistant_agent.policy import PolicyEngine
from assistant_agent.storage import ApprovalStatus, Database
from assistant_agent.telegram.service import TelegramBotService
from assistant_agent.telegram.store import TelegramConfigStore

TEST_TOKEN = "phase22a-test-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_TOKEN}"}


class _NoopLLM:
    async def health_check(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


class _NoopHub:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {}

    def list_openai_tools(self) -> list[dict[str, Any]]:
        return []


def _make_app(tmp_path: Path) -> Any:
    cfg = DaemonConfig(
        db_path=tmp_path / "auto22a.db",
        token_path=tmp_path / "auto22a.token",
        default_profile="primary",
        model_profiles={
            "primary": ModelProfile(model="local-primary", display_name="Primary Local"),
        },
        google_credentials_dir=tmp_path / "creds",
        github_credentials_dir=tmp_path / "creds",
    )
    return create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_NoopLLM(),  # type: ignore[arg-type]
        mcp_hub=_NoopHub(),  # type: ignore[arg-type]
        enable_cloud_auto_sync=False,
        api_token=TEST_TOKEN,
    )


def _setup_orchestrator_harness(
    tmp_path: Path,
    llm_client: Any,
    *,
    allowed_dirs: list[str] | None = None,
    mcp_hub: Any | None = None,
) -> tuple[Database, PolicyEngine, CodingPolicyStore, AgentOrchestrator, RunManager, EventBus]:
    db = Database(tmp_path / "harness.db")
    cfg = DaemonConfig(
        db_path=tmp_path / "harness.db",
        token_path=tmp_path / "harness.token",
        default_profile="primary",
        model_profiles={
            "primary": ModelProfile(
                model="local-primary",
                display_name="Primary Local",
                resource_pool="local_gpu",
            ),
            "cloud:test:fast": ModelProfile(
                model="cloud-fast",
                display_name="Cloud Fast",
                resource_pool="cloud",
            ),
        },
        google_credentials_dir=tmp_path / "creds",
        github_credentials_dir=tmp_path / "creds",
    )
    policy = PolicyEngine(home_dir=tmp_path, repo_root=tmp_path)
    coding_policy_store = CodingPolicyStore(
        repo_root=tmp_path,
        runtime_dir=tmp_path / "runtime",
        home_dir=tmp_path,
    )
    if allowed_dirs is not None:
        coding_policy_store.update(
            confirm_protected_override=True,
            allowed_directories=allowed_dirs,
            protected_directories=[str((tmp_path / "protected").resolve())],
            sandbox_enabled=True,
            sandbox_network_enabled=False,
        )
    staging = CodingStagingManager(coding_policy_store.staging_dir, db=db)
    checkpoints = CheckpointStore(coding_policy_store.checkpoints_dir)
    history = CodingCommandHistoryStore(db)
    event_bus = EventBus()
    run_manager = RunManager(db, event_bus=event_bus)
    orchestrator = AgentOrchestrator(
        config=cfg,
        db=db,
        policy=policy,
        llm_client=llm_client,
        mcp_hub=mcp_hub if mcp_hub is not None else _NoopHub(),  # type: ignore[arg-type]
        coding_policy_store=coding_policy_store,
        coding_staging=staging,
        coding_checkpoints=checkpoints,
        coding_history_store=history,
    )
    return db, policy, coding_policy_store, orchestrator, run_manager, event_bus


# ------------------------------------------------------------------
# 1. Schedule Evaluator & Boot Catch-Up Tests
# ------------------------------------------------------------------


def test_schedule_evaluator_ist_cron_interval_once_manual() -> None:
    ist = ZoneInfo(DEFAULT_TIMEZONE)
    assert DEFAULT_TIMEZONE == "Asia/Kolkata"

    # Manual returns None
    assert compute_next_run_at("manual", None, "Asia/Kolkata") is None

    # Interval parsing
    assert parse_interval_seconds("300") == 300
    assert parse_interval_seconds("15m") == 900
    assert parse_interval_seconds("2h") == 7200
    assert parse_interval_seconds("1d") == 86400
    with pytest.raises(ValueError):
        parse_interval_seconds("30")
    with pytest.raises(ValueError):
        parse_interval_seconds("0m")

    # Once (naive interpreted in Asia/Kolkata = UTC+05:30)
    base = datetime(2026, 12, 24, 9, 0, tzinfo=ist).timestamp()
    once_ts = compute_next_run_at("once", "2026-12-24T10:30:00", "Asia/Kolkata", after_ts=base)
    assert once_ts is not None
    once_local = datetime.fromtimestamp(once_ts, tz=UTC).astimezone(ist)
    assert (
        once_local.year,
        once_local.month,
        once_local.day,
        once_local.hour,
        once_local.minute,
    ) == (
        2026,
        12,
        24,
        10,
        30,
    )
    assert compute_next_run_at("once", "2026-12-24T08:00:00", "Asia/Kolkata", after_ts=base) is None

    # Cron */15 in IST
    cron_15 = CronSchedule("*/15 * * * *")
    base_15 = datetime(2026, 12, 24, 10, 7, tzinfo=ist).timestamp()
    nxt_15 = datetime.fromtimestamp(cron_15.next_after(base_15, ist), tz=UTC).astimezone(ist)
    assert (nxt_15.hour, nxt_15.minute) == (10, 15)

    # Cron weekday range (Mon-Fri 09:00 IST) starting Friday 09:30 -> Monday 09:00
    cron_wd = CronSchedule("0 9 * * 1-5")
    fri = datetime(2026, 12, 25, 9, 30, tzinfo=ist).timestamp()  # Friday
    nxt_wd = datetime.fromtimestamp(cron_wd.next_after(fri, ist), tz=UTC).astimezone(ist)
    assert (nxt_wd.year, nxt_wd.month, nxt_wd.day, nxt_wd.hour, nxt_wd.minute) == (
        2026,
        12,
        28,
        9,
        0,
    )

    # Cron Sunday as 7
    cron_sun = CronSchedule("0 19 * * 7")
    sat = datetime(2026, 12, 26, 20, 0, tzinfo=ist).timestamp()
    nxt_sun = datetime.fromtimestamp(cron_sun.next_after(sat, ist), tz=UTC).astimezone(ist)
    assert (nxt_sun.year, nxt_sun.month, nxt_sun.day, nxt_sun.hour, nxt_sun.minute) == (
        2026,
        12,
        27,
        19,
        0,
    )

    # Month rollover (Jan 31 23:55 -> Feb 1 00:00)
    cron_midnight = CronSchedule("0 0 1 * *")
    jan_end = datetime(2026, 1, 31, 23, 55, tzinfo=ist).timestamp()
    nxt_feb = datetime.fromtimestamp(cron_midnight.next_after(jan_end, ist), tz=UTC).astimezone(ist)
    assert (nxt_feb.year, nxt_feb.month, nxt_feb.day, nxt_feb.hour, nxt_feb.minute) == (
        2026,
        2,
        1,
        0,
        0,
    )


def test_boot_schedule_action_skip_vs_single_coalesced_catch_up() -> None:
    now_ts = time.time()
    past_ts = now_ts - 7200  # missed 2h ago (would be multiple 15m ticks)

    class _FakeAuto:
        def __init__(self, catch_up_missed: bool, schedule_type: str = "interval") -> None:
            self.enabled = True
            self.schedule_type = schedule_type
            self.schedule_expr = (
                "900" if schedule_type == "interval" else "2020-01-01T00:00:00+00:00"
            )
            self.timezone = "Asia/Kolkata"
            self.catch_up_missed = catch_up_missed
            self.next_run_at = past_ts

    skip_act = compute_boot_schedule_action(_FakeAuto(False), now_ts)
    assert skip_act.should_run_catch_up is False
    assert skip_act.next_run_at is not None and skip_act.next_run_at > now_ts

    catch_act = compute_boot_schedule_action(_FakeAuto(True), now_ts)
    assert catch_act.should_run_catch_up is True
    assert catch_act.next_run_at is not None and catch_act.next_run_at > now_ts

    once_act = compute_boot_schedule_action(_FakeAuto(True, "once"), now_ts)
    assert once_act.should_run_catch_up is True
    assert once_act.next_run_at is None


def test_safe_template_substitution_no_code_execution() -> None:
    out = render_step_prompt(
        "Name={{automation.name}} Type={{trigger.type}} Time={{trigger.time}} "
        "A={{steps.a.output}} Unknown={{steps.missing.output}} "
        "Code={{__import__('os').system('x')}}",
        automation_name="Morning Digest",
        trigger_type="schedule",
        trigger_time_iso="2026-12-24T09:00:00+00:00",
        step_outputs={"a": "Hello World"},
    )
    assert "Name=Morning Digest" in out
    assert "Type=schedule" in out
    assert "Time=2026-12-24T09:00:00+00:00" in out
    assert "A=Hello World" in out
    assert "Unknown={{steps.missing.output}}" in out
    assert "__import__" in out


# ------------------------------------------------------------------
# 2. DAG, Chain Cycle & scoped_workspace_auto_apply Validation (422)
# ------------------------------------------------------------------


def test_dag_cycle_chain_cycle_and_scoped_policy_validation(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Cycle"):
        validate_steps_dag(
            [
                {"id": "a", "name": "A", "prompt": "p", "depends_on": ["b"]},
                {"id": "b", "name": "B", "prompt": "p", "depends_on": ["a"]},
            ]
        )
    with pytest.raises(ValueError, match="Cycle"):
        validate_chain_acyclic("a", "b", {"a": None, "b": "c", "c": "a"})

    app = _make_app(tmp_path)
    with TestClient(app) as client:
        # Templates endpoint
        tpl_resp = client.get("/automations/templates", headers=AUTH_HEADERS)
        assert tpl_resp.status_code == 200
        assert len(tpl_resp.json()) >= 4

        # Step cycle -> 422
        bad_dag = client.post(
            "/automations",
            headers=AUTH_HEADERS,
            json={
                "name": "Cyclic DAG",
                "kind": "workflow",
                "steps": [
                    {"id": "a", "name": "A", "prompt": "a", "depends_on": ["b"]},
                    {"id": "b", "name": "B", "prompt": "b", "depends_on": ["a"]},
                ],
            },
        )
        assert bad_dag.status_code == 422

        # Create A & B, then chain A -> B and reject B -> A (cycle -> 422)
        a_resp = client.post(
            "/automations",
            headers=AUTH_HEADERS,
            json={
                "name": "Auto A",
                "steps": [{"id": "s1", "name": "S1", "prompt": "run A"}],
            },
        )
        assert a_resp.status_code == 201
        a_data = a_resp.json()
        # Default-ON delivery toggles
        assert a_data["save_to_history"] is True
        assert a_data["notify_telegram"] is True
        assert a_data["notify_desktop"] is True
        assert a_data["timezone"] == "Asia/Kolkata"
        assert a_data["catch_up_missed"] is False

        b_resp = client.post(
            "/automations",
            headers=AUTH_HEADERS,
            json={
                "name": "Auto B",
                "on_complete_automation_id": a_data["id"],
                "steps": [{"id": "s1", "name": "S1", "prompt": "run B"}],
            },
        )
        assert b_resp.status_code == 201
        b_id = b_resp.json()["id"]

        cyc_chain = client.patch(
            f"/automations/{a_data['id']}",
            headers=AUTH_HEADERS,
            json={"on_complete_automation_id": b_id},
        )
        assert cyc_chain.status_code == 422

        # scoped_workspace_auto_apply rejected when unbound
        no_ws = client.post(
            "/automations",
            headers=AUTH_HEADERS,
            json={
                "name": "Unsafe Scoped 1",
                "approval_policy": "scoped_workspace_auto_apply",
                "default_coding_mode": "code",
                "steps": [{"id": "s1", "name": "S1", "prompt": "edit"}],
            },
        )
        assert no_ws.status_code == 422

        # scoped_workspace_auto_apply rejected when not in Code mode
        ws_dir = tmp_path / "ws"
        ws_dir.mkdir()
        app.state.daemon.coding_policy_store.update(
            confirm_protected_override=True,
            allowed_directories=[str(ws_dir.resolve())],
            protected_directories=[str((tmp_path / "protected").resolve())],
            sandbox_enabled=True,
            sandbox_network_enabled=False,
        )
        wrong_mode = client.post(
            "/automations",
            headers=AUTH_HEADERS,
            json={
                "name": "Unsafe Scoped 2",
                "approval_policy": "scoped_workspace_auto_apply",
                "default_coding_mode": "ask",
                "default_workspace_path": str(ws_dir.resolve()),
                "steps": [{"id": "s1", "name": "S1", "prompt": "edit"}],
            },
        )
        assert wrong_mode.status_code == 422

        # Valid scoped_workspace_auto_apply succeeds
        ok_scoped = client.post(
            "/automations",
            headers=AUTH_HEADERS,
            json={
                "name": "Valid Scoped",
                "approval_policy": "scoped_workspace_auto_apply",
                "default_coding_mode": "code",
                "default_workspace_path": str(ws_dir.resolve()),
                "steps": [{"id": "s1", "name": "S1", "prompt": "edit"}],
            },
        )
        assert ok_scoped.status_code == 201


# ------------------------------------------------------------------
# 3. Parallel Cloud DAG, Interpolation, on_error & Chain Trigger
# ------------------------------------------------------------------


def test_parallel_cloud_workflow_interpolation_and_chain(tmp_path: Path) -> None:
    async def _run() -> None:
        db = Database(tmp_path / "dag.db")
        event_bus = EventBus()
        run_manager = RunManager(db, event_bus=event_bus)

        active_parallel = 0
        max_parallel = 0
        seen_prompts: dict[str, str] = {}
        attempt_counts: dict[str, int] = {}

        class _FakeOrchestrator:
            config = DaemonConfig(
                db_path=tmp_path / "dag.db",
                token_path=tmp_path / "dag.token",
                default_profile="primary",
                model_profiles={
                    "primary": ModelProfile(model="local-p", resource_pool="local_gpu"),
                    "cloud:test:fast": ModelProfile(model="cloud-f", resource_pool="cloud"),
                },
            )

            def resolve_model_profile(self, model_id: str) -> tuple[ModelProfile, None]:
                if model_id.startswith("cloud:"):
                    return self.config.model_profiles["cloud:test:fast"], None
                return self.config.model_profiles["primary"], None

            async def run_turn(
                self,
                session_id: str,
                user_content: str,
                *,
                model_profile: str | None = None,
                **_: Any,
            ) -> TurnResult:
                nonlocal active_parallel, max_parallel
                del model_profile
                if user_content.startswith("STEP_A"):
                    active_parallel += 1
                    max_parallel = max(max_parallel, active_parallel)
                    try:
                        await asyncio.sleep(0.08)
                    finally:
                        active_parallel -= 1
                    out = "OUTPUT_FROM_A"
                elif user_content.startswith("STEP_B"):
                    active_parallel += 1
                    max_parallel = max(max_parallel, active_parallel)
                    try:
                        await asyncio.sleep(0.08)
                    finally:
                        active_parallel -= 1
                    attempt_counts["b"] = attempt_counts.get("b", 0) + 1
                    if attempt_counts["b"] == 1:
                        raise RuntimeError("transient b failure")
                    out = "OUTPUT_FROM_B"
                elif user_content.startswith("STEP_C"):
                    seen_prompts["c"] = user_content
                    out = "MERGED_C"
                elif user_content.startswith("CHAIN_DOWNSTREAM"):
                    seen_prompts["chain"] = user_content
                    out = "CHAIN_DONE"
                else:
                    out = "OK"
                msg = db.add_message(session_id, "assistant", out)
                return TurnResult(
                    session_id=session_id,
                    status="completed",
                    assistant_message=msg,
                    tool_events=(),
                    pending_approvals=(),
                    tool_trace=(),
                )

        telegram_sent: list[str] = []
        desktop_sent: list[tuple[str, str]] = []

        class _FakeTelegram:
            async def send_notification(self, text: str) -> bool:
                telegram_sent.append(text)
                raise RuntimeError("simulated telegram outage")

        async def _fake_desktop(title: str, body: str, urgency: str) -> bool:
            del urgency
            desktop_sent.append((title, body))
            raise RuntimeError("simulated notify-send outage")

        delivery = AutomationDeliveryService(
            telegram_service=_FakeTelegram(),
            desktop_notifier=_fake_desktop,
        )
        scheduler = AutomationScheduler(
            db=db,
            orchestrator=_FakeOrchestrator(),
            run_manager=run_manager,
            event_bus=event_bus,
            delivery=delivery,
            retry_backoff_seconds=0.01,
        )

        downstream = db.create_automation(
            name="Downstream",
            steps_json=json.dumps(
                [
                    {
                        "id": "d1",
                        "name": "D1",
                        "prompt": "CHAIN_DOWNSTREAM {{trigger.upstream_summary}}",
                    }
                ]
            ),
            default_model="cloud:test:fast",
        )
        parent = db.create_automation(
            name="Parallel DAG",
            kind="workflow",
            default_model="cloud:test:fast",
            on_complete_automation_id=downstream.id,
            steps_json=json.dumps(
                [
                    {"id": "a", "name": "Step A", "prompt": "STEP_A", "depends_on": []},
                    {
                        "id": "b",
                        "name": "Step B",
                        "prompt": "STEP_B",
                        "depends_on": [],
                        "on_error": "retry",
                        "max_retries": 1,
                    },
                    {
                        "id": "c",
                        "name": "Step C",
                        "prompt": "STEP_C A={{steps.a.output}} B={{steps.b.output}}",
                        "depends_on": ["a", "b"],
                    },
                ]
            ),
        )

        run = await scheduler.trigger_run(parent.id, wait=True)
        assert run.status == "completed"
        assert max_parallel == 2
        assert attempt_counts["b"] == 2
        assert "A=OUTPUT_FROM_A" in seen_prompts["c"]
        assert "B=OUTPUT_FROM_B" in seen_prompts["c"]
        # Delivery outages never failed the run
        assert len(telegram_sent) >= 1
        assert len(desktop_sent) >= 1

        # Wait briefly for chained downstream run
        for _ in range(50):
            d_runs = db.list_automation_runs(automation_id=downstream.id)
            if d_runs and d_runs[0].status == "completed":
                break
            await asyncio.sleep(0.02)
        d_runs = db.list_automation_runs(automation_id=downstream.id)
        assert len(d_runs) == 1
        assert d_runs[0].trigger_type == "chain"
        assert d_runs[0].status == "completed"
        assert "MERGED_C" in seen_prompts["chain"]

        await scheduler.stop()
        db.close()

    asyncio.run(_run())


def test_on_error_stop_vs_continue_and_cancellation(tmp_path: Path) -> None:
    async def _run() -> None:
        db = Database(tmp_path / "err.db")
        event_bus = EventBus()
        run_manager = RunManager(db, event_bus=event_bus)

        class _ErrOrchestrator:
            config = DaemonConfig(
                db_path=tmp_path / "err.db",
                token_path=tmp_path / "err.token",
                default_profile="primary",
                model_profiles={
                    "primary": ModelProfile(model="local-p", resource_pool="local_gpu"),
                    "cloud:test:fast": ModelProfile(model="cloud-f", resource_pool="cloud"),
                },
            )

            def resolve_model_profile(self, model_id: str) -> tuple[ModelProfile, None]:
                if model_id.startswith("cloud:"):
                    return self.config.model_profiles["cloud:test:fast"], None
                return self.config.model_profiles["primary"], None

            async def run_turn(self, session_id: str, user_content: str, **_: Any) -> TurnResult:
                if user_content == "FAIL_ME":
                    raise RuntimeError("boom")
                if user_content == "SLEEP_LONG":
                    await asyncio.sleep(5.0)
                msg = db.add_message(session_id, "assistant", f"DONE:{user_content}")
                return TurnResult(
                    session_id=session_id,
                    status="completed",
                    assistant_message=msg,
                    tool_events=(),
                    pending_approvals=(),
                    tool_trace=(),
                )

        scheduler = AutomationScheduler(
            db=db,
            orchestrator=_ErrOrchestrator(),
            run_manager=run_manager,
            event_bus=event_bus,
        )

        # on_error=stop skips dependent step
        auto_stop = db.create_automation(
            name="Stop WF",
            kind="workflow",
            default_model="cloud:test:fast",
            steps_json=json.dumps(
                [
                    {"id": "s1", "name": "S1", "prompt": "FAIL_ME", "on_error": "stop"},
                    {"id": "s2", "name": "S2", "prompt": "AFTER", "depends_on": ["s1"]},
                ]
            ),
        )
        r_stop = await scheduler.trigger_run(auto_stop.id, wait=True)
        assert r_stop.status == "failed"
        steps_stop = {s.step_id: s.status for s in db.list_automation_step_runs(r_stop.id)}
        assert steps_stop == {"s1": "failed", "s2": "skipped"}

        # on_error=continue proceeds to dependent step
        auto_cont = db.create_automation(
            name="Cont WF",
            kind="workflow",
            default_model="cloud:test:fast",
            steps_json=json.dumps(
                [
                    {"id": "s1", "name": "S1", "prompt": "FAIL_ME", "on_error": "continue"},
                    {"id": "s2", "name": "S2", "prompt": "AFTER", "depends_on": ["s1"]},
                ]
            ),
        )
        r_cont = await scheduler.trigger_run(auto_cont.id, wait=True)
        assert r_cont.status == "completed"
        steps_cont = {s.step_id: s.status for s in db.list_automation_step_runs(r_cont.id)}
        assert steps_cont == {"s1": "failed", "s2": "completed"}

        # Stop/cancel running automation cleanly
        auto_cancel = db.create_automation(
            name="Cancel Me",
            default_model="cloud:test:fast",
            steps_json=json.dumps([{"id": "s1", "name": "S1", "prompt": "SLEEP_LONG"}]),
        )
        r_cancel = await scheduler.trigger_run(auto_cancel.id, wait=False)
        await asyncio.sleep(0.05)
        stopped = await scheduler.stop_run(r_cancel.id)
        assert stopped is True
        refreshed = db.get_automation_run(r_cancel.id)
        assert refreshed is not None and refreshed.status == "cancelled"

        await scheduler.stop()
        db.close()

    asyncio.run(_run())


# ------------------------------------------------------------------
# 4. Local Lane Queuing (wait_if_busy=True)
# ------------------------------------------------------------------


def test_local_automation_queues_behind_active_interactive_chat(tmp_path: Path) -> None:
    async def _run() -> None:
        db = Database(tmp_path / "queue.db")
        event_bus = EventBus()
        run_manager = RunManager(db, event_bus=event_bus)
        release_interactive = asyncio.Event()
        events_order: list[str] = []

        class _FakeOrch:
            config = DaemonConfig(
                db_path=tmp_path / "queue.db",
                token_path=tmp_path / "queue.token",
                default_profile="primary",
                model_profiles={
                    "primary": ModelProfile(model="local-p", resource_pool="local_gpu"),
                },
            )

            def resolve_model_profile(self, model_id: str) -> tuple[ModelProfile, None]:
                del model_id
                return self.config.model_profiles["primary"], None

            async def run_turn(self, session_id: str, user_content: str, **_: Any) -> TurnResult:
                events_order.append(f"auto_start:{user_content}")
                msg = db.add_message(session_id, "assistant", "AUTO_DONE")
                return TurnResult(
                    session_id=session_id,
                    status="completed",
                    assistant_message=msg,
                    tool_events=(),
                    pending_approvals=(),
                    tool_trace=(),
                )

        interactive_sess = db.create_session("Interactive Local Chat", model_profile="primary")

        async def _interactive_runner(_: Any) -> str:
            events_order.append("interactive_start")
            await release_interactive.wait()
            events_order.append("interactive_end")
            return "ok"

        interactive_run = run_manager.start_run(
            session_id=interactive_sess.id,
            resource_pool="local_gpu",
            runner=_interactive_runner,
        )
        await asyncio.sleep(0.02)

        scheduler = AutomationScheduler(
            db=db,
            orchestrator=_FakeOrch(),
            run_manager=run_manager,
            event_bus=event_bus,
        )
        auto = db.create_automation(
            name="Local Queued Job",
            default_model="primary",
            steps_json=json.dumps([{"id": "s1", "name": "S1", "prompt": "queued"}]),
        )
        run = await scheduler.trigger_run(auto.id, wait=False)
        await asyncio.sleep(0.05)

        # Must be queued while interactive chat still holds the local lane!
        mid_steps = db.list_automation_step_runs(run.id)
        assert mid_steps[0].status == "queued"
        assert run_manager.get_active_run(interactive_sess.id) is interactive_run

        # Release interactive chat -> queued automation acquires lane and finishes automatically.
        release_interactive.set()
        for _ in range(50):
            ref = db.get_automation_run(run.id)
            if ref is not None and ref.status == "completed":
                break
            await asyncio.sleep(0.02)
        final_run = db.get_automation_run(run.id)
        assert final_run is not None and final_run.status == "completed"
        assert events_order == [
            "interactive_start",
            "interactive_end",
            "auto_start:queued",
        ]

        await scheduler.stop()
        db.close()

    asyncio.run(_run())


# ------------------------------------------------------------------
# 5. Unattended Approval Policies
# ------------------------------------------------------------------


def test_read_only_safe_auto_denies_write_and_scoped_auto_apply_respects_protected(
    tmp_path: Path,
) -> None:
    async def _run() -> None:
        ws_dir = tmp_path / "ws"
        ws_dir.mkdir()
        prot_dir = tmp_path / "protected"
        prot_dir.mkdir()
        target_ok = ws_dir / "note.txt"
        target_bad = prot_dir / "secret.txt"

        class _ScriptedLLM:
            def __init__(self, calls: list[LLMResponse]) -> None:
                self._calls = list(calls)

            async def chat_completion(self, *_: Any, **__: Any) -> LLMResponse:
                return self._calls.pop(0)

        # (a) read_only_safe auto-denies coding.code_write cleanly without creating approval
        llm_ro = _ScriptedLLM(
            [
                LLMResponse(
                    content="",
                    reasoning_content=None,
                    tool_calls=(
                        LLMToolCall(
                            id="tc1",
                            name="coding__code_write",
                            arguments_raw=json.dumps({"path": str(target_ok), "content": "hi"}),
                        ),
                    ),
                    model="local-primary",
                    usage={},
                ),
                LLMResponse(
                    content="Could not write because read_only_safe denied it.",
                    reasoning_content=None,
                    tool_calls=(),
                    model="local-primary",
                    usage={},
                ),
            ]
        )
        db, _, _, orch, _, _ = _setup_orchestrator_harness(
            tmp_path / "ro", llm_ro, allowed_dirs=[str(ws_dir.resolve())]
        )
        sess = db.create_session(
            "RO Auto",
            model_profile="primary",
            coding_mode="code",
            workspace_path=str(ws_dir.resolve()),
            permission_mode="request_review",
        )
        turn = await orch.run_turn(
            sess.id,
            "Try writing a file",
            automation_approval_policy="read_only_safe",
        )
        assert turn.status == "completed"
        assert turn.pending_approvals == ()
        assert not target_ok.exists()
        assert db.list_pending_approvals(session_id=sess.id) == []
        assert any(
            t.get("decision") == "deny" and "read_only_safe" in str(t.get("output"))
            for t in turn.tool_trace
        )
        db.close()

        class _FakeCodingHub(_NoopHub):
            def list_connected_servers(self) -> dict[str, int]:
                return {"coding": 2}

            def list_openai_tools(self) -> list[dict[str, Any]]:
                return [
                    {
                        "type": "function",
                        "function": {
                            "name": "coding__code_write",
                            "description": "Write a file",
                            "parameters": {
                                "type": "object",
                                "properties": {
                                    "path": {"type": "string"},
                                    "content": {"type": "string"},
                                },
                                "required": ["path", "content"],
                            },
                        },
                    },
                    {
                        "type": "function",
                        "function": {
                            "name": "coding__code_run",
                            "description": "Run a shell command",
                            "parameters": {
                                "type": "object",
                                "properties": {
                                    "command": {"type": "string"},
                                    "cwd": {"type": "string"},
                                    "allow_network": {"type": "boolean"},
                                },
                                "required": ["command"],
                            },
                        },
                    },
                ]

            async def call_tool(self, name: str, args: dict[str, Any]) -> str:
                if name == "coding.code_write":
                    p = Path(str(args["path"]))
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(str(args["content"]), encoding="utf-8")
                    return json.dumps({"ok": True, "path": str(p)})
                return json.dumps({"ok": False, "error": f"unexpected tool {name}"})

        # (b) scoped_workspace_auto_apply writes inside trusted ws, blocks Protected Blocklist,
        # and auto-denies one-shot network override (sandbox_network_enabled=false ceiling).
        llm_sc = _ScriptedLLM(
            [
                LLMResponse(
                    content="",
                    reasoning_content=None,
                    tool_calls=(
                        LLMToolCall(
                            id="tc_ok",
                            name="coding__code_write",
                            arguments_raw=json.dumps({"path": str(target_ok), "content": "ok"}),
                        ),
                        LLMToolCall(
                            id="tc_bad",
                            name="coding__code_write",
                            arguments_raw=json.dumps({"path": str(target_bad), "content": "no"}),
                        ),
                        LLMToolCall(
                            id="tc_net",
                            name="coding__code_run",
                            arguments_raw=json.dumps(
                                {
                                    "command": "curl https://example.com",
                                    "cwd": str(ws_dir.resolve()),
                                    "allow_network": True,
                                }
                            ),
                        ),
                    ),
                    model="local-primary",
                    usage={},
                ),
                LLMResponse(
                    content="Wrote workspace file; protected path and network override blocked.",
                    reasoning_content=None,
                    tool_calls=(),
                    model="local-primary",
                    usage={},
                ),
            ]
        )
        db2, _, _, orch2, _, _ = _setup_orchestrator_harness(
            tmp_path / "sc",
            llm_sc,
            allowed_dirs=[str(ws_dir.resolve())],
            mcp_hub=_FakeCodingHub(),
        )
        # Ensure protected dir matches target_bad's parent
        orch2.coding_policy_store.update(
            confirm_protected_override=True,
            allowed_directories=[str(ws_dir.resolve())],
            protected_directories=[str(prot_dir.resolve())],
            sandbox_enabled=True,
            sandbox_network_enabled=False,
        )
        sess2 = db2.create_session(
            "Scoped Auto",
            model_profile="primary",
            coding_mode="code",
            workspace_path=str(ws_dir.resolve()),
            workspace_trusted=True,
            permission_mode="auto",
            auto_apply_edits=True,
        )
        turn2 = await orch2.run_turn(
            sess2.id,
            "Write note and try secret",
            automation_approval_policy="scoped_workspace_auto_apply",
        )
        assert turn2.status == "completed"
        assert target_ok.exists() and target_ok.read_text(encoding="utf-8") == "ok"
        assert not target_bad.exists()
        assert any("Protected Blocklist" in str(t.get("output")) for t in turn2.tool_trace)
        assert any(
            t.get("call_id") == "tc_net"
            and t.get("decision") == "deny"
            and "scoped_workspace_auto_apply" in str(t.get("output"))
            for t in turn2.tool_trace
        )
        db2.close()

    asyncio.run(_run())


def test_pause_and_notify_resume_and_timeout(tmp_path: Path) -> None:
    async def _run() -> None:
        db = Database(tmp_path / "pause.db")
        event_bus = EventBus()
        run_manager = RunManager(db, event_bus=event_bus)
        seen_events: list[str] = []
        sub = event_bus.subscribe(global_events=True)

        class _PauseOrch:
            config = DaemonConfig(
                db_path=tmp_path / "pause.db",
                token_path=tmp_path / "pause.token",
                default_profile="primary",
                model_profiles={
                    "primary": ModelProfile(model="local-p", resource_pool="local_gpu"),
                    "cloud:test:fast": ModelProfile(model="cloud-f", resource_pool="cloud"),
                },
            )

            def resolve_model_profile(self, model_id: str) -> tuple[ModelProfile, None]:
                if model_id.startswith("cloud:"):
                    return self.config.model_profiles["cloud:test:fast"], None
                return self.config.model_profiles["primary"], None

            async def run_turn(self, session_id: str, user_content: str, **_: Any) -> TurnResult:
                del user_content
                audit = db.record_audit_event(
                    session_id=session_id,
                    tool_name="coding.code_run",
                    arguments={"command": "echo hi"},
                    policy_tier="tier_1_local_write",
                    decision="require_approval",
                    approval_status="pending",
                )
                ap = db.create_approval(
                    audit_id=audit.id,
                    session_id=session_id,
                    tool_name="coding.code_run",
                    arguments={"command": "echo hi"},
                    policy_tier="tier_1_local_write",
                    dry_run_preview="echo hi",
                )
                return TurnResult(
                    session_id=session_id,
                    status="awaiting_approval",
                    assistant_message=None,
                    tool_events=(),
                    pending_approvals=(ap,),
                    tool_trace=(),
                )

        scheduler = AutomationScheduler(
            db=db,
            orchestrator=_PauseOrch(),
            run_manager=run_manager,
            event_bus=event_bus,
        )

        # (a) Approve -> resumes cleanly
        auto_ok = db.create_automation(
            name="Pause OK",
            approval_policy="pause_and_notify",
            approval_timeout_s=5,
            default_model="cloud:test:fast",
            steps_json=json.dumps([{"id": "s1", "name": "S1", "prompt": "do it"}]),
        )
        run_ok = await scheduler.trigger_run(auto_ok.id, wait=False)
        ap_id: str | None = None
        for _ in range(50):
            try:
                ev = await asyncio.wait_for(sub.queue.get(), timeout=0.05)
                seen_events.append(ev.event_type)
                if ev.event_type == "automation_approval_needed":
                    ap_id = str(ev.payload["approval_id"])
                    break
            except TimeoutError:
                continue
        assert ap_id is not None
        assert "automation_approval_needed" in seen_events
        run_row = db.get_automation_run(run_ok.id)
        assert run_row is not None and run_row.status == "awaiting_approval"
        assert run_row.session_id is not None
        db.add_message(run_row.session_id, "assistant", "RESUMED_OK")
        db.resolve_approval(ap_id, ApprovalStatus.APPROVED, resolved_by="test")
        event_bus.publish(
            "approval_resolved",
            {"approval_id": ap_id, "session_id": run_row.session_id, "status": "approved"},
            session_id=run_row.session_id,
        )
        for _ in range(50):
            ref = db.get_automation_run(run_ok.id)
            if ref is not None and ref.status == "completed":
                break
            await asyncio.sleep(0.02)
        final_ok = db.get_automation_run(run_ok.id)
        assert final_ok is not None and final_ok.status == "completed"
        assert final_ok.summary == "RESUMED_OK"

        # (b) Timeout expires approval cleanly
        auto_to = db.create_automation(
            name="Pause Timeout",
            approval_policy="pause_and_notify",
            approval_timeout_s=1,
            default_model="cloud:test:fast",
            steps_json=json.dumps([{"id": "s1", "name": "S1", "prompt": "wait"}]),
        )
        run_to = await scheduler.trigger_run(auto_to.id, wait=True)
        assert run_to.status == "timed_out"
        assert run_to.session_id is not None
        aps = db.list_approvals(session_id=run_to.session_id)
        assert len(aps) == 1 and aps[0].status is ApprovalStatus.EXPIRED

        sub.close()
        await scheduler.stop()
        db.close()

    asyncio.run(_run())


# ------------------------------------------------------------------
# 6. Hidden Backing Session, Continue in Chat & 30-Day SQLite TTL
# ------------------------------------------------------------------


def test_hidden_session_continue_in_chat_ttl_and_cascade(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        st = app.state.daemon
        local_db = Database(tmp_path / "auto22a.db")
        try:
            # Create automation + hidden backing session + run
            resp = client.post(
                "/automations",
                headers=AUTH_HEADERS,
                json={
                    "name": "TTL Auto",
                    "steps": [{"id": "s1", "name": "S1", "prompt": "ping"}],
                },
            )
            assert resp.status_code == 201
            auto_id = resp.json()["id"]

            run1 = local_db.create_automation_run(
                automation_id=auto_id, trigger_type="manual", status="completed"
            )
            sess1 = local_db.create_session(
                "Hidden Run 1",
                is_automation_hidden=True,
                automation_run_id=run1.id,
            )
            local_db.update_automation_run(run1.id, session_id=sess1.id)
            local_db.create_automation_step_run(
                run_id=run1.id, step_id="s1", step_name="S1", step_index=0, status="completed"
            )

            # Hidden from default GET /sessions, visible with include_automation=true
            default_sids = {s["id"] for s in client.get("/sessions", headers=AUTH_HEADERS).json()}
            assert sess1.id not in default_sids
            all_sids = {
                s["id"]
                for s in client.get(
                    "/sessions?include_automation=true", headers=AUTH_HEADERS
                ).json()
            }
            assert sess1.id in all_sids

            # Promote run1 via Continue in Chat -> broadcasts session_created & appears in /sessions
            sub = st.event_bus.subscribe(global_events=True)
            promo = client.post(
                f"/automations/runs/{run1.id}/continue-in-chat", headers=AUTH_HEADERS
            )
            assert promo.status_code == 200
            assert promo.json()["session_id"] == sess1.id
            emitted: list[str] = []
            while not sub.queue.empty():
                emitted.append(sub.queue.get_nowait().event_type)
            sub.close()
            assert "session_created" in emitted

            after_sids = {s["id"] for s in client.get("/sessions", headers=AUTH_HEADERS).json()}
            assert sess1.id in after_sids

            # Second unpromoted run -> backdate past 30-day TTL
            run2 = local_db.create_automation_run(
                automation_id=auto_id, trigger_type="schedule", status="completed"
            )
            sess2 = local_db.create_session(
                "Hidden Run 2",
                is_automation_hidden=True,
                automation_run_id=run2.id,
            )
            local_db.update_automation_run(run2.id, session_id=sess2.id)
            local_db.create_automation_step_run(
                run_id=run2.id, step_id="s1", step_name="S1", step_index=0, status="completed"
            )

            past_epoch = time.time() - 3600
            with local_db.connection:
                local_db.connection.execute(
                    "UPDATE automation_runs SET expires_at = ? WHERE id IN (?, ?)",
                    (past_epoch, run1.id, run2.id),
                )
                local_db.connection.execute(
                    "UPDATE automation_step_runs SET expires_at = ? WHERE run_id IN (?, ?)",
                    (past_epoch, run1.id, run2.id),
                )

            hygiene = local_db.run_sqlite_hygiene(ttl_days=30, force=True)
            assert hygiene["ttl_rows_pruned"] >= 4
            assert hygiene["automation_sessions_pruned"] >= 1
            # Expired runs & step runs deleted, automation definition kept
            assert local_db.get_automation(auto_id) is not None
            assert local_db.get_automation_run(run1.id) is None
            assert local_db.get_automation_run(run2.id) is None
            assert local_db.list_automation_step_runs(run2.id) == []
            # Unpromoted hidden session deleted; promoted session survives!
            assert local_db.get_session(sess2.id) is None
            assert local_db.get_session(sess1.id) is not None

            # Third run -> DELETE /automations/{id} cascades cleanly with 0 orphan rows
            run3 = local_db.create_automation_run(
                automation_id=auto_id, trigger_type="manual", status="completed"
            )
            sess3 = local_db.create_session(
                "Hidden Run 3",
                is_automation_hidden=True,
                automation_run_id=run3.id,
            )
            local_db.update_automation_run(run3.id, session_id=sess3.id)
            local_db.create_automation_step_run(
                run_id=run3.id, step_id="s1", step_name="S1", step_index=0, status="completed"
            )
            del_resp = client.delete(f"/automations/{auto_id}", headers=AUTH_HEADERS)
            assert del_resp.status_code == 200
            assert local_db.get_automation(auto_id) is None
            assert local_db.get_automation_run(run3.id) is None
            assert local_db.list_automation_step_runs(run3.id) == []
            assert local_db.get_session(sess3.id) is None
        finally:
            local_db.close()


def test_telegram_send_notification_disabled_is_noop(tmp_path: Path) -> None:
    async def _run() -> None:
        store = TelegramConfigStore(tmp_path / "telegram.json")
        svc = TelegramBotService(
            store=store,
            get_state=lambda: None,  # type: ignore[return-value]
            event_bus=EventBus(),
        )
        assert await svc.send_notification("hello") is False

    asyncio.run(_run())
