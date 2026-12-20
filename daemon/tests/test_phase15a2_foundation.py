"""Hermetic tests for Task 15A.2: EventBus, last_model_id, and SPA fallback routing."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from assistant_agent.api.app import create_app
from assistant_agent.api.event_bus import EventBus
from assistant_agent.cloud.registry import CloudProviderRegistry
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse, LLMToolCall
from assistant_agent.mcp import canonical_to_wire_name
from assistant_agent.policy import PolicyEngine
from assistant_agent.storage import Database
from assistant_agent.web_llm.registry import WebLlmRegistry

TEST_TOKEN = "phase15a2-test-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_TOKEN}"}


class _DummyMCPHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {"dev_ops": 1}

    def list_openai_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("dev_ops.git_commit"),
                    "description": "Commit repo changes.",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ]

    async def call_tool(self, wire_or_canonical: str, arguments: dict[str, Any]) -> str:
        self.calls.append((wire_or_canonical, arguments))
        return "commit-ok"


class _ScriptedLLM:
    def __init__(self, responses: list[LLMResponse] | None = None) -> None:
        self.responses = list(responses or [])

    async def health_check(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None

    async def chat_completion(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 2048,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        if self.responses:
            return self.responses.pop(0)
        return LLMResponse(
            content="ok",
            reasoning_content=None,
            tool_calls=(),
            model=profile.model,
            usage={},
        )


def _build_config(tmp_path: Path, name: str = "app") -> DaemonConfig:
    return DaemonConfig(
        db_path=tmp_path / f"{name}.db",
        token_path=tmp_path / f"{name}.token",
        default_profile="primary",
        model_profiles={
            "primary": ModelProfile(model="local-primary", display_name="Primary Local"),
            "fast": ModelProfile(model="local-fast", display_name="Fast Local"),
        },
        google_credentials_dir=tmp_path / "creds",
        github_credentials_dir=tmp_path / "creds",
    )


def _seed_cloud_model(tmp_path: Path) -> tuple[CloudProviderRegistry, str]:
    reg = CloudProviderRegistry(tmp_path / "creds" / "cloud_providers.json")
    reg.create_provider(
        preset="openrouter",
        provider_id="openrouter",
        name="OpenRouter",
        base_url="https://openrouter.ai/api/v1",
        api_key="sk-test-123",
        enabled=True,
    )
    model = reg.create_model(
        provider_id="openrouter",
        model_id="openai/gpt-4o-mini",
        display_name="GPT-4o Mini",
        pool="paid",
        allow_in_chat=True,
    )
    return reg, model.id


def _seed_web_llm(
    tmp_path: Path, *, enabled: bool = True, gemini_enabled: bool = True
) -> WebLlmRegistry:
    reg = WebLlmRegistry(tmp_path / "creds" / "web_llm.json")
    reg.update_settings(
        enabled=enabled,
        default_provider="gemini",
        providers={
            "gemini": {"enabled": gemini_enabled},
            "chatgpt": {"enabled": True},
        },
    )
    return reg


def _make_spa_dist(tmp_path: Path) -> Path:
    dist_dir = tmp_path / "dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text(
        "<!doctype html><html><head><title>Assistant SPA</title></head>"
        "<body><div id='root'></div></body></html>",
        encoding="utf-8",
    )
    (assets_dir / "main.js").write_text("console.log('spa');", encoding="utf-8")
    return dist_dir


# ---------------------------------------------------------------------------
# EventBus unit tests
# ---------------------------------------------------------------------------


def test_event_bus_routes_global_and_session_without_duplicates() -> None:
    async def _run() -> None:
        bus = EventBus()
        dual_sub = bus.subscribe(global_events=True, session_ids={"s1"})
        other_global = bus.subscribe(global_events=True, session_ids={"s2"})
        session_only = bus.subscribe(global_events=False, session_ids={"s1"})

        ev1 = bus.publish("approval_required", {"approval_id": "ap1"}, session_id="s1")
        ev2 = bus.publish("approval_resolved", {"approval_id": "ap1"}, session_id="s1")
        ev3 = bus.publish("tool_call_started", {"call_id": "c1"}, session_id="s1")
        ev4 = bus.publish("session_created", {"session": {"id": "s3"}})

        assert [ev1.seq, ev2.seq, ev3.seq, ev4.seq] == [1, 2, 3, 4]

        # dual_sub subscribes to BOTH global and s1, so it must get each event exactly once.
        dual_events = []
        while not dual_sub.queue.empty():
            dual_events.append(dual_sub.queue.get_nowait())
        assert [e.event_type for e in dual_events] == [
            "approval_required",
            "approval_resolved",
            "tool_call_started",
            "session_created",
        ]
        assert [e.seq for e in dual_events] == [1, 2, 3, 4]

        # other_global receives global events only (not s1's tool_call_started).
        other_events = []
        while not other_global.queue.empty():
            other_events.append(other_global.queue.get_nowait())
        assert [e.event_type for e in other_events] == [
            "approval_required",
            "approval_resolved",
            "session_created",
        ]

        # session_only receives s1 events only (not global session_created).
        s1_events = []
        while not session_only.queue.empty():
            s1_events.append(session_only.queue.get_nowait())
        assert [e.event_type for e in s1_events] == [
            "approval_required",
            "approval_resolved",
            "tool_call_started",
        ]

        assert bus.subscriber_count == 3
        dual_sub.close()
        other_global.close()
        session_only.close()
        assert bus.subscriber_count == 0

        # Publishing after unsubscribe delivers nothing and leaves no dangling state.
        bus.publish("approval_required", {"approval_id": "ap2"}, session_id="s1")
        assert dual_sub.queue.empty()
        assert other_global.queue.empty()
        assert session_only.queue.empty()

    asyncio.run(_run())


def test_event_bus_isolates_slow_consumer() -> None:
    async def _run() -> None:
        bus = EventBus()
        slow = bus.subscribe(global_events=True, max_queue_size=2)
        fast = bus.subscribe(global_events=True, max_queue_size=16)

        for idx in range(5):
            bus.publish("session_updated", {"idx": idx})

        assert slow.queue.qsize() == 2
        assert slow.dropped_count == 3
        assert fast.queue.qsize() == 5
        assert fast.dropped_count == 0

        slow.close()
        fast.close()

    asyncio.run(_run())


def test_ws_client_receives_no_duplicate_approval_events(tmp_path: Path) -> None:
    cfg = _build_config(tmp_path, "ws_dedup")
    llm = _ScriptedLLM(
        [
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="call_ap_1",
                        name=canonical_to_wire_name("dev_ops.git_commit"),
                        arguments_raw='{"repo_path": "/tmp/r", "message": "dedup"}',
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Approved and done.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=_DummyMCPHub(),  # type: ignore[arg-type]
        api_token=TEST_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        sid = client.post("/sessions", json={"title": "Dedup Test"}).json()["id"]
        with client.websocket_connect(f"/ws/sessions/{sid}?token={TEST_TOKEN}") as ws:
            ws.send_json({"type": "chat", "content": "Commit now"})
            seen: list[dict[str, Any]] = []
            approval_id = ""
            for _ in range(10):
                ev = ws.receive_json()
                seen.append(ev)
                if ev["type"] == "approval_required":
                    approval_id = ev["approval_id"]
                    break
            assert approval_id
            assert sum(1 for e in seen if e["type"] == "approval_required") == 1
            assert sum(1 for e in seen if e["type"] == "tool_call_started") == 1
            assert sum(1 for e in seen if e["type"] == "tool_call_finished") == 1

            ws.send_json(
                {
                    "type": "resolve_approval",
                    "approval_id": approval_id,
                    "decision": "approved",
                    "approved_by": "tester",
                }
            )
            after: list[dict[str, Any]] = []
            for _ in range(10):
                ev = ws.receive_json()
                after.append(ev)
                if ev["type"] == "assistant_message":
                    break
            assert sum(1 for e in after if e["type"] == "approval_resolved") == 1
            assert sum(1 for e in after if e["type"] == "assistant_message") == 1
            # Every event_id emitted over the WS is strictly increasing (no duplicates).
            all_ids = [e["event_id"] for e in seen + after if "event_id" in e]
            assert len(all_ids) == len(set(all_ids))
            assert all_ids == sorted(all_ids)


# ---------------------------------------------------------------------------
# last_model_id migration, persistence & availability tests
# ---------------------------------------------------------------------------


def test_sqlite_migration_adds_last_model_id_and_preserves_sessions(tmp_path: Path) -> None:
    db_path = tmp_path / "pre_15a2.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            model_profile TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        "INSERT INTO sessions (id, title, model_profile, created_at, updated_at) "
        "VALUES ('legacy-1', 'Old Chat', 'primary', '2026-01-01T00:00:00+00:00', "
        "'2026-01-01T00:00:00+00:00');"
    )
    conn.commit()
    conn.close()

    with Database(db_path) as db:
        cols = {
            row["name"] for row in db.connection.execute("PRAGMA table_info(sessions);").fetchall()
        }
        assert "last_model_id" in cols
        rec = db.get_session("legacy-1")
        assert rec is not None
        assert rec.title == "Old Chat"
        assert rec.model_profile == "primary"
        assert rec.last_model_id is None


def test_last_model_id_local_cloud_web_llm_and_availability(tmp_path: Path) -> None:
    cfg = _build_config(tmp_path, "models")
    cloud_reg, cloud_slug = _seed_cloud_model(tmp_path)
    web_llm_reg = _seed_web_llm(tmp_path, enabled=True, gemini_enabled=True)
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_ScriptedLLM(),  # type: ignore[arg-type]
        mcp_hub=_DummyMCPHub(),  # type: ignore[arg-type]
        cloud_registry=cloud_reg,
        web_llm_registry=web_llm_reg,
        api_token=TEST_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        # Backwards compatibility: model_profile sets last_model_id.
        local_sess = client.post(
            "/sessions",
            json={"title": "Local Chat", "model_profile": "fast"},
        )
        assert local_sess.status_code == 201
        ls_data = local_sess.json()
        assert ls_data["model_profile"] == "fast"
        assert ls_data["last_model_id"] == "fast"
        assert ls_data["last_model_available"] is True

        # Explicit cloud model ID.
        cloud_sess = client.post(
            "/sessions",
            json={"title": "Cloud Chat", "last_model_id": cloud_slug},
        )
        assert cloud_sess.status_code == 201
        cs_data = cloud_sess.json()
        assert cs_data["last_model_id"] == cloud_slug
        assert cs_data["last_model_available"] is True

        # Explicit @web_llm model ID.
        web_sess = client.post(
            "/sessions",
            json={"title": "WebLLM Chat", "last_model_id": "web_llm:gemini"},
        )
        assert web_sess.status_code == 201
        ws_data = web_sess.json()
        assert ws_data["last_model_id"] == "web_llm:gemini"
        assert ws_data["last_model_available"] is True

        # Turn run with different model updates last_model_id and persists it.
        chat_res = client.post(
            f"/sessions/{ls_data['id']}/chat",
            json={"content": "Switch to primary", "model_profile": "primary"},
        )
        assert chat_res.status_code == 200
        fetched = client.get(f"/sessions/{ls_data['id']}").json()
        assert fetched["last_model_id"] == "primary"
        assert fetched["last_model_available"] is True

        # PATCH session last_model_id directly.
        patched = client.patch(
            f"/sessions/{ls_data['id']}",
            json={"last_model_id": "fast"},
        )
        assert patched.status_code == 200
        assert patched.json()["last_model_id"] == "fast"
        assert patched.json()["last_model_available"] is True

        # Disabling cloud model & web_llm site flips last_model_available to False
        # while preserving the exact saved identifier (zero silent fallback).
        cloud_reg.update_model(cloud_slug, enabled=False)
        web_llm_reg.update_settings(providers={"gemini": {"enabled": False}})

        cs_after = client.get(f"/sessions/{cs_data['id']}").json()
        assert cs_after["last_model_id"] == cloud_slug
        assert cs_after["last_model_available"] is False

        ws_after = client.get(f"/sessions/{ws_data['id']}").json()
        assert ws_after["last_model_id"] == "web_llm:gemini"
        assert ws_after["last_model_available"] is False

        # GET /sessions list exposes the same fields.
        by_id = {s["id"]: s for s in client.get("/sessions").json()}
        assert by_id[cloud_slug_id := cs_data["id"]]["last_model_id"] == cloud_slug
        assert by_id[cloud_slug_id]["last_model_available"] is False
        assert by_id[ws_data["id"]]["last_model_available"] is False


def test_session_turn_emits_session_updated_on_model_change(tmp_path: Path) -> None:
    cfg = _build_config(tmp_path, "model_event")
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_ScriptedLLM(),  # type: ignore[arg-type]
        mcp_hub=_DummyMCPHub(),  # type: ignore[arg-type]
        api_token=TEST_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        sid = client.post(
            "/sessions",
            json={"title": "Switch Watch", "model_profile": "primary"},
        ).json()["id"]
        with client.websocket_connect(f"/ws/sessions/{sid}?token={TEST_TOKEN}") as ws:
            res = client.post(
                f"/sessions/{sid}/chat",
                json={"content": "Use fast", "model_profile": "fast"},
            )
            assert res.status_code == 200
            events = []
            for _ in range(10):
                ev = ws.receive_json()
                events.append(ev)
                if ev["type"] == "assistant_message":
                    break
            updated = [e for e in events if e["type"] == "session_updated"]
            assert len(updated) == 1
            assert updated[0]["session"]["id"] == sid
            assert updated[0]["session"]["last_model_id"] == "fast"
            assert updated[0]["session"]["last_model_available"] is True


# ---------------------------------------------------------------------------
# FastAPI multi-page SPA fallback tests
# ---------------------------------------------------------------------------


def test_spa_fallback_routing_and_api_preservation(tmp_path: Path) -> None:
    dist_dir = _make_spa_dist(tmp_path)
    cfg = _build_config(tmp_path, "spa_routes")
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        static_dir=dist_dir,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_ScriptedLLM(),  # type: ignore[arg-type]
        mcp_hub=_DummyMCPHub(),  # type: ignore[arg-type]
        api_token=TEST_TOKEN,
    )

    with TestClient(app) as client:
        for route in ("/chat", "/chat/abc-123", "/settings", "/settings/models"):
            resp = client.get(route)
            assert resp.status_code == 200, f"Expected 200 for {route}, got {resp.status_code}"
            assert "text/html" in resp.headers["content-type"]
            assert "no-cache" in resp.headers["cache-control"]
            assert "no-store" in resp.headers["cache-control"]
            assert f'<meta name="assistant-token" content="{TEST_TOKEN}" />' in resp.text

        # Browser HTML navigation to /activity serves SPA index.html; API calls stay JSON/401.
        nav_activity = client.get(
            "/activity", headers={"Accept": "text/html,application/xhtml+xml"}
        )
        assert nav_activity.status_code == 200
        assert "text/html" in nav_activity.headers["content-type"]
        assert "no-cache" in nav_activity.headers["cache-control"]

        api_activity_unauth = client.get("/activity")
        assert api_activity_unauth.status_code == 401
        api_activity_auth = client.get("/activity", headers=AUTH_HEADERS)
        assert api_activity_auth.status_code == 200
        assert "application/json" in api_activity_auth.headers["content-type"]

        # Existing static asset serves 200; missing asset/file-extension paths return 404.
        assert client.get("/assets/main.js").status_code == 200
        missing_js = client.get("/assets/does-not-exist.js")
        assert missing_js.status_code == 404
        assert "text/html" not in missing_js.headers.get("content-type", "")
        assert client.get("/foo/bar.css").status_code == 404

        # Existing API routes remain JSON unchanged.
        health = client.get("/health")
        assert health.status_code == 200
        assert "application/json" in health.headers["content-type"]
        assert client.get("/sessions", headers=AUTH_HEADERS).status_code == 200
        doctor = client.get("/coding/doctor", headers=AUTH_HEADERS)
        assert doctor.status_code == 200
        assert "application/json" in doctor.headers["content-type"]

        # Non-GET requests must never return index.html.
        post_settings = client.post("/settings/models")
        assert post_settings.status_code == 405
        assert "text/html" not in post_settings.headers.get("content-type", "")
