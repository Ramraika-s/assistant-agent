"""Hermetic unit tests for Phase 11.3A Orchestrator Mode, Parallel Subagents & Resolution."""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from assistant_agent.agent import AgentOrchestrator
from assistant_agent.agent.prompts import DEFAULT_PROMPT_SECTIONS, compose_system_prompt
from assistant_agent.api import create_app
from assistant_agent.cloud import CloudProviderRegistry, CloudRouter
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse, LLMToolCall
from assistant_agent.mcp import canonical_to_wire_name
from assistant_agent.memory.dlp import clear_runtime_secrets
from assistant_agent.policy import PolicyEngine
from assistant_agent.security import hash_send_pin
from assistant_agent.storage import Database

TEST_API_TOKEN = "test-subagents-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}


@pytest.fixture(autouse=True)
def _clean_dlp() -> Any:
    clear_runtime_secrets()
    yield
    clear_runtime_secrets()


class _StubHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._tools: list[tuple[str, str, dict[str, Any]]] = [
            (
                "fedora_sys.disk_usage",
                "Inspect disk usage.",
                {"type": "object", "properties": {"path": {"type": "string"}}},
            ),
            (
                "dev_ops.git_status",
                "Inspect git status.",
                {"type": "object", "properties": {"repo_path": {"type": "string"}}},
            ),
            (
                "dev_ops.git_commit",
                "Commit changes.",
                {
                    "type": "object",
                    "properties": {
                        "repo_path": {"type": "string"},
                        "message": {"type": "string"},
                    },
                    "required": ["repo_path", "message"],
                },
            ),
            (
                "google.gmail_send",
                "Send Gmail message.",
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
                "github.create_comment",
                "Create GitHub comment.",
                {
                    "type": "object",
                    "properties": {
                        "repo": {"type": "string"},
                        "issue_number": {"type": "integer"},
                        "body": {"type": "string"},
                    },
                    "required": ["repo", "issue_number", "body"],
                },
            ),
        ]

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {"fedora_sys": 1, "dev_ops": 2, "google": 1, "github": 1}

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
        return json.dumps(
            {
                "ok": True,
                "tool": canonical_name,
                "dry_run": bool(arguments.get("dry_run", False)),
                "arguments": arguments,
            }
        )


class _CallbackLLM:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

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
        self.calls.append(
            {
                "profile": profile.model,
                "messages": messages,
                "tools": tools,
                "reasoning_effort": reasoning_effort,
            }
        )
        res = self._handler(profile, messages, tools)
        if asyncio.iscoroutine(res):
            return await res
        return res


def _make_cfg(tmp_path: Path, name: str = "test") -> DaemonConfig:
    return DaemonConfig(
        db_path=tmp_path / f"{name}.db",
        token_path=tmp_path / "daemon.token",
        custom_mcps_path=tmp_path / "custom_mcps.json",
        skills_dir=tmp_path / "skills",
        data_dir=tmp_path / "data",
        uploads_dir=tmp_path / "uploads",
        google_credentials_dir=tmp_path / "credentials",
        github_credentials_dir=tmp_path / "credentials",
    )


