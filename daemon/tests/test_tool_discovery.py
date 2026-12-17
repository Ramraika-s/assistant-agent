"""Hermetic unit tests for dynamic tool discovery, @connector scoping, and KV-cache stability."""

from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path
from typing import Any

import pytest

from assistant_agent.agent import AgentOrchestrator
from assistant_agent.agent.prompts import DEFAULT_PROMPT_SECTIONS, compose_static_core_prompt
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse, LLMToolCall
from assistant_agent.mcp import canonical_to_wire_name
from assistant_agent.policy import PolicyDecision, PolicyEngine, PolicyTier
from assistant_agent.storage import Database


def _make_png(width: int = 8, height: int = 8) -> bytes:
    raw = bytearray()
    row = b"\x00" + (b"\x20\x80\xf0" * width)
    for _ in range(height):
        raw.extend(row)

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw)))
        + chunk(b"IEND", b"")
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
                "tools": tools,
                "reasoning_effort": reasoning_effort,
            }
        )
        if not self._responses:
            raise AssertionError("ScriptedLLM ran out of responses")
        return self._responses.pop(0)

    async def vision_completion(self, **_kwargs: Any) -> dict[str, Any]:
        return {"content": "ok", "model": "vision", "usage": {}}


class _MultiServerStubHub:
    """Stub MCPHub exposing google, github, browser, dev_ops, fedora_sys, and blender tools."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._tools: list[tuple[str, str, dict[str, Any]]] = [
            (
                "google.list_accounts",
                "List enabled Google Workspace accounts.",
                {"type": "object", "properties": {}},
            ),
            (
                "google.gmail_list",
                "List Gmail messages.",
                {
                    "type": "object",
                    "properties": {"query": {"type": "string"}, "account": {"type": "string"}},
                },
            ),
            (
                "google.gmail_read",
                "Read a Gmail message by ID.",
                {
                    "type": "object",
                    "properties": {"message_id": {"type": "string"}},
                    "required": ["message_id"],
                },
            ),
            (
                "google.gmail_send",
                "Send an email via Gmail.",
                {
                    "type": "object",
                    "properties": {
                        "to": {"type": "string"},
                        "subject": {"type": "string"},
                        "body": {"type": "string"},
                    },
                    "required": ["to", "subject", "body"],
                },
            ),
            (
                "github.list_accounts",
                "List enabled GitHub accounts.",
                {"type": "object", "properties": {}},
            ),
            (
                "github.list_repos",
                "List GitHub repositories.",
                {"type": "object", "properties": {"owner": {"type": "string"}}},
            ),
            (
                "browser.browser_navigate",
                "Navigate to a public URL.",
                {
                    "type": "object",
                    "properties": {"url": {"type": "string"}},
                    "required": ["url"],
                },
            ),
            (
                "browser.browser_evaluate",
                "Forbidden arbitrary JS evaluation.",
                {"type": "object", "properties": {"expression": {"type": "string"}}},
            ),
            (
                "dev_ops.git_status",
                "Inspect git working tree status.",
                {
                    "type": "object",
                    "properties": {"repo_path": {"type": "string"}},
                    "required": ["repo_path"],
                },
            ),
            (
                "dev_ops.podman_sandbox_run",
                "Run command inside isolated Podman sandbox.",
                {
                    "type": "object",
                    "properties": {"command": {"type": "string"}},
                    "required": ["command"],
                },
            ),
            (
                "fedora_sys.disk_usage",
                "Inspect filesystem disk usage.",
                {"type": "object", "properties": {"path": {"type": "string"}}},
            ),
            (
                "blender.render_scene",
                "Render a Blender 3D scene.",
                {"type": "object", "properties": {"scene": {"type": "string"}}},
            ),
        ]

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for canonical, _, _ in self._tools:
            srv = canonical.split(".", 1)[0]
            counts[srv] = counts.get(srv, 0) + 1
        return counts

    def list_openai_tools(
        self,
        allowed_canonical_names: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for canonical, desc, params in self._tools:
            if allowed_canonical_names is not None and canonical not in allowed_canonical_names:
                continue
            result.append(
                {
                    "type": "function",
                    "function": {
                        "name": canonical_to_wire_name(canonical),
                        "description": desc,
                        "parameters": params,
                    },
                }
            )
        return result

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        self.calls.append((canonical_name, dict(arguments)))
        return json.dumps({"ok": True, "tool": canonical_name, "arguments": arguments})


def _make_orchestrator(
    tmp_path: Path,
    db: Database,
    llm: _ScriptedLLM,
    hub: _MultiServerStubHub,
) -> AgentOrchestrator:
    cfg = DaemonConfig(
        db_path=tmp_path / "discovery.db",
        skills_dir=tmp_path / "skills",
        data_dir=tmp_path / "data",
        uploads_dir=tmp_path / "runtime" / "uploads",
        google_credentials_dir=tmp_path / "credentials",
        github_credentials_dir=tmp_path / "credentials",
    )
    policy = PolicyEngine(home_dir=tmp_path, repo_root=tmp_path)
    policy.register_custom_server_tools("blender", ["render_scene"], "tier_1_workspace_write")
    return AgentOrchestrator(
        config=cfg,
        db=db,
        policy=policy,
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=hub,  # type: ignore[arg-type]
        enable_auto_summarize=False,
    )


def test_policy_registers_tools_activate_as_tier_0() -> None:
    engine = PolicyEngine()
    ev = engine.evaluate("tools.activate", {"servers": ["google"], "query": "email"})
    assert ev.tier is PolicyTier.TIER_0_READ_ONLY
    assert ev.decision is PolicyDecision.AUTO_ALLOW
    assert ev.requires_dry_run is False


@pytest.mark.anyio
async def test_untagged_step1_lean_tools_catalog_and_vision_on_attachment(
    tmp_path: Path,
) -> None:
    shots = tmp_path / "runtime" / "screenshots"
    shots.mkdir(parents=True)
    shot = shots / "capture.png"
    shot.write_bytes(_make_png())

    llm = _ScriptedLLM(
        [
            LLMResponse(
                content="Hello!",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Looks like a blue square.",
                reasoning_content=None,
                tool_calls=(),
                model="fast",
                usage={},
            ),
        ]
    )
    hub = _MultiServerStubHub()

    with Database(tmp_path / "discovery.db") as db:
        session = db.create_session("Discovery Lean")
        orch = _make_orchestrator(tmp_path, db, llm, hub)

        # Turn 1: untagged without image -> ONLY ~6 base tools
        t1 = await orch.run_turn(session.id, "Check my tools")
        assert t1.status == "completed"
        step1_names = {t["function"]["name"] for t in llm.calls[0]["tools"]}
        assert step1_names == {
            "tools__activate",
            "memory__search",
            "memory__save",
            "memory__forget",
            "skills__load",
            "skills__read_resource",
        }
        assert len(llm.calls[0]["tools"]) == 6

        sys_msg = llm.calls[0]["messages"][0]["content"]
        assert "Available toolsets" in sys_msg
        assert "- google (4): list_accounts, gmail_list, gmail_read, gmail_send" in sys_msg
        assert "- blender (1): render_scene" in sys_msg
        assert "browser_evaluate" not in sys_msg  # forbidden tool excluded from catalog
        assert "Active toolset rules:" not in sys_msg

        # Turn 2: untagged WITH image attachment -> auto-activates vision on step 1
        t2 = await orch.run_turn(
            session.id,
            "What is in this screenshot?",
            model_profile="fast",
            attachments=[str(shot)],
        )
        assert t2.status == "completed"
        step1_img_names = {t["function"]["name"] for t in llm.calls[1]["tools"]}
        assert "vision__inspect_image" in step1_img_names
        assert len(step1_img_names) == 7
        assert "- **vision**:" in llm.calls[1]["messages"][0]["content"]


@pytest.mark.anyio
async def test_tools_activate_by_server_query_and_3_server_cap(tmp_path: Path) -> None:
    llm = _ScriptedLLM(
        [
            # Step 1: activate google by name
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="act_1",
                        name="tools__activate",
                        arguments_raw='{"servers": ["google"]}',
                    ),
                ),
                model="primary",
                usage={},
            ),
            # Step 2: activate by keyword query="email" (already active) + try >3 servers cap
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="act_q",
                        name="tools__activate",
                        arguments_raw='{"query": "email"}',
                    ),
                    LLMToolCall(
                        id="act_cap",
                        name="tools__activate",
                        arguments_raw=json.dumps(
                            {"servers": ["github", "dev_ops", "fedora_sys", "browser"]}
                        ),
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Activated requested tools.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )
    hub = _MultiServerStubHub()

    with Database(tmp_path / "discovery.db") as db:
        session = db.create_session("Activate Flow")
        orch = _make_orchestrator(tmp_path, db, llm, hub)

        turn = await orch.run_turn(session.id, "Load email and dev tools")
        assert turn.status == "completed"

        # Step 1 only had base 6 tools
        assert len(llm.calls[0]["tools"]) == 6

        # Step 2 dynamically loaded google.* schemas and google JIT micro-rules
        step2_names = {t["function"]["name"] for t in llm.calls[1]["tools"]}
        assert {
            "google__list_accounts",
            "google__gmail_list",
            "google__gmail_read",
            "google__gmail_send",
        }.issubset(step2_names)
        assert "github__list_repos" not in step2_names
        step2_sys = llm.calls[1]["messages"][0]["content"]
        assert "- google (4, loaded)" in step2_sys
        assert "- **google**:" in step2_sys
        assert "- **github**:" not in step2_sys

        # Verify tool outputs for query="email" and >3 server cap
        step3_tool_msgs = [
            json.loads(m["content"]) for m in llm.calls[2]["messages"] if m.get("role") == "tool"
        ]
        assert step3_tool_msgs[0]["activated"] == ["google"]
        assert step3_tool_msgs[1]["already_active"] == ["google"]
        assert step3_tool_msgs[2]["activated"] == ["github", "dev_ops", "fedora_sys"]
        assert "Capped at 3 servers per call" in step3_tool_msgs[2]["note"]

        # Step 3 loaded the 3 capped servers, and did NOT load the 4th ("browser")
        step3_names = {t["function"]["name"] for t in llm.calls[2]["tools"]}
        assert "github__list_repos" in step3_names
        assert "dev_ops__git_status" in step3_names
        assert "fedora_sys__disk_usage" in step3_names
        assert "browser__browser_navigate" not in step3_names


@pytest.mark.anyio
async def test_connector_scoping_escape_hatch_turn_reset_and_kv_cache_prefix(
    tmp_path: Path,
) -> None:
    llm = _ScriptedLLM(
        [
            # Turn 1 (@google): call tools__activate escape hatch to load github
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="esc_1",
                        name="tools__activate",
                        arguments_raw='{"servers": ["github"]}',
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Checked Google and GitHub.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
            # Turn 2 (untagged): must reset back to lean 6 base tools!
            LLMResponse(
                content="Back to base tools.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
            # Turn 3 (@github): preloads github only
            LLMResponse(
                content="GitHub ready.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )
    hub = _MultiServerStubHub()

    with Database(tmp_path / "discovery.db") as db:
        session = db.create_session("Connector Scoping")
        orch = _make_orchestrator(tmp_path, db, llm, hub)

        # Turn 1: @google tagged
        t1 = await orch.run_turn(
            session.id,
            "Check my email and GitHub issues",
            connectors=["google"],
        )
        assert t1.status == "completed"
        t1_step1_names = {t["function"]["name"] for t in llm.calls[0]["tools"]}
        assert {
            "tools__activate",
            "memory__search",
            "skills__load",
            "google__list_accounts",
            "google__gmail_list",
        }.issubset(t1_step1_names)
        assert "github__list_repos" not in t1_step1_names
        assert "browser__browser_navigate" not in t1_step1_names

        t1_sys = llm.calls[0]["messages"][0]["content"]
        assert "Priority connector for this turn: @google (schemas pre-loaded)." in t1_sys
        assert "- **google**:" in t1_sys
        assert "- **github**:" not in t1_sys
        # Old redundant injection must not appear in user message
        t1_user = llm.calls[0]["messages"][-1]["content"]
        assert "Prioritize tools from MCP server" not in t1_user

        # Escape hatch loaded github for step 2
        t1_step2_names = {t["function"]["name"] for t in llm.calls[1]["tools"]}
        assert "github__list_repos" in t1_step2_names

        # Turn 2: untagged turn resets active_namespaces strictly to base 6 tools
        t2 = await orch.run_turn(session.id, "Say hi")
        assert t2.status == "completed"
        t2_names = {t["function"]["name"] for t in llm.calls[2]["tools"]}
        assert len(t2_names) == 6
        assert "google__list_accounts" not in t2_names
        assert "github__list_repos" not in t2_names

        # Turn 3: @github tagged
        t3 = await orch.run_turn(session.id, "List repos", connectors=["github"])
        assert t3.status == "completed"
        t3_names = {t["function"]["name"] for t in llm.calls[3]["tools"]}
        assert "github__list_repos" in t3_names
        assert "google__list_accounts" not in t3_names

        # KV-cache prefix stability: static Core System Prompt prefix is byte-identical across
        # @google, untagged, and @github turns!
        static_core = compose_static_core_prompt(DEFAULT_PROMPT_SECTIONS)
        for call in llm.calls:
            sys_prompt = call["messages"][0]["content"]
            assert sys_prompt.startswith(static_core)


@pytest.mark.anyio
async def test_graceful_unloaded_tool_auto_activation_and_policy_enforcement(
    tmp_path: Path,
) -> None:
    llm = _ScriptedLLM(
        [
            # 1) Direct call to unloaded real tool WITH valid args -> auto-activates & executes
            # 2) Direct call to unloaded real tool WITH missing required args -> retry hint
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="direct_ok",
                        name="google__list_accounts",
                        arguments_raw="{}",
                    ),
                    LLMToolCall(
                        id="direct_missing",
                        name="dev_ops__git_status",
                        arguments_raw="{}",
                    ),
                ),
                model="primary",
                usage={},
            ),
            # Step 2: retry dev_ops__git_status with sudo (Tier 4 hard deny)
            # AND attempt unloaded Tier 3 google__gmail_send while External Send is OFF
            # AND attempt unregistered forbidden browser__browser_evaluate
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="hard_deny",
                        name="dev_ops__podman_sandbox_run",
                        arguments_raw='{"command": "sudo ls"}',
                    ),
                    LLMToolCall(
                        id="tier3_blocked",
                        name="google__gmail_send",
                        arguments_raw='{"to": "a@b.com", "subject": "Hi", "body": "Body"}',
                    ),
                    LLMToolCall(
                        id="forbidden_tool",
                        name="browser__browser_evaluate",
                        arguments_raw='{"expression": "1+1"}',
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Handled valid, retry hint, and policy denials.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )
    hub = _MultiServerStubHub()

    with Database(tmp_path / "discovery.db") as db:
        session = db.create_session("Auto Activate")
        orch = _make_orchestrator(tmp_path, db, llm, hub)

        turn = await orch.run_turn(session.id, "Check google and git")
        assert turn.status == "completed"

        # Valid unloaded google__list_accounts executed immediately via PolicyEngine
        assert hub.calls == [("google.list_accounts", {})]

        # Step 2 received full schemas for BOTH google and dev_ops (auto-activated)
        step2_names = {t["function"]["name"] for t in llm.calls[1]["tools"]}
        assert "google__gmail_read" in step2_names
        assert "dev_ops__git_status" in step2_names
        assert "browser__browser_evaluate" not in step2_names

        # Verify retry hint was returned for dev_ops__git_status missing required repo_path
        step2_tool_msgs = [
            json.loads(m["content"]) for m in llm.calls[1]["messages"] if m.get("role") == "tool"
        ]
        assert step2_tool_msgs[0]["ok"] is True
        assert step2_tool_msgs[1]["ok"] is False
        assert step2_tool_msgs[1]["retry_required"] is True
        assert step2_tool_msgs[1]["auto_activated"] == "dev_ops"
        assert "repo_path" in step2_tool_msgs[1]["error"]

        # Verify Tier 4 hard deny, Tier 3 kill-switch deny, and fail-closed unknown deny
        step3_tool_msgs = [
            json.loads(m["content"]) for m in llm.calls[2]["messages"] if m.get("role") == "tool"
        ][-3:]
        assert all(msg["policy_denied"] is True for msg in step3_tool_msgs)
        assert "sudo" in step3_tool_msgs[0]["reason"].lower()
        assert "kill-switch is off" in step3_tool_msgs[1]["reason"].lower()
        assert "not registered" in step3_tool_msgs[2]["reason"].lower()
