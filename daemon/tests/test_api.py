"""Hermetic FastAPI HTTP & WebSocket API tests using TestClient and tmp_path."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from assistant_agent.api import create_app
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse, LLMToolCall, LocalLLMUnavailableError
from assistant_agent.mcp import canonical_to_wire_name
from assistant_agent.policy import PolicyEngine

TEST_API_TOKEN = "test-daemon-api-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}


class ScriptedLLM:
    def __init__(
        self,
        responses: list[LLMResponse | Exception],
        *,
        reachable: bool = True,
    ) -> None:
        self._responses = list(responses)
        self.reachable = reachable

    async def health_check(self) -> bool:
        return self.reachable

    async def chat_completion(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 2048,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        if not self._responses:
            raise AssertionError("ScriptedLLM has no remaining responses")
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def vision_completion(
        self,
        *,
        prompt: str,
        image_data_uri: str,
        profile: ModelProfile | None = None,
        max_tokens: int = 512,
    ) -> dict[str, Any]:
        if not self.reachable:
            raise LocalLLMUnavailableError("vision llm unreachable")
        return {
            "content": "Solid red PNG image.",
            "model": "vision",
            "usage": {"total_tokens": 18},
        }


class StubMCPHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {"fedora_sys": 8, "dev_ops": 8}

    def list_openai_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("fedora_sys.disk_usage"),
                    "description": "Inspect disk usage.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("dev_ops.git_commit"),
                    "description": "Commit repo changes.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        ]

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        self.calls.append((canonical_name, dict(arguments)))
        if canonical_name == "fedora_sys.disk_usage":
            return '{"ok": true, "free_gib": 99.1}'
        if canonical_name == "dev_ops.git_commit":
            if arguments.get("dry_run"):
                return '{"ok": true, "dry_run": true, "command_preview": "git commit"}'
            return '{"ok": true, "dry_run": false}'
        return '{"ok": true}'


def test_http_endpoints_tier0_and_tier1_approval_roundtrip(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "api.db")
    llm = ScriptedLLM(
        [
            # Turn 1: Tier 0 disk_usage
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="c1",
                        name="fedora_sys__disk_usage",
                        arguments_raw='{"path": "/"}',
                    ),
                ),
                model="fast",
                usage={},
            ),
            LLMResponse(
                content="99.1 GiB free on /.",
                reasoning_content=None,
                tool_calls=(),
                model="fast",
                usage={},
            ),
            # Turn 2: Tier 1 git_commit -> approval -> follow-up summary
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="c2",
                        name="dev_ops__git_commit",
                        arguments_raw='{"repo_path": "/tmp/r", "message": "init"}',
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Committed after approval.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )
    hub = StubMCPHub()
    app = create_app(
        config=cfg,
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=hub,  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        health = client.get("/health")
        assert health.status_code == 200
        hdata = health.json()
        assert hdata["llm_reachable"] is True
        assert hdata["mcp_servers"] == {"fedora_sys": 8, "dev_ops": 8}

        models = client.get("/models")
        assert models.status_code == 200
        assert {m["name"] for m in models.json()} == {"primary", "primary_deep", "fast", "vision"}

        sess_resp = client.post("/sessions", json={"title": "API Test", "model_profile": "fast"})
        assert sess_resp.status_code == 201
        sid = sess_resp.json()["id"]

        assert len(client.get("/sessions").json()) == 1

        chat1 = client.post(
            f"/sessions/{sid}/chat",
            json={"content": "Check disk", "reasoning_effort": "off"},
        )
        assert chat1.status_code == 200
        assert chat1.json()["status"] == "completed"
        assert "99.1 GiB" in chat1.json()["assistant_message"]["content"]

        chat2 = client.post(
            f"/sessions/{sid}/chat",
            json={"content": "Commit", "model_profile": "primary"},
        )
        assert chat2.status_code == 200
        assert chat2.json()["status"] == "awaiting_approval"
        ap_id = chat2.json()["pending_approvals"][0]["id"]

        pending = client.get("/approvals?status=pending").json()
        assert [p["id"] for p in pending] == [ap_id]

        resolved = client.post(
            f"/approvals/{ap_id}/resolve",
            json={"decision": "approved", "approved_by": "web-ui"},
        )
        assert resolved.status_code == 200
        assert resolved.json()["approval"]["status"] == "approved"
        assert "Committed" in resolved.json()["assistant_message"]["content"]

        msgs = client.get(f"/sessions/{sid}/messages").json()
        assert len(msgs) >= 4

        audits = client.get(f"/audit?session_id={sid}&limit=50").json()
        assert len(audits) == 2

        sys_tools = client.get("/system/tools").json()
        groups = {s["server"]: s for s in sys_tools["servers"]}
        assert "memory" in groups
        assert {t["canonical_name"] for t in groups["memory"]["tools"]} == {
            "memory.search",
            "memory.save",
            "memory.forget",
        }
        prof = client.get("/profile").json()
        assert prof["memory_enabled"] is True


def test_chat_returns_503_when_local_llm_unreachable(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "down.db")
    llm = ScriptedLLM([LocalLLMUnavailableError("connection refused")], reachable=False)
    app = create_app(
        config=cfg,
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=StubMCPHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        assert client.get("/health").json()["llm_reachable"] is False
        sid = client.post("/sessions", json={"title": "Down Test"}).json()["id"]
        resp = client.post(f"/sessions/{sid}/chat", json={"content": "hello"})
        assert resp.status_code == 503


def test_websocket_chat_and_approval_events(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "ws.db")
    llm = ScriptedLLM(
        [
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="ws_c1",
                        name="dev_ops__git_commit",
                        arguments_raw='{"repo_path": "/tmp/r", "message": "ws"}',
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="WS commit done.",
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
        mcp_hub=StubMCPHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        sid = client.post("/sessions", json={"title": "WS Test"}).json()["id"]
        with client.websocket_connect(f"/ws/sessions/{sid}?token={TEST_API_TOKEN}") as ws:

            def _next_ev() -> dict[str, Any]:
                while True:
                    ev = ws.receive_json()
                    if ev.get("type") not in {"run_started", "run_finished"}:
                        return ev

            ws.send_json({"type": "chat", "content": "Commit via WS"})
            ev1 = _next_ev()
            assert ev1["type"] == "turn_started"
            ev_started = _next_ev()
            assert ev_started["type"] == "tool_call_started"
            assert ev_started["tool_name"] == "dev_ops.git_commit"
            ev_finished = _next_ev()
            assert ev_finished["type"] == "tool_call_finished"
            assert ev_finished["status"] == "awaiting_approval"
            ev2 = _next_ev()
            assert ev2["type"] == "tool_event"
            ev3 = _next_ev()
            assert ev3["type"] == "approval_required"
            ap_id = ev3["approval_id"]

            ws.send_json(
                {
                    "type": "resolve_approval",
                    "approval_id": ap_id,
                    "decision": "approved",
                    "approved_by": "ws-user",
                }
            )
            r1 = _next_ev()
            assert r1["type"] == "approval_resolved"
            assert r1["status"] == "approved"
            r2 = _next_ev()
            streamed_chunks: list[str] = []
            while r2["type"] == "content_chunk":
                streamed_chunks.append(r2["text"])
                r2 = _next_ev()
            assert streamed_chunks
            assert r2["type"] == "assistant_message"
            assert "WS commit done." in r2["content"]


def test_serves_static_web_ui_when_dist_exists(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "static_ok.db")
    dist_dir = tmp_path / "dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text(
        "<!doctype html><html><body>assistant-agent-ui</body></html>",
        encoding="utf-8",
    )
    (assets_dir / "bundle.js").write_text("console.log('ok');", encoding="utf-8")

    llm = ScriptedLLM([], reachable=True)
    app = create_app(
        config=cfg,
        static_dir=dist_dir,
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=StubMCPHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app) as client:
        root_resp = client.get("/")
        assert root_resp.status_code == 200
        assert "assistant-agent-ui" in root_resp.text

        asset_resp = client.get("/assets/bundle.js")
        assert asset_resp.status_code == 200
        assert "console.log('ok');" in asset_resp.text

        assert client.get("/health").status_code == 200
        assert client.get("/models").status_code == 200


def test_skips_static_mount_cleanly_when_dist_missing(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "static_missing.db")
    llm = ScriptedLLM([], reachable=True)
    app = create_app(
        config=cfg,
        static_dir=tmp_path / "missing_dist",
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=StubMCPHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app) as client:
        assert client.get("/").status_code == 404
        assert client.get("/health").status_code == 200
        assert client.get("/models").status_code == 200


def test_post_vision_inspect_endpoint_tiers_and_503(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    shots = repo / "runtime" / "screenshots"
    projects = home / "Projects"
    shots.mkdir(parents=True)
    projects.mkdir(parents=True)

    shot_png = shots / "ok.png"
    shot_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    elevated_png = projects / "pic.png"
    elevated_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x11" * 16)
    txt_file = shots / "bad.txt"
    txt_file.write_text("nope", encoding="utf-8")

    cfg = DaemonConfig(db_path=tmp_path / "vision_api.db")
    policy = PolicyEngine(home_dir=home, repo_root=repo)
    app = create_app(
        config=cfg,
        repo_root=repo,
        policy=policy,
        llm_client=ScriptedLLM([], reachable=True),  # type: ignore[arg-type]
        mcp_hub=StubMCPHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        ok_resp = client.post(
            "/vision/inspect",
            json={"path": "runtime/screenshots/ok.png", "prompt": "What color?"},
        )
        assert ok_resp.status_code == 200
        ok_data = ok_resp.json()
        assert ok_data["status"] == "completed"
        assert ok_data["model_profile"] == "vision"
        assert ok_data["analysis"] == "Solid red PNG image."

        el_resp = client.post("/vision/inspect", json={"path": str(elevated_png)})
        assert el_resp.status_code == 200
        el_data = el_resp.json()
        assert el_data["status"] == "approval_required"
        assert el_data["analysis"] is None

        deny_resp = client.post("/vision/inspect", json={"path": str(txt_file)})
        assert deny_resp.status_code == 403

    down_app = create_app(
        config=DaemonConfig(db_path=tmp_path / "vision_down.db"),
        repo_root=repo,
        policy=policy,
        llm_client=ScriptedLLM([], reachable=False),  # type: ignore[arg-type]
        mcp_hub=StubMCPHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )
    with TestClient(down_app, headers=AUTH_HEADERS) as down_client:
        resp_503 = down_client.post(
            "/vision/inspect",
            json={"path": "runtime/screenshots/ok.png"},
        )
        assert resp_503.status_code == 503


def test_session_rename_delete_preserves_audit_log_and_favicon(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "sess_crud.db")
    llm = ScriptedLLM(
        [
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="c1",
                        name="fedora_sys__disk_usage",
                        arguments_raw='{"path": "/"}',
                    ),
                ),
                model="fast",
                usage={},
            ),
            LLMResponse(
                content="Disk ok.",
                reasoning_content=None,
                tool_calls=(),
                model="fast",
                usage={},
            ),
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="c2",
                        name="dev_ops__git_commit",
                        arguments_raw='{"repo_path": "/tmp/r", "message": "x"}',
                    ),
                ),
                model="primary",
                usage={},
            ),
        ]
    )
    app = create_app(
        config=cfg,
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=StubMCPHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        assert client.get("/favicon.ico").status_code == 204

        created = client.post(
            "/sessions",
            json={"title": "Original Title", "model_profile": "fast"},
        )
        sid = created.json()["id"]

        # Rename validation & happy path
        assert client.patch(f"/sessions/{sid}", json={"title": ""}).status_code == 422
        assert client.patch(f"/sessions/{sid}", json={"title": "   "}).status_code == 422
        assert client.patch(f"/sessions/{sid}", json={"title": "x" * 121}).status_code == 422
        assert client.patch("/sessions/missing", json={"title": "Nope"}).status_code == 404

        renamed = client.patch(f"/sessions/{sid}", json={"title": "  Renamed Session  "})
        assert renamed.status_code == 200
        assert renamed.json()["title"] == "Renamed Session"

        # Generate audit rows + a pending approval on the session
        assert client.post(f"/sessions/{sid}/chat", json={"content": "disk"}).status_code == 200
        chat2 = client.post(
            f"/sessions/{sid}/chat", json={"content": "commit", "model_profile": "primary"}
        )
        assert chat2.status_code == 200
        assert chat2.json()["status"] == "awaiting_approval"
        assert len(client.get("/approvals?status=pending").json()) == 1

        audits_before = client.get("/audit").json()
        audit_ids_before = [a["id"] for a in audits_before]
        assert len(audit_ids_before) == 2

        # Delete session: removes session, messages, and pending approval; preserves audit_log!
        deleted = client.delete(f"/sessions/{sid}")
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted": True, "session_id": sid}

        assert client.get(f"/sessions/{sid}/messages").status_code == 404
        assert client.delete(f"/sessions/{sid}").status_code == 404
        assert client.get("/approvals?status=pending").json() == []

        audits_after = client.get("/audit").json()
        assert [a["id"] for a in audits_after] == audit_ids_before
        assert all(a["session_id"] is None for a in audits_after)