@pytest.mark.anyio
async def test_solo_vs_orchestrator_tool_exposure_prompt_and_max_depth_1(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path, "modes")
    hub = _StubHub()

    def llm_handler(
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> LLMResponse:
        sys_prompt = messages[0]["content"]
        user_msg = messages[-1]["content"]
        tool_names = {(t.get("function") or {}).get("name") for t in (tools or [])}

        # Subagent worker call
        if "focused subagent worker" in sys_prompt:
            assert "subagent__delegate" not in tool_names
            if messages[-1]["role"] == "user":
                # Attempt illegal nested delegation (max_depth = 1 must deny!)
                return LLMResponse(
                    content="",
                    reasoning_content=None,
                    tool_calls=(
                        LLMToolCall(
                            id="nested_del",
                            name="subagent__delegate",
                            arguments_raw=json.dumps(
                                {"tasks": [{"role": "Nested", "goal": "Illegal"}]}
                            ),
                        ),
                    ),
                    model=profile.model,
                    usage={},
                )
            # Verify nested delegation was denied cleanly
            tool_resp = json.loads(messages[-1]["content"])
            assert tool_resp["policy_denied"] is True
            assert "max_depth = 1" in tool_resp["reason"]
            return LLMResponse(
                content="Completed after nested delegation block.",
                reasoning_content=None,
                tool_calls=(),
                model=profile.model,
                usage={},
            )

        # Solo mode call
        if "Solo check" in user_msg:
            assert "subagent__delegate" not in tool_names
            assert "Orchestrator Mode (Coordinator):" not in sys_prompt
            # Core static prefix + dynamic suffix byte-identical to default compose_system_prompt
            expected_solo_prefix = compose_system_prompt(DEFAULT_PROMPT_SECTIONS)
            assert sys_prompt.startswith(expected_solo_prefix)
            return LLMResponse(
                content="Solo response.",
                reasoning_content=None,
                tool_calls=(),
                model=profile.model,
                usage={},
            )

        # Orchestrator Coordinator turn
        assert "subagent__delegate" in tool_names
        assert "Orchestrator Mode (Coordinator):" in sys_prompt
        if messages[-1]["role"] == "user":
            return LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="coord_del_1",
                        name="subagent__delegate",
                        arguments_raw=json.dumps(
                            {
                                "tasks": [
                                    {
                                        "role": "Worker A",
                                        "goal": "Try nested delegate",
                                        "connectors": ["fedora_sys"],
                                    }
                                ]
                            }
                        ),
                    ),
                ),
                model=profile.model,
                usage={},
            )
        return LLMResponse(
            content="Orchestrator final synthesis.",
            reasoning_content=None,
            tool_calls=(),
            model=profile.model,
            usage={},
        )

    llm = _CallbackLLM(llm_handler)
    with Database(cfg.db_path) as db:
        db.update_user_profile(auto_episodic_summary=False)
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
            enable_auto_summarize=False,
        )

        s_solo = db.create_session("Solo Session", mode="solo")
        assert s_solo.mode == "solo"
        r_solo = await orch.run_turn(s_solo.id, "Solo check")
        assert r_solo.status == "completed"
        assert r_solo.assistant_message is not None
        assert r_solo.assistant_message.content == "Solo response."

        # Verify byte-identical solo system prompt vs compose_system_prompt
        solo_sys = llm.calls[0]["messages"][0]["content"]
        assert solo_sys == orch._compose_system_prompt(
            mode="solo",
            tool_catalog_block=orch._format_tool_catalog_block(
                orch._discover_catalog_tools(allow_subagent_delegate=False)[1],
                {"memory", "skills"},
            ),
        )

        s_orch = db.create_session("Orch Session", mode="orchestrator")
        assert s_orch.mode == "orchestrator"
        r_orch = await orch.run_turn(s_orch.id, "Orchestrator check")
        assert r_orch.status == "completed"
        assert r_orch.assistant_message is not None
        assert r_orch.assistant_message.content == "Orchestrator final synthesis."
        assert len(r_orch.subagent_batches) == 1
        _, runs = r_orch.subagent_batches[0]
        assert len(runs) == 1
        assert runs[0].status == "completed"
        assert "Completed after nested delegation block." in (runs[0].summary or "")


