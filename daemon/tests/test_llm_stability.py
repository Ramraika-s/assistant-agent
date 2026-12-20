"""Hermetic tests for gpt-oss-20b sampling, intra-turn CoT, 5xx retry, and write-arg guard."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from assistant_agent.agent import AgentOrchestrator
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse, LLMToolCall, LocalLLMClient, LocalLLMUnavailableError
from assistant_agent.mcp import canonical_to_wire_name
from assistant_agent.policy import PolicyEngine
from assistant_agent.storage import Database


def test_primary_payload_sets_min_p_and_disables_parallel_tool_calls() -> None:
    cfg = DaemonConfig()
    primary = cfg.get_profile("primary")
    tools = [
        {
            "type": "function",
            "function": {
                "name": "tools__activate",
                "description": "Activate tools",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]

    with_tools = LocalLLMClient.build_payload(
        primary,
        [{"role": "user", "content": "Send email"}],
        tools=tools,
        reasoning_effort="medium",
    )
    assert with_tools["min_p"] == 0.01
    assert with_tools["temperature"] == 1.0
    assert with_tools["top_p"] == 1.0
    assert with_tools["top_k"] == 0
    assert with_tools["repeat_penalty"] == 1.0
    assert with_tools["parallel_tool_calls"] is False

    without_tools = LocalLLMClient.build_payload(
        primary,
        [{"role": "user", "content": "Hello"}],
        tools=None,
        reasoning_effort="medium",
    )
    assert "parallel_tool_calls" not in without_tools

    fast = cfg.get_profile("fast")
    fast_payload = LocalLLMClient.build_payload(
        fast,
        [{"role": "user", "content": "Check disk"}],
        tools=tools,
        reasoning_effort="off",
    )
    assert "parallel_tool_calls" not in fast_payload


@pytest.mark.anyio
async def test_upstream_500_logs_body_and_retries_once(caplog: pytest.LogCaptureFixture) -> None:
    attempts = 0

    def _retry_ok_handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(
                500,
                text="PEG parse error: unexpected token after <|channel|>commentary\n"
                + ("x" * 600),
            )
        return httpx.Response(
            200,
            json={
                "model": "primary",
                "choices": [{"message": {"content": "Recovered on retry."}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
            },
        )

    client = LocalLLMClient(
        "http://127.0.0.1:8080/v1",
        transport=httpx.MockTransport(_retry_ok_handler),
    )
    try:
        with caplog.at_level(logging.WARNING):
            resp = await client.chat_completion(
                DaemonConfig().get_profile("primary"),
                [{"role": "user", "content": "hi"}],
            )
        assert attempts == 2
        assert resp.content == "Recovered on retry."
        assert any(
            "HTTP 500" in rec.message and "PEG parse error" in rec.message for rec in caplog.records
        )
    finally:
        await client.aclose()

    fail_attempts = 0

    def _always_500(request: httpx.Request) -> httpx.Response:
        nonlocal fail_attempts
        fail_attempts += 1
        return httpx.Response(500, text="Persistent llama-server 500")

    fail_client = LocalLLMClient(
        "http://127.0.0.1:8080/v1",
        transport=httpx.MockTransport(_always_500),
    )
    try:
        with pytest.raises(LocalLLMUnavailableError, match="HTTP 500"):
            await fail_client.chat_completion(
                DaemonConfig().get_profile("primary"),
                [{"role": "user", "content": "hi"}],
            )
        assert fail_attempts == 2
    finally:
        await fail_client.aclose()


class _RecordingLLM:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[list[dict[str, Any]]] = []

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
    ) -> LLMResponse:
        self.calls.append(json.loads(json.dumps(messages)))
        return self._responses.pop(0)


class _GmailStubHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {"google": 2}

    def list_openai_tools(
        self,
        allowed_canonical_names: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        tools = {
            "google.gmail_send": {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("google.gmail_send"),
                    "description": "Send email via Gmail.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "to": {"type": "string"},
                            "subject": {"type": "string"},
                            "body": {"type": "string"},
                        },
                        "required": ["to", "subject", "body"],
                    },
                },
            },
            "google.list_accounts": {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("google.list_accounts"),
                    "description": "List Google accounts.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        }
        return [
            schema
            for name, schema in tools.items()
            if allowed_canonical_names is None or name in allowed_canonical_names
        ]

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        self.calls.append((canonical_name, dict(arguments)))
        return json.dumps({"ok": True, "dry_run": bool(arguments.get("dry_run"))})


@pytest.mark.anyio
async def test_intraturn_reasoning_preserved_and_prior_turn_stripped(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "cot.db")
    llm = _RecordingLLM(
        [
            # Turn 1: tools.activate -> final answer
            LLMResponse(
                content="",
                reasoning_content="T1_ACTIVATE_REASONING",
                tool_calls=(
                    LLMToolCall(
                        id="t1_c1",
                        name="tools__activate",
                        arguments_raw='{"servers": ["google"]}',
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="",
                reasoning_content="T1_LIST_REASONING",
                tool_calls=(
                    LLMToolCall(
                        id="t1_c2",
                        name="google__list_accounts",
                        arguments_raw="{}",
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Turn 1 done.",
                reasoning_content="T1_FINAL_REASONING",
                tool_calls=(),
                model="primary",
                usage={},
            ),
            # Turn 2: tools.activate -> google.list_accounts -> final answer
            LLMResponse(
                content="",
                reasoning_content="T2_ACTIVATE_REASONING",
                tool_calls=(
                    LLMToolCall(
                        id="t2_c1",
                        name="tools__activate",
                        arguments_raw='{"servers": ["google"]}',
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Turn 2 done.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )
    hub = _GmailStubHub()
    with Database(cfg.db_path) as db:
        session = db.create_session("Intra-turn CoT", model_profile="primary")
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
            enable_auto_summarize=False,
        )
        t1 = await orch.run_turn(session.id, "Check google")
        assert t1.status == "completed"

        # Within Turn 1 step 2 (after t1_c1), T1_ACTIVATE_REASONING must be present
        call1_assistants = [m for m in llm.calls[1] if m["role"] == "assistant"]
        assert call1_assistants[0]["reasoning_content"] == "T1_ACTIVATE_REASONING"

        # Within Turn 1 step 3 (after t1_c2), both intra-turn tool-call reasonings remain
        call2_assistants = [m for m in llm.calls[2] if m["role"] == "assistant"]
        assert call2_assistants[0]["reasoning_content"] == "T1_ACTIVATE_REASONING"
        assert call2_assistants[1]["reasoning_content"] == "T1_LIST_REASONING"

        # Turn 2: prior Turn 1 reasoning MUST be stripped, while Turn 2 intra-turn reasoning is kept
        t2 = await orch.run_turn(session.id, "Check again")
        assert t2.status == "completed"
        call4_msgs = llm.calls[4]
        serialized_before_t2 = json.dumps(call4_msgs[:-3])
        assert "T1_ACTIVATE_REASONING" not in serialized_before_t2
        assert "T1_LIST_REASONING" not in serialized_before_t2
        assert "T1_FINAL_REASONING" not in serialized_before_t2
        t2_assistant_call = [m for m in call4_msgs[-2:] if m["role"] == "assistant"][0]
        assert t2_assistant_call["reasoning_content"] == "T2_ACTIVATE_REASONING"


@pytest.mark.anyio
async def test_write_argument_sanity_guard_blocks_corrupted_gmail_and_retries(
    tmp_path: Path,
) -> None:
    cfg = DaemonConfig(
        db_path=tmp_path / "guard.db",
        google_credentials_dir=tmp_path / "creds",
        github_credentials_dir=tmp_path / "creds",
    )
    llm = _RecordingLLM(
        [
            LLMResponse(
                content="",
                reasoning_content="Activating google.",
                tool_calls=(
                    LLMToolCall(
                        id="c_act",
                        name="tools__activate",
                        arguments_raw='{"servers": ["google"]}',
                    ),
                ),
                model="primary",
                usage={},
            ),
            # Corrupted arguments matching observed failure a611887a6512
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="c_bad",
                        name="google__gmail_send",
                        arguments_raw=json.dumps(
                            {
                                "to": "24052455@kiot??!??\\back???...\\?? ...??",
                                "subject": "like……!!…?…áb…",
                                "body": (
                                    "…..……???????OK???? ?....??……??…________)"
                                    "।?「...……体……ପରି???..✅?}… ???……!…"
                                ),
                            }
                        ),
                    ),
                ),
                model="primary",
                usage={},
            ),
            # Model regenerates clean arguments on retry
            LLMResponse(
                content="",
                reasoning_content="Fixing recipient and email body.",
                tool_calls=(
                    LLMToolCall(
                        id="c_good",
                        name="google__gmail_send",
                        arguments_raw=json.dumps(
                            {
                                "to": "24052455@kiit.ac.in",
                                "subject": "Hello",
                                "body": "Hi, hope you are doing well!",
                            }
                        ),
                    ),
                ),
                model="primary",
                usage={},
            ),
        ]
    )
    hub = _GmailStubHub()
    with Database(cfg.db_path) as db:
        db.set_external_send_enabled(True)
        db.set_send_pin_hash("scrypt_dummy_hash")
        session = db.create_session("Guard test", model_profile="primary")
        policy = PolicyEngine()
        policy.set_external_send_state_provider(lambda: (True, True))
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=policy,
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
            enable_auto_summarize=False,
        )
        turn = await orch.run_turn(session.id, "Send mail to 24052455@kiit.ac.in")
        assert turn.status == "awaiting_approval"
        assert len(turn.pending_approvals) == 1
        ap = turn.pending_approvals[0]
        assert json.loads(ap.arguments_json)["to"] == "24052455@kiit.ac.in"

        # Verify model saw structured corrupted_or_invalid_arguments error on retry
        tool_msgs = [m for m in llm.calls[2] if m["role"] == "tool"]
        assert any("corrupted_or_invalid_arguments" in m["content"] for m in tool_msgs)
        # Never passed corrupted payload to MCP dry_run
        assert all(call_args.get("to") == "24052455@kiit.ac.in" for _, call_args in hub.calls)


@pytest.mark.anyio
async def test_write_argument_sanity_guard_aborts_after_second_corrupted_attempt(
    tmp_path: Path,
) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "guard_abort.db")
    bad_args = json.dumps(
        {
            "to": "alice@example.com",
            "subject": "Test",
            "body": "…..……???????OK???? ?....??……??…________)।?「...……体……ପରି???..✅?}…",
        }
    )
    llm = _RecordingLLM(
        [
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="c_act",
                        name="tools__activate",
                        arguments_raw='{"servers": ["google"]}',
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(id="c_b1", name="google__gmail_send", arguments_raw=bad_args),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(id="c_b2", name="google__gmail_send", arguments_raw=bad_args),
                ),
                model="primary",
                usage={},
            ),
        ]
    )
    hub = _GmailStubHub()
    with Database(cfg.db_path) as db:
        db.set_external_send_enabled(True)
        db.set_send_pin_hash("scrypt_dummy_hash")
        session = db.create_session("Guard abort", model_profile="primary")
        policy = PolicyEngine()
        policy.set_external_send_state_provider(lambda: (True, True))
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=policy,
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
            enable_auto_summarize=False,
        )
        turn = await orch.run_turn(session.id, "Send mail")
        assert turn.status == "completed"
        assert turn.pending_approvals == ()
        assert db.list_pending_approvals(session_id=session.id) == []
        assert turn.assistant_message is not None
        assert "corrupted arguments" in turn.assistant_message.content.lower()
