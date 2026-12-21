"""Hermetic Task 17B tests: SSE streaming, cloud thinking, policy retirement, and fixes."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from assistant_agent.agent.orchestrator import AgentOrchestrator
from assistant_agent.agent.runs import ManagedRun
from assistant_agent.api.app import create_app
from assistant_agent.browser.service import BrowserService
from assistant_agent.browser.subagent import BrowserSubagentRunState
from assistant_agent.cloud.adapters import (
    AnthropicMessagesAdapter,
    OpenAICompatibleAdapter,
    resolve_cloud_thinking_config,
)
from assistant_agent.cloud.registry import CloudProviderRegistry
from assistant_agent.cloud.router import CloudRouter
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm.client import (
    LLMResponse,
    LLMToolCall,
    LocalLLMClient,
    StreamReasoningSplitter,
    extract_reasoning_and_content,
)
from assistant_agent.policy.engine import PolicyEngine
from assistant_agent.storage.db import Database
from assistant_agent.telegram.service import TelegramBotService
from assistant_agent.telegram.store import TelegramConfigStore


class _SSEByteStream(httpx.AsyncByteStream):
    """Async SSE byte stream emitting discrete chunks for streaming parser tests."""

    def __init__(self, chunks: list[str], *, delay: float = 0.0) -> None:
        self._chunks = [c.encode("utf-8") for c in chunks]
        self._delay = delay
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for raw in self._chunks:
            if self._delay > 0:
                await asyncio.sleep(self._delay)
            yield raw

    async def aclose(self) -> None:
        self.closed = True


class _FakeMCPHub:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {}

    def list_server_statuses(self) -> list[dict[str, Any]]:
        return []

    def get_server_runtime_status(self, name: str) -> Any:
        return None

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        return json.dumps({"ok": True, "tool": canonical_name, "arguments": arguments})


class _FakeToolHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def list_server_statuses(self) -> list[dict[str, Any]]:
        return []

    def list_openai_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": "fedora_sys__get_host_info",
                    "description": "Return read-only host info",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ]

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        self.calls.append((canonical_name, dict(arguments)))
        return json.dumps({"os": "Fedora 45"})


def _sse_data(obj: dict[str, Any]) -> str:
    return f"data: {json.dumps(obj)}\n\n"


def _sse_event(event_name: str, obj: dict[str, Any]) -> str:
    payload = {"type": event_name, **obj} if "type" not in obj else obj
    return f"event: {event_name}\ndata: {json.dumps(payload)}\n\n"


def test_extract_reasoning_and_content_variants() -> None:
    # reasoning_content takes priority
    c, r = extract_reasoning_and_content({"content": "Answer", "reasoning_content": "Step 1"})
    assert c == "Answer"
    assert r == "Step 1"

    # reasoning fallback
    c, r = extract_reasoning_and_content({"content": "Answer", "reasoning": "Alt step"})
    assert c == "Answer"
    assert r == "Alt step"

    # reasoning_details array (text + summary)
    c, r = extract_reasoning_and_content(
        {
            "content": "Done",
            "reasoning_details": [
                {"type": "reasoning.text", "text": "Part A. "},
                {"type": "reasoning.summary", "summary": "Part B."},
            ],
        }
    )
    assert c == "Done"
    assert r == "Part A. Part B."

    # closed inline <think>
    c, r = extract_reasoning_and_content({"content": "<think>Hidden thought</think>Visible reply"})
    assert c == "Visible reply"
    assert r == "Hidden thought"

    # unclosed <think> (e.g. finish_reason=length mid-think) never leaks raw tag to content
    c, r = extract_reasoning_and_content({"content": "<think>Still thinking about the proof"})
    assert c == ""
    assert r == "Still thinking about the proof"


def test_stream_reasoning_splitter_across_chunk_boundaries() -> None:
    splitter = StreamReasoningSplitter()
    events: list[tuple[str, str]] = []
    for chunk in ["<th", "ink>Alpha", " beta</thi", "nk>Final", " answer"]:
        events.extend(splitter.feed(chunk))
    events.extend(splitter.flush())

    reasoning = "".join(text for kind, text in events if kind == "reasoning")
    content = "".join(text for kind, text in events if kind == "content")
    assert reasoning == "Alpha beta"
    assert content == "Final answer"

    # Unclosed trailing <think> flushes as reasoning
    s2 = StreamReasoningSplitter()
    ev2 = s2.feed("Pre<think>Unclosed tail") + s2.flush()
    assert "".join(t for k, t in ev2 if k == "content") == "Pre"
    assert "".join(t for k, t in ev2 if k == "reasoning") == "Unclosed tail"


@pytest.mark.anyio
async def test_local_llm_client_streams_deltas_and_cancels() -> None:
    chunks = [
        _sse_data(
            {
                "model": "qwen3.5-4b",
                "choices": [{"delta": {"reasoning_content": "Let me "}, "finish_reason": None}],
            }
        ),
        _sse_data(
            {
                "model": "qwen3.5-4b",
                "choices": [{"delta": {"reasoning_content": "check."}, "finish_reason": None}],
            }
        ),
        _sse_data(
            {
                "model": "qwen3.5-4b",
                "choices": [{"delta": {"content": "Hello "}, "finish_reason": None}],
            }
        ),
        _sse_data(
            {
                "model": "qwen3.5-4b",
                "choices": [{"delta": {"content": "world!"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
            }
        ),
        "data: [DONE]\n\n",
    ]
    seen_payload: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_payload.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_SSEByteStream(chunks),
        )

    deltas: list[tuple[str, str]] = []

    async def on_delta(kind: str, text: str) -> None:
        deltas.append((kind, text))

    client = LocalLLMClient(
        base_url="http://127.0.0.1:9",
        transport=httpx.MockTransport(handler),
    )
    profile = ModelProfile(
        model="fast",
        thinking_mode="toggle",
        thinking_options=["off", "on"],
        default_thinking="on",
    )
    resp = await client.chat_completion(
        profile,
        [{"role": "user", "content": "hi"}],
        on_delta=on_delta,
    )
    await client.aclose()

    assert seen_payload["stream"] is True
    assert deltas == [
        ("reasoning", "Let me "),
        ("reasoning", "check."),
        ("content", "Hello "),
        ("content", "world!"),
    ]
    assert resp.content == "Hello world!"
    assert resp.reasoning_content == "Let me check."
    assert resp.total_tokens == 20

    # Cancellation mid-stream closes the upstream byte stream cleanly
    slow_stream = _SSEByteStream(chunks, delay=0.05)

    def slow_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=slow_stream,
        )

    started = asyncio.Event()

    async def cancel_on_delta(_kind: str, _text: str) -> None:
        started.set()

    c2 = LocalLLMClient(
        base_url="http://127.0.0.1:9",
        transport=httpx.MockTransport(slow_handler),
    )
    task = asyncio.create_task(
        c2.chat_completion(
            profile,
            [{"role": "user", "content": "hi"}],
            on_delta=cancel_on_delta,
        )
    )
    await asyncio.wait_for(started.wait(), timeout=2.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert slow_stream.closed is True
    await c2.aclose()


@pytest.mark.anyio
async def test_openai_adapter_streams_reasoning_details_and_parallel_tool_calls_by_index(
    tmp_path: Path,
) -> None:
    reg = CloudProviderRegistry(tmp_path / "cloud.json")
    prov = reg.create_provider(preset="nvidia_nim", api_key="nvapi-test-1234567890")
    model = reg.create_model(
        provider_id=prov.id,
        model_id="nemotron-reasoning-test",
        display_name="Nemotron Test",
        supports_reasoning=True,
        supports_tools=True,
    )

    chunks = [
        _sse_data(
            {
                "choices": [
                    {
                        "delta": {
                            "reasoning_details": [{"type": "reasoning.text", "text": "Plan: "}],
                        },
                        "finish_reason": None,
                    }
                ]
            }
        ),
        _sse_data(
            {
                "choices": [
                    {
                        "delta": {
                            "reasoning_details": [
                                {"type": "reasoning.summary", "summary": "2 tools"}
                            ],
                        },
                        "finish_reason": None,
                    }
                ]
            }
        ),
        # Two parallel tool calls where id is omitted on delta continuation and reused/empty
        _sse_data(
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_shared",
                                    "function": {"name": "alpha", "arguments": '{"a":'},
                                },
                                {
                                    "index": 1,
                                    "id": "call_shared",
                                    "function": {"name": "beta", "arguments": '{"b":'},
                                },
                            ]
                        },
                        "finish_reason": None,
                    }
                ]
            }
        ),
        _sse_data(
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {"index": 0, "function": {"arguments": "1}"}},
                                {"index": 1, "function": {"arguments": "2}"}},
                            ]
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            }
        ),
        "data: [DONE]\n\n",
    ]
    captured_payload: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_payload.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_SSEByteStream(chunks),
        )

    deltas: list[tuple[str, str]] = []

    async def on_delta(kind: str, text: str) -> None:
        deltas.append((kind, text))

    adapter = OpenAICompatibleAdapter(transport=httpx.MockTransport(handler))
    resp = await adapter.chat_completion(
        prov,
        model,
        [{"role": "user", "content": "run tools"}],
        api_key="nvapi-test-1234567890",
        on_delta=on_delta,
    )

    assert captured_payload["stream"] is True
    assert deltas == [("reasoning", "Plan: "), ("reasoning", "2 tools")]
    assert resp.reasoning_content == "Plan: 2 tools"
    assert len(resp.tool_calls) == 2
    assert resp.tool_calls[0].name == "alpha"
    assert resp.tool_calls[0].arguments_raw == '{"a":1}'
    assert resp.tool_calls[1].name == "beta"
    assert resp.tool_calls[1].arguments_raw == '{"b":2}'


@pytest.mark.anyio
async def test_anthropic_adapter_streams_thinking_text_and_tool_json(tmp_path: Path) -> None:
    reg = CloudProviderRegistry(tmp_path / "cloud.json")
    prov = reg.create_provider(
        preset="custom",
        name="Anthropic Test",
        adapter="anthropic",
        base_url="https://api.anthropic.example/v1",
        api_key="sk-ant-test-1234567890",
    )
    model = reg.create_model(
        provider_id=prov.id,
        model_id="claude-sonnet-test",
        display_name="Claude Test",
        supports_reasoning=True,
        supports_tools=True,
    )

    chunks = [
        _sse_event("message_start", {"message": {"usage": {"input_tokens": 15}}}),
        _sse_event("content_block_start", {"index": 0, "content_block": {"type": "thinking"}}),
        _sse_event(
            "content_block_delta",
            {"index": 0, "delta": {"type": "thinking_delta", "thinking": "Think "}},
        ),
        _sse_event(
            "content_block_delta",
            {"index": 0, "delta": {"type": "thinking_delta", "thinking": "hard."}},
        ),
        _sse_event("content_block_start", {"index": 1, "content_block": {"type": "text"}}),
        _sse_event(
            "content_block_delta",
            {"index": 1, "delta": {"type": "text_delta", "text": "Ready "}},
        ),
        _sse_event(
            "content_block_delta",
            {"index": 1, "delta": {"type": "text_delta", "text": "now."}},
        ),
        _sse_event(
            "content_block_start",
            {
                "index": 2,
                "content_block": {"type": "tool_use", "id": "tu_1", "name": "lookup"},
            },
        ),
        _sse_event(
            "content_block_delta",
            {"index": 2, "delta": {"type": "input_json_delta", "partial_json": '{"q":'}},
        ),
        _sse_event(
            "content_block_delta",
            {"index": 2, "delta": {"type": "input_json_delta", "partial_json": '"ok"}'}},
        ),
        _sse_event("message_delta", {"usage": {"output_tokens": 9}}),
        _sse_event("message_stop", {}),
    ]

    captured_payload: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_payload.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_SSEByteStream(chunks),
        )

    deltas: list[tuple[str, str]] = []

    async def on_delta(kind: str, text: str) -> None:
        deltas.append((kind, text))

    adapter = AnthropicMessagesAdapter(transport=httpx.MockTransport(handler))
    resp = await adapter.chat_completion(
        prov,
        model,
        [{"role": "user", "content": "hi"}],
        api_key="sk-ant-test-1234567890",
        reasoning_effort="high",
        on_delta=on_delta,
    )

    assert captured_payload["stream"] is True
    assert captured_payload["thinking"]["type"] == "enabled"
    assert deltas == [
        ("reasoning", "Think "),
        ("reasoning", "hard."),
        ("content", "Ready "),
        ("content", "now."),
    ]
    assert resp.reasoning_content == "Think hard."
    assert resp.content == "Ready now."
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].id == "tu_1"
    assert resp.tool_calls[0].name == "lookup"
    assert resp.tool_calls[0].arguments_raw == '{"q":"ok"}'
    assert resp.prompt_tokens == 15
    assert resp.completion_tokens == 9


def test_managed_run_reasoning_chunk_step_joining() -> None:
    run = ManagedRun(
        run_id="r1",
        session_id="s1",
        resource_pool="local",
    )
    run.handle_event("reasoning_chunk", {"step": 1, "text": "Hello "})
    run.handle_event("reasoning_chunk", {"step": 1, "text": "step one"})
    run.handle_event("reasoning_chunk", {"step": 2, "text": "Step two"})
    assert run.partial_reasoning == "Hello step one\n\nStep two"


@pytest.mark.anyio
async def test_orchestrator_preserves_interleaved_reasoning_and_emits_stream_events(
    tmp_path: Path,
) -> None:
    runtime = tmp_path / "runtime"
    home = tmp_path / "home"
    home.mkdir(parents=True)
    cfg = DaemonConfig(
        db_path=runtime / "daemon.db",
        token_path=runtime / "daemon.token",
        skills_dir=tmp_path / "skills",
        data_dir=tmp_path / "data",
    )
    db = Database(cfg.db_path)
    policy = PolicyEngine(repo_root=tmp_path, home_dir=home)
    hub = _FakeToolHub()

    recorded_messages_calls: list[list[dict[str, Any]]] = []
    call_count = 0

    class _StreamingScriptedLLM:
        async def chat_completion(
            self,
            profile: ModelProfile,
            messages: list[dict[str, Any]],
            *,
            tools: list[dict[str, Any]] | None = None,
            reasoning_effort: str | None = None,
            on_delta: Any = None,
        ) -> LLMResponse:
            nonlocal call_count
            call_count += 1
            recorded_messages_calls.append(json.loads(json.dumps(messages)))
            if call_count == 1:
                if on_delta is not None:
                    await on_delta("reasoning", "Need host info.")
                return LLMResponse(
                    content="",
                    reasoning_content="Need host info.",
                    tool_calls=(
                        LLMToolCall(
                            id="tc1",
                            name="fedora_sys__get_host_info",
                            arguments_raw="{}",
                        ),
                    ),
                    model="fast",
                    usage={},
                )
            if on_delta is not None:
                await on_delta("reasoning", "Got Fedora 45.")
                await on_delta("content", "You run ")
                await on_delta("content", "Fedora 45.")
            return LLMResponse(
                content="You run Fedora 45.",
                reasoning_content="Got Fedora 45.",
                tool_calls=(),
                model="fast",
                usage={},
            )

    orch = AgentOrchestrator(
        config=cfg,
        db=db,
        policy=policy,
        llm_client=_StreamingScriptedLLM(),  # type: ignore[arg-type]
        mcp_hub=hub,  # type: ignore[arg-type]
    )
    events: list[tuple[str, dict[str, Any]]] = []

    async def on_event(ev_type: str, payload: dict[str, Any]) -> None:
        events.append((ev_type, payload))

    try:
        sess = db.create_session("stream-test")
        res = await orch.run_turn(sess.id, "what OS?", on_event=on_event)
        assert res.status == "completed"
        assert res.assistant_message is not None
        assert res.assistant_message.content == "You run Fedora 45."

        # Interleaved thinking preserved on assistant tool-call turn in step 2 request
        assert len(recorded_messages_calls) == 2
        assistant_tc_msgs = [
            m
            for m in recorded_messages_calls[1]
            if m.get("role") == "assistant" and m.get("tool_calls")
        ]
        assert len(assistant_tc_msgs) == 1
        assert assistant_tc_msgs[0]["reasoning_content"] == "Need host info."

        # Live incremental events emitted before final assistant_message
        ev_types = [t for t, _ in events]
        assert "reasoning_chunk" in ev_types
        assert "reasoning_done" in ev_types
        content_idxs = [i for i, t in enumerate(ev_types) if t == "content_chunk"]
        assert len(content_idxs) == 2
        msg_idx = ev_types.index("assistant_message")
        assert max(content_idxs) < msg_idx
    finally:
        db.close()


def test_cloud_thinking_controls_and_non_reasoning_omission(tmp_path: Path) -> None:
    reg = CloudProviderRegistry(tmp_path / "cloud.json")
    or_prov = reg.create_provider(preset="openrouter", api_key="sk-or-test-1234567890")
    or_reason = reg.create_model(
        provider_id=or_prov.id,
        model_id="openai/o3-mini",
        display_name="o3-mini",
        supports_reasoning=True,
    )
    nim_prov = reg.create_provider(preset="nvidia_nim", api_key="nvapi-test-1234567890")
    nim_reason = reg.create_model(
        provider_id=nim_prov.id,
        model_id="nvidia/nemotron-3-nano",
        display_name="Nemotron",
        supports_reasoning=True,
    )
    nim_plain = reg.create_model(
        provider_id=nim_prov.id,
        model_id="meta/llama-3.1-8b",
        display_name="Llama Plain",
        supports_reasoning=False,
    )
    ant_prov = reg.create_provider(
        preset="custom",
        name="Anthropic",
        adapter="anthropic",
        base_url="https://api.anthropic.example/v1",
        api_key="sk-ant-test-1234567890",
    )
    ant_plain = reg.create_model(
        provider_id=ant_prov.id,
        model_id="claude-plain",
        display_name="Claude Plain",
        supports_reasoning=False,
    )

    assert resolve_cloud_thinking_config(or_prov, or_reason)["thinking_mode"] == "effort"
    assert resolve_cloud_thinking_config(nim_prov, nim_reason)["thinking_mode"] == "toggle"
    assert resolve_cloud_thinking_config(nim_prov, nim_plain)["thinking_mode"] == "none"

    oai = OpenAICompatibleAdapter()
    plain_payload = oai.build_payload(
        nim_plain,
        [{"role": "user", "content": "hi"}],
        provider=nim_prov,
        reasoning_effort="high",
    )
    assert "reasoning_effort" not in plain_payload
    assert "chat_template_kwargs" not in plain_payload

    effort_payload = oai.build_payload(
        or_reason,
        [{"role": "user", "content": "hi"}],
        provider=or_prov,
        reasoning_effort="high",
    )
    assert effort_payload["reasoning_effort"] == "high"

    toggle_payload = oai.build_payload(
        nim_reason,
        [{"role": "user", "content": "hi"}],
        provider=nim_prov,
        reasoning_effort="off",
    )
    assert toggle_payload["chat_template_kwargs"] == {"enable_thinking": False}

    ant = AnthropicMessagesAdapter()
    ant_plain_payload = ant.build_payload(
        ant_prov, ant_plain, [{"role": "user", "content": "hi"}], reasoning_effort="high"
    )
    assert "thinking" not in ant_plain_payload


def test_api_models_thinking_policy_retirement_session_avail_and_delete_clears_browser_run(
    tmp_path: Path,
) -> None:
    runtime = tmp_path / "runtime"
    home = tmp_path / "home"
    ws = home / "Desktop" / "proj"
    ws.mkdir(parents=True)
    policy_path = runtime / "coding_policy.json"
    runtime.mkdir(parents=True, exist_ok=True)
    policy_path.write_text(
        json.dumps(
            {
                "allowed_directories": [str(home / "Desktop")],
                "active_workspace": str(ws),
            }
        ),
        encoding="utf-8",
    )

    cfg = DaemonConfig(
        db_path=runtime / "assistant.db",
        token_path=runtime / "daemon.token",
        data_dir=runtime / "data",
    )
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        static_dir=tmp_path / "no-static",
        llm_client=LocalLLMClient(base_url="http://127.0.0.1:9"),
        mcp_hub=_FakeMCPHub(),  # type: ignore[arg-type]
        policy=PolicyEngine(repo_root=tmp_path, home_dir=home),
        enable_cloud_auto_sync=False,
        api_token="tok-17b",
    )
    headers = {"Authorization": "Bearer tok-17b"}

    with TestClient(app) as client:
        st = app.state.daemon
        # BUG-08: cloud reasoning model exposes thinking controls in GET /models
        prov = st.cloud_registry.create_provider(
            preset="nvidia_nim", api_key="nvapi-test-1234567890"
        )
        m_reason = st.cloud_registry.create_model(
            provider_id=prov.id,
            model_id="nvidia/nemotron-test-reason",
            display_name="Nemotron Reason",
            supports_reasoning=True,
            allow_in_chat=True,
        )
        models = client.get("/models", headers=headers).json()
        cloud_entry = next(m for m in models if m["name"] == m_reason.id)
        assert cloud_entry["thinking_mode"] == "toggle"
        assert cloud_entry["thinking_options"] == ["off", "on"]
        # BUG-14: unprobed model reports "unverified"
        assert cloud_entry["health_status"] == "unverified"

        # BUG-09 (finalized in 17D): GET omits active_workspace; PATCH rejects retired key with 422
        get_pol = client.get("/coding/policy", headers=headers)
        assert get_pol.status_code == 200
        assert "active_workspace" not in get_pol.json()

        patch_legacy = client.patch(
            "/coding/policy",
            headers=headers,
            json={"active_workspace": str(ws), "default_coding_mode": "ask"},
        )
        assert patch_legacy.status_code == 422

        patch_pol = client.patch(
            "/coding/policy",
            headers=headers,
            json={"default_coding_mode": "ask"},
        )
        assert patch_pol.status_code == 200
        assert "active_workspace" not in patch_pol.json()
        on_disk = json.loads(policy_path.read_text("utf-8"))
        assert "active_workspace" not in on_disk

        # BUG-09: generate-commit-message does not fall back to global active_workspace
        gen = client.post(
            "/coding/generate-commit-message",
            headers=headers,
            json={},
        )
        assert gen.status_code == 400

        # BUG-12: last_model_id=None with healthy model_profile -> last_model_available=True
        created = client.post(
            "/sessions",
            headers=headers,
            json={"title": "HealthCheck", "model_profile": "fast"},
        )
        assert created.status_code == 201
        sid = created.json()["id"]
        assert created.json()["last_model_available"] is True

        listed = client.get("/sessions", headers=headers).json()
        item = next(s for s in listed if s["id"] == sid)
        assert item["last_model_available"] is True

        # BUG-19: DELETE /sessions/{id} clears matching browser_service.active_run
        bsvc: BrowserService = st.browser_service
        bsvc._runs["run-17b"] = BrowserSubagentRunState(
            run_id="run-17b",
            session_id=sid,
            task="inspect",
            profile=ModelProfile(model="fast"),
            reasoning_effort=None,
            step_limit=5,
            max_identical_failures=3,
            snapshot_window=4,
            status="paused_approval",
        )
        bsvc._active_run_id = "run-17b"
        bsvc.allow_domain_for_session(sid, "example.com")

        deleted = client.delete(f"/sessions/{sid}", headers=headers)
        assert deleted.status_code == 200
        assert bsvc.get_run("run-17b") is None
        assert bsvc._active_run_id is None
        assert bsvc.get_session_allowed_domains(sid) == set()


def test_telegram_store_reloads_on_mtime_change(tmp_path: Path) -> None:
    cfg_path = tmp_path / "telegram.json"
    cfg_path.write_text(
        json.dumps({"enabled": False, "allowed_user_ids": [123]}),
        encoding="utf-8",
    )
    store = TelegramConfigStore(cfg_path)
    assert store.get().enabled is False

    # Mutate file externally with strictly newer mtime_ns
    prev_mtime = cfg_path.stat().st_mtime_ns
    cfg_path.write_text(
        json.dumps({"enabled": True, "allowed_user_ids": [123, 456], "bot_token": "999:abcDEF"}),
        encoding="utf-8",
    )
    new_mtime = prev_mtime + 10_000_000
    os.utime(cfg_path, ns=(new_mtime, new_mtime))

    reloaded = store.get()
    assert reloaded.enabled is True
    assert reloaded.allowed_user_ids == [123, 456]
    assert reloaded.has_token is True


@pytest.mark.anyio
async def test_telegram_workspace_is_session_scoped(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    home = tmp_path / "home"
    ws = home / "Desktop" / "tg-proj"
    ws.mkdir(parents=True)

    cfg = DaemonConfig(
        db_path=runtime / "assistant.db",
        token_path=runtime / "daemon.token",
        data_dir=runtime / "data",
    )
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        static_dir=tmp_path / "no-static",
        llm_client=LocalLLMClient(base_url="http://127.0.0.1:9"),
        mcp_hub=_FakeMCPHub(),  # type: ignore[arg-type]
        policy=PolicyEngine(repo_root=tmp_path, home_dir=home),
        enable_cloud_auto_sync=False,
        api_token="tok-tg-17b",
    )
    async with app.router.lifespan_context(app):
        st = app.state.daemon
        service = TelegramBotService(
            store=st.telegram_store,
            get_state=lambda: st,
            event_bus=st.event_bus,
        )
        tg_store: TelegramConfigStore = st.telegram_store
        tg_store.update(allowed_user_ids=[42], bot_token="123:tok")
        sess = st.db.create_session("TG")
        tg_store.set_active_session_id(42, sess.id)

        sent: list[str] = []

        class _Bot:
            async def send_message(self, *, chat_id: int, text: str, **_: Any) -> Any:
                sent.append(text)
                return type("Msg", (), {"message_id": len(sent)})()

        service._bot = _Bot()  # type: ignore[assignment]

        class _User:
            id = 42

        class _Chat:
            id = 42

        class _Msg:
            async def reply_text(self, text: str, **_: Any) -> None:
                sent.append(text)

        class _Update:
            effective_user = _User()
            effective_chat = _Chat()
            effective_message = _Msg()

        class _Ctx:
            def __init__(self, args: list[str]) -> None:
                self.args = args

        await service.handle_workspace(_Update(), _Ctx([str(ws)]))  # type: ignore[arg-type]
        assert st.db.get_session(sess.id).workspace_path == str(ws.resolve())
        assert not hasattr(st.coding_policy_store.get(), "active_workspace")

        await service.handle_workspace(_Update(), _Ctx(["clear"]))  # type: ignore[arg-type]
        assert st.db.get_session(sess.id).workspace_path is None


@pytest.mark.anyio
async def test_cloud_router_unverified_default_consult_and_deprecated_error(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "router.db")
    reg = CloudProviderRegistry(tmp_path / "cloud.json")
    prov = reg.create_provider(
        preset="nvidia_nim", api_key="nvapi-test-1234567890", rpm_limit_enabled=False
    )
    m_ok = reg.create_model(
        provider_id=prov.id,
        model_id="ok-model",
        display_name="OK",
        allow_in_chat=True,
        allow_in_consult=True,
    )
    m_gone = reg.create_model(
        provider_id=prov.id,
        model_id="gone-model",
        display_name="Gone",
        allow_in_chat=True,
        allow_in_consult=True,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if body["model"] == "gone-model":
            return httpx.Response(404, json={"error": "model not found"})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "alive"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
            },
        )

    router = CloudRouter(
        registry=reg,
        db=db,
        transport=httpx.MockTransport(handler),
        enable_background_probes=False,
    )
    try:
        # Unprobed models start "unverified", not "healthy"
        assert router.get_model_health(m_ok.id).status == "unverified"
        assert router.get_model_health(m_gone.id).status == "unverified"

        # Consult still picks "unverified" models and promotes on live success
        res = await router.consult(task="ping")
        assert res["model_slug"] == m_ok.id
        assert router.get_model_health(m_ok.id).status == "healthy"

        # Direct call to 404 model marks deprecated; subsequent call gives explicit deprecated error
        with pytest.raises(RuntimeError):
            await router.chat_completion(m_gone.id, [{"role": "user", "content": "hi"}])
        assert router.get_model_health(m_gone.id).status == "deprecated"

        with pytest.raises(RuntimeError, match="deprecated \\(upstream 404\\)"):
            await router.chat_completion(m_gone.id, [{"role": "user", "content": "hi again"}])
    finally:
        await router.aclose()
        db.close()