@pytest.mark.anyio
async def test_parallel_semaphore_cap_4_and_cloud_key_spreading_plus_vision_and_quality(
    tmp_path: Path,
) -> None:
    cfg = _make_cfg(tmp_path, "spread")
    db = Database(cfg.db_path)
    db.update_user_profile(auto_episodic_summary=False)
    reg = CloudProviderRegistry(tmp_path / "cloud.json")

    prov1 = reg.create_provider(
        preset="nvidia_nim",
        api_keys=[
            {"id": "p1_k1", "label": "NIM Key 1", "api_key": "nvapi-p1-k1-1234567890"},
            {"id": "p1_k2", "label": "NIM Key 2", "api_key": "nvapi-p1-k2-1234567890"},
        ],
    )
    prov2 = reg.create_provider(
        preset="groq",
        api_keys=[
            {"id": "p2_k1", "label": "Groq Key 1", "api_key": "gsk_p2_k1_1234567890"},
            {"id": "p2_k2", "label": "Groq Key 2", "api_key": "gsk_p2_k2_1234567890"},
        ],
    )
    reg.create_model(
        provider_id=prov1.id,
        model_id="qwen/qwen3-coder",
        display_name="NIM Coder",
        quality_score=95,
        supports_vision=False,
    )
    reg.create_model(
        provider_id=prov2.id,
        model_id="llama-3.3-70b",
        display_name="Groq 70B",
        quality_score=90,
        supports_vision=True,
    )

    in_flight = 0
    max_in_flight = 0
    cloud_tokens_seen: list[str] = []
    cloud_models_seen: list[tuple[str, str]] = []
    wave_gate = asyncio.Event()

    async def cloud_handler(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, max_in_flight
        auth = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        body = json.loads(request.content.decode("utf-8"))
        cloud_tokens_seen.append(auth)
        cloud_models_seen.append((auth, body["model"]))
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        if in_flight >= 4:
            wave_gate.set()
        else:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(wave_gate.wait(), timeout=0.15)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "choices": [{"message": {"role": "assistant", "content": f"done by {auth}"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    router = CloudRouter(
        registry=reg,
        db=db,
        transport=httpx.MockTransport(cloud_handler),
        enable_background_probes=False,
    )

    def local_handler(
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> LLMResponse:
        # Coordinator delegates 6 tasks (1 requires vision -> must get Groq vision model)
        if messages[-1]["role"] == "user":
            tasks = [
                {"role": f"Worker {i}", "goal": f"Task {i}", "require_vision": (i == 5)}
                for i in range(6)
            ]
            return LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="del_6",
                        name="subagent__delegate",
                        arguments_raw=json.dumps({"tasks": tasks}),
                    ),
                ),
                model=profile.model,
                usage={},
            )
        return LLMResponse(
            content="Synthesized all 6 workers.",
            reasoning_content=None,
            tool_calls=(),
            model=profile.model,
            usage={},
        )

    orch = AgentOrchestrator(
        config=cfg,
        db=db,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_CallbackLLM(local_handler),  # type: ignore[arg-type]
        mcp_hub=_StubHub(),  # type: ignore[arg-type]
        cloud_router=router,
        enable_auto_summarize=False,
    )

    sess = db.create_session("Parallel 6", mode="orchestrator")
    res = await orch.run_turn(sess.id, "Run 6 tasks")
    assert res.status == "completed"
    assert res.assistant_message is not None
    assert res.assistant_message.content == "Synthesized all 6 workers."

    # Enforces max_parallel_subagents = 4
    assert max_in_flight == 4

    # Spread across all 4 distinct (provider, key) pairs
    assert set(cloud_tokens_seen) == {
        "nvapi-p1-k1-1234567890",
        "nvapi-p1-k2-1234567890",
        "gsk_p2_k1_1234567890",
        "gsk_p2_k2_1234567890",
    }

    batch, runs = res.subagent_batches[0]
    assert batch.status == "completed"
    assert len(runs) == 6
    assert len({(r.provider_id, r.key_id) for r in runs[:4]}) == 4
    # Task 5 required vision -> assigned to Groq vision model
    assert runs[5].provider_id == prov2.id
    assert "llama-3.3-70b" in runs[5].model_profile

    await router.aclose()
    db.close()


@pytest.mark.anyio
async def test_sequential_local_fallback_when_no_cloud_models_enabled(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path, "local_fallback")
    hub = _StubHub()
    local_in_flight = 0
    max_local_in_flight = 0

    async def llm_handler(
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> LLMResponse:
        nonlocal local_in_flight, max_local_in_flight
        sys_prompt = messages[0]["content"]
        if "focused subagent worker" in sys_prompt:
            local_in_flight += 1
            max_local_in_flight = max(max_local_in_flight, local_in_flight)
            await asyncio.sleep(0.02)
            local_in_flight -= 1
            return LLMResponse(
                content="Local worker finished.",
                reasoning_content=None,
                tool_calls=(),
                model=profile.model,
                usage={},
            )

        if messages[-1]["role"] == "user":
            return LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="del_local_3",
                        name="subagent__delegate",
                        arguments_raw=json.dumps(
                            {
                                "tasks": [
                                    {"role": "Local 1", "goal": "G1"},
                                    {"role": "Local 2", "goal": "G2"},
                                    {"role": "Local 3", "goal": "G3"},
                                ]
                            }
                        ),
                    ),
                ),
                model=profile.model,
                usage={},
            )
        return LLMResponse(
            content="All 3 local workers done.",
            reasoning_content=None,
            tool_calls=(),
            model=profile.model,
            usage={},
        )

    with Database(cfg.db_path) as db:
        db.update_user_profile(auto_episodic_summary=False)
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
            llm_client=_CallbackLLM(llm_handler),  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
            enable_auto_summarize=False,
        )
        sess = db.create_session("Local Fallback", mode="orchestrator")
        res = await orch.run_turn(sess.id, "Run 3 local tasks")
        assert res.status == "completed"
        assert max_local_in_flight == 1
        _, runs = res.subagent_batches[0]
        assert all(r.provider_id is None and r.model_profile == "primary" for r in runs)


