"""Hermetic tests for Phase 14B coding MCP registration, modes, approvals, staging, and APIs."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from assistant_agent.agent.orchestrator import AgentOrchestrator
from assistant_agent.api.app import create_app
from assistant_agent.coding import (
    CodingCommandHistoryStore,
    CodingPolicyStore,
    CodingStagingManager,
    OrchestratorPolicyStore,
)
from assistant_agent.config import DaemonConfig
from assistant_agent.llm.client import LLMResponse, LLMToolCall
from assistant_agent.mcp.custom_registry import RESERVED_SERVER_IDS
from assistant_agent.mcp.hub import default_server_specs, find_repo_root
from assistant_agent.policy import PolicyDecision, PolicyEngine
from assistant_agent.storage import Database


class _FakeCodingMCPHub:
    """Hermetic fake MCP hub exposing coding, files_rag, and fedora_sys schemas."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._schemas: dict[str, list[dict[str, Any]]] = {
            "coding": [
                {
                    "type": "function",
                    "function": {
                        "name": "coding__code_read",
                        "description": "Read a file",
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
                        "name": "coding__code_edit",
                        "description": "Edit a file",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string"},
                                "old_str": {"type": "string"},
                                "new_str": {"type": "string"},
                            },
                            "required": ["path", "old_str", "new_str"],
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "coding__code_mkdir",
                        "description": "Create directory",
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
                        "name": "coding__code_run",
                        "description": "Run command",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "command": {"type": "string"},
                                "cwd": {"type": "string"},
                            },
                            "required": ["command"],
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "coding__code_bg_start",
                        "description": "Start background server",
                        "parameters": {
                            "type": "object",
                            "properties": {"command": {"type": "string"}},
                            "required": ["command"],
                        },
                    },
                },
            ],
            "files_rag": [
                {
                    "type": "function",
                    "function": {
                        "name": "files_rag__list_directory",
                        "description": "List directory",
                        "parameters": {
                            "type": "object",
                            "properties": {"path": {"type": "string"}},
                            "required": ["path"],
                        },
                    },
                },
            ],
            "fedora_sys": [
                {
                    "type": "function",
                    "function": {
                        "name": "fedora_sys__system_health",
                        "description": "System health",
                        "parameters": {"type": "object", "properties": {}},
                    },
                },
            ],
        }

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {k: len(v) for k, v in self._schemas.items()}

    def list_openai_tools(
        self, allowed_canonical_names: set[str] | None = None
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for _ns, items in self._schemas.items():
            for item in items:
                wire = item["function"]["name"]
                canon = wire.replace("__", ".", 1)
                if allowed_canonical_names is None or canon in allowed_canonical_names:
                    out.append(item)
        return out

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        self.calls.append((canonical_name, dict(arguments)))
        if canonical_name == "coding.code_write":
            p = Path(arguments["path"])
            p.parent.mkdir(parents=True, exist_ok=True)
            content = str(arguments["content"])
            existed = p.exists()
            p.write_text(content, encoding="utf-8")
            sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
            return json.dumps(
                {
                    "ok": True,
                    "kind": "file",
                    "path": str(p.resolve(strict=False)),
                    "created": not existed,
                    "bytes_written": len(content.encode("utf-8")),
                    "diff": f"+++ b/{p.name}\n+{content}\n",
                    "sha256_after": sha,
                }
            )
        if canonical_name == "coding.code_read":
            return json.dumps(
                {
                    "ok": True,
                    "kind": "file",
                    "path": str(arguments["path"]),
                    "total_lines": 1,
                    "start_line": 1,
                    "end_line": 1,
                    "content": "    1| hello\n",
                    "truncated": False,
                }
            )
        if canonical_name == "coding.code_run":
            return json.dumps(
                {
                    "ok": True,
                    "exit_code": 0,
                    "cwd": str(arguments.get("cwd") or "/tmp"),
                    "stdout": "ran ok\n",
                    "stderr": "",
                    "duration_ms": 12,
                    "truncated": False,
                    "sandboxed": True,
                }
            )
        return json.dumps({"ok": True})


class _ScriptedLLM:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls = 0

    async def aclose(self) -> None:
        return None

    async def chat_completion(self, *args: Any, **kwargs: Any) -> LLMResponse:
        if not self._responses:
            return _llm_resp("done")
        self.calls += 1
        return self._responses.pop(0)


def _llm_resp(content: str, tool_calls: tuple[LLMToolCall, ...] = ()) -> LLMResponse:
    return LLMResponse(
        content=content,
        reasoning_content=None,
        tool_calls=tool_calls,
        model="primary",
        usage={},
    )


def _make_orch(
    tmp_path: Path,
    *,
    llm_responses: list[LLMResponse] | None = None,
    coding_mode: str = "code",
) -> tuple[
    AgentOrchestrator,
    Database,
    CodingPolicyStore,
    CodingStagingManager,
    CodingCommandHistoryStore,
    OrchestratorPolicyStore,
    _FakeCodingMCPHub,
    list[tuple[str, dict[str, Any]]],
    Path,
]:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    ws = home / "Desktop" / "proj"
    ws.mkdir(parents=True)
    runtime = repo / "runtime"
    runtime.mkdir(parents=True)

    # Symlink real built assistant-code binary into tmp repo for real Rust policy checks.
    real_bin = find_repo_root() / "bin" / "assistant-code"
    (repo / "bin").mkdir(parents=True)
    (repo / "bin" / "assistant-code").symlink_to(real_bin)

    cfg = DaemonConfig(
        db_path=runtime / "daemon.db",
        token_path=runtime / "daemon.token",
        skills_dir=repo / "skills",
        data_dir=repo / "data",
        custom_mcps_path=runtime / "custom_mcps.json",
    )
    db = Database(cfg.db_path)
    policy = PolicyEngine(repo_root=repo, home_dir=home)
    coding_store = CodingPolicyStore(repo_root=repo, runtime_dir=runtime, home_dir=home)
    coding_store.update(
        confirm_protected_override=True,
        active_workspace=str(ws),
        default_coding_mode=coding_mode,
        allowed_directories=[str(home / "Desktop")],
        protected_directories=[str(home / ".ssh"), str(runtime / "credentials")],
    )
    staging = CodingStagingManager(coding_store.staging_dir, db=db)
    history = CodingCommandHistoryStore(db)
    orch_policy = OrchestratorPolicyStore(runtime_dir=runtime)
    hub = _FakeCodingMCPHub()
    global_events: list[tuple[str, dict[str, Any]]] = []

    async def _capture(event_type: str, payload: dict[str, Any]) -> None:
        global_events.append((event_type, payload))

    orch = AgentOrchestrator(
        config=cfg,
        db=db,
        policy=policy,
        llm_client=_ScriptedLLM(llm_responses or []),  # type: ignore[arg-type]
        mcp_hub=hub,  # type: ignore[arg-type]
        coding_policy_store=coding_store,
        coding_staging=staging,
        coding_history_store=history,
        orchestrator_policy_store=orch_policy,
        global_event_callback=_capture,
        enable_auto_summarize=False,
    )
    return orch, db, coding_store, staging, history, orch_policy, hub, global_events, ws


def test_coding_mcp_registration_and_policy_rules(tmp_path: Path) -> None:
    assert "coding" in RESERVED_SERVER_IDS
    specs = default_server_specs(repo_root=tmp_path)
    coding_spec = next(s for s in specs if s.name == "coding")
    assert coding_spec.command == str(tmp_path / "bin" / "assistant-code")
    assert coding_spec.args == (
        "mcp",
        "--policy",
        str(tmp_path / "runtime" / "coding_policy.json"),
    )

    policy = PolicyEngine(repo_root=tmp_path)
    assert (
        policy.evaluate("coding.code_read", {"path": "a.py"}).decision is PolicyDecision.AUTO_ALLOW
    )
    assert (
        policy.evaluate("coding.code_glob", {"pattern": "*.py"}).decision
        is PolicyDecision.AUTO_ALLOW
    )
    assert (
        policy.evaluate("coding.code_write", {"path": "a.py", "content": "x"}).decision
        is PolicyDecision.REQUIRE_APPROVAL
    )
    assert (
        policy.evaluate("coding.code_run", {"command": "pytest"}).decision
        is PolicyDecision.REQUIRE_APPROVAL
    )
    assert (
        policy.evaluate(
            "coding.code_read", {"path": "runtime/credentials/cloud_providers.json"}
        ).decision
        is PolicyDecision.DENY
    )


def test_tools_activate_environment_payload_is_zero_bloat(tmp_path: Path) -> None:
    orch, db, coding_store, *_rest, ws = _make_orch(tmp_path)
    try:
        sess = db.create_session("env test", coding_mode="plan")
        _, by_ns = orch._discover_catalog_tools(allow_subagent_delegate=False)

        # Unrelated toolset -> NO environment payload.
        out_sys = json.loads(
            orch._execute_tools_activate(
                {"servers": ["fedora_sys"]},
                active_namespaces=set(),
                by_namespace=by_ns,
                session_id=sess.id,
            )
        )
        assert out_sys["ok"] is True
        assert "environment" not in out_sys

        # coding -> compact environment payload included.
        out_code = json.loads(
            orch._execute_tools_activate(
                {"servers": ["coding"]},
                active_namespaces=set(),
                by_namespace=by_ns,
                session_id=sess.id,
            )
        )
        assert out_code["ok"] is True
        assert out_code["environment"] == {
            "home": str(orch.policy._home_dir),
            "active_workspace": str(ws),
            "allowed_roots": list(coding_store.get().allowed_directories),
            "coding_mode": "plan",
        }

        # files_rag -> compact environment payload included.
        out_rag = json.loads(
            orch._execute_tools_activate(
                {"servers": ["files_rag"]},
                active_namespaces=set(),
                by_namespace=by_ns,
                session_id=sess.id,
            )
        )
        assert "environment" in out_rag
    finally:
        db.close()


def test_plan_ask_code_modes_and_auto_staging(tmp_path: Path) -> None:
    async def _run() -> None:
        ws = tmp_path / "home" / "Desktop" / "proj"
        # Plan mode blocks writes cleanly without touching disk.
        orch, db, coding_store, staging, _history, _op, hub, events, ws = _make_orch(
            tmp_path,
            coding_mode="plan",
            llm_responses=[
                _llm_resp(
                    "",
                    (
                        LLMToolCall(
                            id="c1",
                            name="coding__code_write",
                            arguments_raw=json.dumps({"path": str(ws / "a.txt"), "content": "hi"}),
                        ),
                    ),
                ),
                _llm_resp("blocked in plan"),
            ],
        )
        try:
            sess = db.create_session("plan", coding_mode="plan")
            res = await orch.run_turn(sess.id, "write a.txt")
            assert res.status == "completed"
            assert not (ws / "a.txt").exists()
            assert len(hub.calls) == 0

            # Ask mode pauses for approval even inside active_workspace.
            db.update_session(sess.id, coding_mode="ask")
            orch.llm_client = _ScriptedLLM(  # type: ignore[assignment]
                [
                    _llm_resp(
                        "",
                        (
                            LLMToolCall(
                                id="c2",
                                name="coding__code_write",
                                arguments_raw=json.dumps(
                                    {"path": str(ws / "a.txt"), "content": "hi"}
                                ),
                            ),
                        ),
                    ),
                ]
            )
            res_ask = await orch.run_turn(sess.id, "write a.txt in ask")
            assert res_ask.status == "awaiting_approval"
            assert len(res_ask.pending_approvals) == 1
            assert not (ws / "a.txt").exists()

            # Code mode auto-applies inside active_workspace and records pending diff backup.
            db.update_session(sess.id, coding_mode="code")
            orch.llm_client = _ScriptedLLM(  # type: ignore[assignment]
                [
                    _llm_resp(
                        "",
                        (
                            LLMToolCall(
                                id="c3",
                                name="coding__code_write",
                                arguments_raw=json.dumps(
                                    {"path": str(ws / "inside.txt"), "content": "v1"}
                                ),
                            ),
                        ),
                    ),
                    _llm_resp("wrote inside"),
                ]
            )
            res_code = await orch.run_turn(sess.id, "write inside.txt")
            assert res_code.status == "completed"
            assert (ws / "inside.txt").read_text(encoding="utf-8") == "v1"
            staged = staging.list_changes(session_id=sess.id)
            assert len(staged) == 1
            assert staged[0].path == str((ws / "inside.txt").resolve())
            assert any(ev[0] == "coding_pending_changes_updated" for ev in events)

            # Code mode pauses for writes OUTSIDE active_workspace.
            outside_path = tmp_path / "home" / "Desktop" / "outside.txt"
            orch.llm_client = _ScriptedLLM(  # type: ignore[assignment]
                [
                    _llm_resp(
                        "",
                        (
                            LLMToolCall(
                                id="c4",
                                name="coding__code_write",
                                arguments_raw=json.dumps(
                                    {"path": str(outside_path), "content": "out"}
                                ),
                            ),
                        ),
                    ),
                ]
            )
            res_out = await orch.run_turn(sess.id, "write outside")
            assert res_out.status == "awaiting_approval"
            assert not outside_path.exists()
        finally:
            db.close()

    asyncio.run(_run())


def test_four_choice_approvals_and_command_history(tmp_path: Path) -> None:
    async def _run() -> None:
        orch, db, coding_store, _staging, history, _op, hub, events, ws = _make_orch(
            tmp_path,
            coding_mode="code",
        )
        try:
            sess = db.create_session("approvals", coding_mode="code")

            def _make_cmd_approval(cmd: str) -> str:
                preview = {
                    "kind": "coding_command",
                    "tool_name": "coding.code_run",
                    "command": cmd,
                    "cwd": str(ws),
                    "matched_commands": [cmd],
                    "suggested_pattern": cmd,
                    "sandboxed": True,
                    "coding_mode": "code",
                    "choices": ["allow_once", "always_allow", "deny_once", "block"],
                }
                audit = db.record_audit_event(
                    session_id=sess.id,
                    tool_name="coding.code_run",
                    arguments={"command": cmd, "cwd": str(ws)},
                    policy_tier="tier_1_local_write",
                    decision="require_approval",
                    dry_run_preview=json.dumps(preview),
                    approval_status="pending",
                )
                ap = db.create_approval(
                    audit_id=audit.id,
                    session_id=sess.id,
                    tool_name="coding.code_run",
                    arguments={"command": cmd, "cwd": str(ws)},
                    policy_tier="tier_1_local_write",
                    dry_run_preview=json.dumps(preview),
                    payload_preview=preview,
                )
                return ap.id

            # 1. allow_once: executes without persisting policy.
            ap1 = _make_cmd_approval("pytest -k one")
            r1 = await orch.resolve_approval(ap1, "allow_once")
            assert r1.approval.status.value == "approved"
            assert "pytest -k one" not in coding_store.get().allowed_commands
            assert hub.calls[-1][1].get("_approved_once") is True

            # 2. always_allow: persists allowlist pattern and executes.
            ap2 = _make_cmd_approval("npm test")
            r2 = await orch.resolve_approval(ap2, "always_allow")
            assert r2.approval.status.value == "approved"
            assert "npm test" in coding_store.get().allowed_commands

            # 3. deny_once: declines without modifying blocklist.
            ap3 = _make_cmd_approval("npm run dangerous")
            r3 = await orch.resolve_approval(ap3, "deny_once")
            assert r3.approval.status.value == "denied"
            assert "npm run dangerous" not in coding_store.get().blocked_commands

            # 4. block: persists blocklist pattern and declines.
            ap4 = _make_cmd_approval("curl evil.example")
            r4 = await orch.resolve_approval(ap4, "block")
            assert r4.approval.status.value == "denied"
            assert "curl evil.example" in coding_store.get().blocked_commands

            decisions = [row.decision for row in history.list_recent(limit=10)]
            assert set(decisions) == {"allow_once", "always_allow", "deny_once", "block"}
            assert sum(1 for ev in events if ev[0] == "approval_resolved") == 4
        finally:
            db.close()

    asyncio.run(_run())


def test_staging_accept_revert_conflict_and_force(tmp_path: Path) -> None:
    db = Database(tmp_path / "staging.db")
    try:
        sess = db.create_session("staging-session")
        sid = sess.id
        staging = CodingStagingManager(tmp_path / "staging", db=db)
        target = tmp_path / "hello.txt"
        target.write_text("original\n", encoding="utf-8")

        existed, pre_bytes, sha_before = staging.capture_pre_edit(target)
        target.write_text("edited\n", encoding="utf-8")
        sha_after = hashlib.sha256(b"edited\n").hexdigest()
        rec = staging.stage_change(
            run_id="run1",
            session_id=sid,
            path=target,
            operation="edit",
            existed_before=existed,
            pre_edit_bytes=pre_bytes,
            sha256_before=sha_before,
            sha256_after=sha_after,
            unified_diff="-original\n+edited\n",
        )
        assert rec.backup_path and Path(rec.backup_path).is_file()

        # External manual edit triggers conflict=True without overwriting.
        target.write_text("manual zed edit\n", encoding="utf-8")
        conflict_res = staging.revert(rec.change_id, force=False)
        assert conflict_res["ok"] is False
        assert conflict_res["conflict"] is True
        assert target.read_text(encoding="utf-8") == "manual zed edit\n"

        # force=True restores original and removes backup.
        ok_revert = staging.revert(rec.change_id, force=True)
        assert ok_revert["ok"] is True
        assert target.read_text(encoding="utf-8") == "original\n"
        assert not Path(rec.backup_path).exists()
        assert staging.list_changes() == []

        # Create + accept deletes backup metadata and writes compact audit row.
        new_file = tmp_path / "created.txt"
        new_file.write_text("brand new\n", encoding="utf-8")
        rec2 = staging.stage_change(
            run_id="run2",
            session_id=sid,
            path=new_file,
            operation="create",
            existed_before=False,
            pre_edit_bytes=None,
            sha256_before=None,
            sha256_after=hashlib.sha256(b"brand new\n").hexdigest(),
            unified_diff="+brand new\n",
        )
        acc = staging.accept(rec2.change_id)
        assert acc["ok"] is True
        assert staging.list_changes() == []
        audits = db.list_audit_events(session_id=sid)
        assert any(a.tool_name == "coding.diff_accepted" for a in audits)
        assert any(a.tool_name == "coding.diff_reverted" for a in audits)

        # Revert on newly created file deletes it cleanly.
        rec3 = staging.stage_change(
            run_id="run3",
            session_id=sid,
            path=new_file,
            operation="create",
            existed_before=False,
            pre_edit_bytes=None,
            sha256_before=None,
            sha256_after=hashlib.sha256(b"brand new\n").hexdigest(),
            unified_diff="+brand new\n",
        )
        rev_new = staging.revert(rec3.change_id, force=False)
        assert rev_new["ok"] is True
        assert not new_file.exists()
    finally:
        db.close()


def test_orchestrator_custom_subagent_model_pool_strict_routing(tmp_path: Path) -> None:
    from assistant_agent.agent.subagents import SubagentTaskSpec

    orch, db, _cs, _st, _hi, orch_policy, *_rest = _make_orch(tmp_path)
    try:
        tasks = [SubagentTaskSpec(role="Worker", goal="Check code")]

        # Custom pool OFF -> smart auto selection works normally.
        assert orch_policy.get().custom_subagent_models_enabled is False
        auto_assign = orch.subagent_executor._assign_workers(
            tasks, coordinator_profile_name="primary"
        )
        assert len(auto_assign) == 1

        # Custom pool ON + empty -> fails loudly.
        orch_policy.update(custom_subagent_models_enabled=True, subagent_model_pool=[])
        with pytest.raises(ValueError, match="empty"):
            orch.subagent_executor._assign_workers(tasks, coordinator_profile_name="primary")

        # Custom pool ON + unavailable model -> fails loudly.
        orch_policy.update(
            custom_subagent_models_enabled=True,
            subagent_model_pool=["cloud:nonexistent-model"],
        )
        with pytest.raises(ValueError, match="No models in custom subagent_model_pool"):
            orch.subagent_executor._assign_workers(tasks, coordinator_profile_name="primary")

        # Custom pool ON + valid local model profile -> strictly selects from pool.
        orch_policy.update(
            custom_subagent_models_enabled=True,
            subagent_model_pool=["primary"],
        )
        strict_assign = orch.subagent_executor._assign_workers(
            tasks, coordinator_profile_name="primary"
        )
        assert [a.model_profile for a in strict_assign] == ["primary"]
    finally:
        db.close()


def test_coding_and_orchestrator_rest_endpoints(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    runtime = repo / "runtime"
    runtime.mkdir(parents=True)
    tmpl = repo / "config" / "zed" / "settings.json"
    tmpl.parent.mkdir(parents=True)
    tmpl.write_text(
        json.dumps(
            {
                "telemetry": {"diagnostics": False, "metrics": False},
                "features": {"edit_prediction_provider": "none"},
                "session": {"trust_all_worktrees": False},
                "auto_install_extensions": {},
                "auto_update_extensions": {},
                "agent_servers": {
                    "Assistant Agent": {"type": "custom", "command": "x", "args": [], "env": {}}
                },
            }
        ),
        encoding="utf-8",
    )
    cfg = DaemonConfig(
        db_path=runtime / "daemon.db",
        token_path=runtime / "daemon.token",
        skills_dir=repo / "skills",
        data_dir=repo / "data",
        custom_mcps_path=runtime / "custom_mcps.json",
    )
    app = create_app(
        config=cfg,
        repo_root=repo,
        llm_client=_ScriptedLLM([]),  # type: ignore[arg-type]
        mcp_hub=_FakeCodingMCPHub(),  # type: ignore[arg-type]
        policy=PolicyEngine(repo_root=repo, home_dir=tmp_path / "home"),
        enable_cloud_auto_sync=False,
        api_token="test-token-14b",
    )
    headers = {"Authorization": "Bearer test-token-14b"}

    with TestClient(app) as client:
        # Policy GET / PATCH / protected override gate
        p0 = client.get("/coding/policy", headers=headers)
        assert p0.status_code == 200
        assert p0.json()["default_coding_mode"] == "ask"

        p1 = client.patch(
            "/coding/policy",
            headers=headers,
            json={"default_coding_mode": "code", "sandbox_network_enabled": False},
        )
        assert p1.status_code == 200
        assert p1.json()["default_coding_mode"] == "code"
        assert p1.json()["sandbox_network_enabled"] is False

        bad_prot = client.patch(
            "/coding/policy/protected",
            headers=headers,
            json={
                "confirm_protected_override": False,
                "confirmation_text": "I understand",
                "block_git_hooks_write": False,
            },
        )
        assert bad_prot.status_code == 400

        ok_prot = client.patch(
            "/coding/policy/protected",
            headers=headers,
            json={
                "confirm_protected_override": True,
                "confirmation_text": "disable hooks guard",
                "block_git_hooks_write": False,
            },
        )
        assert ok_prot.status_code == 200
        assert ok_prot.json()["block_git_hooks_write"] is False

        # History GET / DELETE (write via separate handle for SQLite thread affinity)
        seed_db = Database(cfg.db_path)
        try:
            seed_db.record_coding_command(
                command="echo hi",
                cwd="/tmp",
                exit_code=0,
                duration_ms=5,
                decision="auto_allowed",
                sandboxed=True,
            )
        finally:
            seed_db.close()
        h = client.get("/coding/history", headers=headers)
        assert h.status_code == 200
        assert len(h.json()["entries"]) == 1
        dh = client.delete("/coding/history", headers=headers)
        assert dh.status_code == 200
        assert dh.json()["deleted"] == 1

        # Pending changes: conflict returns 409, accept/revert succeed.
        f = tmp_path / "api_edit.txt"
        f.write_text("before\n", encoding="utf-8")
        ex, pre, sha_b = app.state.daemon.coding_staging.capture_pre_edit(f)
        f.write_text("after\n", encoding="utf-8")
        rec = app.state.daemon.coding_staging.stage_change(
            run_id="r1",
            session_id=None,
            path=f,
            operation="edit",
            existed_before=ex,
            pre_edit_bytes=pre,
            sha256_before=sha_b,
            sha256_after=hashlib.sha256(b"after\n").hexdigest(),
            unified_diff="-before\n+after\n",
        )
        assert len(client.get("/coding/changes", headers=headers).json()["changes"]) == 1
        f.write_text("external\n", encoding="utf-8")
        c409 = client.post(
            f"/coding/changes/{rec.change_id}/revert",
            headers=headers,
            json={"force": False},
        )
        assert c409.status_code == 409
        c200 = client.post(
            f"/coding/changes/{rec.change_id}/revert",
            headers=headers,
            json={"force": True},
        )
        assert c200.status_code == 200
        assert f.read_text(encoding="utf-8") == "before\n"

        # accept-all / revert-all endpoints
        assert client.post("/coding/changes/accept-all", headers=headers).status_code == 200
        assert (
            client.post(
                "/coding/changes/revert-all", headers=headers, json={"force": False}
            ).status_code
            == 200
        )

        # Doctor, cache clear, Zed sync/reset
        doc = client.get("/coding/doctor", headers=headers)
        assert doc.status_code == 200
        assert doc.json()["coding_mcp"]["connected"] is True

        cc = client.post("/coding/cache/clear", headers=headers)
        assert cc.status_code == 200

        zs = client.post("/coding/zed/sync", headers=headers)
        assert zs.status_code == 200
        zr = client.post("/coding/zed/reset", headers=headers)
        assert zr.status_code == 200

        # Orchestrator settings GET / PATCH
        os0 = client.get("/orchestrator/settings", headers=headers)
        assert os0.status_code == 200
        assert os0.json()["default_execution_mode"] == "individual"
        os1 = client.patch(
            "/orchestrator/settings",
            headers=headers,
            json={
                "default_execution_mode": "orchestrator",
                "custom_subagent_models_enabled": True,
                "subagent_model_pool": ["primary"],
            },
        )
        assert os1.status_code == 200
        assert os1.json()["default_execution_mode"] == "orchestrator"
        assert os1.json()["custom_subagent_models_enabled"] is True
        assert os1.json()["subagent_model_pool"] == ["primary"]

        # Session coding_mode round-trip
        s = client.post(
            "/sessions",
            headers=headers,
            json={"title": "coding sess", "coding_mode": "plan"},
        )
        assert s.status_code == 201
        assert s.json()["coding_mode"] == "plan"
        sp = client.patch(
            f"/sessions/{s.json()['id']}",
            headers=headers,
            json={"coding_mode": "code"},
        )
        assert sp.status_code == 200
        assert sp.json()["coding_mode"] == "code"
