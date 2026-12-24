"""Hermetic tests for modular prompts, user profile, reasoning_effort, traces, and /system/tools."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from assistant_agent.agent.prompts import DEFAULT_PROMPT_SECTIONS, compose_system_prompt
from assistant_agent.api import create_app
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm.client import (
    LLMResponse,
    LLMToolCall,
    LocalLLMClient,
    extract_reasoning_and_content,
)
from assistant_agent.mcp import canonical_to_wire_name
from assistant_agent.policy import PolicyEngine
from assistant_agent.storage import Database

TEST_API_TOKEN = "prompt-reasoning-test-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}


class RecordingLLM:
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
                "profile_model": profile.model,
                "messages": messages,
                "tools": tools,
                "reasoning_effort": reasoning_effort,
            }
        )
        if not self._responses:
            raise AssertionError("RecordingLLM has no remaining responses")
        return self._responses.pop(0)

    async def vision_completion(
        self,
        *,
        prompt: str,
        image_data_uri: str,
        profile: ModelProfile | None = None,
        max_tokens: int = 512,
    ) -> dict[str, Any]:
        return {"content": "ok", "model": "vision", "usage": {}}


class CatalogStubHub:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {"fedora_sys": 2, "browser": 2}

    def list_openai_tools(
        self,
        allowed_canonical_names: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        all_tools = [
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("fedora_sys.get_current_time"),
                    "description": "Return current local time.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("fedora_sys.dnf_install_upgrade"),
                    "description": "Install or upgrade Fedora packages.",
                    "parameters": {
                        "type": "object",
                        "properties": {"action": {"type": "string"}},
                        "required": ["action"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("browser.act"),
                    "description": "Perform an interactive browser action.",
                    "parameters": {
                        "type": "object",
                        "properties": {"action": {"type": "string"}},
                        "required": ["action"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("browser.browser_evaluate"),
                    "description": "Evaluate arbitrary JS.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        ]
        if allowed_canonical_names is None:
            return all_tools
        return [
            t
            for t in all_tools
            if t["function"]["name"].replace("__", ".", 1) in allowed_canonical_names
        ]

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        if canonical_name == "fedora_sys.get_current_time":
            return json.dumps(
                {
                    "ok": True,
                    "date": "2026-12-16",
                    "weekday": "Wednesday",
                    "time": "14:42:58",
                }
            )
        return json.dumps({"ok": True})


def test_compose_system_prompt_is_static_and_skips_empty_sections() -> None:
    p1 = compose_system_prompt(DEFAULT_PROMPT_SECTIONS, user_display_name="")
    p2 = compose_system_prompt(DEFAULT_PROMPT_SECTIONS, user_display_name="   ")
    assert p1 == p2
    assert "tools__activate" in p1
    assert "<<<UNTRUSTED_EXTERNAL_CONTENT ...>>>" in p1
    assert "preferred name" not in p1

    custom = dict(DEFAULT_PROMPT_SECTIONS)
    custom["custom_instructions"] = "Always reply in bullet points."
    p3 = compose_system_prompt(custom, user_display_name="Shivam")
    assert "Always reply in bullet points." in p3
    assert "The user's preferred name is Shivam." in p3


def test_extract_reasoning_and_content_handles_structured_and_think_tags() -> None:
    c1, r1 = extract_reasoning_and_content(
        {"content": "Final answer.", "reasoning_content": "Step-by-step thought."}
    )
    assert c1 == "Final answer."
    assert r1 == "Step-by-step thought."

    c2, r2 = extract_reasoning_and_content(
        {"content": "Answer.", "reasoning": "Alt reasoning field."}
    )
    assert c2 == "Answer."
    assert r2 == "Alt reasoning field."

    c3, r3 = extract_reasoning_and_content(
        {"content": "<think>Hidden chain\nof thought</think>\nVisible reply."}
    )
    assert c3 == "Visible reply."
    assert r3 == "Hidden chain\nof thought"


def test_build_payload_passes_reasoning_effort_and_preserves_vision_kwargs() -> None:
    cfg = DaemonConfig()
    primary = cfg.get_profile("primary")
    payload_low = LocalLLMClient.build_payload(
        primary,
        [{"role": "user", "content": "Hi"}],
        reasoning_effort="low",
    )
    assert payload_low["reasoning_effort"] == "low"
    assert payload_low["chat_template_kwargs"] == {"reasoning_effort": "low"}
    assert payload_low["max_tokens"] == 2048

    payload_med = LocalLLMClient.build_payload(
        primary,
        [{"role": "user", "content": "Hi"}],
        reasoning_effort="medium",
    )
    assert payload_med["max_tokens"] == 4096

    payload_high = LocalLLMClient.build_payload(
        primary,
        [{"role": "user", "content": "Hi"}],
        reasoning_effort="high",
    )
    assert payload_high["reasoning_effort"] == "high"
    assert payload_high["chat_template_kwargs"] == {"reasoning_effort": "high"}
    assert payload_high["max_tokens"] == 8192

    # Explicit caller max_tokens override is respected
    payload_override = LocalLLMClient.build_payload(
        primary,
        [{"role": "user", "content": "Hi"}],
        reasoning_effort="high",
        max_tokens=512,
    )
    assert payload_override["max_tokens"] == 512

    # Qwen 3.5 (4B) and (9B) toggle mode: off -> non-thinking sampling, on -> thinking sampling
    for prof_key in ("fast", "vision"):
        prof = cfg.get_profile(prof_key)
        payload_off = LocalLLMClient.build_payload(
            prof,
            [{"role": "user", "content": "Hi"}],
            reasoning_effort="off",
        )
        assert "reasoning_effort" not in payload_off
        assert payload_off["chat_template_kwargs"] == {"enable_thinking": False}
        assert payload_off["temperature"] == 0.7
        assert payload_off["top_p"] == 0.8
        assert payload_off["top_k"] == 20
        assert payload_off["min_p"] == 0.0
        assert payload_off["presence_penalty"] == 1.5
        assert payload_off["repeat_penalty"] == 1.0
        assert payload_off["max_tokens"] == 2048

        payload_on = LocalLLMClient.build_payload(
            prof,
            [{"role": "user", "content": "Hi"}],
            reasoning_effort="on",
        )
        assert "reasoning_effort" not in payload_on
        assert payload_on["chat_template_kwargs"] == {"enable_thinking": True}
        assert payload_on["temperature"] == 0.6
        assert payload_on["top_p"] == 0.95
        assert payload_on["top_k"] == 20
        assert payload_on["min_p"] == 0.0
        assert payload_on["presence_penalty"] == 0.0
        assert payload_on["repeat_penalty"] == 1.0
        assert payload_on["max_tokens"] == 8192

        # Cross-mode effort value falls back cleanly to default_thinking ("off")
        payload_cross = LocalLLMClient.build_payload(
            prof,
            [{"role": "user", "content": "Hi"}],
            reasoning_effort="high",
        )
        assert "reasoning_effort" not in payload_cross
        assert payload_cross["chat_template_kwargs"] == {"enable_thinking": False}

    # Legacy primary_deep alias maps to primary + high
    resolved_prof, resolved_eff = cfg.resolve_profile_and_effort("primary_deep")
    assert resolved_prof.model == "primary"
    assert resolved_eff == "high"


@pytest.mark.anyio
async def test_local_llm_client_extracts_think_tags_over_http() -> None:
    captured: dict[str, Any] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "model": "primary",
                "choices": [
                    {"message": {"content": "<think>Checking time first.</think>It is 2026-12-16."}}
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
            },
        )

    client = LocalLLMClient(
        "http://127.0.0.1:8080/v1",
        transport=httpx.MockTransport(_handler),
    )
    try:
        resp = await client.chat_completion(
            DaemonConfig().get_profile("primary"),
            [{"role": "user", "content": "What date is it?"}],
            reasoning_effort="medium",
        )
    finally:
        await client.aclose()

    assert captured["body"]["chat_template_kwargs"] == {"reasoning_effort": "medium"}
    assert resp.content == "It is 2026-12-16."
    assert resp.reasoning_content == "Checking time first."
    assert resp.prompt_tokens == 12
    assert resp.completion_tokens == 8
    assert resp.total_tokens == 20
    assert resp.usage["total_tokens"] == 20


def test_sqlite_migration_adds_tool_trace_json_without_data_loss(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            model_profile TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE messages (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            reasoning_content TEXT,
            tool_calls_json TEXT,
            created_at TEXT NOT NULL
        );
        INSERT INTO sessions (id, title, model_profile, created_at, updated_at)
        VALUES ('s1', 'Legacy Session', 'primary', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
        INSERT INTO messages (
            id, session_id, role, content, reasoning_content, tool_calls_json, created_at
        )
        VALUES ('m1', 's1', 'user', 'Hello legacy', NULL, NULL, '2026-01-01T00:00:01Z');
        """
    )
    conn.commit()
    conn.close()

    with Database(db_path) as db:
        cols = {
            row["name"] for row in db.connection.execute("PRAGMA table_info(messages);").fetchall()
        }
        assert "tool_trace_json" in cols
        msgs = db.get_messages("s1")
        assert len(msgs) == 1
        assert msgs[0].content == "Hello legacy"
        assert msgs[0].tool_trace_json is None


