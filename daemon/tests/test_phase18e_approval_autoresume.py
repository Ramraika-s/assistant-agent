"""Hermetic tests for Task 18E: turbo new-file writes, hard ceilings, and coding auto-resume."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from assistant_agent.agent.orchestrator import AgentOrchestrator
from assistant_agent.api.app import create_app
from assistant_agent.coding.policy_store import CodingPolicyStore
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm.client import LLMResponse, LLMToolCall
from assistant_agent.mcp import canonical_to_wire_name
from assistant_agent.policy import PolicyEngine, PolicyTier
from assistant_agent.storage import Database

TEST_TOKEN = "test-token-18e"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_TOKEN}"}


class _StubCodingHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {"coding": 5}

    def list_openai_tools(
        self, allowed_canonical_names: set[str] | None = None
    ) -> list[dict[str, Any]]:
        tools = [
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("coding.code_mkdir"),
                    "description": "Create directory.",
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
                    "name": canonical_to_wire_name("coding.code_write"),
                    "description": "Write file.",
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
                    "name": canonical_to_wire_name("coding.code_read"),
                    "description": "Read file.",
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
                    "name": canonical_to_wire_name("coding.code_edit"),
                    "description": "Edit file.",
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
                    "name": canonical_to_wire_name("coding.code_run"),
                    "description": "Run command.",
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
        if allowed_canonical_names is None:
            return tools
        return [
            t
            for t in tools
            if t["function"]["name"].replace("__", ".", 1) in allowed_canonical_names
        ]

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        self.calls.append((canonical_name, dict(arguments)))
        if canonical_name == "coding.code_mkdir":
            target = Path(arguments["path"])
            created = not target.exists()
            target.mkdir(parents=True, exist_ok=True)
            return json.dumps({"ok": True, "path": str(target), "created": created})
        if canonical_name == "coding.code_write":
            target = Path(arguments["path"])
            created = not target.exists()
            target.parent.mkdir(parents=True, exist_ok=True)
            content = str(arguments["content"])
            target.write_text(content, encoding="utf-8")
            sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
            return json.dumps(
                {
                    "ok": True,
                    "path": str(target.resolve(strict=False)),
                    "created": created,
                    "bytes_written": len(content.encode("utf-8")),
                    "diff": f"+++ b/{target.name}\n+{content}\n",
                    "sha256_after": sha,
                }
            )
        if canonical_name == "coding.code_read":
            target = Path(arguments["path"])
            text = target.read_text(encoding="utf-8")
            return json.dumps({"ok": True, "path": str(target), "content": text})
        if canonical_name == "coding.code_edit":
            target = Path(arguments["path"])
            orig = target.read_text(encoding="utf-8")
            old = str(arguments["old_str"])
            new = str(arguments["new_str"])
            if old not in orig:
                return json.dumps({"ok": False, "error": "old_str not found in file"})
            updated = orig.replace(old, new, 1)
            target.write_text(updated, encoding="utf-8")
            sha = hashlib.sha256(updated.encode("utf-8")).hexdigest()
            return json.dumps(
                {
                    "ok": True,
                    "path": str(target.resolve(strict=False)),
                    "diff": f"-{old}\n+{new}\n",
                    "sha256_after": sha,
                }
            )
        return json.dumps(
            {
                "ok": True,
                "exit_code": 0,
                "cwd": str(arguments.get("cwd") or ""),
                "stdout": f"ran: {arguments.get('command')}",
                "stderr": "",
                "sandboxed": True,
            }
        )


class _ScriptedLLM:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def health_check(self) -> bool:
        return True

    async def chat_completion(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 2048,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        self.calls.append(
            {
                "profile": profile.model,
                "messages": messages,
                "tools": tools or [],
                "reasoning_effort": reasoning_effort,
            }
        )
        if not self._responses:
            return LLMResponse(
                content="Done.",
                reasoning_content=None,
                tool_calls=(),
                model=profile.model,
                usage={},
            )
        return self._responses.pop(0)


def _setup_orch(
    tmp_path: Path,
    *,
    responses: list[LLMResponse],
    allowed_dirs: list[str] | None = None,
) -> tuple[
    AgentOrchestrator,
    Database,
    CodingPolicyStore,
    _StubCodingHub,
    _ScriptedLLM,
    list[tuple[str, dict[str, Any]]],
    Path,
    Path,
]:
    home_dir = tmp_path / "home" / "alice"
    ws_dir = home_dir / "Projects" / "next-calc"
    runtime_dir = tmp_path / "runtime"
    creds_dir = runtime_dir / "credentials"
    (home_dir / ".ssh").mkdir(parents=True)
    ws_dir.mkdir(parents=True)
    creds_dir.mkdir(parents=True, mode=0o700)

    cfg = DaemonConfig(
        db_path=runtime_dir / "test.db",
        model_profiles={
            "primary": ModelProfile(
                model="primary-model",
                temperature=0.2,
                supports_tools=True,
                resource_pool="local_gpu",
            ),
            "fast": ModelProfile(
                model="fast-model",
                temperature=0.2,
                supports_tools=True,
                resource_pool="local_gpu",
            ),
            "deep": ModelProfile(
                model="deep-model",
                temperature=0.2,
                supports_tools=True,
                supports_reasoning_effort=True,
                reasoning_efforts=("low", "medium", "high"),
                default_reasoning_effort="medium",
                resource_pool="local_gpu",
            ),
        },
        default_profile="primary",
    )
    db = Database(cfg.db_path)
    policy_store = CodingPolicyStore(
        repo_root=tmp_path,
        runtime_dir=runtime_dir,
        home_dir=home_dir,
    )
    policy_store.update(
        allowed_directories=(
            allowed_dirs if allowed_dirs is not None else [str(home_dir / "Desktop")]
        ),
        sandbox_enabled=True,
        sandbox_network_enabled=False,
        allowed_commands=["ls", "echo"],
        blocked_commands=[],
        default_coding_mode="ask",
        default_permission_mode="request_review",
        default_auto_apply_edits=False,
    )
    hub = _StubCodingHub()
    llm = _ScriptedLLM(responses)
    events: list[tuple[str, dict[str, Any]]] = []

    def _on_ev(ev_type: str, payload: dict[str, Any]) -> None:
        events.append((ev_type, payload))

    orch = AgentOrchestrator(
        config=cfg,
        db=db,
        policy=PolicyEngine(home_dir=home_dir, repo_root=tmp_path),
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=hub,  # type: ignore[arg-type]
        coding_policy_store=policy_store,
        global_event_callback=_on_ev,
        enable_auto_summarize=False,
    )

    def _stub_check(sub_args: list[str]) -> dict[str, Any]:
        if sub_args and sub_args[0] == "check-command":
            cmd = sub_args[sub_args.index("--command") + 1]
            if cmd.strip().startswith(("ls", "echo")):
                return {"decision": "allow", "matched_commands": [cmd], "suggested_pattern": cmd}
            return {
                "decision": "require_approval",
                "matched_commands": [cmd],
                "suggested_pattern": cmd.split()[0],
            }
        return {"verdict": "allowed"}

    orch._run_assistant_code_check = _stub_check  # type: ignore[method-assign]
    return orch, db, policy_store, hub, llm, events, home_dir, ws_dir


@pytest.mark.anyio
async def test_turbo_creates_new_files_and_dirs_without_prompts_or_pending_changes(
    tmp_path: Path,
) -> None:
    # Intentionally keep ws_dir (~/Projects/next-calc) OUTSIDE coding_policy.allowed_directories
    # (~/Desktop) to prove _approved_once=True bridges session workspace scoping to assistant-code.
    responses = [
        LLMResponse(
            content="",
            reasoning_content=None,
            tool_calls=(
                LLMToolCall(
                    id="mkdir-1",
                    name="coding__code_mkdir",
                    arguments_raw=json.dumps({"path": "src/components"}),
                ),
                LLMToolCall(
                    id="write-1",
                    name="coding__code_write",
                    arguments_raw=json.dumps(
                        {"path": "src/new/app.ts", "content": "export const ok = true;\n"}
                    ),
                ),
            ),
            model="primary-model",
            usage={},
        ),
        LLMResponse(
            content="Created directory and file.",
            reasoning_content=None,
            tool_calls=(),
            model="primary-model",
            usage={},
        ),
    ]
    orch, db, _policy_store, hub, _llm, events, _home_dir, ws_dir = _setup_orch(
        tmp_path,
        responses=responses,
    )
    with db:
        sess = db.create_session(
            "Turbo New Files",
            workspace_path=str(ws_dir),
            coding_mode="code",
            permission_mode="turbo",
            auto_apply_edits=False,
        )
        turn = await orch.run_turn(sess.id, "Create files")
        assert turn.status == "completed"
        assert turn.pending_approvals == ()
        assert (ws_dir / "src" / "components").is_dir()
        assert (ws_dir / "src" / "new" / "app.ts").read_text(encoding="utf-8") == (
            "export const ok = true;\n"
        )
        # Zero staged Pending Changes prompt — recorded as Turn Checkpoint instead.
        assert orch.coding_staging.list_changes(session_id=sess.id) == []
        assert any(ev[0] == "checkpoint_created" for ev in events)
        assert not any(ev[0] == "coding_pending_changes_updated" for ev in events)
        assert all(args.get("_approved_once") is True for _name, args in hub.calls)
        # DB session auto_apply_edits flag is not mutated silently.
        assert db.get_session(sess.id).auto_apply_edits is False  # type: ignore[union-attr]


@pytest.mark.anyio
async def test_turbo_hard_ceilings_hold_for_blocklist_outside_ws_plan_ask_and_review(
    tmp_path: Path,
) -> None:
    orch, db, _policy_store, _hub, _llm, _events, home_dir, ws_dir = _setup_orch(
        tmp_path,
        responses=[],
    )
    with db:
        s_turbo_code = db.create_session(
            "Turbo Code",
            workspace_path=str(ws_dir),
            coding_mode="code",
            permission_mode="turbo",
            auto_apply_edits=False,
        )
        ssh_target = home_dir / ".ssh" / "authorized_keys"
        cred_target = tmp_path / "runtime" / "credentials" / "test.json"
        escape_link = ws_dir / "escape_ssh"
        os.symlink(home_dir / ".ssh", escape_link)
        outside_target = home_dir / "Desktop" / "outside.txt"

        for blocked in (str(ssh_target), str(cred_target), str(escape_link / "id_rsa")):
            action, payload, _ = orch._evaluate_coding_gate(
                "coding.code_write",
                {"path": blocked, "content": "nope"},
                session_id=s_turbo_code.id,
            )
            assert action == "deny"
            assert payload is not None and payload.get("blocked") is True

        # Outside attached session workspace_path MUST still pause for approval.
        out_action, _, _ = orch._evaluate_coding_gate(
            "coding.code_write",
            {"path": str(outside_target), "content": "ext"},
            session_id=s_turbo_code.id,
        )
        assert out_action == "approve"

        # Plan mode hard-denies writes even in turbo.
        s_turbo_plan = db.create_session(
            "Turbo Plan",
            workspace_path=str(ws_dir),
            coding_mode="plan",
            permission_mode="turbo",
        )
        plan_action, _, _ = orch._evaluate_coding_gate(
            "coding.code_write",
            {"path": str(ws_dir / "a.txt"), "content": "x"},
            session_id=s_turbo_plan.id,
        )
        assert plan_action == "deny"

        # Ask mode NEVER auto-writes even in turbo.
        s_turbo_ask = db.create_session(
            "Turbo Ask",
            workspace_path=str(ws_dir),
            coding_mode="ask",
            permission_mode="turbo",
        )
        ask_action, _, _ = orch._evaluate_coding_gate(
            "coding.code_write",
            {"path": str(ws_dir / "a.txt"), "content": "x"},
            session_id=s_turbo_ask.id,
        )
        assert ask_action == "approve"

        # request_review + ask still prompts before creating/writing a file.
        s_rev_ask = db.create_session(
            "Review Ask",
            workspace_path=str(ws_dir),
            coding_mode="ask",
            permission_mode="request_review",
        )
        rev_action, _, _ = orch._evaluate_coding_gate(
            "coding.code_write",
            {"path": str(ws_dir / "a.txt"), "content": "x"},
            session_id=s_rev_ask.id,
        )
        assert rev_action == "approve"


@pytest.mark.anyio
async def test_single_approval_auto_resumes_and_keeps_policy_unchanged(tmp_path: Path) -> None:
    responses = [
        LLMResponse(
            content="",
            reasoning_content=None,
            tool_calls=(
                LLMToolCall(
                    id="net-1",
                    name="coding__code_run",
                    arguments_raw=json.dumps(
                        {"command": "npm install -y", "cwd": ".", "allow_network": True}
                    ),
                ),
            ),
            model="deep-model",
            usage={},
        ),
        LLMResponse(
            content="Dependencies installed successfully.",
            reasoning_content=None,
            tool_calls=(),
            model="deep-model",
            usage={},
        ),
    ]
    orch, db, policy_store, hub, llm, events, _home_dir, ws_dir = _setup_orch(
        tmp_path,
        responses=responses,
    )
    with db:
        policy_bytes_before = policy_store.path.read_bytes()
        sess = db.create_session(
            "Single Auto-Resume",
            model_profile="deep",
            workspace_path=str(ws_dir),
            coding_mode="code",
            permission_mode="turbo",
        )
        turn = await orch.run_turn(sess.id, "Install deps", model_profile="deep")
        assert turn.status == "awaiting_approval"
        assert len(turn.pending_approvals) == 1
        ap = turn.pending_approvals[0]
        assert ap.policy_tier == PolicyTier.TIER_1_NETWORK.value
        assert hub.calls == []

        res = await orch.resolve_approval(
            ap.id,
            "allow_once",
            approved_by="tester",
            on_event=lambda ev_type, payload: events.append((ev_type, payload)),
        )
        assert res.approval.status.value == "approved"
        assert res.status == "completed"
        assert res.assistant_message is not None
        assert "Dependencies installed" in res.assistant_message.content
        # Exact model preserved across resume (zero silent fallback).
        assert llm.calls[-1]["profile"] == "deep-model"
        assert len(hub.calls) == 1
        assert hub.calls[0][1]["allow_network"] is True
        assert hub.calls[0][1]["_approved_once"] is True
        assert policy_store.get().sandbox_network_enabled is False
        assert policy_store.path.read_bytes() == policy_bytes_before
        ev_names = [e[0] for e in events]
        assert "approval_resolved" in ev_names
        assert "turn_started" in ev_names
        assert "assistant_message" in ev_names


def test_chained_approvals_via_http_run_manager_and_no_leaks(tmp_path: Path) -> None:
    runtime_dir = tmp_path / "runtime"
    ws_dir = tmp_path / "home" / "alice" / "Desktop" / "next-calc"
    ws_dir.mkdir(parents=True)
    (tmp_path / "home" / "alice" / ".ssh").mkdir(parents=True)

    cfg = DaemonConfig(
        db_path=runtime_dir / "api.db",
        token_path=runtime_dir / "daemon.token",
        model_profiles={
            "primary": ModelProfile(
                model="primary-model",
                supports_tools=True,
                resource_pool="local_gpu",
            ),
            "deep": ModelProfile(
                model="deep-model",
                supports_tools=True,
                resource_pool="local_gpu",
            ),
        },
        default_profile="primary",
    )
    hub = _StubCodingHub()
    llm = _ScriptedLLM(
        [
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="chain-1",
                        name="coding__code_run",
                        arguments_raw=json.dumps(
                            {"command": "npm install -y", "allow_network": True}
                        ),
                    ),
                ),
                model="deep-model",
                usage={},
            ),
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="chain-2",
                        name="coding__code_run",
                        arguments_raw=json.dumps(
                            {"command": "npm run build", "allow_network": True}
                        ),
                    ),
                ),
                model="deep-model",
                usage={},
            ),
            LLMResponse(
                content="App built cleanly.",
                reasoning_content=None,
                tool_calls=(),
                model="deep-model",
                usage={},
            ),
        ]
    )
    app = create_app(
        config=cfg,
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=hub,  # type: ignore[arg-type]
        api_token=TEST_TOKEN,
    )
    with TestClient(app, headers=AUTH_HEADERS) as client:
        st = app.state.daemon
        st.coding_policy_store.update(
            allowed_directories=[str(tmp_path / "home" / "alice" / "Desktop")],
            sandbox_enabled=True,
            sandbox_network_enabled=False,
        )

        def _stub_check(sub_args: list[str]) -> dict[str, Any]:
            if sub_args and sub_args[0] == "check-command":
                cmd = sub_args[sub_args.index("--command") + 1]
                return {
                    "decision": "require_approval",
                    "matched_commands": [cmd],
                    "suggested_pattern": cmd.split()[0],
                }
            return {"verdict": "allowed"}

        st.orchestrator._run_assistant_code_check = _stub_check
        policy_bytes_before = st.coding_policy_store.path.read_bytes()

        r_sess = client.post(
            "/sessions",
            json={
                "title": "Chained Build",
                "model_profile": "deep",
                "workspace_path": str(ws_dir),
                "coding_mode": "code",
                "permission_mode": "turbo",
                "auto_apply_edits": False,
            },
        )
        assert r_sess.status_code == 201
        sid = r_sess.json()["id"]

        r_chat = client.post(f"/sessions/{sid}/chat", json={"content": "Install and build"})
        assert r_chat.status_code == 200
        d1 = r_chat.json()
        assert d1["status"] == "awaiting_approval"
        assert len(d1["pending_approvals"]) == 1
        ap1_id = d1["pending_approvals"][0]["id"]
        assert st.run_manager.get_active_runs() == []

        # Approve #1 -> auto-resumes -> pauses cleanly on #2.
        r_res1 = client.post(
            f"/approvals/{ap1_id}/resolve",
            json={"decision": "allow_once", "approved_by": "web-ui"},
        )
        assert r_res1.status_code == 200
        d2 = r_res1.json()
        assert d2["status"] == "awaiting_approval"
        assert len(d2["pending_approvals"]) == 1
        ap2_id = d2["pending_approvals"][0]["id"]
        assert ap2_id != ap1_id
        assert d2["pending_approvals"][0]["policy_tier"] == PolicyTier.TIER_1_NETWORK.value
        assert st.run_manager.get_active_runs() == []

        # Approve #2 -> auto-resumes -> final assistant message.
        r_res2 = client.post(
            f"/approvals/{ap2_id}/resolve",
            json={"decision": "allow_once", "approved_by": "web-ui"},
        )
        assert r_res2.status_code == 200
        d3 = r_res2.json()
        assert d3["status"] == "completed"
        assert d3["pending_approvals"] == []
        assert d3["assistant_message"]["content"] == "App built cleanly."
        assert st.run_manager.get_active_runs() == []
        assert st.coding_policy_store.get().sandbox_network_enabled is False
        assert st.coding_policy_store.path.read_bytes() == policy_bytes_before
        assert [c["profile"] for c in llm.calls] == ["deep-model", "deep-model", "deep-model"]


@pytest.mark.anyio
async def test_deny_is_terminal_and_read_files_persist_across_coding_resume(
    tmp_path: Path,
) -> None:
    responses = [
        # Case A: deny_once does not execute or auto-resume.
        LLMResponse(
            content="",
            reasoning_content=None,
            tool_calls=(
                LLMToolCall(
                    id="deny-1",
                    name="coding__code_run",
                    arguments_raw=json.dumps({"command": "npm audit", "allow_network": True}),
                ),
            ),
            model="deep-model",
            usage={},
        ),
        # Case B: approved code_write marks file read so code_edit works right after resume.
        LLMResponse(
            content="",
            reasoning_content=None,
            tool_calls=(
                LLMToolCall(
                    id="w-ask-1",
                    name="coding__code_write",
                    arguments_raw=json.dumps(
                        {"path": "calc.py", "content": "def add(a,b): return a+b\n"}
                    ),
                ),
            ),
            model="deep-model",
            usage={},
        ),
        LLMResponse(
            content="",
            reasoning_content=None,
            tool_calls=(
                LLMToolCall(
                    id="e-after-resume",
                    name="coding__code_edit",
                    arguments_raw=json.dumps(
                        {
                            "path": "calc.py",
                            "old_str": "def add(a,b): return a+b",
                            "new_str": "def add(a,b): return a+b\ndef mul(a,b): return a*b",
                        }
                    ),
                ),
            ),
            model="deep-model",
            usage={},
        ),
        LLMResponse(
            content="Added mul.",
            reasoning_content=None,
            tool_calls=(),
            model="deep-model",
            usage={},
        ),
    ]
    orch, db, policy_store, hub, _llm, _events, _home_dir, ws_dir = _setup_orch(
        tmp_path,
        responses=responses,
    )
    with db:
        policy_bytes_before = policy_store.path.read_bytes()
        s_deny = db.create_session(
            "Deny Terminal",
            model_profile="deep",
            workspace_path=str(ws_dir),
            coding_mode="code",
            permission_mode="turbo",
        )
        t_deny = await orch.run_turn(s_deny.id, "Audit", model_profile="deep")
        ap_deny = t_deny.pending_approvals[0]
        r_deny = await orch.resolve_approval(ap_deny.id, "deny_once", approved_by="tester")
        assert r_deny.approval.status.value == "denied"
        assert r_deny.assistant_message is None
        assert hub.calls == []
        assert policy_store.path.read_bytes() == policy_bytes_before

        # Case B: coding_mode=ask pauses on code_write; after allow_once, code_edit proceeds.
        s_ask = db.create_session(
            "Write Then Edit",
            model_profile="deep",
            workspace_path=str(ws_dir),
            coding_mode="ask",
            permission_mode="request_review",
        )
        t_ask = await orch.run_turn(s_ask.id, "Create and edit calc.py", model_profile="deep")
        assert t_ask.status == "awaiting_approval"
        ap_w = t_ask.pending_approvals[0]
        r_w = await orch.resolve_approval(ap_w.id, "allow_once", approved_by="tester")
        # Resume emits code_edit which in ask mode pauses (not read_before_edit_required).
        assert r_w.status == "awaiting_approval"
        assert r_w.pending_approvals[0].tool_name == "coding.code_edit"
        ap_e = r_w.pending_approvals[0]
        r_e = await orch.resolve_approval(ap_e.id, "allow_once", approved_by="tester")
        assert r_e.status == "completed"
        assert r_e.assistant_message is not None
        assert "mul" in (ws_dir / "calc.py").read_text(encoding="utf-8")
