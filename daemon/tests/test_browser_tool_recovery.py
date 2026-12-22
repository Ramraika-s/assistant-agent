"""Hermetic tests for approval-resume active_namespaces, <tool_call> XML recovery & browser hint."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from assistant_agent.agent import AgentOrchestrator
from assistant_agent.agent.prompts import JIT_SERVER_MICRO_RULES
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse, LLMToolCall
from assistant_agent.mcp import canonical_to_wire_name
from assistant_agent.policy import PolicyEngine
from assistant_agent.storage import ApprovalStatus, Database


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


class _BrowserStubHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._tools: list[tuple[str, str, dict[str, Any]]] = [
            (
                "browser.open",
                "Navigate to a public URL.",
                {
                    "type": "object",
                    "properties": {"url": {"type": "string"}},
                    "required": ["url"],
                },
            ),
            (
                "browser.snapshot",
                "Capture accessibility snapshot.",
                {"type": "object", "properties": {}},
            ),
            (
                "browser.act",
                "Perform an interactive browser action.",
                {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string"},
                        "ref": {"type": "string"},
                        "text": {"type": "string"},
                        "submit": {"type": "boolean"},
                    },
                    "required": ["action"],
                },
            ),
            (
                "browser.read",
                "Read markdown text from tab.",
                {"type": "object", "properties": {}},
            ),
            (
                "fedora_sys.disk_usage",
                "Inspect disk usage.",
                {"type": "object", "properties": {"path": {"type": "string"}}},
            ),
        ]

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {"browser": 4, "fedora_sys": 1}

    def list_openai_tools(
        self, allowed_canonical_names: set[str] | None = None
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for canonical, desc, params in self._tools:
            if allowed_canonical_names is not None and canonical not in allowed_canonical_names:
                continue
            out.append(
                {
                    "type": "function",
                    "function": {
                        "name": canonical_to_wire_name(canonical),
                        "description": desc,
                        "parameters": params,
                    },
                }
            )
        return out

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        self.calls.append((canonical_name, dict(arguments)))
        return json.dumps({"ok": True, "tool": canonical_name, "arguments": arguments})


def _make_orchestrator(
    tmp_path: Path, db: Database, llm: _ScriptedLLM, hub: _BrowserStubHub
) -> AgentOrchestrator:
    cfg = DaemonConfig(
        db_path=db.db_path,
        skills_dir=tmp_path / "skills",
        data_dir=tmp_path / "data",
        uploads_dir=tmp_path / "runtime" / "uploads",
        google_credentials_dir=tmp_path / "credentials",
        github_credentials_dir=tmp_path / "credentials",
    )
    return AgentOrchestrator(
        config=cfg,
        db=db,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=hub,  # type: ignore[arg-type]
        enable_auto_summarize=False,
    )


def test_browser_jit_micro_rule_mentions_unified_tools() -> None:
    rule = JIT_SERVER_MICRO_RULES["browser"]
    assert "browser__run_task" in rule
    assert "browser__open" in rule


@pytest.mark.anyio
async def test_approval_resume_restores_browser_namespace_and_continues_loop(
    tmp_path: Path,
) -> None:
    llm = _ScriptedLLM(
        [
            # Step 1: activate browser toolset
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="act_b",
                        name="tools__activate",
                        arguments_raw='{"servers": ["browser"]}',
                    ),
                ),
                model="primary",
                usage={},
            ),
            # Step 2: navigate (Tier 0)
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="nav_1",
                        name="browser__open",
                        arguments_raw='{"url": "https://example.org"}',
                    ),
                ),
                model="primary",
                usage={},
            ),
            # Step 3: act fill with submit=True (Tier 1 -> pauses for approval)
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="type_1",
                        name="browser__act",
                        arguments_raw=json.dumps(
                            {"action": "fill", "ref": "@e5", "text": "Fedora 45", "submit": True}
                        ),
                    ),
                ),
                model="primary",
                usage={},
            ),
            # Step 4 (RESUMED): model must STILL have browser.* schemas and calls snapshot!
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="snap_2",
                        name="browser__snapshot",
                        arguments_raw="{}",
                    ),
                ),
                model="primary",
                usage={},
            ),
            # Step 5: final answer after snapshot
            LLMResponse(
                content="Searched Fedora 45 and read the updated page.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )
    hub = _BrowserStubHub()

    with Database(tmp_path / "resume.db") as db:
        session = db.create_session("Browser Resume")
        orch = _make_orchestrator(tmp_path, db, llm, hub)

        turn = await orch.run_turn(session.id, "Search example.org for Fedora 45")
        assert turn.status == "awaiting_approval"
        assert len(turn.pending_approvals) == 1
        ap = turn.pending_approvals[0]
        assert ap.tool_name == "browser.act"

        resolved = await orch.resolve_approval(ap.id, "approved", approved_by="tester")
        assert resolved.approval.status == ApprovalStatus.APPROVED
        assert resolved.status == "completed"
        assert resolved.assistant_message is not None
        assert "Fedora 45" in resolved.assistant_message.content

        # Resumed LLM call (index 3) MUST have received browser.* schemas & browser JIT rule
        resumed_call = llm.calls[3]
        assert resumed_call["tools"] is not None
        resumed_tool_names = {t["function"]["name"] for t in resumed_call["tools"]}
        assert {
            "browser__open",
            "browser__snapshot",
            "browser__act",
            "browser__read",
        }.issubset(resumed_tool_names)
        assert "## Browser Automation" in resumed_call["messages"][0]["content"]
        assert "- browser (4, loaded)" in resumed_call["messages"][0]["content"]

        # Snapshot was actually executed on hub after the approved browser.act!
        assert [name for name, _ in hub.calls] == [
            "browser.open",
            "browser.act",
            "browser.snapshot",
        ]


@pytest.mark.anyio
async def test_xml_and_hermes_tool_call_recovery_strips_text_auto_activates_and_enforces_policy(
    tmp_path: Path,
) -> None:
    llm = _ScriptedLLM(
        [
            # Step 1: Standard Qwen XML calling unloaded Tier 0 tool (browser.open)
            LLMResponse(
                content=(
                    "Let me open the site.\n"
                    "<tool_call>\n"
                    "<function=browser__open>\n"
                    "<parameter=url>\nhttps://fedoraproject.org\n</parameter>\n"
                    "</function>\n"
                    "</tool_call>"
                ),
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
            # Step 2: JSON Hermes block calling Tier 0 tool (short name normalization)
            LLMResponse(
                content=(
                    "Checking snapshot.\n"
                    '<tool_call>{"name": "snapshot", "arguments": {}}</tool_call>'
                ),
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
            # Step 3: Drifted Qwen XML calling Tier 1 tool -> MUST trigger PolicyEngine approval!
            LLMResponse(
                content=(
                    "Typing query.\n"
                    "<tool_call>\n"
                    "<function=browser__act>\n"
                    "<parameter>action</parameter><value>fill</value>\n"
                    "<parameter>ref</parameter><value>@e12</value>\n"
                    "<parameter>text</parameter><value>KDE Plasma 6.8</value>\n"
                    "<parameter>submit</parameter><value>true</value>\n"
                    "</function>\n"
                    "</tool_call>"
                ),
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
            # Step 4 (after approval): final clean answer
            LLMResponse(
                content="Submitted search for KDE Plasma 6.8.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )
    hub = _BrowserStubHub()

    with Database(tmp_path / "xml_recovery.db") as db:
        session = db.create_session("XML Recovery")
        orch = _make_orchestrator(tmp_path, db, llm, hub)

        turn = await orch.run_turn(session.id, "Open fedoraproject and search KDE Plasma 6.8")
        assert turn.status == "awaiting_approval"
        assert len(turn.pending_approvals) == 1
        ap = turn.pending_approvals[0]
        assert ap.tool_name == "browser.act"
        parsed_args = json.loads(ap.arguments_json)
        assert parsed_args == {
            "action": "fill",
            "ref": "@e12",
            "text": "KDE Plasma 6.8",
            "submit": True,
        }

        # Tier 0 calls executed; Tier 1 browser.act did NOT execute before approval
        assert hub.calls == [
            ("browser.open", {"url": "https://fedoraproject.org"}),
            ("browser.snapshot", {}),
        ]

        # Raw <tool_call> XML MUST be stripped from persisted assistant messages
        persisted_msgs = db.get_messages(session.id)
        for msg in persisted_msgs:
            assert "<tool_call" not in msg.content.lower()

        resolved = await orch.resolve_approval(ap.id, "approved", approved_by="tester")
        assert resolved.approval.status == ApprovalStatus.APPROVED
        assert hub.calls[-1][0] == "browser.act"
        assert hub.calls[-1][1]["submit"] is True


@pytest.mark.anyio
async def test_xml_recovery_caps_retries_per_turn_against_infinite_loops(tmp_path: Path) -> None:
    repeated_xml = LLMResponse(
        content=(
            "Checking again.\n"
            "<tool_call><function=fedora_sys__disk_usage><parameter=path>/</parameter>"
            "</function></tool_call>"
        ),
        reasoning_content=None,
        tool_calls=(),
        model="primary",
        usage={},
    )
    llm = _ScriptedLLM([repeated_xml] * 8)
    hub = _BrowserStubHub()

    with Database(tmp_path / "xml_cap.db") as db:
        session = db.create_session("XML Loop Cap")
        orch = _make_orchestrator(tmp_path, db, llm, hub)

        turn = await orch.run_turn(session.id, "Check disk repeatedly")
        assert turn.status == "completed"
        assert turn.assistant_message is not None
        assert "<tool_call" not in turn.assistant_message.content.lower()
        # Capped at MAX_XML_TOOL_RECOVERY_RETRIES (3) recovered steps + 1 final = 4 LLM calls
        assert len(llm.calls) == 4
        assert len(hub.calls) == 3