def test_prompt_profile_system_tools_and_trace_endpoints(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "p6.db")
    llm = RecordingLLM(
        [
            LLMResponse(
                content="",
                reasoning_content="Need to check local system clock.",
                tool_calls=(
                    LLMToolCall(
                        id="call_time_1",
                        name="fedora_sys__get_current_time",
                        arguments_raw="{}",
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Today is Wednesday, 2026-12-16.",
                reasoning_content="Verified from get_current_time.",
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )
    app = create_app(
        config=cfg,
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=CatalogStubHub(),  # type: ignore[arg-type]
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        # Models catalog metadata
        models = client.get("/models").json()
        by_name = {m["name"]: m for m in models}
        assert by_name["primary"]["short_label"] == "GPT-OSS (20B)"
        assert by_name["primary"]["supports_reasoning_effort"] is True
        assert by_name["primary"]["reasoning_efforts"] == ["low", "medium", "high"]
        assert by_name["primary"]["thinking_mode"] == "effort"
        assert by_name["primary"]["thinking_options"] == ["low", "medium", "high"]
        assert by_name["primary"]["default_thinking"] == "medium"
        assert by_name["primary"]["context_window"] == 32768
        assert by_name["primary"]["hidden_in_selector"] is False
        assert by_name["primary_deep"]["hidden_in_selector"] is True
        assert by_name["fast"]["short_label"] == "Qwen 3.5 (4B)"
        assert by_name["fast"]["thinking_mode"] == "toggle"
        assert by_name["fast"]["thinking_options"] == ["off", "on"]
        assert by_name["fast"]["default_thinking"] == "off"
        assert by_name["fast"]["context_window"] == 32768
        assert by_name["fast"]["supports_vision"] is True
        assert by_name["fast"]["supports_tools"] is True
        assert by_name["vision"]["short_label"] == "Qwen 3.5 (9B)"
        assert by_name["vision"]["thinking_mode"] == "toggle"
        assert by_name["vision"]["thinking_options"] == ["off", "on"]
        assert by_name["vision"]["default_thinking"] == "off"
        assert by_name["vision"]["context_window"] == 65536
        assert by_name["vision"]["supports_vision"] is True
        assert by_name["vision"]["supports_tools"] is True

        # Prompt settings GET / PUT / validation / reset
        prompts0 = client.get("/settings/prompts")
        assert prompts0.status_code == 200
        sections0 = {s["key"]: s for s in prompts0.json()["sections"]}
        assert sections0["security_guardrails"]["warn_on_edit"] is True
        assert sections0["custom_instructions"]["is_customized"] is False

        assert (
            client.put("/settings/prompts", json={"sections": {"unknown": "nope"}}).status_code
            == 422
        )
        assert (
            client.put("/settings/prompts", json={"sections": {"persona": "x" * 2001}}).status_code
            == 422
        )

        updated_prompts = client.put(
            "/settings/prompts",
            json={"sections": {"custom_instructions": "Prefer concise tables."}},
        )
        assert updated_prompts.status_code == 200
        assert "Prefer concise tables." in updated_prompts.json()["composed_preview"]

        # Profile GET / PUT / validation
        assert client.put("/profile", json={"display_name": "a" * 81}).status_code == 422
        assert client.put("/profile", json={"preferred_model": "nonexistent"}).status_code == 422
        prof_put = client.put(
            "/profile",
            json={
                "display_name": "Shivam",
                "preferred_model": "primary",
                "default_reasoning_effort": "high",
                "auto_episodic_summary": False,
            },
        )
        assert prof_put.status_code == 200
        assert prof_put.json()["display_name"] == "Shivam"
        assert prof_put.json()["default_reasoning_effort"] == "high"

        # Chat turn uses dynamic prompt, reasoning_effort, and persists reasoning + tool_trace
        sid = client.post(
            "/sessions", json={"title": "Clock Check", "model_profile": "primary"}
        ).json()["id"]
        chat = client.post(
            f"/sessions/{sid}/chat",
            json={"content": "What is today's date?", "reasoning_effort": "high"},
        )
        assert chat.status_code == 200
        cdata = chat.json()
        assert cdata["status"] == "completed"
        assert cdata["assistant_message"]["reasoning_content"] == (
            "Need to check local system clock.\n\nVerified from get_current_time."
        )
        assert len(cdata["tool_trace"]) == 1
        assert cdata["tool_trace"][0]["tool_name"] == "fedora_sys.get_current_time"
        assert cdata["tool_trace"][0]["status"] == "completed"
        assert (
            cdata["assistant_message"]["tool_trace"][0]["tool_name"]
            == "fedora_sys.get_current_time"
        )

        # Verify LLM saw composed system prompt & high reasoning_effort
        assert llm.calls[0]["reasoning_effort"] == "high"
        sys_msg = llm.calls[0]["messages"][0]["content"]
        assert "Prefer concise tables." in sys_msg
        assert "The user's preferred name is Shivam." in sys_msg

        # Messages endpoint returns persisted reasoning_content + tool_trace
        msgs = client.get(f"/sessions/{sid}/messages").json()
        final_msg = msgs[-1]
        assert final_msg["reasoning_content"] is not None
        assert len(final_msg["tool_trace"]) == 1

        # Reset single section
        reset_one = client.post("/settings/prompts/reset", json={"section": "custom_instructions"})
        assert reset_one.status_code == 200
        assert "Prefer concise tables." not in reset_one.json()["composed_preview"]

        # GET /system/tools catalog
        tools_resp = client.get("/system/tools")
        assert tools_resp.status_code == 200
        tdata = tools_resp.json()
        assert tdata["total_tools"] == 16  # +2 skills +3 data +2 cloud +1 subagent
        servers = {s["server"]: s for s in tdata["servers"]}
        assert set(servers.keys()) == {
            "fedora_sys",
            "browser",
            "vision",
            "memory",
            "skills",
            "data",
            "cloud",
            "subagent",
        }
        browser_by_name = {t["canonical_name"]: t for t in servers["browser"]["tools"]}
        assert browser_by_name["browser.act"]["category"] == "Local Write / Sensitive Read"
        assert browser_by_name["browser.browser_evaluate"]["category"] == "Denied"


def test_websocket_emits_reasoning_and_tool_trace_events(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "ws_trace.db")
    llm = RecordingLLM(
        [
            LLMResponse(
                content="",
                reasoning_content="Checking clock via WS.",
                tool_calls=(
                    LLMToolCall(
                        id="ws_t1",
                        name="fedora_sys__get_current_time",
                        arguments_raw="{}",
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Today is 2026-12-16.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )
    app = create_app(
        config=cfg,
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=CatalogStubHub(),  # type: ignore[arg-type]
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        sid = client.post("/sessions", json={"title": "WS Trace"}).json()["id"]
        with client.websocket_connect(f"/ws/sessions/{sid}?token={TEST_API_TOKEN}") as ws:
            ws.send_json({"type": "chat", "content": "Date?", "reasoning_effort": "low"})
            events: list[dict[str, Any]] = []
            while True:
                ev = ws.receive_json()
                events.append(ev)
                if ev["type"] == "assistant_message":
                    break

        turn_events = [e for e in events if e["type"] not in {"run_started", "run_finished"}]
        types = [e["type"] for e in turn_events]
        assert types == [
            "turn_started",
            "reasoning_chunk",
            "reasoning_done",
            "tool_call_started",
            "tool_call_finished",
            "tool_event",
            "content_chunk",
            "assistant_message",
        ]
        assert turn_events[0]["reasoning_effort"] == "low"
        assert turn_events[1]["text"] == "Checking clock via WS."
        assert turn_events[-1]["reasoning_content"] == "Checking clock via WS."
        assert len(turn_events[-1]["tool_trace"]) == 1
