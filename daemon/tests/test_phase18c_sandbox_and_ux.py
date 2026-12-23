"""Hermetic tests for Task 18C: one-shot allow_network, un-redaction, auto-activate, hints."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from assistant_agent.agent.orchestrator import AgentOrchestrator
from assistant_agent.cloud.privacy import REDACTED_USER_PLACEHOLDER, sanitize_outbound_messages
from assistant_agent.coding.policy_store import CodingPolicyStore, is_path_within_protected_dirs
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm.client import LLMResponse, LLMToolCall
from assistant_agent.mcp import canonical_to_wire_name
from assistant_agent.policy import (
    PolicyDecision,
    PolicyEngine,
    PolicyTier,
    normalize_local_tool_path_args,
    unredact_local_path,
)
from assistant_agent.storage import Database


class _StubCodingHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def list_connected_servers(self) -> dict[str, int]:
        return {"coding": 2, "fedora_sys": 1}

    def list_openai_tools(
        self, allowed_canonical_names: set[str] | None = None
    ) -> list[dict[str, Any]]:
        tools = [
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("coding.code_run"),
                    "description": "Run a shell command inside bwrap sandbox.",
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
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("coding.code_read"),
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
                    "name": canonical_to_wire_name("fedora_sys.get_current_time"),
                    "description": "Get local time.",
                    "parameters": {"type": "object", "properties": {}},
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
        return json.dumps(
            {
                "ok": True,
                "exit_code": 0,
                "cwd": str(arguments.get("cwd") or ""),
                "stdout": "OK",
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


def _make_orch(
    tmp_path: Path,
    *,
    responses: list[LLMResponse],
    sandbox_network_enabled: bool = False,
) -> tuple[
    AgentOrchestrator,
    Database,
    CodingPolicyStore,
    _StubCodingHub,
    _ScriptedLLM,
    Path,
    Path,
]:
    home_dir = tmp_path / "home" / "alice"
    ws_dir = home_dir / "Desktop" / "proj"
    runtime_dir = tmp_path / "runtime"
    (home_dir / ".ssh").mkdir(parents=True)
    ws_dir.mkdir(parents=True)
    runtime_dir.mkdir(parents=True)

    cfg = DaemonConfig(db_path=runtime_dir / "test.db")
    db = Database(cfg.db_path)
    policy_store = CodingPolicyStore(
        repo_root=tmp_path,
        runtime_dir=runtime_dir,
        home_dir=home_dir,
    )
    policy_store.update(
        allowed_directories=[str(home_dir / "Desktop")],
        sandbox_enabled=True,
        sandbox_network_enabled=sandbox_network_enabled,
        allowed_commands=["ls", "echo"],
        blocked_commands=[],
        default_coding_mode="ask",
        default_permission_mode="request_review",
    )
    hub = _StubCodingHub()
    llm = _ScriptedLLM(responses)
    orch = AgentOrchestrator(
        config=cfg,
        db=db,
        policy=PolicyEngine(home_dir=home_dir, repo_root=tmp_path),
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=hub,  # type: ignore[arg-type]
        coding_policy_store=policy_store,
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
    return orch, db, policy_store, hub, llm, home_dir, ws_dir


@pytest.mark.anyio
@pytest.mark.parametrize("permission_mode", ["request_review", "auto", "turbo"])
async def test_one_shot_allow_network_always_pauses_and_never_mutates_policy(
    tmp_path: Path,
    permission_mode: str,
) -> None:
    responses = [
        LLMResponse(
            content="",
            reasoning_content=None,
            tool_calls=(
                LLMToolCall(
                    id=f"net-{permission_mode}",
                    name="coding__code_run",
                    arguments_raw=json.dumps(
                        {"command": "npm install", "cwd": ".", "allow_network": True}
                    ),
                ),
            ),
            model="primary",
            usage={},
        )
    ]
    orch, db, policy_store, hub, _llm, _home_dir, ws_dir = _make_orch(
        tmp_path,
        responses=responses,
        sandbox_network_enabled=False,
    )
    with db:
        policy_bytes_before = policy_store.path.read_bytes()
        sess = db.create_session(
            f"Net {permission_mode}",
            workspace_path=str(ws_dir),
            coding_mode="code",
            permission_mode=permission_mode,
        )
        turn = await orch.run_turn(sess.id, "Install deps")
        assert turn.status == "awaiting_approval"
        assert len(turn.pending_approvals) == 1
        assert hub.calls == []

        ap = turn.pending_approvals[0]
        assert ap.policy_tier == PolicyTier.TIER_1_NETWORK.value
        preview = json.loads(ap.payload_preview_json or "{}")
        assert preview["kind"] == "coding_network"
        assert preview["summary"] == "Allow one-time network access for this sandboxed command"
        assert preview["command"] == "npm install"
        assert preview["cwd"] == str(ws_dir)
        assert preview["choices"] == ["allow_once", "deny_once"]

        # Approve once: executes command with _approved_once + allow_network, policy unchanged.
        res = await orch.resolve_approval(ap.id, "allow_once")
        assert res.approval.status.value == "approved"
        assert len(hub.calls) == 1
        called_name, called_args = hub.calls[0]
        assert called_name == "coding.code_run"
        assert called_args["_approved_once"] is True
        assert called_args["allow_network"] is True
        assert called_args["cwd"] == str(ws_dir)
        assert policy_store.get().sandbox_network_enabled is False
        assert policy_store.path.read_bytes() == policy_bytes_before


@pytest.mark.anyio
async def test_one_shot_allow_network_deny_and_always_allow_never_persist(
    tmp_path: Path,
) -> None:
    responses = [
        LLMResponse(
            content="",
            reasoning_content=None,
            tool_calls=(
                LLMToolCall(
                    id="net-deny",
                    name="coding__code_run",
                    arguments_raw=json.dumps({"command": "npm ci", "allow_network": True}),
                ),
            ),
            model="primary",
            usage={},
        ),
        LLMResponse(
            content="",
            reasoning_content=None,
            tool_calls=(
                LLMToolCall(
                    id="net-always",
                    name="coding__code_run",
                    arguments_raw=json.dumps({"command": "npm test", "allow_network": True}),
                ),
            ),
            model="primary",
            usage={},
        ),
    ]
    orch, db, policy_store, hub, _llm, _home_dir, ws_dir = _make_orch(
        tmp_path,
        responses=responses,
        sandbox_network_enabled=False,
    )
    with db:
        policy_bytes_before = policy_store.path.read_bytes()
        sess = db.create_session(
            "Net Guard",
            workspace_path=str(ws_dir),
            coding_mode="code",
            permission_mode="turbo",
        )
        # 1. Deny leaves command unexecuted and policy unchanged.
        t1 = await orch.run_turn(sess.id, "Run ci")
        ap1 = t1.pending_approvals[0]
        d1 = await orch.resolve_approval(ap1.id, "deny_once")
        assert d1.approval.status.value == "denied"
        assert hub.calls == []
        assert policy_store.path.read_bytes() == policy_bytes_before

        # 2. Forcing always_allow on coding_network MUST coerce to allow_once without mutation.
        t2 = await orch.run_turn(sess.id, "Run test")
        ap2 = t2.pending_approvals[0]
        d2 = await orch.resolve_approval(ap2.id, "always_allow")
        assert d2.approval.status.value == "approved"
        history = orch.coding_history_store.list_recent(limit=5)
        assert history[0].decision == "allow_once"
        assert len(hub.calls) == 1
        assert policy_store.get().sandbox_network_enabled is False
        assert "npm" not in policy_store.get().allowed_commands
        assert policy_store.path.read_bytes() == policy_bytes_before


@pytest.mark.anyio
async def test_code_run_when_global_network_enabled_skips_extra_network_prompt(
    tmp_path: Path,
) -> None:
    responses = [
        LLMResponse(
            content="",
            reasoning_content=None,
            tool_calls=(
                LLMToolCall(
                    id="net-on",
                    name="coding__code_run",
                    arguments_raw=json.dumps({"command": "npm run build", "allow_network": True}),
                ),
            ),
            model="primary",
            usage={},
        )
    ]
    orch, db, _policy_store, hub, _llm, _home_dir, ws_dir = _make_orch(
        tmp_path,
        responses=responses,
        sandbox_network_enabled=True,
    )
    with db:
        sess = db.create_session(
            "Net Global On",
            workspace_path=str(ws_dir),
            coding_mode="code",
            permission_mode="turbo",
        )
        turn = await orch.run_turn(sess.id, "Build")
        assert turn.status == "completed"
        assert turn.pending_approvals == ()
        assert len(hub.calls) == 1
        assert hub.calls[0][1]["cwd"] == str(ws_dir)


def test_safe_unredaction_and_protected_blocklist_enforcement(tmp_path: Path) -> None:
    home_dir = tmp_path / "home" / "alice"
    ws_dir = home_dir / "Desktop" / "proj"
    ssh_dir = home_dir / ".ssh"
    ws_dir.mkdir(parents=True)
    ssh_dir.mkdir(parents=True)
    id_rsa = ssh_dir / "id_rsa"
    id_rsa.write_text("SECRET", encoding="utf-8")
    evil_link = ws_dir / "evil_link"
    os.symlink(id_rsa, evil_link)

    # Normal redacted and tilde paths resolve locally to canonical host path.
    redacted_proj = f"/home/{REDACTED_USER_PLACEHOLDER}/Desktop/proj/src/app.tsx"
    assert unredact_local_path(redacted_proj, home_dir=home_dir) == str(ws_dir / "src" / "app.tsx")
    assert unredact_local_path("~/Desktop/proj/src/app.tsx", home_dir=home_dir) == str(
        ws_dir / "src" / "app.tsx"
    )
    norm_args = normalize_local_tool_path_args(
        "coding.code_run",
        {"command": "ls", "cwd": "sub"},
        home_dir=home_dir,
        workspace_path=ws_dir,
    )
    assert norm_args["cwd"] == str(ws_dir / "sub")

    # Protected paths stay strictly blocked even when redacted, traversed, or symlinked.
    redacted_ssh = f"/home/{REDACTED_USER_PLACEHOLDER}/.ssh/id_rsa"
    unredacted_ssh = unredact_local_path(redacted_ssh, home_dir=home_dir)
    assert unredacted_ssh == str(id_rsa)
    assert is_path_within_protected_dirs(unredacted_ssh, (), home_dir=home_dir, repo_root=tmp_path)

    traversal_ssh = unredact_local_path(
        f"/home/{REDACTED_USER_PLACEHOLDER}/Desktop/../.ssh/id_rsa",
        home_dir=home_dir,
    )
    assert is_path_within_protected_dirs(traversal_ssh, (), home_dir=home_dir, repo_root=tmp_path)

    symlink_target = unredact_local_path("evil_link", home_dir=home_dir, workspace_path=ws_dir)
    assert is_path_within_protected_dirs(symlink_target, (), home_dir=home_dir, repo_root=tmp_path)

    # Direct PolicyEngine.evaluate un-redacts before sensitivity / blocklist checks.
    engine = PolicyEngine(home_dir=home_dir, repo_root=tmp_path)
    ev_read = engine.evaluate("files_rag.read_file", {"path": redacted_ssh})
    assert ev_read.decision is PolicyDecision.REQUIRE_APPROVAL
    assert ".ssh" in ev_read.reason
    ev_write = engine.evaluate(
        "files_rag.write_or_edit_file",
        {"path": redacted_ssh, "content": "x"},
    )
    assert ev_write.decision is PolicyDecision.DENY

    # Outbound cloud DLP still scrubs real username back to [REDACTED_USER].
    sanitized = sanitize_outbound_messages(
        [{"role": "tool", "content": f"Read {ws_dir / 'src' / 'app.tsx'}"}],
        redact_pii=True,
    )
    assert "alice" not in sanitized.messages[0]["content"]
    assert REDACTED_USER_PLACEHOLDER in sanitized.messages[0]["content"]


@pytest.mark.anyio
async def test_turn1_auto_activates_coding_for_ide_workspace_and_code_plan_only(
    tmp_path: Path,
) -> None:
    orch, db, _policy_store, _hub, llm, _home_dir, ws_dir = _make_orch(tmp_path, responses=[])
    with db:
        cases = [
            ("IDE", {"client_source": "ide", "coding_mode": "ask", "workspace_path": None}, True),
            (
                "Web WS",
                {"client_source": "web", "coding_mode": "ask", "workspace_path": str(ws_dir)},
                True,
            ),
            ("Web Code", {"client_source": "web", "coding_mode": "code"}, True),
            ("Web Plan", {"client_source": "web", "coding_mode": "plan"}, True),
            ("Web Unbound Ask", {"client_source": "web", "coding_mode": "ask"}, False),
        ]
        for label, kwargs, expect_coding in cases:
            llm.calls.clear()
            sess = db.create_session(label, model_profile="fast", **kwargs)
            await orch.run_turn(sess.id, "Hello")
            assert llm.calls
            tool_names = {t["function"]["name"] for t in llm.calls[0]["tools"]}
            has_coding = "coding__code_run" in tool_names
            assert has_coding is expect_coding, f"case={label} tools={tool_names}"


@pytest.mark.anyio
async def test_actionable_fail_closed_hints_for_unprefixed_tools(tmp_path: Path) -> None:
    # 1. Unbound Web Ask chat -> coding is unloaded -> hint says tools__activate + coding__code_run
    orch1, db1, _ps1, _hub1, _llm1, _home1, _ws1 = _make_orch(
        tmp_path / "case1",
        responses=[
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(id="u1", name="code_run", arguments_raw='{"command":"ls"}'),
                    LLMToolCall(id="u2", name="totally_fake_tool", arguments_raw="{}"),
                ),
                model="primary",
                usage={},
            )
        ],
    )
    with db1:
        s1 = db1.create_session("Unbound Ask", coding_mode="ask", client_source="web")
        await orch1.run_turn(s1.id, "Run ls")
        tool_msgs = [m for m in db1.get_messages(s1.id) if m.role == "tool"]
        p1 = json.loads(tool_msgs[0].content)
        assert p1["ok"] is False
        assert p1["policy_denied"] is True
        assert p1["reason"] == (
            "Tool 'code_run' is not active. Call tools__activate(servers=['coding']) "
            "and invoke 'coding__code_run'."
        )
        p2 = json.loads(tool_msgs[1].content)
        assert p2["ok"] is False
        assert p2["policy_denied"] is True
        assert "not registered in policy (fail-closed)" in p2["reason"]

    # 2. Code mode (coding already active) -> hint says use fully qualified name 'coding__code_run'
    orch2, db2, _ps2, _hub2, _llm2, _home2, ws2 = _make_orch(
        tmp_path / "case2",
        responses=[
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(id="u3", name="code_run", arguments_raw='{"command":"ls"}'),
                ),
                model="primary",
                usage={},
            )
        ],
    )
    with db2:
        s2 = db2.create_session("Code Mode", coding_mode="code", workspace_path=str(ws2))
        await orch2.run_turn(s2.id, "Run ls")
        tool_msgs = [m for m in db2.get_messages(s2.id) if m.role == "tool"]
        p3 = json.loads(tool_msgs[0].content)
        assert p3["ok"] is False
        assert p3["policy_denied"] is True
        assert p3["reason"] == (
            "Tool 'code_run' is not registered; use the fully qualified name 'coding__code_run'."
        )