@pytest.mark.anyio
async def test_max_steps_per_subagent_8_caps_runaway_loop(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path, "step_cap")
    hub = _StubHub()
    subagent_llm_calls = 0

    def llm_handler(
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> LLMResponse:
        nonlocal subagent_llm_calls
        sys_prompt = messages[0]["content"]
        if "focused subagent worker" in sys_prompt:
            subagent_llm_calls += 1
            return LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id=f"loop_{subagent_llm_calls}",
                        name="fedora_sys__disk_usage",
                        arguments_raw='{"path": "/"}',
                    ),
                ),
                model=profile.model,
                usage={},
            )
        if messages[-1]["role"] == "user":
            return LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="del_cap",
                        name="subagent__delegate",
                        arguments_raw=json.dumps(
                            {
                                "tasks": [
                                    {
                                        "role": "Looping Worker",
                                        "goal": "Check disk",
                                        "connectors": ["fedora_sys"],
                                    }
                                ]
                            }
                        ),
                    ),
                ),
                model=profile.model,
                usage={},
            )
        return LLMResponse(
            content="Coordinator handled capped subagent.",
            reasoning_content=None,
            tool_calls=(),
            model=profile.model,
            usage={},
        )

    with Database(cfg.db_path) as db:
        db.update_user_profile(auto_episodic_summary=False)
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
            llm_client=_CallbackLLM(llm_handler),  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
            enable_auto_summarize=False,
        )
        sess = db.create_session("Step Cap", mode="orchestrator")
        res = await orch.run_turn(sess.id, "Test step cap")
        assert res.status == "completed"
        assert subagent_llm_calls == 8
        assert len(hub.calls) == 8
        _, runs = res.subagent_batches[0]
        assert runs[0].status == "completed"
        assert "maximum subagent step limit (8)" in (runs[0].summary or "")


