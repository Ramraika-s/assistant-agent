"""Hermetic tests for Task 16A.1: workspace scoping, permission modes, checkpoints, commit msg."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import stat
import subprocess
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from assistant_agent.agent.orchestrator import AgentOrchestrator
from assistant_agent.api.app import create_app
from assistant_agent.coding import (
    CheckpointStore,
    CodingCommandHistoryStore,
    CodingPolicyStore,
    CodingStagingManager,
    OrchestratorPolicyStore,
    is_path_within_allowed_dirs,
    is_path_within_protected_dirs,
)
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse, LocalLLMUnavailableError
from assistant_agent.mcp.hub import find_repo_root
from assistant_agent.policy import PolicyDecision, PolicyEngine, PolicyTier
from assistant_agent.storage import Database

TEST_TOKEN = "phase16a1-test-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_TOKEN}"}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _ScriptedLLM:
    def __init__(self, responses: list[LLMResponse | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def health_check(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None

    async def chat_completion(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        self.calls.append(
            {
                "model": profile.model,
                "messages": messages,
                "tools": tools,
                "reasoning_effort": reasoning_effort,
            }
        )
        if not self._responses:
            return LLMResponse(
                content="done",
                reasoning_content=None,
                tool_calls=(),
                model=profile.model,
                usage={},
            )
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


class _FakeCodingMCPHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {"coding": 2}

    def list_openai_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": "coding__code_write",
                    "description": "Write file",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "coding__code_run",
                    "description": "Run command",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        ]

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        self.calls.append((canonical_name, dict(arguments)))
        if canonical_name == "coding.code_write":
            target = Path(str(arguments["path"]))
            existed = target.exists()
            target.parent.mkdir(parents=True, exist_ok=True)
            data = str(arguments.get("content", "")).encode("utf-8")
            target.write_bytes(data)
            return json.dumps(
                {
                    "ok": True,
                    "path": str(target.resolve(strict=False)),
                    "created": not existed,
                    "sha256_after": _sha256(data),
                    "diff": f"+++ {target.name}\n",
                }
            )
        if canonical_name == "coding.code_run":
            return json.dumps(
                {
                    "ok": True,
                    "cwd": str(arguments.get("cwd") or ""),
                    "exit_code": 0,
                    "duration_ms": 12,
                    "sandboxed": bool(arguments.get("_require_sandbox", True)),
                    "stdout": "ok",
                }
            )
        return json.dumps({"ok": True})


def _make_api_app(tmp_path: Path, llm: _ScriptedLLM | None = None) -> tuple[Any, Path, Path]:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    runtime = repo / "runtime"
    (runtime / "credentials").mkdir(parents=True)
    (home / ".ssh").mkdir(parents=True)
    proj = home / "Desktop" / "proj"
    proj.mkdir(parents=True)

    cfg = DaemonConfig(
        db_path=runtime / "daemon.db",
        token_path=runtime / "daemon.token",
        default_profile="primary",
        model_profiles={
            "primary": ModelProfile(model="local-primary", display_name="Primary Local"),
            "alt": ModelProfile(model="local-alt", display_name="Alt Local"),
        },
        skills_dir=repo / "skills",
        data_dir=repo / "data",
        custom_mcps_path=runtime / "custom_mcps.json",
        google_credentials_dir=runtime / "credentials",
        github_credentials_dir=runtime / "credentials",
    )
    app = create_app(
        config=cfg,
        repo_root=repo,
        policy=PolicyEngine(home_dir=home, repo_root=repo),
        llm_client=(llm or _ScriptedLLM([])),  # type: ignore[arg-type]
        mcp_hub=_FakeCodingMCPHub(),  # type: ignore[arg-type]
        api_token=TEST_TOKEN,
    )
    return app, home, runtime


def _make_orch(
    tmp_path: Path,
    *,
    llm_responses: list[LLMResponse | Exception] | None = None,
    coding_mode: str = "ask",
) -> tuple[
    AgentOrchestrator,
    Database,
    CodingPolicyStore,
    CodingStagingManager,
    CheckpointStore,
    _FakeCodingMCPHub,
    list[tuple[str, dict[str, Any]]],
    Path,
    Path,
]:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    ws = home / "Desktop" / "proj"
    ws.mkdir(parents=True)
    (home / ".ssh").mkdir(parents=True)
    runtime = repo / "runtime"
    (runtime / "credentials").mkdir(parents=True)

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
        default_coding_mode=coding_mode,
        allowed_directories=[str(home / "Desktop")],
        protected_directories=[str(home / ".ssh"), str(runtime / "credentials")],
    )
    staging = CodingStagingManager(coding_store.staging_dir, db=db)
    checkpoints = CheckpointStore(coding_store.checkpoints_dir)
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
        coding_checkpoints=checkpoints,
        coding_history_store=history,
        orchestrator_policy_store=orch_policy,
        global_event_callback=_capture,
        enable_auto_summarize=False,
    )
    return orch, db, coding_store, staging, checkpoints, hub, global_events, ws, home


def test_sqlite_idempotent_migration_and_session_crud(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            model_profile TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT INTO sessions VALUES "
        "('legacy-1', 'Old Chat', 'primary', '2026-01-01', '2026-01-01')"
    )
    conn.commit()
    conn.close()

    # Run migration twice to confirm idempotency.
    db1 = Database(db_path)
    s1 = db1.get_session("legacy-1")
    assert s1 is not None
    assert s1.workspace_path is None
    assert s1.permission_mode == "request_review"
    assert s1.auto_apply_edits is False
    db1.close()

    db2 = Database(db_path)
    s2 = db2.get_session("legacy-1")
    assert s2 is not None
    assert s2.workspace_path is None
    assert s2.permission_mode == "request_review"
    assert s2.auto_apply_edits is False
    db2.close()

    # API CRUD + validation + Protected Blocklist + symlink escape + policy sync.
    app, home, runtime = _make_api_app(tmp_path)
    proj = home / "Desktop" / "proj"
    link_to_ssh = home / "Desktop" / "sneaky_ssh"
    link_to_ssh.symlink_to(home / ".ssh")
    plain_file = home / "Desktop" / "notes.txt"
    plain_file.write_text("hi", encoding="utf-8")

    with TestClient(app) as client:
        # Unauth checks for new coding routes.
        assert client.get("/coding/checkpoints").status_code == 401
        assert (
            client.post("/coding/checkpoints/t1/restore", json={"session_id": "s1"}).status_code
            == 401
        )
        assert client.post("/coding/generate-commit-message", json={}).status_code == 401

        # Defaults on POST /sessions
        r_default = client.post("/sessions", headers=AUTH_HEADERS, json={"title": "Web"})
        assert r_default.status_code == 201
        sd = r_default.json()
        assert sd["workspace_path"] is None
        assert sd["permission_mode"] == "request_review"
        assert sd["auto_apply_edits"] is False

        # Protected Blocklist & symlink escape rejected (403)
        for bad_path in (
            str(home / ".ssh"),
            str(runtime / "credentials"),
            "/etc",
            str(link_to_ssh),
        ):
            r_bad = client.patch(
                f"/sessions/{sd['id']}",
                headers=AUTH_HEADERS,
                json={"workspace_path": bad_path},
            )
            assert r_bad.status_code == 403, f"Expected 403 for {bad_path}, got {r_bad.status_code}"

        # Missing or non-directory rejected (400)
        for invalid in (str(home / "Desktop" / "does_not_exist"), str(plain_file)):
            r_inv = client.patch(
                f"/sessions/{sd['id']}",
                headers=AUTH_HEADERS,
                json={"workspace_path": invalid},
            )
            assert r_inv.status_code == 400

        # Valid update persists on GET /sessions/{id} and GET /sessions
        r_patch = client.patch(
            f"/sessions/{sd['id']}",
            headers=AUTH_HEADERS,
            json={
                "workspace_path": str(proj),
                "permission_mode": "turbo",
                "auto_apply_edits": True,
            },
        )
        assert r_patch.status_code == 200
        patched = r_patch.json()
        assert patched["workspace_path"] == str(proj.resolve())
        assert patched["permission_mode"] == "turbo"
        assert patched["auto_apply_edits"] is True

        r_detail = client.get(f"/sessions/{sd['id']}", headers=AUTH_HEADERS)
        assert r_detail.status_code == 200
        assert r_detail.json()["workspace_path"] == str(proj.resolve())
        assert r_detail.json()["permission_mode"] == "turbo"
        assert r_detail.json()["auto_apply_edits"] is True

        # Explicitly clear workspace_path back to null
        r_clear = client.patch(
            f"/sessions/{sd['id']}",
            headers=AUTH_HEADERS,
            json={"workspace_path": None},
        )
        assert r_clear.status_code == 200
        assert r_clear.json()["workspace_path"] is None

        # Coding policy default sync
        p0 = client.get("/coding/policy", headers=AUTH_HEADERS).json()
        assert p0["default_permission_mode"] == "request_review"
        assert p0["default_auto_apply_edits"] is False
        p1 = client.patch(
            "/coding/policy",
            headers=AUTH_HEADERS,
            json={"default_permission_mode": "auto", "default_auto_apply_edits": True},
        )
        assert p1.status_code == 200
        assert p1.json()["default_permission_mode"] == "auto"
        assert p1.json()["default_auto_apply_edits"] is True


def test_recursive_folder_permissions_and_symlink_escape_block(tmp_path: Path) -> None:
    home = tmp_path / "home"
    proj = home / "Desktop" / "proj"
    nested = proj / "sub" / "nested"
    nested.mkdir(parents=True)
    ssh_dir = home / ".ssh"
    ssh_dir.mkdir(parents=True)
    (ssh_dir / "id_rsa").write_text("secret", encoding="utf-8")
    escape_link = proj / "escape"
    escape_link.symlink_to(ssh_dir / "id_rsa")
    creds = tmp_path / "repo" / "runtime" / "credentials"
    creds.mkdir(parents=True)

    # Allowing proj covers deeply nested subfolder/file.
    assert is_path_within_allowed_dirs(
        nested / "file.py",
        [proj],
        protected_dirs=[ssh_dir, creds],
        home_dir=home,
        repo_root=tmp_path / "repo",
    )
    # Symlink inside proj pointing to protected ~/.ssh/id_rsa is BLOCKED.
    assert not is_path_within_allowed_dirs(
        escape_link,
        [proj],
        protected_dirs=[ssh_dir, creds],
        home_dir=home,
        repo_root=tmp_path / "repo",
    )
    assert is_path_within_protected_dirs(
        escape_link,
        [ssh_dir, creds],
        home_dir=home,
        repo_root=tmp_path / "repo",
    )
    # Protected check fails closed even when protected dir sits inside an allowed parent.
    nested_creds = proj / "runtime" / "credentials" / "token.json"
    nested_creds.parent.mkdir(parents=True)
    assert not is_path_within_allowed_dirs(
        nested_creds,
        [proj],
        protected_dirs=[nested_creds.parent],
        home_dir=home,
        repo_root=tmp_path / "repo",
    )


def test_permission_modes_and_turbo_hard_ceilings(tmp_path: Path) -> None:
    async def _run() -> None:
        orch, db, coding_store, _staging, _checkpoints, hub, _events, ws, home = _make_orch(
            tmp_path,
            coding_mode="ask",
        )
        try:
            sub_file = ws / "sub" / "mod.py"
            outside_dir = tmp_path / "outside"
            outside_dir.mkdir(parents=True)
            outside_file = outside_dir / "ext.py"

            # 1. request_review: prompts on write & unknown command.
            s_rev = db.create_session(
                "rev", workspace_path=str(ws), permission_mode="request_review"
            )
            act, _p, _prev = orch._evaluate_coding_gate(
                "coding.code_write", {"path": str(sub_file), "content": "a"}, session_id=s_rev.id
            )
            assert act == "approve"
            act_cmd, _p, _prev = orch._evaluate_coding_gate(
                "coding.code_run", {"command": "pytest -q", "cwd": str(ws)}, session_id=s_rev.id
            )
            assert act_cmd == "approve"

            # 2. auto: allows nested write & safe test command inside approved tree;
            # prompts on destructive command & outside write.
            s_auto = db.create_session(
                "auto",
                coding_mode="code",
                workspace_path=str(ws),
                permission_mode="auto",
            )
            act, _p, _prev = orch._evaluate_coding_gate(
                "coding.code_write", {"path": str(sub_file), "content": "b"}, session_id=s_auto.id
            )
            assert act == "allow"
            act_safe, _p, _prev = orch._evaluate_coding_gate(
                "coding.code_run", {"command": "pytest -q", "cwd": str(ws)}, session_id=s_auto.id
            )
            assert act_safe == "allow"
            act_destr, _p, _prev = orch._evaluate_coding_gate(
                "coding.code_run", {"command": "rm -rf build", "cwd": str(ws)}, session_id=s_auto.id
            )
            assert act_destr == "approve"
            act_out, _p, _prev = orch._evaluate_coding_gate(
                "coding.code_write",
                {"path": str(outside_file), "content": "x"},
                session_id=s_auto.id,
            )
            assert act_out == "approve"

            # 2b. coding_mode='ask' NEVER auto-writes even in turbo.
            s_ask_turbo = db.create_session(
                "ask-turbo",
                coding_mode="ask",
                workspace_path=str(ws),
                permission_mode="turbo",
            )
            act_ask_t, _p, _prev = orch._evaluate_coding_gate(
                "coding.code_write",
                {"path": str(sub_file), "content": "nope"},
                session_id=s_ask_turbo.id,
            )
            assert act_ask_t == "approve"

            # 3. turbo: auto-approves command (even destructive in-scope) & write inside scope,
            # while STILL enforcing bwrap, Protected Blocklist, sudo deny, Tier 2, Tier 3!
            s_turbo = db.create_session(
                "turbo",
                coding_mode="code",
                workspace_path=str(ws),
                permission_mode="turbo",
                auto_apply_edits=True,
            )
            act_t_write, _p, _prev = orch._evaluate_coding_gate(
                "coding.code_write", {"path": str(sub_file), "content": "c"}, session_id=s_turbo.id
            )
            assert act_t_write == "allow"
            act_t_run, _p, _prev = orch._evaluate_coding_gate(
                "coding.code_run", {"command": "rm -rf dist", "cwd": str(ws)}, session_id=s_turbo.id
            )
            assert act_t_run == "allow"

            # Hard ceiling: turbo executes code_run with _require_sandbox=True.
            await orch._execute_coding_tool_tracked(
                "coding.code_run",
                {"command": "pytest -q", "cwd": str(ws)},
                session_id=s_turbo.id,
                run_id="t-sandbox",
                decision_label="auto_allowed",
                on_event=None,
            )
            assert hub.calls[-1][0] == "coding.code_run"
            assert hub.calls[-1][1].get("_require_sandbox") is True

            # Hard ceiling: Protected Blocklist path (and symlink escape) ALWAYS denied in turbo!
            ssh_escape = ws / "bad_link"
            ssh_escape.symlink_to(home / ".ssh" / "id_rsa")
            for blocked_target in (str(home / ".ssh" / "id_rsa"), str(ssh_escape), "/etc/shadow"):
                act_blk, payload_blk, _ = orch._evaluate_coding_gate(
                    "coding.code_write",
                    {"path": blocked_target, "content": "pwn"},
                    session_id=s_turbo.id,
                )
                assert act_blk == "deny"
                assert payload_blk and payload_blk.get("blocked") is True

            # Hard ceiling: PolicyEngine NEVER lets turbo bypass sudo, Tier 2 pkexec, or Tier 3.
            ev_sudo = orch.policy.evaluate(
                "coding.code_run", {"command": "sudo ls"}, permission_mode="turbo"
            )
            assert ev_sudo.decision is PolicyDecision.DENY

            ev_t2 = orch.policy.evaluate(
                "fedora_sys.dnf_install_upgrade",
                {"packages": ["ripgrep"]},
                permission_mode="turbo",
            )
            assert ev_t2.tier is PolicyTier.TIER_2_PRIVILEGED
            assert ev_t2.decision is PolicyDecision.REQUIRE_APPROVAL_AND_PKEXEC
            assert ev_t2.requires_pkexec is True

            ev_t3 = orch.policy.evaluate(
                "google.gmail_send",
                {"to": "a@example.com", "subject": "Hi", "body": "Yo"},
                external_send_enabled=True,
                send_pin_configured=True,
                permission_mode="turbo",
            )
            assert ev_t3.tier is PolicyTier.TIER_3_EXTERNAL_SEND_WRITE
            assert ev_t3.decision is PolicyDecision.REQUIRE_APPROVAL
            assert ev_t3.requires_send_pin is True

            # Effective workspace fallback: Web/Telegram session with workspace_path=None
            # works across recursive allowed_directories without requiring global active_workspace.
            s_web = db.create_session(
                "web-free",
                coding_mode="code",
                workspace_path=None,
                permission_mode="auto",
            )
            eff_ws = orch.get_effective_workspace(s_web.id, target_path=str(sub_file))
            assert eff_ws == sub_file.parent.resolve()
            act_web, _p, _prev = orch._evaluate_coding_gate(
                "coding.code_write", {"path": str(sub_file), "content": "w"}, session_id=s_web.id
            )
            assert act_web == "allow"
        finally:
            db.close()

    asyncio.run(_run())


def test_checkpoints_auto_apply_drift_conflict_force_and_pruning(tmp_path: Path) -> None:
    app, home, _runtime = _make_api_app(tmp_path)
    proj = home / "Desktop" / "proj"
    existing = proj / "existing.py"
    existing.write_text("v0\n", encoding="utf-8")
    created = proj / "new_file.py"

    # Part A: Test orchestrator auto-apply -> CheckpointStore on its own same-thread DB.
    orch_tmp = tmp_path / "orch"
    orch, db, _cstore, staging, checkpoints, _hub, events, ows, _ohome = _make_orch(orch_tmp)
    o_existing = ows / "existing.py"
    o_existing.write_text("v0\n", encoding="utf-8")
    o_created = ows / "new_file.py"
    try:
        o_sess = db.create_session(
            "orch-cp",
            workspace_path=str(ows),
            permission_mode="turbo",
            auto_apply_edits=True,
        )

        async def _drive_orch() -> None:
            await orch._execute_coding_tool_tracked(
                "coding.code_write",
                {"path": str(o_existing), "content": "v1\n"},
                session_id=o_sess.id,
                run_id="turn-orch",
                decision_label="auto_allowed",
                on_event=None,
            )
            await orch._execute_coding_tool_tracked(
                "coding.code_write",
                {"path": str(o_existing), "content": "v2\n"},
                session_id=o_sess.id,
                run_id="turn-orch",
                decision_label="auto_allowed",
                on_event=None,
            )
            await orch._execute_coding_tool_tracked(
                "coding.code_write",
                {"path": str(o_created), "content": "hello\n"},
                session_id=o_sess.id,
                run_id="turn-orch",
                decision_label="auto_allowed",
                on_event=None,
            )

        asyncio.run(_drive_orch())
        assert staging.list_changes(session_id=o_sess.id) == []
        assert any(ev[0] == "checkpoint_created" for ev in events)
        rec = checkpoints.get_checkpoint(o_sess.id, "turn-orch")
        assert rec is not None
        by_path_o = {f.path: f for f in rec.files}
        assert by_path_o[str(o_existing.resolve())].pre_sha256 == _sha256(b"v0\n")
        assert by_path_o[str(o_existing.resolve())].post_sha256 == _sha256(b"v2\n")
        assert by_path_o[str(o_created.resolve())].existed is False
    finally:
        db.close()

    # Part B: Test HTTP routes, 0700/0600 perms, 409 drift conflict, force restore, and 20-turn cap.
    with TestClient(app) as client:
        st = app.state.daemon
        r_sess = client.post(
            "/sessions",
            headers=AUTH_HEADERS,
            json={
                "title": "cp-sess",
                "workspace_path": str(proj),
                "permission_mode": "turbo",
                "auto_apply_edits": True,
            },
        )
        assert r_sess.status_code == 201
        sess_id = r_sess.json()["id"]

        # Simulate turn-001: double-write existing.py (v0 -> v1 -> v2) + create new_file.py.
        st.coding_checkpoints.capture_pre_turn_file(
            session_id=sess_id,
            turn_id="turn-001",
            target_path=existing,
            existed=True,
            pre_bytes=b"v0\n",
        )
        existing.write_bytes(b"v1\n")
        st.coding_checkpoints.capture_pre_turn_file(
            session_id=sess_id,
            turn_id="turn-001",
            target_path=existing,
            existed=True,
            pre_bytes=b"v1\n",
        )
        existing.write_bytes(b"v2\n")
        st.coding_checkpoints.record_post_write(
            session_id=sess_id,
            turn_id="turn-001",
            target_path=existing,
        )
        st.coding_checkpoints.capture_pre_turn_file(
            session_id=sess_id,
            turn_id="turn-001",
            target_path=created,
            existed=False,
            pre_bytes=None,
        )
        created.write_bytes(b"hello\n")
        st.coding_checkpoints.record_post_write(
            session_id=sess_id,
            turn_id="turn-001",
            target_path=created,
        )

        # Verify 0700 dirs / 0600 manifest permissions.
        cp_dir = st.coding_checkpoints.checkpoints_dir / sess_id / "turn-001"
        assert stat.S_IMODE(cp_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE((cp_dir / "manifest.json").stat().st_mode) == 0o600

        # GET /coding/checkpoints returns pre_sha256 & post_sha256 accurately.
        r_list = client.get(f"/coding/checkpoints?session_id={sess_id}", headers=AUTH_HEADERS)
        assert r_list.status_code == 200
        cps = r_list.json()["checkpoints"]
        assert len(cps) == 1
        by_path = {f["path"]: f for f in cps[0]["files"]}
        assert by_path[str(existing.resolve())]["existed"] is True
        assert by_path[str(existing.resolve())]["pre_sha256"] == _sha256(b"v0\n")
        assert by_path[str(existing.resolve())]["post_sha256"] == _sha256(b"v2\n")
        assert by_path[str(created.resolve())]["existed"] is False
        assert by_path[str(created.resolve())]["post_sha256"] == _sha256(b"hello\n")

        # Manual edit after turn triggers 409 Conflict without touching disk.
        existing.write_text("user-manual-edit\n", encoding="utf-8")
        r_conflict = client.post(
            "/coding/checkpoints/turn-001/restore",
            headers=AUTH_HEADERS,
            json={"session_id": sess_id, "force": False},
        )
        assert r_conflict.status_code == 409
        detail = r_conflict.json()["detail"]
        assert str(existing.resolve()) in detail["drifted_files"]
        assert existing.read_text(encoding="utf-8") == "user-manual-edit\n"
        assert created.exists()

        # force=True restores v0 and unlinks newly created file.
        r_force = client.post(
            "/coding/checkpoints/turn-001/restore",
            headers=AUTH_HEADERS,
            json={"session_id": sess_id, "force": True},
        )
        assert r_force.status_code == 200
        body = r_force.json()
        assert body["ok"] is True
        assert str(existing.resolve()) in body["restored_files"]
        assert str(created.resolve()) in body["removed_files"]
        assert existing.read_text(encoding="utf-8") == "v0\n"
        assert not created.exists()

        # Clean restore (no drift) on a second turn.
        st.coding_checkpoints.capture_pre_turn_file(
            session_id=sess_id,
            turn_id="turn-002",
            target_path=existing,
            existed=True,
            pre_bytes=b"v0\n",
        )
        existing.write_bytes(b"clean-v1\n")
        st.coding_checkpoints.record_post_write(
            session_id=sess_id,
            turn_id="turn-002",
            target_path=existing,
        )
        r_clean = client.post(
            "/coding/checkpoints/turn-002/restore",
            headers=AUTH_HEADERS,
            json={"session_id": sess_id, "force": False},
        )
        assert r_clean.status_code == 200
        assert existing.read_text(encoding="utf-8") == "v0\n"

        # Pruning cap: writing 25 turns retains at most 20.
        for i in range(25):
            tid = f"prune-{i:03d}"
            st.coding_checkpoints.capture_pre_turn_file(
                session_id="prune-sess",
                turn_id=tid,
                target_path=existing,
                existed=True,
                pre_bytes=b"v0\n",
            )
            st.coding_checkpoints.record_post_write(
                session_id="prune-sess",
                turn_id=tid,
                target_path=existing,
                post_sha256=_sha256(b"v0\n"),
            )
        kept = st.coding_checkpoints.list_checkpoints(session_id="prune-sess")
        assert len(kept) == 20


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        },
    )


def test_generate_commit_message_excludes_lockfile_and_fails_closed(tmp_path: Path) -> None:
    llm = _ScriptedLLM(
        [
            LLMResponse(
                content="```text\nfeat: add greet helper\n```",
                reasoning_content=None,
                tool_calls=(),
                model="local-primary",
                usage={},
            ),
            LocalLLMUnavailableError("llama-server down"),
        ]
    )
    app, home, runtime = _make_api_app(tmp_path, llm=llm)
    repo = home / "Desktop" / "gitproj"
    repo.mkdir(parents=True)
    _git(repo, "init")

    with TestClient(app) as client:
        # Empty staging returns 400.
        r_empty = client.post(
            "/coding/generate-commit-message",
            headers=AUTH_HEADERS,
            json={"repo_path": str(repo)},
        )
        assert r_empty.status_code == 400
        assert "No staged changes" in r_empty.json()["detail"]

        # Protected path returns 403.
        r_prot = client.post(
            "/coding/generate-commit-message",
            headers=AUTH_HEADERS,
            json={"repo_path": str(runtime / "credentials")},
        )
        assert r_prot.status_code == 403

        # Non-git dir returns 400.
        not_git = home / "Desktop" / "plain"
        not_git.mkdir()
        r_ng = client.post(
            "/coding/generate-commit-message",
            headers=AUTH_HEADERS,
            json={"repo_path": str(not_git)},
        )
        assert r_ng.status_code == 400

        # Stage source file + lockfile on unborn repo (0 commits).
        (repo / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
        (repo / "pnpm-lock.yaml").write_text(
            "LOCKFILE_SECRET_SENTINEL_99999: true\n", encoding="utf-8"
        )
        _git(repo, "add", "app.py", "pnpm-lock.yaml")

        # Unavailable model fails closed (400) with ZERO LLM calls / fallback.
        r_bad_model = client.post(
            "/coding/generate-commit-message",
            headers=AUTH_HEADERS,
            json={"repo_path": str(repo), "model_id": "nonexistent-model"},
        )
        assert r_bad_model.status_code == 400
        assert llm.calls == []

        # Valid call excludes lockfile diff content while reporting accurate staged_files.
        r_ok = client.post(
            "/coding/generate-commit-message",
            headers=AUTH_HEADERS,
            json={"repo_path": str(repo)},
        )
        assert r_ok.status_code == 200
        data = r_ok.json()
        assert data["message"] == "feat: add greet helper"
        assert data["model_id"] == "primary"
        assert set(data["staged_files"]) == {"app.py", "pnpm-lock.yaml"}
        assert len(data["staged_files"]) == 2
        prompt_text = llm.calls[0]["messages"][1]["content"]
        assert "def greet():" in prompt_text
        assert "LOCKFILE_SECRET_SENTINEL_99999" not in prompt_text

        # When local LLM is unreachable, fail closed (503) — never silently fall back.
        r_down = client.post(
            "/coding/generate-commit-message",
            headers=AUTH_HEADERS,
            json={"repo_path": str(repo)},
        )
        assert r_down.status_code == 503
