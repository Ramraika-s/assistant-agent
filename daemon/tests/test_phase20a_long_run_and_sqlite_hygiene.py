"""Hermetic tests for Task 20A: streaming, doom-loop, compaction, Soft Stop, SQLite hygiene."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from assistant_agent.agent.orchestrator import AgentOrchestrator
from assistant_agent.agent.runs import RunManager
from assistant_agent.api import create_app
from assistant_agent.cloud.adapters import (
    DEFAULT_CLOUD_READ_TIMEOUT_SECONDS,
    AnthropicMessagesAdapter,
    OpenAICompatibleAdapter,
    build_cloud_streaming_timeout,
)
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import (
    LLMResponse,
    LLMToolCall,
    LocalLLMClient,
)
from assistant_agent.llm.client import build_streaming_llm_timeout
from assistant_agent.memory import MemoryManager
from assistant_agent.policy import PolicyEngine
from assistant_agent.storage import ApprovalStatus, Database
from assistant_agent.vision import VisionInspector

TEST_API_TOKEN = "phase20a-test-token-12345"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}


def _coding_tools() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": "coding__code_read",
                "description": "Read a file.",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "coding__code_write",
                "description": "Write a file.",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                    "required": ["path", "content"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "coding__code_glob",
                "description": "Glob files.",
                "parameters": {
                    "type": "object",
                    "properties": {"pattern": {"type": "string"}},
                    "required": ["pattern"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "coding__code_run",
                "description": "Run a shell command.",
                "parameters": {
                    "type": "object",
                    "properties": {"command": {"type": "string"}},
                    "required": ["command"],
                },
            },
        },
    ]


class FakeCodingHub:
    def __init__(self, workspace: Path, handler: Any = None) -> None:
        self.workspace = workspace
        self.handler = handler
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {"coding": len(_coding_tools())}

    def list_openai_tools(
        self, allowed_canonical_names: set[str] | None = None
    ) -> list[dict[str, Any]]:
        return _coding_tools()

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        self.calls.append((canonical_name, dict(arguments)))
        if self.handler is not None:
            return await self.handler(canonical_name, arguments)
        if canonical_name == "coding.code_read":
            p = self.workspace / str(arguments.get("path", ""))
            if not p.exists():
                return json.dumps({"ok": False, "error": f"File not found: {p.name}"})
            return json.dumps({"ok": True, "path": str(p), "content": p.read_text("utf-8")})
        if canonical_name == "coding.code_write":
            p = self.workspace / str(arguments.get("path", ""))
            p.parent.mkdir(parents=True, exist_ok=True)
            content = str(arguments.get("content", ""))
            p.write_text(content, encoding="utf-8")
            return json.dumps(
                {
                    "ok": True,
                    "path": str(p),
                    "created": True,
                    "sha256_after": "abc123",
                    "diff": "",
                }
            )
        if canonical_name == "coding.code_glob":
            return json.dumps({"ok": True, "matches": ["a.txt"]})
        if canonical_name == "coding.code_run":
            return json.dumps({"ok": True, "exit_code": 0, "stdout": "ok", "stderr": ""})
        return json.dumps({"ok": False, "error": f"Unknown tool: {canonical_name}"})


class ScriptedLLM:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    async def health_check(self) -> bool:
        return True

    async def chat_completion(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        on_delta: Any = None,
    ) -> LLMResponse:
        self.calls.append(
            {
                "profile": profile.model,
                "messages": [dict(m) for m in messages],
                "tools": tools,
                "max_tokens": max_tokens,
            }
        )
        return await self._handler(len(self.calls) - 1, messages, tools, on_delta)


def _make_orchestrator(
    tmp_path: Path,
    workspace: Path,
    llm: Any,
    hub: FakeCodingHub,
    *,
    context_window: int = 32768,
) -> tuple[Database, AgentOrchestrator]:
    db = Database(tmp_path / "test.db")
    cfg = DaemonConfig(
        db_path=tmp_path / "test.db",
        token_path=tmp_path / "daemon.token",
        model_profiles={
            "primary": ModelProfile(
                model="primary",
                display_name="Primary",
                short_label="Primary",
                context_window=context_window,
                supports_tools=True,
            )
        },
    )
    policy = PolicyEngine(home_dir=tmp_path, repo_root=tmp_path)
    mem = MemoryManager(db=db, llm_client=llm, api_token=TEST_API_TOKEN, config=cfg)
    vision = VisionInspector(llm_client=llm, config=cfg, repo_root=tmp_path, home_dir=tmp_path)
    orch = AgentOrchestrator(
        config=cfg,
        db=db,
        policy=policy,
        llm_client=llm,
        mcp_hub=hub,  # type: ignore[arg-type]
        vision_inspector=vision,
        memory_manager=mem,
        max_steps=8,
    )
    # Configure workspace allowlist & trust cleanly inside tmp_path
    coding_pol = orch.coding_policy_store.get()
    orch.coding_policy_store.update(
        allowed_directories=[*coding_pol.allowed_directories, str(workspace.resolve())],
    )
    return db, orch


def test_llm_streaming_timeouts_have_no_short_wall_clock_cap() -> None:
    local_to = build_streaming_llm_timeout()
    assert local_to.connect == 30.0
    assert local_to.read is not None and local_to.read >= 300.0
    assert local_to.write == 60.0
    assert local_to.pool == 30.0

    local_client = LocalLLMClient("http://127.0.0.1:8080/v1")
    assert local_client._client.timeout.read is not None
    assert local_client._client.timeout.read >= 300.0

    cloud_to = build_cloud_streaming_timeout()
    assert DEFAULT_CLOUD_READ_TIMEOUT_SECONDS >= 300.0
    assert cloud_to.connect == 30.0
    assert cloud_to.read is not None and cloud_to.read >= 300.0
    assert cloud_to.write == 60.0
    assert cloud_to.pool == 30.0

    oa = OpenAICompatibleAdapter()
    anth = AnthropicMessagesAdapter()
    assert oa.timeout >= 300.0
    assert anth.timeout >= 300.0


def test_code_mode_allows_35_plus_steps_with_zero_doom_loop_false_positives(
    tmp_path: Path,
) -> None:
    async def _run() -> None:
        workspace = tmp_path / "ws"
        workspace.mkdir()
        hub = FakeCodingHub(workspace)
        total_tool_steps = 36

        async def _handler(step: int, messages: Any, tools: Any, on_delta: Any) -> LLMResponse:
            if step < total_tool_steps:
                fname = f"file_{step}.txt"
                return LLMResponse(
                    content="",
                    reasoning_content=None,
                    tool_calls=(
                        LLMToolCall(
                            id=f"c_{step}",
                            name="coding__code_write",
                            arguments_raw=json.dumps(
                                {"path": str(workspace / fname), "content": f"v{step}"}
                            ),
                        ),
                    ),
                    model="primary",
                    usage={},
                )
            return LLMResponse(
                content=f"Wrote {total_tool_steps} files.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            )

        db, orch = _make_orchestrator(tmp_path, workspace, ScriptedLLM(_handler), hub)
        try:
            sess = db.create_session(
                "Long build",
                coding_mode="code",
                permission_mode="turbo",
                auto_apply_edits=True,
                workspace_path=str(workspace.resolve()),
                workspace_trusted=True,
            )
            res = await orch.run_turn(sess.id, "Build 36 files", workspace_trusted=True)
            assert res.status == "completed"
            assert res.pause_reason is None
            assert res.assistant_message is not None
            assert res.assistant_message.content == "Wrote 36 files."
            assert len(hub.calls) == total_tool_steps
            assert (workspace / "file_35.txt").read_text("utf-8") == "v35"
        finally:
            db.close()

    asyncio.run(_run())


def test_doom_loop_nudges_at_4_and_soft_stops_at_6(tmp_path: Path) -> None:
    async def _run() -> None:
        workspace = tmp_path / "ws"
        workspace.mkdir()
        hub = FakeCodingHub(workspace)
        observed_nudges: dict[int, bool] = {}

        async def _handler(step: int, messages: Any, tools: Any, on_delta: Any) -> LLMResponse:
            joined = "\n".join(str(m.get("content") or "") for m in messages)
            if "Doom-loop warning" in joined:
                observed_nudges[step] = True
            return LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id=f"c_{step}",
                        name="coding__code_read",
                        arguments_raw=json.dumps({"path": str(workspace / "missing.txt")}),
                    ),
                ),
                model="primary",
                usage={},
            )

        db, orch = _make_orchestrator(tmp_path, workspace, ScriptedLLM(_handler), hub)
        events: list[tuple[str, dict[str, Any]]] = []

        async def _on_event(etype: str, payload: dict[str, Any]) -> None:
            events.append((etype, payload))

        try:
            sess = db.create_session(
                "Doom loop test",
                coding_mode="code",
                permission_mode="turbo",
                workspace_path=str(workspace.resolve()),
                workspace_trusted=True,
            )
            res = await orch.run_turn(
                sess.id, "Read missing", on_event=_on_event, workspace_trusted=True
            )
            assert res.status == "paused"
            assert res.pause_reason == "doom_loop"
            assert len(hub.calls) == 6
            assert observed_nudges.get(4) is True
            event_types = [t for t, _ in events]
            assert "run_paused" in event_types
            assert "run_stopped" in event_types
            stop_payload = next(p for t, p in events if t == "run_stopped")
            assert stop_payload["reason"] == "doom_loop"
            assert res.assistant_message is not None
            assert res.assistant_message.stopped is True
            assert len(res.tool_trace) == 6
        finally:
            db.close()

    asyncio.run(_run())


def test_doom_loop_detects_ab_oscillation(tmp_path: Path) -> None:
    async def _run() -> None:
        workspace = tmp_path / "ws"
        workspace.mkdir()
        hub = FakeCodingHub(workspace)
        nudged_steps: list[int] = []

        async def _handler(step: int, messages: Any, tools: Any, on_delta: Any) -> LLMResponse:
            if any("Doom-loop warning" in str(m.get("content") or "") for m in messages):
                nudged_steps.append(step)
            target = "a.missing" if step % 2 == 0 else "b.missing"
            return LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id=f"c_{step}",
                        name="coding__code_read",
                        arguments_raw=json.dumps({"path": str(workspace / target)}),
                    ),
                ),
                model="primary",
                usage={},
            )

        db, orch = _make_orchestrator(tmp_path, workspace, ScriptedLLM(_handler), hub)
        try:
            sess = db.create_session(
                "Oscillation test",
                coding_mode="code",
                permission_mode="turbo",
                workspace_path=str(workspace.resolve()),
                workspace_trusted=True,
            )
            res = await orch.run_turn(sess.id, "Loop AB", workspace_trusted=True)
            assert res.status == "paused"
            assert res.pause_reason == "doom_loop"
            assert len(hub.calls) == 6
            assert 4 in nudged_steps
        finally:
            db.close()

    asyncio.run(_run())


def test_mid_run_auto_compaction_preserves_read_files_and_workspace_context(
    tmp_path: Path,
) -> None:
    async def _run() -> None:
        workspace = tmp_path / "ws"
        workspace.mkdir()
        seed = workspace / "existing.py"
        seed.write_text("VALUE = 1\n" + ("# pad\n" * 600), encoding="utf-8")
        (workspace / "AGENTS.md").write_text(
            "# Workspace Rules\nKEEP_ME_MARKER\n", encoding="utf-8"
        )
        hub = FakeCodingHub(workspace)
        compaction_calls = 0

        async def _handler(step: int, messages: Any, tools: Any, on_delta: Any) -> LLMResponse:
            nonlocal compaction_calls
            if tools is None:
                compaction_calls += 1
                return LLMResponse(
                    content=(
                        "## Goal & Decisions\nKeep editing existing.py.\n"
                        "## Exact Files, Commands & Values\nexisting.py\n"
                        "## Verified Tool Findings\nRead existing.py.\n"
                        "## Open Tasks & Next Steps\nFinish turn."
                    ),
                    reasoning_content=None,
                    tool_calls=(),
                    model="primary",
                    usage={"prompt_tokens": 200, "completion_tokens": 50, "total_tokens": 250},
                )
            tool_steps = step - compaction_calls
            if tool_steps == 0:
                return LLMResponse(
                    content="",
                    reasoning_content=None,
                    tool_calls=(
                        LLMToolCall(
                            id="read_seed",
                            name="coding__code_read",
                            arguments_raw=json.dumps({"path": str(seed)}),
                        ),
                    ),
                    model="primary",
                    usage={"prompt_tokens": 1200, "completion_tokens": 40, "total_tokens": 1240},
                )
            if tool_steps < 5:
                return LLMResponse(
                    content="",
                    reasoning_content=None,
                    tool_calls=(
                        LLMToolCall(
                            id=f"glob_{tool_steps}",
                            name="coding__code_glob",
                            arguments_raw=json.dumps({"pattern": f"*.py{tool_steps}"}),
                        ),
                    ),
                    model="primary",
                    usage={"prompt_tokens": 1800, "completion_tokens": 40, "total_tokens": 1840},
                )
            return LLMResponse(
                content="Done after mid-run compaction.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={"prompt_tokens": 400, "completion_tokens": 20, "total_tokens": 420},
            )

        # Small context window (2048) ensures mid-run compaction triggers cleanly
        db, orch = _make_orchestrator(
            tmp_path, workspace, ScriptedLLM(_handler), hub, context_window=2048
        )
        events: list[tuple[str, dict[str, Any]]] = []

        async def _on_event(etype: str, payload: dict[str, Any]) -> None:
            events.append((etype, payload))

        try:
            sess = db.create_session(
                "Mid compact",
                coding_mode="code",
                permission_mode="turbo",
                workspace_path=str(workspace.resolve()),
                workspace_trusted=True,
            )
            res = await orch.run_turn(
                sess.id, "Inspect and summarize", on_event=_on_event, workspace_trusted=True
            )
            assert res.status == "completed"
            assert compaction_calls >= 1
            mid_events = [p for t, p in events if t == "context_compacted" and p.get("mid_turn")]
            assert len(mid_events) >= 1
            # read_files_in_session MUST still contain existing.py after mid-run compaction!
            assert orch.check_read_before_edit(str(seed), session_id=sess.id) is None
            # Workspace context (AGENTS.md marker) must still appear in messages after compaction
            built = orch._build_openai_messages(
                sess.id,
                turn_workspace_context="KEEP_ME_MARKER",
            )
            assert any("KEEP_ME_MARKER" in str(m.get("content") or "") for m in built)
        finally:
            db.close()

    asyncio.run(_run())


def test_run_manager_emits_activity_heartbeats_and_clean_user_stop(tmp_path: Path) -> None:
    async def _run() -> None:
        db = Database(tmp_path / "hb.db")
        sess = db.create_session("HB Session", mode="orchestrator")
        rm = RunManager(db, heartbeat_interval_seconds=0.04)
        seen_events: list[tuple[str, dict[str, Any]]] = []
        release = asyncio.Event()

        async def _runner(on_event: Any) -> Any:
            await on_event("turn_started", {"session_id": sess.id, "model_profile": "primary"})
            await on_event(
                "tool_call_started",
                {
                    "session_id": sess.id,
                    "call_id": "t1",
                    "tool_name": "coding.code_read",
                    "arguments": {"path": "src/app.py"},
                },
            )
            await asyncio.sleep(0.08)
            await on_event(
                "tool_call_finished",
                {
                    "session_id": sess.id,
                    "call_id": "t1",
                    "tool_name": "coding.code_read",
                    "arguments": {"path": "src/app.py"},
                    "output": "ok",
                    "tier": "tier_0_read_only",
                    "decision": "auto_allow",
                    "duration_ms": 20,
                    "status": "completed",
                },
            )
            await on_event(
                "tool_call_started",
                {
                    "session_id": sess.id,
                    "call_id": "t2",
                    "tool_name": "coding.code_run",
                    "arguments": {"command": "pytest"},
                },
            )
            await asyncio.sleep(0.08)
            await release.wait()

        try:
            run = rm.start_run(session_id=sess.id, resource_pool="local_gpu", runner=_runner)
            replay, q = rm.subscribe_run(run)
            seen_events.extend((str(e.get("type")), e) for e in replay)
            for _ in range(10):
                ev = await asyncio.wait_for(q.get(), timeout=1.0)
                if ev is None:
                    break
                seen_events.append((str(ev.get("type")), ev))
                if sum(1 for t, _ in seen_events if t == "run_heartbeat") >= 2:
                    break
            hb_phases = {p.get("phase") for t, p in seen_events if t == "run_heartbeat"}
            assert hb_phases & {"reading_file", "running_command", "thinking"}
            stopped, stopped_run = await rm.stop_run(sess.id, reason="user_stop")
            assert stopped is True
            assert stopped_run is not None
            assert stopped_run.status == "stopped"
            assert stopped_run.stopped_message is not None
            # Drain remaining events
            while not q.empty():
                ev = q.get_nowait()
                if ev is None:
                    break
                seen_events.append((str(ev.get("type")), ev))
            assert any(
                t == "run_stopped" and p.get("reason") == "user_stop" for t, p in seen_events
            )
        finally:
            db.close()

    asyncio.run(_run())


def test_fire_and_stream_chat_wait_false_returns_running_immediately(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    hub = FakeCodingHub(workspace)

    async def _handler(step: int, messages: Any, tools: Any, on_delta: Any) -> LLMResponse:
        await asyncio.sleep(0.1)
        return LLMResponse(
            content="streamed done",
            reasoning_content=None,
            tool_calls=(),
            model="primary",
            usage={},
        )

    cfg = DaemonConfig(
        db_path=tmp_path / "api.db",
        token_path=tmp_path / "daemon.token",
    )
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        llm_client=ScriptedLLM(_handler),  # type: ignore[arg-type]
        mcp_hub=hub,  # type: ignore[arg-type]
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        enable_cloud_auto_sync=False,
        api_token=TEST_API_TOKEN,
    )
    with TestClient(app, headers=AUTH_HEADERS) as client:
        sess = client.post("/sessions", json={"title": "Async Chat"}).json()
        sid = sess["id"]
        resp = client.post(
            f"/sessions/{sid}/chat?wait=false",
            json={"content": "hello"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "running"
        assert body["run_id"]
        # Wait for background run to finish cleanly via /sessions/{id}/run
        for _ in range(50):
            r = client.get(f"/sessions/{sid}/run").json()
            if not r["active"] and r["status"] == "completed":
                break
            time.sleep(0.02)
        msgs = client.get(f"/sessions/{sid}/messages").json()
        assert any(m["role"] == "assistant" and m["content"] == "streamed done" for m in msgs)


def test_sqlite_zero_bloat_hygiene_cascade_ttl_and_incremental_vacuum(tmp_path: Path) -> None:
    # 1. Create a legacy auto_vacuum=0 database file first and verify migration to 2.
    legacy_path = tmp_path / "legacy.db"
    raw = sqlite3.connect(legacy_path)
    raw.execute("CREATE TABLE dummy (id INTEGER PRIMARY KEY, body TEXT)")
    raw.execute("INSERT INTO dummy (body) VALUES (?)", ("x" * 10000,))
    raw.commit()
    assert raw.execute("PRAGMA auto_vacuum;").fetchone()[0] == 0
    raw.close()

    with Database(legacy_path) as db:
        assert int(db.connection.execute("PRAGMA auto_vacuum;").fetchone()[0]) == 2

        # 2. delete_session leaves zero orphans across all session-owned tables + approvals
        s1 = db.create_session("Delete Me")
        db.add_message(s1.id, "user", "hi")
        db.create_compaction(
            session_id=s1.id,
            compacted_through_message_id="m1",
            summary_text="sum",
            tokens_before=100,
            tokens_after=50,
            messages_compacted=1,
        )
        b1 = db.create_subagent_batch(
            session_id=s1.id,
            parent_turn_user_message_id=None,
            coordinator_tool_call_id="tc1",
            coordinator_model_profile="primary",
            status="completed",
        )
        db.create_subagent_run(
            batch_id=b1.id,
            session_id=s1.id,
            slot_index=0,
            role="Researcher",
            goal="Goal",
            connectors=[],
            model_profile="primary",
            status="completed",
        )
        aud = db.record_audit_event(
            session_id=s1.id,
            tool_name="coding.code_write",
            arguments={"path": "a.py"},
            policy_tier="tier_1_local_write",
            decision="require_approval",
        )
        ap = db.create_approval(
            audit_id=aud.id,
            session_id=s1.id,
            tool_name="coding.code_write",
            arguments={"path": "a.py"},
            policy_tier="tier_1_local_write",
            dry_run_preview="{}",
        )
        db.resolve_approval(ap.id, ApprovalStatus.APPROVED)
        assert db.delete_session(s1.id) is True

        for tbl in (
            "messages",
            "session_compactions",
            "subagent_batches",
            "subagent_runs",
            "session_attachments",
            "session_repos",
            "approvals",
        ):
            cnt = int(
                db.connection.execute(
                    f"SELECT COUNT(*) FROM {tbl} WHERE session_id = ?", (s1.id,)
                ).fetchone()[0]
            )
            assert cnt == 0, f"Found {cnt} orphan row(s) in {tbl}"

        # 3. TTL hygiene prunes >30d resolved approvals & batches while preserving <30d rows
        s_keep = db.create_session("Keep Me")
        old_ts = (datetime.now(UTC) - timedelta(days=45)).isoformat()
        fresh_ts = (datetime.now(UTC) - timedelta(days=5)).isoformat()

        aud_old = db.record_audit_event(
            session_id=s_keep.id,
            tool_name="coding.code_write",
            arguments={},
            policy_tier="tier_1_local_write",
            decision="require_approval",
        )
        ap_old = db.create_approval(
            audit_id=aud_old.id,
            session_id=s_keep.id,
            tool_name="coding.code_write",
            arguments={},
            policy_tier="tier_1_local_write",
            dry_run_preview="{}",
        )
        db.resolve_approval(ap_old.id, ApprovalStatus.DENIED)
        db.connection.execute(
            "UPDATE approvals SET created_at = ?, resolved_at = ? WHERE id = ?",
            (old_ts, old_ts, ap_old.id),
        )

        aud_fresh = db.record_audit_event(
            session_id=s_keep.id,
            tool_name="coding.code_write",
            arguments={},
            policy_tier="tier_1_local_write",
            decision="require_approval",
        )
        ap_fresh = db.create_approval(
            audit_id=aud_fresh.id,
            session_id=s_keep.id,
            tool_name="coding.code_write",
            arguments={},
            policy_tier="tier_1_local_write",
            dry_run_preview="{}",
        )
        db.resolve_approval(ap_fresh.id, ApprovalStatus.APPROVED)
        db.connection.execute(
            "UPDATE approvals SET created_at = ?, resolved_at = ? WHERE id = ?",
            (fresh_ts, fresh_ts, ap_fresh.id),
        )

        b_old = db.create_subagent_batch(
            session_id=s_keep.id,
            parent_turn_user_message_id=None,
            coordinator_tool_call_id="old",
            coordinator_model_profile="primary",
            status="completed",
        )
        db.connection.execute(
            "UPDATE subagent_batches SET updated_at = ? WHERE id = ?", (old_ts, b_old.id)
        )
        b_fresh = db.create_subagent_batch(
            session_id=s_keep.id,
            parent_turn_user_message_id=None,
            coordinator_tool_call_id="fresh",
            coordinator_model_profile="primary",
            status="completed",
        )
        db.connection.execute(
            "UPDATE subagent_batches SET updated_at = ? WHERE id = ?", (fresh_ts, b_fresh.id)
        )

        # Registered custom expires_at TTL table (Task 20B hook)
        db.connection.execute(
            "CREATE TABLE diff_history_stub (id TEXT PRIMARY KEY, expires_at TEXT)"
        )
        db.connection.execute(
            "INSERT INTO diff_history_stub VALUES (?, ?), (?, ?)",
            ("exp", old_ts, "live", (datetime.now(UTC) + timedelta(days=10)).isoformat()),
        )
        db.connection.commit()
        db.register_ttl_table("diff_history_stub", "expires_at")

        # Create freelist pages and confirm incremental_vacuum shrinks them
        db.connection.execute("CREATE TABLE bloat (id INTEGER PRIMARY KEY, pad TEXT)")
        db.connection.executemany(
            "INSERT INTO bloat (pad) VALUES (?)", [("z" * 4000,) for _ in range(40)]
        )
        db.connection.execute("DELETE FROM bloat")
        db.connection.commit()

        stats = db.run_sqlite_hygiene(ttl_days=30, force=True, vacuum_pages=200)
        assert stats["auto_vacuum"] == 2
        assert stats["approvals_pruned"] == 1
        assert stats["subagent_batches_pruned"] == 1
        assert stats["ttl_rows_pruned"] == 1
        assert stats["freelist_after"] < stats["freelist_before"]

        assert db.get_approval(ap_old.id) is None
        assert db.get_approval(ap_fresh.id) is not None
        assert db.get_subagent_batch(b_old.id) is None
        assert db.get_subagent_batch(b_fresh.id) is not None
        remaining_ttl = [
            r[0] for r in db.connection.execute("SELECT id FROM diff_history_stub").fetchall()
        ]
        assert remaining_ttl == ["live"]

        # Throttled second call without force skips cleanly
        skipped = db.run_sqlite_hygiene(ttl_days=30, force=False)
        assert skipped["skipped"] == 1