@pytest.mark.anyio
async def test_multi_subagent_approval_barrier_and_surgical_partial_resolution(
    tmp_path: Path,
) -> None:
    cfg = _make_cfg(tmp_path, "surgical")
    hub = _StubHub()
    coordinator_synthesis_calls = 0
    subagent_llm_calls_by_role: dict[str, int] = {}

    def llm_handler(
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> LLMResponse:
        nonlocal coordinator_synthesis_calls
        sys_prompt = messages[0]["content"]
        if "focused subagent worker" in sys_prompt:
            if "Role: Git Committer" in sys_prompt:
                subagent_llm_calls_by_role["Git Committer"] = (
                    subagent_llm_calls_by_role.get("Git Committer", 0) + 1
                )
                if messages[-1]["role"] == "user":
                    return LLMResponse(
                        content="",
                        reasoning_content=None,
                        tool_calls=(
                            LLMToolCall(
                                id="call_a",
                                name="dev_ops__git_commit",
                                arguments_raw=json.dumps(
                                    {"repo_path": str(tmp_path), "message": "feat: A"}
                                ),
                            ),
                        ),
                        model=profile.model,
                        usage={},
                    )
                return LLMResponse(
                    content="Commit A executed.",
                    reasoning_content=None,
                    tool_calls=(),
                    model=profile.model,
                    usage={},
                )

            if "Role: GitHub Commenter" in sys_prompt:
                subagent_llm_calls_by_role["GitHub Commenter"] = (
                    subagent_llm_calls_by_role.get("GitHub Commenter", 0) + 1
                )
                return LLMResponse(
                    content="",
                    reasoning_content=None,
                    tool_calls=(
                        LLMToolCall(
                            id="call_b",
                            name="github__create_comment",
                            arguments_raw=json.dumps(
                                {
                                    "repo": "owner/repo",
                                    "issue_number": 42,
                                    "body": "Initial comment B",
                                }
                            ),
                        ),
                    ),
                    model=profile.model,
                    usage={},
                )

            if "Role: Email Sender" in sys_prompt:
                subagent_llm_calls_by_role["Email Sender"] = (
                    subagent_llm_calls_by_role.get("Email Sender", 0) + 1
                )
                if messages[-1]["role"] == "user":
                    return LLMResponse(
                        content="",
                        reasoning_content=None,
                        tool_calls=(
                            LLMToolCall(
                                id="call_c1",
                                name="google__gmail_send",
                                arguments_raw=json.dumps(
                                    {
                                        "to": "alice@example.com",
                                        "subject": "Long Subject C1",
                                        "body": "Draft 1",
                                    }
                                ),
                            ),
                        ),
                        model=profile.model,
                        usage={},
                    )
                last_payload = json.loads(messages[-1]["content"])
                if last_payload.get("changes_requested"):
                    assert "Make subject concise" in last_payload["feedback"]
                    return LLMResponse(
                        content="",
                        reasoning_content=None,
                        tool_calls=(
                            LLMToolCall(
                                id="call_c2",
                                name="google__gmail_send",
                                arguments_raw=json.dumps(
                                    {
                                        "to": "alice@example.com",
                                        "subject": "Concise C2",
                                        "body": "Revised Draft 2",
                                    }
                                ),
                            ),
                        ),
                        model=profile.model,
                        usage={},
                    )
                return LLMResponse(
                    content="Revised email C2 sent.",
                    reasoning_content=None,
                    tool_calls=(),
                    model=profile.model,
                    usage={},
                )

        # Coordinator
        if len(messages) == 2:
            return LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="coord_batch_1",
                        name="subagent__delegate",
                        arguments_raw=json.dumps(
                            {
                                "tasks": [
                                    {
                                        "role": "Git Committer",
                                        "goal": "Commit repo",
                                        "connectors": ["dev_ops"],
                                    },
                                    {
                                        "role": "GitHub Commenter",
                                        "goal": "Comment on issue 42",
                                        "connectors": ["github"],
                                    },
                                    {
                                        "role": "Email Sender",
                                        "goal": "Send status email",
                                        "connectors": ["google"],
                                    },
                                ]
                            }
                        ),
                    ),
                ),
                model=profile.model,
                usage={},
            )

        coordinator_synthesis_calls += 1
        # Verify combined batch payload contains all 3 outcomes
        tool_msg = next(m for m in reversed(messages) if m.get("role") == "tool")
        combined = json.loads(tool_msg["content"])
        assert combined["status"] == "completed"
        statuses = {r["role"]: r["status"] for r in combined["subagent_results"]}
        assert statuses == {
            "Git Committer": "completed",
            "GitHub Commenter": "denied",
            "Email Sender": "completed",
        }
        return LLMResponse(
            content="All 3 subagents resolved: A committed, B denied, C2 emailed.",
            reasoning_content=None,
            tool_calls=(),
            model=profile.model,
            usage={},
        )

    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_CallbackLLM(llm_handler),  # type: ignore[arg-type]
        mcp_hub=hub,  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    async with app.router.lifespan_context(app):
        app.state.daemon.db.update_user_profile(auto_episodic_summary=False)
        app.state.daemon.db.set_external_send_enabled(True)
        app.state.daemon.db.set_send_pin_hash(hash_send_pin("654321"))

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1:8787",
            headers=AUTH_HEADERS,
        ) as client:
            sess_resp = await client.post(
                "/sessions",
                json={"title": "Surgical Batch", "mode": "orchestrator"},
            )
            assert sess_resp.status_code == 201
            sid = sess_resp.json()["id"]
            assert sess_resp.json()["mode"] == "orchestrator"

            chat_resp = await client.post(
                f"/sessions/{sid}/chat",
                json={"content": "Do A, B, and C"},
            )
            assert chat_resp.status_code == 200
            cdata = chat_resp.json()
            assert cdata["status"] == "awaiting_approval"
            assert len(cdata["pending_approvals"]) == 3
            assert len(cdata["subagent_batches"]) == 1

            aps = {ap["subagent_role"]: ap for ap in cdata["pending_approvals"]}
            ap_a = aps["Git Committer"]
            ap_b = aps["GitHub Commenter"]
            ap_c = aps["Email Sender"]
            assert ap_a["batch_id"] == ap_b["batch_id"] == ap_c["batch_id"]
            assert ap_a["subagent_id"] != ap_b["subagent_id"] != ap_c["subagent_id"]

            # GET /sessions/{sid}/subagents exposes all 3 awaiting_approval runs
            sub_resp = await client.get(f"/sessions/{sid}/subagents")
            assert sub_resp.status_code == 200
            assert len(sub_resp.json()["batches"][0]["runs"]) == 3

            # 1) Approve A -> ONLY Subagent #1 executes A once; Coordinator does NOT run yet
            res_a = await client.post(
                f"/approvals/{ap_a['id']}/resolve",
                json={"decision": "approved", "approved_by": "tester"},
            )
            assert res_a.status_code == 200
            ra = res_a.json()
            assert ra["status"] == "awaiting_approval"
            assert ra["batch_remaining_approvals"] == 2
            assert ra["assistant_message"] is None
            assert coordinator_synthesis_calls == 0
            commit_execs = [
                c for c in hub.calls if c[0] == "dev_ops.git_commit" and not c[1].get("dry_run")
            ]
            assert len(commit_execs) == 1

            # 2) Deny B -> ONLY Subagent #2 records denial; Subagent #1 NOT re-run
            res_b = await client.post(
                f"/approvals/{ap_b['id']}/resolve",
                json={"decision": "denied", "approved_by": "tester"},
            )
            assert res_b.status_code == 200
            rb = res_b.json()
            assert rb["status"] == "awaiting_approval"
            assert rb["batch_remaining_approvals"] == 1
            assert rb["assistant_message"] is None
            assert coordinator_synthesis_calls == 0
            assert (
                len(
                    [
                        c
                        for c in hub.calls
                        if c[0] == "dev_ops.git_commit" and not c[1].get("dry_run")
                    ]
                )
                == 1
            )

            # 3) Request Changes on C -> ONLY Subagent #3 re-runs and proposes C2
            res_c = await client.post(
                f"/approvals/{ap_c['id']}/resolve",
                json={
                    "decision": "request_changes",
                    "feedback": "Make subject concise",
                    "approved_by": "tester",
                },
            )
            assert res_c.status_code == 200
            rc = res_c.json()
            assert rc["status"] == "awaiting_approval"
            assert rc["batch_remaining_approvals"] == 1
            assert len(rc["pending_approvals"]) == 1
            ap_c2 = rc["pending_approvals"][0]
            assert ap_c2["id"] != ap_c["id"]
            assert ap_c2["subagent_role"] == "Email Sender"
            assert json.loads(ap_c2["arguments_json"])["subject"] == "Concise C2"
            assert coordinator_synthesis_calls == 0
            # Subagent #1 execution & LLM calls strictly untouched
            assert (
                len(
                    [
                        c
                        for c in hub.calls
                        if c[0] == "dev_ops.git_commit" and not c[1].get("dry_run")
                    ]
                )
                == 1
            )
            assert subagent_llm_calls_by_role["Git Committer"] == 2

            # 4) Approve C2 with Send PIN + SHA-256 -> remaining=0 -> Coordinator synthesizes!
            res_c2 = await client.post(
                f"/approvals/{ap_c2['id']}/resolve",
                json={
                    "decision": "approved",
                    "approved_by": "tester",
                    "send_pin": "654321",
                    "payload_sha256": ap_c2["payload_sha256"],
                },
            )
            assert res_c2.status_code == 200
            rc2 = res_c2.json()
            assert rc2["status"] == "completed"
            assert rc2["batch_remaining_approvals"] == 0
            assert rc2["batch_status"] == "completed"
            assert coordinator_synthesis_calls == 1
            assert rc2["assistant_message"]["content"] == (
                "All 3 subagents resolved: A committed, B denied, C2 emailed."
            )
            # Messages endpoint attaches completed subagent batch to final assistant message
            msgs = (await client.get(f"/sessions/{sid}/messages")).json()
            assert len(msgs[-1]["subagent_batches"]) == 1
            assert msgs[-1]["subagent_batches"][0]["status"] == "completed"


