"""Hermetic tests for Task 19C — global session lifecycle WS, workspace_exists & fail-fast guard."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from assistant_agent.agent.orchestrator import AgentOrchestrator
from assistant_agent.api.app import create_app
from assistant_agent.coding.policy_store import CodingPolicyStore
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.policy import PolicyEngine
from assistant_agent.storage import Database

TEST_TOKEN = "phase19c-test-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_TOKEN}"}


class _NoopLLM:
    async def health_check(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


class _RecordingHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {}

    def list_openai_tools(self) -> list[dict[str, Any]]:
        return []

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> str:
        self.calls.append((tool_name, dict(arguments)))
        return json.dumps({"ok": True})


def _make_app(tmp_path: Path) -> Any:
    cfg = DaemonConfig(
        db_path=tmp_path / "phase19c.db",
        token_path=tmp_path / "phase19c.token",
        default_profile="primary",
        model_profiles={
            "primary": ModelProfile(model="local-primary", display_name="Primary Local"),
        },
        google_credentials_dir=tmp_path / "creds",
        github_credentials_dir=tmp_path / "creds",
    )
    return create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_NoopLLM(),  # type: ignore[arg-type]
        mcp_hub=_RecordingHub(),  # type: ignore[arg-type]
        api_token=TEST_TOKEN,
    )


def test_global_ws_events_broadcast_session_crud(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        # Unauthenticated /ws/events must reject with 4401.
        rejected = False
        try:
            with client.websocket_connect("/ws/events") as ws:
                ws.receive_json()
        except Exception:
            rejected = True
        assert rejected

        with client.websocket_connect(f"/ws/events?token={TEST_TOKEN}") as ws:
            # Heartbeat ping/pong
            ws.send_text(json.dumps({"type": "ping"}))
            assert ws.receive_json() == {"type": "pong"}

            r_create = client.post(
                "/sessions",
                headers=AUTH_HEADERS,
                json={"title": "Sync Test"},
            )
            assert r_create.status_code == 201
            sid = r_create.json()["id"]

            ev_created = ws.receive_json()
            assert ev_created["type"] == "session_created"
            assert ev_created["session"]["id"] == sid
            assert ev_created["session"]["workspace_exists"] is None

            r_patch = client.patch(
                f"/sessions/{sid}",
                headers=AUTH_HEADERS,
                json={"title": "Sync Test Renamed"},
            )
            assert r_patch.status_code == 200
            ev_updated = ws.receive_json()
            assert ev_updated["type"] == "session_updated"
            assert ev_updated["session"]["title"] == "Sync Test Renamed"

            r_del = client.delete(f"/sessions/{sid}", headers=AUTH_HEADERS)
            assert r_del.status_code == 200
            ev_deleted = ws.receive_json()
            assert ev_deleted["type"] == "session_deleted"
            assert ev_deleted["session_id"] == sid


def test_session_response_workspace_exists_states(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    proj = tmp_path / "calculator"
    proj.mkdir()

    with TestClient(app) as client:
        # Unbound session -> None
        r_unbound = client.post("/sessions", headers=AUTH_HEADERS, json={"title": "Unbound"})
        assert r_unbound.status_code == 201
        assert r_unbound.json()["workspace_exists"] is None

        # Existing directory -> True
        r_bound = client.post(
            "/sessions",
            headers=AUTH_HEADERS,
            json={"title": "Bound", "workspace_path": str(proj)},
        )
        assert r_bound.status_code == 201
        sid = r_bound.json()["id"]
        assert r_bound.json()["workspace_exists"] is True

        # Remove directory -> GET list and detail both report False
        proj.rmdir()
        r_list = client.get("/sessions", headers=AUTH_HEADERS)
        assert r_list.status_code == 200
        match = next(s for s in r_list.json() if s["id"] == sid)
        assert match["workspace_exists"] is False

        r_detail = client.get(f"/sessions/{sid}", headers=AUTH_HEADERS)
        assert r_detail.status_code == 200
        assert r_detail.json()["workspace_exists"] is False


def test_coding_tools_fail_fast_when_workspace_directory_missing(tmp_path: Path) -> None:
    db = Database(tmp_path / "guard.db")
    hub = _RecordingHub()
    policy = PolicyEngine(home_dir=tmp_path, repo_root=tmp_path)
    cfg = DaemonConfig(
        db_path=tmp_path / "guard.db",
        token_path=tmp_path / "guard.token",
        default_profile="primary",
        model_profiles={"primary": ModelProfile(model="local-primary")},
        google_credentials_dir=tmp_path / "creds",
        github_credentials_dir=tmp_path / "creds",
    )
    orch = AgentOrchestrator(
        config=cfg,
        db=db,
        llm_client=_NoopLLM(),  # type: ignore[arg-type]
        mcp_hub=hub,  # type: ignore[arg-type]
        policy=policy,
    )
    orch.coding_policy_store = CodingPolicyStore(tmp_path)

    missing_ws = tmp_path / "deleted-calculator"
    sess = db.create_session(
        "Deleted Workspace",
        model_profile="primary",
        coding_mode="code",
        workspace_path=str(missing_ws),
        workspace_trusted=True,
    )

    for tool_name, tool_args in (
        ("coding.code_read", {"path": "main.py"}),
        ("coding.code_write", {"path": "main.py", "content": "x = 1"}),
        ("coding.code_run", {"command": "ls"}),
    ):
        action, payload, _preview = orch._evaluate_coding_gate(
            tool_name,
            tool_args,
            session_id=sess.id,
        )
        assert action == "deny"
        assert payload is not None
        assert payload["ok"] is False
        assert payload["code"] == "workspace_missing"
        assert "no longer exists on disk" in payload["error"]

    # Defense-in-depth on _execute_coding_tool_tracked: never invokes mcp_hub / bwrap.
    raw = asyncio.run(
        orch._execute_coding_tool_tracked(
            "coding.code_run",
            {"command": "pwd"},
            session_id=sess.id,
            run_id="run-1",
            decision_label="auto_allowed",
            on_event=None,
        )
    )
    parsed = json.loads(raw)
    assert parsed["ok"] is False
    assert parsed["code"] == "workspace_missing"
    assert "no longer exists on disk" in parsed["error"]
    assert hub.calls == []
