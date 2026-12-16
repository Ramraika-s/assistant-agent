"""Hermetic unit tests for AgentOrchestrator, wire-name bijection, and approvals."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from assistant_agent.agent import AgentOrchestrator
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse, LLMToolCall
from assistant_agent.mcp import canonical_to_wire_name, wire_to_canonical_name
from assistant_agent.policy import PolicyEngine
from assistant_agent.storage import ApprovalStatus, Database


class FakeLLMClient:
    """Deterministic scripted LLM client for orchestrator tests."""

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
    ) -> LLMResponse:
        self.calls.append({"profile": profile.model, "messages": messages, "tools": tools})
        if not self._responses:
            raise AssertionError("FakeLLMClient ran out of scripted responses")
        return self._responses.pop(0)


class FakeMCPHub:
    """In-memory MCPHub stub recording tool calls."""

    def __init__(self, tools_by_canonical: dict[str, str] | None = None) -> None:
        self.started = False
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._tools = tools_by_canonical or {
            "fedora_sys.disk_usage": "Inspect filesystem disk usage.",
            "dev_ops.git_commit": "Stage and commit git changes.",
        }

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.started = False

    def list_connected_servers(self) -> dict[str, int]:
        return {"fedora_sys": 1, "dev_ops": 1}

    def list_openai_tools(
        self,
        allowed_canonical_names: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name(name),
                    "description": desc,
                    "parameters": {"type": "object", "properties": {}},
                },
            }
            for name, desc in self._tools.items()
            if allowed_canonical_names is None or name in allowed_canonical_names
        ]

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        self.calls.append((canonical_name, dict(arguments)))
        if canonical_name == "fedora_sys.disk_usage":
            return json.dumps({"ok": True, "path": "/", "free_gib": 120.5})
        if canonical_name == "dev_ops.git_commit":
            if arguments.get("dry_run"):
                return json.dumps({"ok": True, "dry_run": True, "command_preview": "git commit"})
            return json.dumps({"ok": True, "dry_run": False, "committed": True})
        return json.dumps({"ok": True})


def test_wire_name_canonical_bijection() -> None:
    assert canonical_to_wire_name("fedora_sys.disk_usage") == "fedora_sys__disk_usage"
    assert wire_to_canonical_name("fedora_sys__disk_usage") == "fedora_sys.disk_usage"
    assert canonical_to_wire_name("dev_ops.podman_ps") == "dev_ops__podman_ps"
    assert wire_to_canonical_name("dev_ops__podman_ps") == "dev_ops.podman_ps"

    with pytest.raises(ValueError):
        canonical_to_wire_name("invalid_no_dot")
    with pytest.raises(ValueError):
        wire_to_canonical_name("invalid_no_double_underscore")


@pytest.mark.anyio
async def test_tier_0_auto_executes_and_logs_audit(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "t0.db")
    llm = FakeLLMClient(
        [
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="call_1",
                        name="fedora_sys__disk_usage",
                        arguments_raw='{"path": "/"}',
                    ),
                ),
                model="fast",
                usage={},
            ),
            LLMResponse(
                content="Root filesystem has 120.5 GiB free.",
                reasoning_content=None,
                tool_calls=(),
                model="fast",
                usage={},
            ),
        ]
    )
    hub = FakeMCPHub()

    with Database(cfg.db_path) as db:
        session = db.create_session("Disk check", model_profile="fast")
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
        )
        turn = await orch.run_turn(session.id, "Check / disk usage")

        assert turn.status == "completed"
        assert turn.assistant_message is not None
        assert "120.5 GiB" in turn.assistant_message.content
        assert hub.calls == [("fedora_sys.disk_usage", {"path": "/"})]

        audits = db.list_audit_events(session_id=session.id)
        assert len(audits) == 1
        assert audits[0].tool_name == "fedora_sys.disk_usage"
        assert audits[0].decision == "auto_allow"
        assert audits[0].duration_ms is not None
        assert "120.5" in (audits[0].result_summary or "")


@pytest.mark.anyio
async def test_tier_1_forces_dry_run_then_executes_on_approval(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "t1.db")
    llm = FakeLLMClient(
        [
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="call_commit",
                        name="dev_ops__git_commit",
                        # LLM attempts dry_run=False; orchestrator MUST override to True
                        arguments_raw=(
                            '{"repo_path": "/tmp/repo", "message": "hi", "dry_run": false}'
                        ),
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Commit completed after your approval.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )
    hub = FakeMCPHub()

    with Database(cfg.db_path) as db:
        session = db.create_session("Commit test")
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
        )
        turn = await orch.run_turn(session.id, "Commit my repo")

        assert turn.status == "awaiting_approval"
        assert len(turn.pending_approvals) == 1
        ap = turn.pending_approvals[0]
        assert ap.status == ApprovalStatus.PENDING
        # Must have forced dry_run=True and NEVER called dry_run=False yet
        assert hub.calls == [
            (
                "dev_ops.git_commit",
                {"repo_path": "/tmp/repo", "message": "hi", "dry_run": True},
            )
        ]

        resolved = await orch.resolve_approval(ap.id, "approved", approved_by="tester")
        assert resolved.approval.status == ApprovalStatus.APPROVED
        assert resolved.assistant_message is not None
        assert "approval" in resolved.assistant_message.content.lower()
        assert hub.calls[-1] == (
            "dev_ops.git_commit",
            {"repo_path": "/tmp/repo", "message": "hi", "dry_run": False},
        )

        # Double-resolution must fail cleanly
        with pytest.raises(ValueError):
            await orch.resolve_approval(ap.id, "denied")


@pytest.mark.anyio
async def test_tier_1_denial_never_executes_dry_run_false(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "deny.db")
    llm = FakeLLMClient(
        [
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="call_commit",
                        name="dev_ops__git_commit",
                        arguments_raw='{"repo_path": "/tmp/repo", "message": "hi"}',
                    ),
                ),
                model="primary",
                usage={},
            )
        ]
    )
    hub = FakeMCPHub()

    with Database(cfg.db_path) as db:
        session = db.create_session("Deny test")
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
        )
        turn = await orch.run_turn(session.id, "Commit")
        ap_id = turn.pending_approvals[0].id

        res = await orch.resolve_approval(ap_id, "denied", approved_by="user")
        assert res.approval.status == ApprovalStatus.DENIED
        assert res.assistant_message is None
        assert len(hub.calls) == 1
        assert hub.calls[0][1]["dry_run"] is True

        audits = db.list_audit_events(session_id=session.id)
        assert audits[0].approval_status == "denied"


@pytest.mark.anyio
async def test_hard_deny_guard_blocks_before_mcp_invocation(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "hard_deny.db")
    llm = FakeLLMClient(
        [
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="call_bad",
                        name="fedora_sys__systemd_status",
                        arguments_raw='{"unit": "sudo systemctl restart sshd"}',
                    ),
                ),
                model="fast",
                usage={},
            ),
            LLMResponse(
                content="That request was blocked by policy.",
                reasoning_content=None,
                tool_calls=(),
                model="fast",
                usage={},
            ),
        ]
    )
    hub = FakeMCPHub()

    with Database(cfg.db_path) as db:
        session = db.create_session("Hard deny test")
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
        )
        turn = await orch.run_turn(session.id, "Run sudo")

        assert turn.status == "completed"
        assert hub.calls == []
        audits = db.list_audit_events(session_id=session.id)
        assert len(audits) == 1
        assert audits[0].decision == "deny"
        assert audits[0].approval_status == "denied"


@pytest.mark.anyio
async def test_external_tier1_tool_skips_pre_approval_call_and_dry_run_key(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "ext_approve.db")
    llm = FakeLLMClient(
        [
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="call_click",
                        name="browser__browser_click",
                        arguments_raw='{"element": "Submit", "ref": "e1"}',
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Clicked Submit after your approval.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )
    hub = FakeMCPHub(
        tools_by_canonical={
            "browser.browser_click": "Click element.",
            "browser.browser_evaluate": "Run JS.",
        }
    )

    with Database(cfg.db_path) as db:
        session = db.create_session("External browser click")
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
        )
        turn = await orch.run_turn(session.id, "Click submit")

        assert turn.status == "awaiting_approval"
        assert hub.calls == []
        # Forbidden tool must be filtered out of tools sent to LLM
        advertised_names = [t["function"]["name"] for t in llm.calls[0]["tools"]]
        assert "browser__browser_click" in advertised_names
        assert "browser__browser_evaluate" not in advertised_names

        ap = turn.pending_approvals[0]
        preview = json.loads(ap.dry_run_preview)
        assert preview["external_preview"] is True
        assert preview["tool_name"] == "browser.browser_click"

        resolved = await orch.resolve_approval(ap.id, "approved", approved_by="tester")
        assert resolved.approval.status == ApprovalStatus.APPROVED
        assert hub.calls == [("browser.browser_click", {"element": "Submit", "ref": "e1"})]
        assert "dry_run" not in hub.calls[0][1]


@pytest.mark.anyio
async def test_external_tier1_denial_never_calls_mcp_hub(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "ext_deny.db")
    llm = FakeLLMClient(
        [
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="call_type",
                        name="browser__browser_type",
                        arguments_raw='{"element": "Search", "ref": "e2", "text": "fedora"}',
                    ),
                ),
                model="primary",
                usage={},
            )
        ]
    )
    hub = FakeMCPHub(tools_by_canonical={"browser.browser_type": "Type text."})

    with Database(cfg.db_path) as db:
        session = db.create_session("External browser deny")
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
        )
        turn = await orch.run_turn(session.id, "Type fedora")
        assert turn.status == "awaiting_approval"
        assert hub.calls == []

        res = await orch.resolve_approval(
            turn.pending_approvals[0].id, "denied", approved_by="user"
        )
        assert res.approval.status == ApprovalStatus.DENIED
        assert hub.calls == []


@pytest.mark.anyio
async def test_elevated_files_rag_read_forces_dry_run_preview_then_executes(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "elevated_read.db")
    llm = FakeLLMClient(
        [
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="call_read",
                        name="files_rag__read_file",
                        arguments_raw='{"path": "/var/log/boot.log", "dry_run": false}',
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Read /var/log/boot.log after approval.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )
    hub = FakeMCPHub(tools_by_canonical={"files_rag.read_file": "Read file lines."})

    with Database(cfg.db_path) as db:
        session = db.create_session("Elevated read test")
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
        )
        turn = await orch.run_turn(session.id, "Read /var/log/boot.log")
        assert turn.status == "awaiting_approval"
        assert hub.calls == [
            ("files_rag.read_file", {"path": "/var/log/boot.log", "dry_run": True})
        ]

        res = await orch.resolve_approval(
            turn.pending_approvals[0].id, "approved", approved_by="user"
        )
        assert res.approval.status == ApprovalStatus.APPROVED
        assert hub.calls[-1] == (
            "files_rag.read_file",
            {"path": "/var/log/boot.log", "dry_run": False},
        )