@pytest.mark.anyio
async def test_stop_endpoint_cancels_inflight_subagents_and_buffers_ws_events(
    tmp_path: Path,
) -> None:
    cfg = _make_cfg(tmp_path, "stop_subagents")
    reg = CloudProviderRegistry(tmp_path / "cloud.json")
    prov = reg.create_provider(
        preset="nvidia_nim",
        api_keys=[
            {"id": "k1", "label": "K1", "api_key": "nvapi-stop-k1-1234567890"},
            {"id": "k2", "label": "K2", "api_key": "nvapi-stop-k2-1234567890"},
        ],
    )
    reg.create_model(provider_id=prov.id, model_id="qwen/qwen3-coder", display_name="Coder")

    subagent_started = asyncio.Event()
    cloud_cancelled = 0
    started_count = 0

    async def slow_cloud_handler(request: httpx.Request) -> httpx.Response:
        nonlocal cloud_cancelled, started_count
        started_count += 1
        if started_count >= 2:
            subagent_started.set()
        try:
            await asyncio.sleep(30.0)
        except asyncio.CancelledError:
            cloud_cancelled += 1
            raise
        return httpx.Response(200, json={})

    def local_handler(
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> LLMResponse:
        return LLMResponse(
            content="",
            reasoning_content=None,
            tool_calls=(
                LLMToolCall(
                    id="del_stop",
                    name="subagent__delegate",
                    arguments_raw=json.dumps(
                        {
                            "tasks": [
                                {"role": "Slow A", "goal": "Wait A"},
                                {"role": "Slow B", "goal": "Wait B"},
                            ]
                        }
                    ),
                ),
            ),
            model=profile.model,
            usage={},
        )

    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_CallbackLLM(local_handler),  # type: ignore[arg-type]
        mcp_hub=_StubHub(),  # type: ignore[arg-type]
        cloud_registry=reg,
        cloud_transport=httpx.MockTransport(slow_cloud_handler),
        api_token=TEST_API_TOKEN,
    )

    async with app.router.lifespan_context(app):
        app.state.daemon.db.update_user_profile(auto_episodic_summary=False)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1:8787",
            headers=AUTH_HEADERS,
        ) as client:
            sid = (
                await client.post(
                    "/sessions",
                    json={"title": "Stop Subagents", "mode": "orchestrator"},
                )
            ).json()["id"]

            chat_task = asyncio.create_task(
                client.post(f"/sessions/{sid}/chat", json={"content": "Launch slow subagents"})
            )
            await asyncio.wait_for(subagent_started.wait(), timeout=2.0)

            # Live run snapshot buffers subagent_batch_started & subagent_status events
            run_resp = await client.get(f"/sessions/{sid}/run")
            assert run_resp.status_code == 200
            run_data = run_resp.json()
            assert run_data["active"] is True
            event_types = {ev["type"] for ev in run_data["events"]}
            assert "subagent_batch_started" in event_types
            assert "subagent_status" in event_types

            stop_resp = await client.post(f"/sessions/{sid}/stop")
            assert stop_resp.status_code == 200
            assert stop_resp.json()["stopped"] is True
            assert stop_resp.json()["status"] == "stopped"

            chat_res = await asyncio.wait_for(chat_task, timeout=2.0)
            assert chat_res.status_code == 200

            assert cloud_cancelled == 2
            sub_data = (await client.get(f"/sessions/{sid}/subagents")).json()
            assert len(sub_data["batches"]) == 1
            assert sub_data["batches"][0]["status"] == "cancelled"
            assert all(r["status"] == "cancelled" for r in sub_data["batches"][0]["runs"])


