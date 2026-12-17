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
        self.vision_calls: list[dict[str, Any]] = []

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
                "tools": tools,
                "reasoning_effort": reasoning_effort,
            }
        )
        if not self._responses:
            raise AssertionError("FakeLLMClient ran out of scripted responses")
        return self._responses.pop(0)

    async def vision_completion(
        self,
        *,
        prompt: str,
        image_data_uri: str,
        profile: ModelProfile | None = None,
        max_tokens: int = 512,
    ) -> dict[str, Any]:
        self.vision_calls.append({"prompt": prompt, "image_data_uri": image_data_uri})
        return {
            "content": "The screenshot shows a red status banner.",
            "model": "vision",
            "usage": {"total_tokens": 25},
        }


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
        counts: dict[str, int] = {}
        for canonical in self._tools:
            srv = canonical.split(".", 1)[0]
            counts[srv] = counts.get(srv, 0) + 1
        return counts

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
        turn = await orch.run_turn(session.id, "Click submit", connectors=["browser"])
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


@pytest.mark.anyio
async def test_vision_inspect_tier0_and_tier1_orchestrator_flow(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    shots = repo / "runtime" / "screenshots"
    projects = home / "Projects"
    shots.mkdir(parents=True)
    projects.mkdir(parents=True)

    shot_png = shots / "shot.png"
    shot_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    elevated_png = projects / "pic.png"
    elevated_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x11" * 16)

    cfg = DaemonConfig(db_path=tmp_path / "vision_orch.db")
    llm = FakeLLMClient(
        [
            # Turn 1: Tier 0 runtime/screenshots/shot.png
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="v1",
                        name="vision__inspect_image",
                        arguments_raw=json.dumps({"path": str(shot_png), "prompt": "Describe"}),
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="The screenshot shows a red status banner.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
            # Turn 2: Tier 1 elevated Projects/pic.png -> pause -> approve
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="v2",
                        name="vision__inspect_image",
                        arguments_raw=json.dumps({"path": str(elevated_png), "dry_run": False}),
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Elevated image analyzed after approval.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )
    hub = FakeMCPHub()
    policy = PolicyEngine(home_dir=home, repo_root=repo)

    with Database(cfg.db_path) as db:
        session = db.create_session("Vision orch test")
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=policy,
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
        )

        turn1 = await orch.run_turn(session.id, "Analyze the screenshot")
        assert turn1.status == "completed"
        assert len(llm.vision_calls) == 1
        # Untagged turn without image attachment starts with lean base tools;
        # calling vision__inspect_image auto-activates vision for step 2.
        assert "vision__inspect_image" not in [t["function"]["name"] for t in llm.calls[0]["tools"]]
        assert "vision__inspect_image" in [t["function"]["name"] for t in llm.calls[1]["tools"]]
        assert db.list_audit_events(session_id=session.id)[0].tool_name == "vision.inspect_image"

        turn2 = await orch.run_turn(session.id, "Analyze elevated pic.png")
        assert turn2.status == "awaiting_approval"
        assert len(llm.vision_calls) == 1  # dry_run=True did NOT invoke vision_completion
        ap = turn2.pending_approvals[0]
        preview = json.loads(ap.dry_run_preview)
        assert preview["dry_run"] is True
        assert preview["mime_type"] == "image/png"

        resolved = await orch.resolve_approval(ap.id, "approved", approved_by="tester")
        assert resolved.approval.status == ApprovalStatus.APPROVED
        assert len(llm.vision_calls) == 2
        assert resolved.assistant_message is not None
        assert "approval" in resolved.assistant_message.content.lower()


@pytest.mark.anyio
async def test_orchestrator_memory_tools_dlp_and_context_injection(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "mem_orch.db")
    llm = FakeLLMClient(
        [
            # Turn 1: save semantic memory + attempt secret save (blocked by DLP)
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="m1",
                        name="memory__save",
                        arguments_raw=json.dumps(
                            {
                                "content": "User prefers uv instead of pip on Fedora 45.",
                                "memory_type": "semantic",
                                "tags": ["python", "tooling"],
                            }
                        ),
                    ),
                    LLMToolCall(
                        id="m2",
                        name="memory__save",
                        arguments_raw=json.dumps(
                            {
                                "content": "My key is sk-secret1234567890",
                                "memory_type": "semantic",
                            }
                        ),
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Saved your uv preference and blocked the secret.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
            # Turn 2: query about uv should inject retrieved memory before latest user message,
            # leaving static system prompt unchanged.
            LLMResponse(
                content="Use uv for Python packages on Fedora 45.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
            # Turn 3: forget memory
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="m3",
                        name="memory__forget",
                        arguments_raw=json.dumps({"query": "uv"}),
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Forgotten.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )
    hub = FakeMCPHub()

    with Database(cfg.db_path) as db:
        session = db.create_session("Memory Orch")
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
            enable_auto_summarize=False,
        )

        t1 = await orch.run_turn(session.id, "Remember I prefer uv instead of pip on Fedora 45.")
        assert t1.status == "completed"
        advertised = {t["function"]["name"] for t in llm.calls[0]["tools"]}
        assert {"memory__search", "memory__save", "memory__forget"}.issubset(advertised)

        # Verify DLP blocked the second save while first succeeded
        items, _, total = orch.memory_manager.list_memories()
        assert total == 1
        assert "uv" in items[0].content

        # Turn 2: retrieved memory injected into latest user message, not system prompt
        sys_before = llm.calls[0]["messages"][0]["content"]
        t2 = await orch.run_turn(session.id, "Which Python package tool do I prefer?")
        assert t2.status == "completed"
        sys_after = llm.calls[2]["messages"][0]["content"]
        assert sys_before == sys_after
        latest_user_msg = llm.calls[2]["messages"][-1]["content"]
        assert "[Relevant Local Memory]" in latest_user_msg
        assert "uv instead of pip" in latest_user_msg

        # Turn 3: forget
        t3 = await orch.run_turn(session.id, "Forget my uv preference.")
        assert t3.status == "completed"
        _, _, total_after = orch.memory_manager.list_memories()
        assert total_after == 0
        audits = db.list_audit_events(session_id=session.id)
        assert {a.tool_name for a in audits} == {"memory.save", "memory.forget"}


@pytest.mark.anyio
async def test_multimodal_tools_and_zero_reasoning_history_bloat(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    shots = repo / "runtime" / "screenshots"
    shots.mkdir(parents=True)
    shot_png = shots / "ui.png"
    shot_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)

    cfg = DaemonConfig(db_path=tmp_path / "mm_tools.db")
    llm = FakeLLMClient(
        [
            LLMResponse(
                content="",
                reasoning_content="SECRET_PRIOR_THINKING_STEP_1",
                tool_calls=(
                    LLMToolCall(
                        id="c_disk",
                        name="fedora_sys__disk_usage",
                        arguments_raw='{"path": "/"}',
                    ),
                ),
                model="fast",
                usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
            ),
            LLMResponse(
                content="Disk has 120.5 GiB free and the screenshot looks fine.",
                reasoning_content="SECRET_PRIOR_THINKING_STEP_2",
                tool_calls=(),
                model="fast",
                usage={"prompt_tokens": 150, "completion_tokens": 25, "total_tokens": 175},
            ),
            LLMResponse(
                content="Follow-up answer without old thinking.",
                reasoning_content=None,
                tool_calls=(),
                model="fast",
                usage={"prompt_tokens": 180, "completion_tokens": 15, "total_tokens": 195},
            ),
        ]
    )
    hub = FakeMCPHub()
    policy = PolicyEngine(home_dir=tmp_path, repo_root=repo)

    with Database(cfg.db_path) as db:
        session = db.create_session("Qwen3.5 4B Multimodal + Tools", model_profile="fast")
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=policy,
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
            enable_auto_summarize=False,
        )
        t1 = await orch.run_turn(
            session.id,
            "Inspect this image and check disk usage",
            model_profile="fast",
            reasoning_effort="on",
            attachments=[str(shot_png)],
        )
        assert t1.status == "completed"
        assert llm.calls[0]["profile"] == "fast"
        assert llm.calls[0]["reasoning_effort"] == "on"
        assert llm.calls[0]["tools"] is not None
        assert isinstance(llm.calls[0]["messages"][-1]["content"], list)
        assert llm.calls[0]["messages"][-1]["content"][1]["type"] == "image_url"

        # Follow-up turn must NEVER include prior reasoning_content in history
        t2 = await orch.run_turn(session.id, "Summarize that again", model_profile="fast")
        assert t2.status == "completed"
        assert llm.calls[2]["reasoning_effort"] == "off"
        serialized_history = json.dumps(llm.calls[2]["messages"])
        assert "SECRET_PRIOR_THINKING_STEP_1" not in serialized_history
        assert "SECRET_PRIOR_THINKING_STEP_2" not in serialized_history
        for msg in llm.calls[2]["messages"]:
            assert "reasoning_content" not in msg
