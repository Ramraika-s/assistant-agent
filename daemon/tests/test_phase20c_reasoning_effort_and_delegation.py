"""Hermetic tests for Task 20C: per-session reasoning_effort, zero-400 adapters, subagent parity."""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from assistant_agent.agent.orchestrator import AgentOrchestrator
from assistant_agent.api import create_app
from assistant_agent.cloud import CloudProviderRegistry, CloudRouter
from assistant_agent.cloud.adapters import (
    AnthropicMessagesAdapter,
    OpenAICompatibleAdapter,
    resolve_cloud_thinking_config,
)
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm.client import LLMResponse, LLMToolCall, LocalLLMClient
from assistant_agent.mcp import canonical_to_wire_name
from assistant_agent.policy import PolicyEngine
from assistant_agent.storage import Database

TEST_TOKEN = "task-20c-test-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_TOKEN}"}


class _CodingSubagentStubHub:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.writes: list[tuple[str, str]] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {"coding": 3}

    def list_openai_tools(
        self,
        allowed_canonical_names: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        tools = [
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("coding.code_write"),
                    "description": "Write a file.",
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
                    "name": canonical_to_wire_name("coding.code_edit"),
                    "description": "Edit a file.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "old_text": {"type": "string"},
                            "new_text": {"type": "string"},
                        },
                        "required": ["path", "old_text", "new_text"],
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
        raw_path = str(arguments.get("path") or "")
        p = Path(raw_path) if Path(raw_path).is_absolute() else self.workspace / raw_path
        p = p.resolve(strict=False)
        if canonical_name == "coding.code_write":
            content = str(arguments.get("content") or "")
            existed = p.exists()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
            self.writes.append((str(p), content))
            return json.dumps(
                {
                    "ok": True,
                    "path": str(p),
                    "created": not existed,
                    "sha256_after": "sha256-after-stub",
                }
            )
        if canonical_name == "coding.code_read":
            return json.dumps({"ok": True, "path": str(p), "content": p.read_text("utf-8")})
        if canonical_name == "coding.code_edit":
            old = str(arguments.get("old_text") or "")
            new = str(arguments.get("new_text") or "")
            text = p.read_text("utf-8")
            p.write_text(text.replace(old, new, 1), encoding="utf-8")
            return json.dumps({"ok": True, "path": str(p), "sha256_after": "sha256-edited"})
        return json.dumps({"ok": True})


class _RecordingLLM:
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
                "reasoning_effort": reasoning_effort,
                "system_prompt": messages[0]["content"] if messages else "",
                "tools": tools,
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


def test_legacy_sessions_migration_and_api_reasoning_effort_persistence(tmp_path: Path) -> None:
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
        INSERT INTO sessions (id, title, model_profile, created_at, updated_at)
        VALUES ('legacy-1', 'Old Chat', 'primary', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
        """
    )
    conn.commit()
    conn.close()

    with Database(db_path) as db:
        migrated = db.get_session("legacy-1")
        assert migrated is not None
        assert migrated.reasoning_effort == "high"

    runtime = tmp_path / "runtime"
    cfg = DaemonConfig(
        db_path=runtime / "assistant.db",
        token_path=runtime / "daemon.token",
        data_dir=runtime / "data",
    )
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        static_dir=tmp_path / "no-static",
        llm_client=_RecordingLLM([]),  # type: ignore[arg-type]
        mcp_hub=_CodingSubagentStubHub(tmp_path),  # type: ignore[arg-type]
        policy=PolicyEngine(repo_root=tmp_path, home_dir=tmp_path),
        enable_cloud_auto_sync=False,
        api_token=TEST_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        # Default reasoning_effort is "high"
        created = client.post("/sessions", json={"title": "Default Effort"})
        assert created.status_code == 201
        sess = created.json()
        assert sess["reasoning_effort"] == "high"
        sid = sess["id"]

        # Persist each valid value via PATCH
        for val in ("low", "medium", "high", "xhigh"):
            patched = client.patch(f"/sessions/{sid}", json={"reasoning_effort": val})
            assert patched.status_code == 200
            assert patched.json()["reasoning_effort"] == val
            detail = client.get(f"/sessions/{sid}")
            assert detail.status_code == 200
            assert detail.json()["reasoning_effort"] == val

        # Reject invalid values with 422
        bad_post = client.post(
            "/sessions",
            json={"title": "Bad Effort", "reasoning_effort": "ultra"},
        )
        assert bad_post.status_code == 422
        bad_patch = client.patch(f"/sessions/{sid}", json={"reasoning_effort": "max"})
        assert bad_patch.status_code == 422

        # /models exposes supported_reasoning_efforts
        models = {m["name"]: m for m in client.get("/models").json()}
        assert models["primary"]["supported_reasoning_efforts"] == ["low", "medium", "high"]
        assert models["fast"]["supported_reasoning_efforts"] == []


@pytest.mark.anyio
async def test_provider_clamping_omission_and_400_retry_without_reasoning_param(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cfg = DaemonConfig()
    primary = cfg.get_profile("primary")
    # Local GPT-OSS clamps xhigh -> high cleanly
    local_payload = LocalLLMClient.build_payload(
        primary,
        [{"role": "user", "content": "hi"}],
        reasoning_effort="xhigh",
    )
    assert local_payload["reasoning_effort"] == "high"
    assert local_payload["chat_template_kwargs"] == {"reasoning_effort": "high"}
    assert local_payload["max_tokens"] == 8192

    db = Database(tmp_path / "cloud.db")
    try:
        reg = CloudProviderRegistry(tmp_path / "cloud_providers.json")
        openai_prov = reg.create_provider(
            preset="openai",
            name="OpenAI",
            adapter="openai_compatible",
            base_url="https://api.openai.example/v1",
            api_key="sk-test-openai-1234567890",
        )
        gpt52 = reg.create_model(
            provider_id=openai_prov.id,
            model_id="gpt-5.2",
            display_name="GPT-5.2",
            supports_reasoning=True,
        )
        gpt5_base = reg.create_model(
            provider_id=openai_prov.id,
            model_id="gpt-5-mini",
            display_name="GPT-5 Mini",
            supports_reasoning=True,
        )
        nim_prov = reg.create_provider(
            preset="nvidia_nim",
            name="NVIDIA NIM",
            adapter="openai_compatible",
            base_url="https://integrate.api.nvidia.example/v1",
            api_key="nvapi-test-1234567890",
        )
        nemotron = reg.create_model(
            provider_id=nim_prov.id,
            model_id="nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
            display_name="Nemotron",
            supports_reasoning=True,
        )
        plain = reg.create_model(
            provider_id=nim_prov.id,
            model_id="meta/llama-3.1-8b",
            display_name="Llama",
            supports_reasoning=False,
        )
        ant_prov = reg.create_provider(
            preset="anthropic",
            name="Anthropic",
            adapter="anthropic",
            base_url="https://api.anthropic.example/v1",
            api_key="sk-ant-test-1234567890",
        )
        claude = reg.create_model(
            provider_id=ant_prov.id,
            model_id="claude-sonnet-4-6",
            display_name="Claude Sonnet 4.6",
            supports_reasoning=True,
            max_output_tokens=32768,
        )
        claude_capped = reg.create_model(
            provider_id=ant_prov.id,
            model_id="claude-sonnet-4-6-capped",
            display_name="Claude Sonnet 4.6 (4K cap)",
            supports_reasoning=True,
            max_output_tokens=4096,
        )

        # Capability metadata
        assert resolve_cloud_thinking_config(openai_prov, gpt52)["supported_reasoning_efforts"] == [
            "low",
            "medium",
            "high",
            "xhigh",
        ]
        assert resolve_cloud_thinking_config(openai_prov, gpt5_base)[
            "supported_reasoning_efforts"
        ] == ["low", "medium", "high"]
        assert (
            resolve_cloud_thinking_config(nim_prov, nemotron)["supported_reasoning_efforts"] == []
        )
        assert resolve_cloud_thinking_config(nim_prov, plain)["supported_reasoning_efforts"] == []
        assert resolve_cloud_thinking_config(ant_prov, claude)["supported_reasoning_efforts"] == [
            "low",
            "medium",
            "high",
            "xhigh",
        ]

        # OpenAI payload: native xhigh vs clamped xhigh -> high vs toggle/plain omission
        oai = OpenAICompatibleAdapter()
        assert (
            oai.build_payload(
                gpt52,
                [{"role": "user", "content": "hi"}],
                reasoning_effort="xhigh",
                provider=openai_prov,
            )["reasoning_effort"]
            == "xhigh"
        )
        assert (
            oai.build_payload(
                gpt5_base,
                [{"role": "user", "content": "hi"}],
                reasoning_effort="xhigh",
                provider=openai_prov,
            )["reasoning_effort"]
            == "high"
        )
        nim_payload = oai.build_payload(
            nemotron,
            [{"role": "user", "content": "hi"}],
            reasoning_effort="xhigh",
            provider=nim_prov,
        )
        assert "reasoning_effort" not in nim_payload
        plain_payload = oai.build_payload(
            plain,
            [{"role": "user", "content": "hi"}],
            reasoning_effort="high",
            provider=nim_prov,
        )
        assert "reasoning_effort" not in plain_payload

        # Anthropic payload supports xhigh -> budget 16384; capped models clamp < max_tokens
        ant = AnthropicMessagesAdapter()
        ant_payload = ant.build_payload(
            ant_prov,
            claude,
            [{"role": "user", "content": "hi"}],
            reasoning_effort="xhigh",
            max_tokens=20000,
        )
        assert ant_payload["thinking"] == {"type": "enabled", "budget_tokens": 16384}
        ant_capped_payload = ant.build_payload(
            ant_prov,
            claude_capped,
            [{"role": "user", "content": "hi"}],
            reasoning_effort="xhigh",
            max_tokens=20000,
        )
        assert ant_capped_payload["max_tokens"] == 4096
        assert ant_capped_payload["thinking"] == {"type": "enabled", "budget_tokens": 3584}

        # OpenAI-compat 400 retry once without reasoning_effort
        oai_attempts: list[dict[str, Any]] = []

        def _oai_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            oai_attempts.append(body)
            if "reasoning_effort" in body:
                return httpx.Response(
                    400,
                    json={"error": {"message": "Unsupported parameter: reasoning_effort"}},
                )
            return httpx.Response(
                200,
                json={
                    "model": "gpt-5.2",
                    "choices": [{"message": {"content": "recovered"}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
                },
            )

        oai_retry = OpenAICompatibleAdapter(transport=httpx.MockTransport(_oai_handler))
        with caplog.at_level(logging.WARNING):
            res = await oai_retry.chat_completion(
                openai_prov,
                gpt52,
                [{"role": "user", "content": "hi"}],
                reasoning_effort="xhigh",
            )
        assert res.content == "recovered"
        assert len(oai_attempts) == 2
        assert "reasoning_effort" in oai_attempts[0]
        assert "reasoning_effort" not in oai_attempts[1]
        assert any("retrying once without reasoning fields" in r.message for r in caplog.records)

        # Anthropic 400 retry once without thinking
        ant_attempts: list[dict[str, Any]] = []

        def _ant_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            ant_attempts.append(body)
            if "thinking" in body:
                return httpx.Response(
                    400,
                    json={"error": {"message": "Invalid field: thinking is not supported"}},
                )
            return httpx.Response(
                200,
                json={
                    "model": "claude-sonnet-4-6",
                    "content": [{"type": "text", "text": "ant-recovered"}],
                    "usage": {"input_tokens": 4, "output_tokens": 2},
                },
            )

        ant_retry = AnthropicMessagesAdapter(transport=httpx.MockTransport(_ant_handler))
        ant_res = await ant_retry.chat_completion(
            ant_prov,
            claude,
            [{"role": "user", "content": "hi"}],
            reasoning_effort="high",
            max_tokens=10000,
        )
        assert ant_res.content == "ant-recovered"
        assert len(ant_attempts) == 2
        assert "thinking" in ant_attempts[0]
        assert "thinking" not in ant_attempts[1]
    finally:
        db.close()


@pytest.mark.anyio
async def test_subagent_inherits_session_effort_and_records_diff_tray_and_turn_summary(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True)
    cfg = DaemonConfig(db_path=tmp_path / "orch.db")
    hub = _CodingSubagentStubHub(ws)
    llm = _RecordingLLM(
        [
            # Coordinator step 1: delegate file creation to coding subagent
            LLMResponse(
                content="",
                reasoning_content="Delegating backend creation.",
                tool_calls=(
                    LLMToolCall(
                        id="del-1",
                        name="subagent__delegate",
                        arguments_raw=json.dumps(
                            {
                                "tasks": [
                                    {
                                        "role": "Backend Implementer",
                                        "goal": "Create backend/server.js",
                                        "connectors": ["coding"],
                                        "prefer_cloud": False,
                                    }
                                ]
                            }
                        ),
                    ),
                ),
                model="primary",
                usage={},
            ),
            # Subagent step 1: write backend/server.js
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="sub-w1",
                        name="coding__code_write",
                        arguments_raw=json.dumps(
                            {
                                "path": "backend/server.js",
                                "content": "console.log('ok');\n",
                            }
                        ),
                    ),
                ),
                model="primary",
                usage={},
            ),
            # Subagent step 2: done
            LLMResponse(
                content="Created backend/server.js.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
            # Coordinator step 2: final summary
            LLMResponse(
                content="Backend is ready.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )

    with Database(cfg.db_path) as db:
        db.update_user_profile(auto_episodic_summary=False)
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
            cloud_router=CloudRouter(
                registry=CloudProviderRegistry(tmp_path / "empty_cloud.json"),
                db=db,
                enable_background_probes=False,
            ),
            enable_auto_summarize=False,
        )
        orch.coding_policy_store.add_allowed_directory(str(ws))
        sess = db.create_session(
            "Orch Diff Parity",
            model_profile="primary",
            mode="orchestrator",
            coding_mode="code",
            permission_mode="turbo",
            auto_apply_edits=True,
            workspace_path=str(ws),
            reasoning_effort="low",
        )
        res = await orch.run_turn(sess.id, "Create a minimal backend", connectors=["coding"])
        assert res.status == "completed"

        # Both coordinator and subagent received session reasoning_effort="low"
        assert len(llm.calls) == 4
        assert [c["reasoning_effort"] for c in llm.calls] == ["low", "low", "low", "low"]

        # Delegated file write ran and populated unreviewed_file_changes + turn_diff_summaries
        assert (ws / "backend" / "server.js").read_text("utf-8") == "console.log('ok');\n"
        unreviewed = db.list_unreviewed_file_changes(sess.id)
        assert len(unreviewed) == 1
        assert unreviewed[0].rel_path == "backend/server.js"
        assert unreviewed[0].status == "created"

        summaries = db.list_turn_diff_summaries(sess.id)
        assert len(summaries) == 1
        assert summaries[0].total_files == 1
        assert summaries[0].total_additions == 1