@pytest.mark.anyio
async def test_session_mode_crud_patch_and_per_turn_override(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path, "mode_crud")

    def llm_handler(
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> LLMResponse:
        tool_names = {(t.get("function") or {}).get("name") for t in (tools or [])}
        has_delegate = "subagent__delegate" in tool_names
        return LLMResponse(
            content=f"has_delegate={has_delegate}",
            reasoning_content=None,
            tool_calls=(),
            model=profile.model,
            usage={},
        )

    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_CallbackLLM(llm_handler),  # type: ignore[arg-type]
        mcp_hub=_StubHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    async with app.router.lifespan_context(app):
        app.state.daemon.db.update_user_profile(auto_episodic_summary=False)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1:8787",
            headers=AUTH_HEADERS,
        ) as client:
            # Default mode is solo
            s1 = (await client.post("/sessions", json={"title": "Mode S1"})).json()
            assert s1["mode"] == "solo"
            sid = s1["id"]

            # Empty PATCH returns 422
            assert (await client.patch(f"/sessions/{sid}", json={})).status_code == 422

            # Chat in solo mode -> no subagent__delegate
            c1 = (await client.post(f"/sessions/{sid}/chat", json={"content": "hi"})).json()
            assert c1["assistant_message"]["content"] == "has_delegate=False"

            # Per-turn mode override to orchestrator
            c2 = (
                await client.post(
                    f"/sessions/{sid}/chat",
                    json={"content": "hi orch", "mode": "orchestrator"},
                )
            ).json()
            assert c2["assistant_message"]["content"] == "has_delegate=True"

            # PATCH mode to orchestrator
            patched = await client.patch(f"/sessions/{sid}", json={"mode": "orchestrator"})
            assert patched.status_code == 200
            assert patched.json()["mode"] == "orchestrator"

            detail = (await client.get(f"/sessions/{sid}")).json()
            assert detail["mode"] == "orchestrator"

            c3 = (await client.post(f"/sessions/{sid}/chat", json={"content": "persisted"})).json()
            assert c3["assistant_message"]["content"] == "has_delegate=True"
