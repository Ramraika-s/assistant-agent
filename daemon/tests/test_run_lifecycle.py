"""Hermetic tests for background RunManager, resource_pool locking, Stop, Edit, Regen, Branch."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from assistant_agent.api import create_app
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse, LLMToolCall
from assistant_agent.mcp import canonical_to_wire_name

TEST_API_TOKEN = "test-lifecycle-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}


class _SlowOrScriptedLLM:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.started_event = asyncio.Event()
        self.release_event = asyncio.Event()
        self.cancelled_count = 0
        self.delay_on_call_indices: set[int] = set()
        self.responses: list[LLMResponse] = []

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
        call_idx = len(self.calls)
        self.calls.append(
            {
                "profile": profile.model,
                "resource_pool": profile.resource_pool,
                "messages": messages,
            }
        )
        scripted = self.responses.pop(0) if self.responses else None
        if call_idx in self.delay_on_call_indices:
            self.started_event.set()
            try:
                await self.release_event.wait()
            except asyncio.CancelledError:
                self.cancelled_count += 1
                raise
        if scripted is not None:
            return scripted
        return LLMResponse(
            content=f"Reply #{call_idx + 1}",
            reasoning_content=None,
            tool_calls=(),
            model=profile.model,
            usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        )


class _StubMCPHub:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {"dev_ops": 1}

    def list_openai_tools(
        self,
        allowed_canonical_names: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        schema = {
            "type": "function",
            "function": {
                "name": canonical_to_wire_name("dev_ops.git_commit"),
                "description": "Commit changes",
                "parameters": {"type": "object", "properties": {}},
            },
        }
        if (
            allowed_canonical_names is not None
            and "dev_ops.git_commit" not in allowed_canonical_names
        ):
            return []
        return [schema]

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        return '{"ok": true, "dry_run": true}'


def _build_test_config(tmp_path: Path, name: str) -> DaemonConfig:
    cfg = DaemonConfig(db_path=tmp_path / f"{name}.db")
    cfg.model_profiles["cloud_test"] = ModelProfile(
        model="cloud_test",
        display_name="Cloud Test",
        short_label="Cloud Test",
        resource_pool="cloud:test",
        supports_tools=True,
    )
    return cfg


@pytest.mark.anyio
async def test_run_manager_disconnect_resilience_active_endpoint_and_pool_lock(
    tmp_path: Path,
) -> None:
    cfg = _build_test_config(tmp_path, "pool")
    llm = _SlowOrScriptedLLM()
    llm.delay_on_call_indices = {0}
    llm.responses = [
        LLMResponse(
            content="Completed after disconnect.",
            reasoning_content="Background thought.",
            tool_calls=(),
            model="primary",
            usage={"prompt_tokens": 12, "completion_tokens": 6, "total_tokens": 18},
        ),
        LLMResponse(
            content="Cloud reply while local busy.",
            reasoning_content=None,
            tool_calls=(),
            model="cloud_test",
            usage={"prompt_tokens": 8, "completion_tokens": 4, "total_tokens": 12},
        ),
    ]
    app = create_app(
        config=cfg,
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=_StubMCPHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1:8787",
            headers=AUTH_HEADERS,
        ) as client:
            await client.put("/profile", json={"auto_episodic_summary": False})
            s1 = (await client.post("/sessions", json={"title": "Local S1"})).json()["id"]
            s2 = (await client.post("/sessions", json={"title": "Local S2"})).json()["id"]
            s3 = (
                await client.post(
                    "/sessions",
                    json={"title": "Cloud S3", "model_profile": "cloud_test"},
                )
            ).json()["id"]

            # Simulate client starting chat on S1 and disconnecting mid-request
            async def _aborting_chat_request() -> None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        client.post(f"/sessions/{s1}/chat", json={"content": "Slow local task"}),
                        timeout=0.05,
                    )

            req_task = asyncio.create_task(_aborting_chat_request())
            await asyncio.wait_for(llm.started_event.wait(), timeout=2.0)
            await req_task

            # Active run stays running in background and is visible via /runs/active & /run
            active = (await client.get("/runs/active")).json()
            assert len(active) == 1
            assert active[0]["session_id"] == s1
            assert active[0]["resource_pool"] == "local_gpu"
            assert active[0]["status"] == "running"

            s1_run = (await client.get(f"/sessions/{s1}/run")).json()
            assert s1_run["active"] is True
            assert s1_run["run_id"] == active[0]["run_id"]

            # Second local_gpu session MUST be rejected with HTTP 409 + active_session_id
            conflict = await client.post(
                f"/sessions/{s2}/chat",
                json={"content": "Second local task"},
            )
            assert conflict.status_code == 409
            detail = conflict.json()["detail"]
            assert detail["code"] == "local_lane_busy"
            assert detail["active_session_id"] == s1
            assert detail["active_session_title"] == "Local S1"
            assert detail["active_run_id"] == active[0]["run_id"]
            assert detail["lane"] == "local"

            # Non-local pool (cloud:test) is NOT blocked by local_gpu
            cloud_resp = await client.post(
                f"/sessions/{s3}/chat",
                json={"content": "Concurrent cloud task"},
            )
            assert cloud_resp.status_code == 200
            assert (
                cloud_resp.json()["assistant_message"]["content"] == "Cloud reply while local busy."
            )

            # Release S1 LLM call and confirm background task persisted final assistant message
            llm.release_event.set()
            for _ in range(40):
                if not (await client.get("/runs/active")).json():
                    break
                await asyncio.sleep(0.02)

            assert (await client.get("/runs/active")).json() == []
            msgs = (await client.get(f"/sessions/{s1}/messages")).json()
            assert len(msgs) == 2
            assert msgs[1]["content"] == "Completed after disconnect."
            assert msgs[1]["reasoning_content"] == "Background thought."


@pytest.mark.anyio
async def test_stop_endpoint_cancels_inflight_llm_and_releases_lock(tmp_path: Path) -> None:
    cfg = _build_test_config(tmp_path, "stop")
    llm = _SlowOrScriptedLLM()
    llm.delay_on_call_indices = {0}
    app = create_app(
        config=cfg,
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=_StubMCPHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1:8787",
            headers=AUTH_HEADERS,
        ) as client:
            await client.put("/profile", json={"auto_episodic_summary": False})
            s1 = (await client.post("/sessions", json={"title": "Stop S1"})).json()["id"]
            s2 = (await client.post("/sessions", json={"title": "Next S2"})).json()["id"]

            chat_task = asyncio.create_task(
                client.post(f"/sessions/{s1}/chat", json={"content": "Generate long reply"})
            )
            await asyncio.wait_for(llm.started_event.wait(), timeout=2.0)

            # Seed partial reasoning on active run to verify partial persistence
            run = app.state.daemon.run_manager.get_active_run(s1)
            assert run is not None
            run.handle_event(
                "reasoning_done",
                {
                    "session_id": s1,
                    "step": 0,
                    "reasoning_content": "Partial thinking before stop.",
                },
            )

            stop_resp = await client.post(f"/sessions/{s1}/stop")
            assert stop_resp.status_code == 200
            stop_data = stop_resp.json()
            assert stop_data["stopped"] is True
            assert stop_data["status"] == "stopped"
            assert stop_data["assistant_message"]["stopped"] is True
            assert (
                stop_data["assistant_message"]["reasoning_content"]
                == "Partial thinking before stop."
            )

            # In-flight coroutine was cancelled immediately and lock released
            assert llm.cancelled_count == 1
            assert (await client.get("/runs/active")).json() == []

            # Awaiting original /chat HTTP task finishes cleanly
            chat_res = await asyncio.wait_for(chat_task, timeout=2.0)
            assert chat_res.status_code == 200

            # Idempotent second /stop returns 200 with stopped=False
            stop_again = await client.post(f"/sessions/{s1}/stop")
            assert stop_again.status_code == 200
            assert stop_again.json()["stopped"] is False

            # Lock is released so S2 can run immediately
            s2_res = await client.post(f"/sessions/{s2}/chat", json={"content": "After stop"})
            assert s2_res.status_code == 200


def test_websocket_reattach_receives_run_snapshot_and_live_events(tmp_path: Path) -> None:
    cfg = _build_test_config(tmp_path, "ws_reattach")
    sync_started = threading.Event()
    sync_release = threading.Event()

    class _SyncBlockingLLM(_SlowOrScriptedLLM):
        async def chat_completion(
            self,
            profile: ModelProfile,
            messages: list[dict[str, Any]],
            *,
            tools: list[dict[str, Any]] | None = None,
            max_tokens: int | None = None,
            reasoning_effort: str | None = None,
        ) -> LLMResponse:
            sync_started.set()
            while not sync_release.is_set():
                await asyncio.sleep(0.01)
            return LLMResponse(
                content="Finished after reattach",
                reasoning_content="Reattached reasoning",
                tool_calls=(),
                model=profile.model,
                usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            )

    llm = _SyncBlockingLLM()
    app = create_app(
        config=cfg,
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=_StubMCPHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        client.put("/profile", json={"auto_episodic_summary": False})
        sid = client.post("/sessions", json={"title": "WS Reattach"}).json()["id"]

        post_result: dict[str, Any] = {}

        def _run_http_chat() -> None:
            resp = client.post(f"/sessions/{sid}/chat", json={"content": "Slow WS reattach"})
            post_result["status"] = resp.status_code

        t = threading.Thread(target=_run_http_chat, daemon=True)
        t.start()
        assert sync_started.wait(timeout=3.0)

        with client.websocket_connect(f"/ws/sessions/{sid}?token={TEST_API_TOKEN}") as ws:
            snap = ws.receive_json()
            assert snap["type"] == "run_snapshot"
            assert snap["session_id"] == sid
            assert snap["status"] == "running"
            sync_release.set()

            received_types: list[str] = []
            for _ in range(5):
                ev = ws.receive_json()
                received_types.append(ev["type"])
                if ev["type"] == "assistant_message":
                    assert ev["content"] == "Finished after reattach"
                    break
            assert "assistant_message" in received_types

        t.join(timeout=3.0)
        assert post_result.get("status") == 200


def test_edit_regenerate_and_branch_endpoints(tmp_path: Path) -> None:
    cfg = _build_test_config(tmp_path, "mutations")
    llm = _SlowOrScriptedLLM()
    llm.responses = [
        # Turn 1: reply
        LLMResponse(
            content="First answer.",
            reasoning_content="R1",
            tool_calls=(),
            model="primary",
            usage={},
        ),
        # Turn 2: triggers pending approval
        LLMResponse(
            content="",
            reasoning_content="R2",
            tool_calls=(
                LLMToolCall(
                    id="c_commit",
                    name="dev_ops__git_commit",
                    arguments_raw='{"repo_path": "/tmp/r", "message": "t2"}',
                ),
            ),
            model="primary",
            usage={},
        ),
        # Edited Turn 2 reply
        LLMResponse(
            content="Edited Turn 2 answer.",
            reasoning_content="R2_edited",
            tool_calls=(),
            model="primary",
            usage={},
        ),
        # Regenerated Turn 2 reply
        LLMResponse(
            content="Regenerated Turn 2 answer.",
            reasoning_content="R2_regen",
            tool_calls=(),
            model="primary",
            usage={},
        ),
    ]
    app = create_app(
        config=cfg,
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=_StubMCPHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        client.put("/profile", json={"auto_episodic_summary": False})
        sid = client.post("/sessions", json={"title": "Mutation Test"}).json()["id"]

        r1 = client.post(f"/sessions/{sid}/chat", json={"content": "Turn 1 prompt"})
        assert r1.status_code == 200
        a1_id = r1.json()["assistant_message"]["id"]

        r2 = client.post(f"/sessions/{sid}/chat", json={"content": "Turn 2 commit"})
        assert r2.status_code == 200
        assert r2.json()["status"] == "awaiting_approval"
        ap_id = r2.json()["pending_approvals"][0]["id"]

        # Branch from a1 (before Turn 2 pending approval)
        b1 = client.post(f"/sessions/{sid}/messages/{a1_id}/branch")
        assert b1.status_code == 201
        b1_data = b1.json()
        assert b1_data["title"] == "Branch: Mutation Test"
        b1_msgs = client.get(f"/sessions/{b1_data['id']}/messages").json()
        assert [m["content"] for m in b1_msgs] == ["Turn 1 prompt", "First answer."]
        assert client.get(f"/approvals?status=pending&session_id={b1_data['id']}").json() == []

        # Branching a branch avoids stacked "Branch: Branch:" prefix
        b1_a1_id = b1_msgs[1]["id"]
        b2 = client.post(f"/sessions/{b1_data['id']}/messages/{b1_a1_id}/branch")
        assert b2.status_code == 201
        assert b2.json()["title"] == "Branch: Mutation Test"

        # Edit impact on Turn 2 user message counts Turn 2 messages + Turn 2 pending approval
        orig_msgs = client.get(f"/sessions/{sid}/messages").json()
        u2_id = orig_msgs[2]["id"]
        impact = client.get(f"/sessions/{sid}/messages/{u2_id}/edit-impact")
        assert impact.status_code == 200
        assert impact.json()["deleted_messages_count"] == 3  # u2 + assistant(tool_calls) + tool
        assert impact.json()["later_messages_count"] == 2
        assert impact.json()["pending_approvals_count"] == 1

        # Edit Turn 2 user message -> deletes u2 + later messages + pending approval, re-runs
        edit_resp = client.post(
            f"/sessions/{sid}/messages/{u2_id}/edit",
            json={"content": "Turn 2 edited question"},
        )
        assert edit_resp.status_code == 200
        assert edit_resp.json()["assistant_message"]["content"] == "Edited Turn 2 answer."
        assert client.get(f"/approvals?status=pending&session_id={sid}").json() == []
        # Turn 1 messages remained intact
        after_edit_msgs = client.get(f"/sessions/{sid}/messages").json()
        assert [m["content"] for m in after_edit_msgs] == [
            "Turn 1 prompt",
            "First answer.",
            "Turn 2 edited question",
            "Edited Turn 2 answer.",
        ]
        assert after_edit_msgs[0]["id"] == orig_msgs[0]["id"]
        assert after_edit_msgs[1]["id"] == a1_id

        # Regenerate Turn 2 assistant message -> keeps Turn 2 user message ID, replaces answer
        edited_u2_id = after_edit_msgs[2]["id"]
        edited_a2_id = after_edit_msgs[3]["id"]
        regen_resp = client.post(f"/sessions/{sid}/messages/{edited_a2_id}/regenerate")
        assert regen_resp.status_code == 200
        assert regen_resp.json()["assistant_message"]["content"] == "Regenerated Turn 2 answer."
        after_regen_msgs = client.get(f"/sessions/{sid}/messages").json()
        assert [m["content"] for m in after_regen_msgs] == [
            "Turn 1 prompt",
            "First answer.",
            "Turn 2 edited question",
            "Regenerated Turn 2 answer.",
        ]
        assert after_regen_msgs[2]["id"] == edited_u2_id
        assert after_regen_msgs[3]["id"] != edited_a2_id
        assert ap_id not in [
            p["id"] for p in client.get(f"/approvals?status=pending&session_id={sid}").json()
        ]
