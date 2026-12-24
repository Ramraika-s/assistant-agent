"""Hermetic tests for Task 21A: local tool-JSON crash recovery & lane-based concurrency."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from assistant_agent.agent.orchestrator import AgentOrchestrator
from assistant_agent.agent.runs import RunManager
from assistant_agent.api import create_app
from assistant_agent.cloud import CloudProviderRegistry, CloudRouter
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import (
    LLMResponse,
    LLMToolCall,
    LocalLLMClient,
    LocalToolCallJsonParseError,
    sanitize_messages_tool_calls,
    sanitize_tool_arguments_json,
)
from assistant_agent.mcp import canonical_to_wire_name
from assistant_agent.policy import PolicyEngine
from assistant_agent.storage import Database

TEST_API_TOKEN = "test-phase21a-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}


class _StubMCPHub:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {"coding": 1}

    def list_openai_tools(
        self,
        allowed_canonical_names: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        schema = {
            "type": "function",
            "function": {
                "name": canonical_to_wire_name("coding.code_write"),
                "description": "Write file",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["path", "content"],
                },
            },
        }
        if (
            allowed_canonical_names is not None
            and "coding.code_write" not in allowed_canonical_names
        ):
            return []
        return [schema]

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        return json.dumps({"ok": True, "tool": canonical_name})


def _make_config(tmp_path: Path, name: str) -> DaemonConfig:
    cfg = DaemonConfig(
        db_path=tmp_path / f"{name}.db",
        token_path=tmp_path / f"{name}.token",
        google_credentials_dir=tmp_path / "creds",
        github_credentials_dir=tmp_path / "creds",
    )
    cfg.model_profiles["cloud_test_a"] = ModelProfile(
        model="cloud:test:model-a",
        display_name="Cloud Test A",
        short_label="Cloud A",
        resource_pool="cloud:test",
        supports_tools=True,
    )
    return cfg


def test_sanitize_tool_arguments_json_and_local_max_tokens_floor() -> None:
    malformed = '{"path":"app.js","content":"const x = \\"unterminated'
    wrapped = sanitize_tool_arguments_json(malformed)
    parsed = json.loads(wrapped)
    assert parsed["_malformed_json"] is True
    assert "parse_error" in parsed
    assert parsed["raw_preview"].startswith('{"path":"app.js"')

    valid = '{"path":"app.js","content":"ok"}'
    assert sanitize_tool_arguments_json(valid) == valid

    non_obj = sanitize_tool_arguments_json('["a","b"]')
    assert json.loads(non_obj)["_malformed_json"] is True

    msgs = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_bad",
                    "type": "function",
                    "function": {"name": "coding__code_write", "arguments": malformed},
                }
            ],
        }
    ]
    clean_msgs = sanitize_messages_tool_calls(msgs)
    replayed_args = clean_msgs[0]["tool_calls"][0]["function"]["arguments"]
    assert json.loads(replayed_args)["_malformed_json"] is True

    # Local tool turns bump low/off 2048 default up to 4096 while respecting context window
    fast_prof = DaemonConfig().get_profile("fast")
    tool_schema = [
        {
            "type": "function",
            "function": {
                "name": "coding__code_write",
                "description": "Write file",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    payload_with_tools = LocalLLMClient.build_payload(
        fast_prof,
        msgs,
        tools=tool_schema,
        reasoning_effort="off",
    )
    assert payload_with_tools["max_tokens"] == 4096
    # Message history inside payload is sanitized too
    assert (
        json.loads(payload_with_tools["messages"][0]["tool_calls"][0]["function"]["arguments"])[
            "_malformed_json"
        ]
        is True
    )
    # Non-tool turns keep existing 2048 default
    payload_no_tools = LocalLLMClient.build_payload(
        fast_prof,
        [{"role": "user", "content": "Hi"}],
        tools=None,
        reasoning_effort="off",
    )
    assert payload_no_tools["max_tokens"] == 2048


@pytest.mark.anyio
async def test_local_http_500_json_parse_error_classified_without_blind_retry() -> None:
    attempts = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(
            500,
            text=(
                "Failed to parse tool call arguments as JSON: "
                "[json.exception.parse_error.101] parse error at line 1, column 42: "
                "syntax error while parsing value - unexpected end of input"
            ),
        )

    client = LocalLLMClient(
        "http://127.0.0.1:8080/v1",
        transport=httpx.MockTransport(_handler),
    )
    try:
        with pytest.raises(LocalToolCallJsonParseError) as exc_info:
            await client.chat_completion(
                DaemonConfig().get_profile("primary"),
                [{"role": "user", "content": "write big file"}],
            )
        assert attempts == 1
        assert exc_info.value.status_code == 500
    finally:
        await client.aclose()


@pytest.mark.anyio
async def test_orchestrator_sanitizes_malformed_tool_json_before_persist_and_replay(
    tmp_path: Path,
) -> None:
    seen_messages: list[list[dict[str, Any]]] = []

    class _MalformedThenOkLLM:
        def __init__(self) -> None:
            self.step = 0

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
            seen_messages.append(messages)
            self.step += 1
            if self.step == 1:
                return LLMResponse(
                    content="",
                    reasoning_content=None,
                    tool_calls=(
                        LLMToolCall(
                            id="call_trunc",
                            name="coding__code_write",
                            arguments_raw='{"path":"big.py","content":"unterminated',
                        ),
                    ),
                    model=profile.model,
                    usage={"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
                )
            return LLMResponse(
                content="Recovered cleanly after malformed tool JSON.",
                reasoning_content=None,
                tool_calls=(),
                model=profile.model,
                usage={"prompt_tokens": 12, "completion_tokens": 6, "total_tokens": 18},
            )

    cfg = _make_config(tmp_path, "sanitize_orch")
    db = Database(cfg.db_path)
    policy = PolicyEngine(home_dir=tmp_path, repo_root=tmp_path)
    orch = AgentOrchestrator(
        config=cfg,
        db=db,
        policy=policy,
        llm_client=_MalformedThenOkLLM(),  # type: ignore[arg-type]
        mcp_hub=_StubMCPHub(),  # type: ignore[arg-type]
        enable_auto_summarize=False,
    )
    sess = db.create_session("Malformed JSON test", model_profile="primary")
    turn = await orch.run_turn(sess.id, "Write big.py", model_profile="primary")
    assert turn.status == "completed"
    assert turn.assistant_message is not None
    assert "Recovered cleanly" in turn.assistant_message.content

    # Persisted SQLite assistant.tool_calls_json MUST contain valid parseable JSON arguments
    msgs = db.get_messages(sess.id)
    asst_with_tc = next(m for m in msgs if m.role == "assistant" and m.tool_calls_json)
    stored_tcs = json.loads(asst_with_tc.tool_calls_json or "[]")
    stored_args = json.loads(stored_tcs[0]["function"]["arguments"])
    assert stored_args["_malformed_json"] is True

    # Replayed assistant message sent back to LLM on step 2 MUST also be valid JSON
    assert len(seen_messages) >= 2
    replayed_tc_msg = next(
        m for m in seen_messages[1] if m.get("role") == "assistant" and m.get("tool_calls")
    )
    replayed_args = json.loads(replayed_tc_msg["tool_calls"][0]["function"]["arguments"])
    assert replayed_args["_malformed_json"] is True

    # Model received crisp tool rejection result
    tool_msg = next(m for m in seen_messages[1] if m.get("role") == "tool")
    assert json.loads(tool_msg["content"])["ok"] is False
    db.close()


@pytest.mark.anyio
async def test_orchestrator_http_500_parse_error_retries_and_recovers_then_gracefully_stops(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path, "parse_retry")
    db = Database(cfg.db_path)
    policy = PolicyEngine(home_dir=tmp_path, repo_root=tmp_path)

    # Case A: Fails once with HTTP 500 JSON parse error, recovers on retry 1
    class _FailOnceLLM:
        def __init__(self) -> None:
            self.calls = 0
            self.last_messages: list[dict[str, Any]] = []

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
            self.calls += 1
            self.last_messages = messages
            if self.calls == 1:
                raise LocalToolCallJsonParseError(
                    "Failed to parse tool call arguments as JSON: [json.exception.parse_error.101]",
                    raw_error="json.exception.parse_error.101",
                )
            return LLMResponse(
                content="Succeeded with smaller chunked edits.",
                reasoning_content=None,
                tool_calls=(),
                model=profile.model,
                usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            )

    llm_once = _FailOnceLLM()
    orch_once = AgentOrchestrator(
        config=cfg,
        db=db,
        policy=policy,
        llm_client=llm_once,  # type: ignore[arg-type]
        mcp_hub=_StubMCPHub(),  # type: ignore[arg-type]
        enable_auto_summarize=False,
    )
    sess_a = db.create_session("Recover once", model_profile="primary")
    res_a = await orch_once.run_turn(sess_a.id, "Build module", model_profile="primary")
    assert res_a.status == "completed"
    assert llm_once.calls == 2
    assert res_a.assistant_message is not None
    assert "Succeeded with smaller chunked edits." in res_a.assistant_message.content
    assert "coding__code_write" in str(llm_once.last_messages[-1]["content"])

    # Case B: Fails 3 times (initial + 2 retries) -> graceful user-facing message, no raw stack
    class _AlwaysParseErrorLLM:
        def __init__(self) -> None:
            self.calls = 0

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
            self.calls += 1
            raise LocalToolCallJsonParseError(
                "Failed to parse tool call arguments as JSON: [json.exception.parse_error.101]",
                raw_error="json.exception.parse_error.101",
            )

    llm_fail = _AlwaysParseErrorLLM()
    orch_fail = AgentOrchestrator(
        config=cfg,
        db=db,
        policy=policy,
        llm_client=llm_fail,  # type: ignore[arg-type]
        mcp_hub=_StubMCPHub(),  # type: ignore[arg-type]
        enable_auto_summarize=False,
    )
    sess_b = db.create_session("Exhaust retries", model_profile="primary")
    res_b = await orch_fail.run_turn(sess_b.id, "Huge monolith", model_profile="primary")
    assert res_b.status == "completed"
    assert llm_fail.calls == 3  # initial + 2 auto retries
    assert res_b.assistant_message is not None
    msg_text = res_b.assistant_message.content
    assert "2 automatic retries" in msg_text
    assert "json.exception.parse_error.101" not in msg_text
    db.close()


@pytest.mark.anyio
async def test_concurrent_cloud_runs_and_exclusive_local_lane_with_zero_orphan_messages(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path, "lanes")

    class _LaneBlockingLLM:
        def __init__(self) -> None:
            self.local_started = asyncio.Event()
            self.local_release = asyncio.Event()
            self.cloud_started: dict[str, asyncio.Event] = {}
            self.cloud_release = asyncio.Event()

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
            if profile.resource_pool == "local_gpu":
                self.local_started.set()
                await self.local_release.wait()
                return LLMResponse(
                    content="Local finished cleanly.",
                    reasoning_content=None,
                    tool_calls=(),
                    model=profile.model,
                    usage={"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
                )
            prompt = str(messages[-1].get("content") or "")
            ev = self.cloud_started.setdefault(prompt, asyncio.Event())
            ev.set()
            await self.cloud_release.wait()
            return LLMResponse(
                content=f"Cloud reply: {prompt}",
                reasoning_content=None,
                tool_calls=(),
                model=profile.model,
                usage={"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
            )

    llm = _LaneBlockingLLM()
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=_StubMCPHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )
    ws_dir = str(tmp_path / "shared_ws")
    Path(ws_dir).mkdir()

    async with app.router.lifespan_context(app):
        # Also route cloud_test_a through llm directly by bypassing cloud_router for cloud:* stub
        app.state.daemon.orchestrator._call_chat_completion = (  # type: ignore[method-assign]
            lambda profile, messages, **kwargs: llm.chat_completion(
                profile,
                messages,
                tools=kwargs.get("tools"),
                reasoning_effort=kwargs.get("reasoning_effort"),
            )
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1:8787",
            headers=AUTH_HEADERS,
        ) as client:
            await client.put("/profile", json={"auto_episodic_summary": False})
            s_local_a = (
                await client.post(
                    "/sessions",
                    json={"title": "Local A", "model_profile": "primary", "workspace_path": ws_dir},
                )
            ).json()["id"]
            s_local_b = (
                await client.post(
                    "/sessions",
                    json={"title": "Local B", "model_profile": "primary", "workspace_path": ws_dir},
                )
            ).json()["id"]
            s_cloud_1 = (
                await client.post(
                    "/sessions",
                    json={
                        "title": "Cloud 1",
                        "model_profile": "cloud_test_a",
                        "workspace_path": ws_dir,
                    },
                )
            ).json()["id"]
            s_cloud_2 = (
                await client.post(
                    "/sessions",
                    json={
                        "title": "Cloud 2",
                        "model_profile": "cloud_test_a",
                        "workspace_path": ws_dir,
                    },
                )
            ).json()["id"]

            # 1. Start local run in A
            r_a = await client.post(
                f"/sessions/{s_local_a}/chat?wait=false",
                json={"content": "Local work A"},
            )
            assert r_a.status_code == 200
            await asyncio.wait_for(llm.local_started.wait(), timeout=2.0)

            # 2. Local run in B MUST return HTTP 409 local_lane_busy with zero dangling user msg
            r_b = await client.post(
                f"/sessions/{s_local_b}/chat?wait=false",
                json={"content": "Should not persist"},
            )
            assert r_b.status_code == 409
            detail = r_b.json()["detail"]
            assert detail["code"] == "local_lane_busy"
            assert detail["active_session_id"] == s_local_a
            assert detail["active_session_title"] == "Local A"
            assert detail["lane"] == "local"
            msgs_b = (await client.get(f"/sessions/{s_local_b}/messages")).json()
            assert msgs_b == []

            # 3. Start TWO cloud runs simultaneously alongside local A -> all 3 run in parallel!
            llm.cloud_started["Cloud job 1"] = asyncio.Event()
            llm.cloud_started["Cloud job 2"] = asyncio.Event()
            rc1 = await client.post(
                f"/sessions/{s_cloud_1}/chat?wait=false",
                json={"content": "Cloud job 1"},
            )
            rc2 = await client.post(
                f"/sessions/{s_cloud_2}/chat?wait=false",
                json={"content": "Cloud job 2"},
            )
            assert rc1.status_code == 200
            assert rc2.status_code == 200
            await asyncio.wait_for(llm.cloud_started["Cloud job 1"].wait(), timeout=2.0)
            await asyncio.wait_for(llm.cloud_started["Cloud job 2"].wait(), timeout=2.0)

            active = (await client.get("/runs/active")).json()
            assert len(active) == 3
            by_sid = {item["session_id"]: item for item in active}
            assert by_sid[s_local_a]["lane"] == "local"
            assert by_sid[s_local_a]["session_title"] == "Local A"
            assert by_sid[s_local_a]["workspace_path"] == ws_dir
            assert by_sid[s_cloud_1]["lane"] == "cloud"
            assert by_sid[s_cloud_2]["lane"] == "cloud"

            # 4. Release all runs and verify all 3 complete cleanly
            llm.cloud_release.set()
            llm.local_release.set()
            for _ in range(60):
                if not (await client.get("/runs/active")).json():
                    break
                await asyncio.sleep(0.02)
            assert (await client.get("/runs/active")).json() == []
            assert (await client.get(f"/sessions/{s_local_a}/messages")).json()[-1][
                "content"
            ] == "Local finished cleanly."
            assert (await client.get(f"/sessions/{s_cloud_1}/messages")).json()[-1][
                "content"
            ] == "Cloud reply: Cloud job 1"
            assert (await client.get(f"/sessions/{s_cloud_2}/messages")).json()[-1][
                "content"
            ] == "Cloud reply: Cloud job 2"


@pytest.mark.anyio
async def test_run_manager_wait_if_busy_queues_local_lease_and_broadcasts_events(
    tmp_path: Path,
) -> None:
    from assistant_agent.api.event_bus import EventBus

    db = Database(tmp_path / "wait_busy.db")
    bus = EventBus()
    sub = bus.subscribe(global_events=True)
    rm = RunManager(db, event_bus=bus)

    s1 = db.create_session("First", model_profile="primary")
    s2 = db.create_session("Second", model_profile="primary")
    first_started = asyncio.Event()
    first_release = asyncio.Event()
    second_started = asyncio.Event()

    async def _run_first(_on_event: Any) -> str:
        first_started.set()
        await first_release.wait()
        return "done1"

    async def _run_second(_on_event: Any) -> str:
        second_started.set()
        return "done2"

    r1 = rm.start_run(session_id=s1.id, resource_pool="local_gpu", runner=_run_first)
    await asyncio.wait_for(first_started.wait(), timeout=2.0)

    # Queue second run via wait_if_busy=True
    lease_task = asyncio.create_task(
        rm.start_run_with_lease(
            session_id=s2.id,
            resource_pool="local_gpu",
            runner=_run_second,
            wait_if_busy=True,
            timeout=2.0,
        )
    )
    await asyncio.sleep(0.05)
    assert not second_started.is_set()

    first_release.set()
    r2 = await asyncio.wait_for(lease_task, timeout=2.0)
    await asyncio.wait_for(second_started.wait(), timeout=2.0)
    await rm.await_run(r1)
    await rm.await_run(r2)

    events: list[dict[str, Any]] = []
    while not sub.queue.empty():
        events.append(sub.queue.get_nowait().to_wire_dict())
    started = [e for e in events if e["type"] == "run_started"]
    finished = [e for e in events if e["type"] == "run_finished"]
    assert {e["session_id"] for e in started} == {s1.id, s2.id}
    assert {e["session_id"] for e in finished} == {s1.id, s2.id}
    assert all(e["lane"] == "local" for e in started + finished)
    assert any(e["session_title"] == "First" for e in started)
    sub.close()
    db.close()


@pytest.mark.anyio
async def test_cloud_orchestrator_enforces_cloud_only_subagents(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path, "cloud_sub")
    db = Database(cfg.db_path)
    policy = PolicyEngine(home_dir=tmp_path, repo_root=tmp_path)

    local_calls = 0

    class _NoLocalLLM:
        async def health_check(self) -> bool:
            return True

        async def chat_completion(self, *args: Any, **kwargs: Any) -> LLMResponse:
            nonlocal local_calls
            local_calls += 1
            raise AssertionError("Local LLM must NEVER be called for cloud orchestrator subagents!")

    cloud_reg = CloudProviderRegistry(tmp_path / "cloud_providers.json")
    cloud_reg.create_provider(
        preset="custom",
        provider_id="testprov",
        name="Test Provider",
        adapter="openai_compatible",
        base_url="https://api.example.invalid/v1",
        api_key="fake-test-key-0001",
        enabled=True,
    )
    model_rec = cloud_reg.create_model(
        provider_id="testprov",
        model_id="worker-model",
        display_name="Worker Cloud Model",
        pool="free",
        enabled=True,
        supports_tools=True,
        allow_in_chat=True,
        allow_in_consult=True,
    )

    cloud_calls: list[str] = []

    class _FakeCloudRouter(CloudRouter):
        async def _invoke_model_with_key(self, **kwargs: Any) -> tuple[LLMResponse, int, int]:
            m = kwargs["model"]
            cloud_calls.append(m.id)
            return (
                LLMResponse(
                    content="Cloud worker done",
                    reasoning_content=None,
                    tool_calls=(),
                    model=m.id,
                    usage={"prompt_tokens": 5, "completion_tokens": 4, "total_tokens": 9},
                ),
                0,
                0,
            )

    router = _FakeCloudRouter(registry=cloud_reg, db=db)
    orch = AgentOrchestrator(
        config=cfg,
        db=db,
        policy=policy,
        llm_client=_NoLocalLLM(),  # type: ignore[arg-type]
        mcp_hub=_StubMCPHub(),  # type: ignore[arg-type]
        cloud_router=router,
        enable_auto_summarize=False,
    )
    # Even when user configures local custom subagent pool and prefer_cloud=False:
    orch.orchestrator_policy_store.update(
        custom_subagent_models_enabled=True,
        subagent_model_pool=["primary"],
    )
    sess = db.create_session("Cloud Orch", model_profile=model_rec.id)
    outcome = await orch.subagent_executor.run_batch(
        session_id=sess.id,
        coordinator_tool_call_id="tc_parent",
        coordinator_model_profile=model_rec.id,
        parent_turn_user_message_id=None,
        raw_tasks=[
            {
                "role": "Worker A",
                "goal": "Summarize task A",
                "prefer_cloud": False,
            }
        ],
        on_event=None,
    )
    assert outcome.status == "completed"
    assert local_calls == 0
    assert cloud_calls == [model_rec.id]
    assert outcome.runs[0].model_profile == model_rec.id
    db.close()


def test_ws_events_broadcasts_run_started_and_run_finished(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path, "ws_events_runs")

    class _QuickLLM:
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
            return LLMResponse(
                content="WS run complete",
                reasoning_content=None,
                tool_calls=(),
                model=profile.model,
                usage={"prompt_tokens": 3, "completion_tokens": 3, "total_tokens": 6},
            )

    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_QuickLLM(),  # type: ignore[arg-type]
        mcp_hub=_StubMCPHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )
    with TestClient(app) as client:
        client.put("/profile", headers=AUTH_HEADERS, json={"auto_episodic_summary": False})
        sess = client.post(
            "/sessions",
            headers=AUTH_HEADERS,
            json={"title": "WS Event Chat", "workspace_path": str(tmp_path)},
        ).json()
        with client.websocket_connect(f"/ws/events?token={TEST_API_TOKEN}") as ws:
            resp = client.post(
                f"/sessions/{sess['id']}/chat",
                headers=AUTH_HEADERS,
                json={"content": "Ping"},
            )
            assert resp.status_code == 200
            seen: list[dict[str, Any]] = []
            for _ in range(10):
                ev = ws.receive_json()
                seen.append(ev)
                if ev.get("type") == "run_finished":
                    break
            types = [e.get("type") for e in seen]
            assert "run_started" in types
            assert "run_finished" in types
            rs = next(e for e in seen if e.get("type") == "run_started")
            rf = next(e for e in seen if e.get("type") == "run_finished")
            assert rs["session_id"] == sess["id"]
            assert rs["session_title"] == "WS Event Chat"
            assert rs["lane"] == "local"
            assert rs["workspace_path"] == str(tmp_path)
            assert rf["session_id"] == sess["id"]
            assert rf["lane"] == "local"
            assert rf["status"] == "completed"
