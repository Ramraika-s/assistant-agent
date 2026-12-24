"""Security tests for loopback bearer auth, Host/Origin guards, and security headers."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from assistant_agent.api import create_app
from assistant_agent.api.auth import load_or_create_token
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse
from assistant_agent.policy import PolicyEngine


class _DummyLLM:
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
        return LLMResponse(
            content="ok",
            reasoning_content=None,
            tool_calls=(),
            model="fast",
            usage={},
        )

    async def vision_completion(
        self,
        *,
        prompt: str,
        image_data_uri: str,
        profile: ModelProfile | None = None,
        max_tokens: int = 512,
    ) -> dict[str, Any]:
        return {"content": "ok", "model": "vision", "usage": {}}


class _DummyHub:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {"fedora_sys": 8}

    def list_openai_tools(self) -> list[dict[str, Any]]:
        return []

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        return '{"ok": true}'


def test_load_or_create_token_sets_0600_and_persists(tmp_path: Path) -> None:
    token_path = tmp_path / "nested" / "daemon.token"
    token1 = load_or_create_token(token_path)
    assert len(token1) >= 32
    assert stat.S_IMODE(token_path.stat().st_mode) == 0o600

    # Widen permissions and confirm reload re-tightens to 0600 and preserves token.
    os.chmod(token_path, 0o644)
    token2 = load_or_create_token(token_path)
    assert token2 == token1
    assert stat.S_IMODE(token_path.stat().st_mode) == 0o600


def test_bearer_auth_required_on_http_and_websocket(tmp_path: Path) -> None:
    token_path = tmp_path / "daemon.token"
    cfg = DaemonConfig(db_path=tmp_path / "auth.db", token_path=token_path)
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_DummyLLM(),  # type: ignore[arg-type]
        mcp_hub=_DummyHub(),  # type: ignore[arg-type]
    )

    with TestClient(app) as client:
        token = load_or_create_token(token_path)
        auth_headers = {"Authorization": f"Bearer {token}"}

        # Public probes remain accessible without auth.
        assert client.get("/health").status_code == 200
        assert client.get("/models").status_code == 200
        fav = client.get("/favicon.ico")
        assert fav.status_code == 204
        assert fav.headers["x-content-type-options"] == "nosniff"

        # Unauthenticated protected endpoints return 401.
        assert client.post("/sessions", json={"title": "unauth"}).status_code == 401
        assert client.patch("/sessions/s1", json={"title": "unauth"}).status_code == 401
        assert client.delete("/sessions/s1").status_code == 401
        assert client.get("/sessions").status_code == 401
        assert client.get("/approvals").status_code == 401
        assert client.get("/audit").status_code == 401
        assert client.get("/activity").status_code == 401
        assert client.get("/activity/export").status_code == 401
        assert client.delete("/activity/a1").status_code == 401
        assert client.delete("/activity?older_than_days=30").status_code == 401
        assert (
            client.post("/vision/inspect", json={"path": "runtime/screenshots/a.png"}).status_code
            == 401
        )
        assert client.get("/sessions/s1/messages").status_code == 401
        assert client.get("/sessions/s1").status_code == 401
        assert client.get("/sessions/s1/context").status_code == 401
        assert client.post("/sessions/s1/compact", json={}).status_code == 401
        assert client.post("/sessions/s1/chat", json={"content": "hi"}).status_code == 401
        assert client.get("/settings/prompts").status_code == 401
        assert (
            client.put("/settings/prompts", json={"sections": {"persona": "x"}}).status_code == 401
        )
        assert client.post("/settings/prompts/reset", json={"section": None}).status_code == 401
        assert client.get("/profile").status_code == 401
        assert client.put("/profile", json={"display_name": "Alice"}).status_code == 401
        assert client.get("/system/tools").status_code == 401
        assert client.get("/memories").status_code == 401
        assert client.post("/memories", json={"content": "Prefer uv"}).status_code == 401
        assert client.patch("/memories/m1", json={"content": "Updated"}).status_code == 401
        assert client.delete("/memories/m1").status_code == 401
        assert client.post("/sessions/s1/summarize").status_code == 401
        assert (
            client.post(
                "/uploads/image",
                json={"filename": "a.png", "mime_type": "image/png", "data_base64": "AA=="},
            ).status_code
            == 401
        )
        assert (
            client.get("/uploads/image/00000000-0000-0000-0000-000000000000.png").status_code == 401
        )
        assert (
            client.post(
                "/approvals/ap1/resolve",
                json={"decision": "denied", "approved_by": "test"},
            ).status_code
            == 401
        )
        assert client.get("/ops/status").status_code == 401
        assert client.post("/ops/doctor").status_code == 401
        assert client.get("/ops/backups").status_code == 401
        assert client.post("/ops/backups", json={"keep": 7}).status_code == 401
        assert client.post("/ops/backups/backup_20261216_103548Z/verify").status_code == 401
        assert client.delete("/ops/backups/backup_20261216_103548Z").status_code == 401
        assert client.get("/ops/cleanup/preview").status_code == 401
        assert client.post("/ops/cleanup/apply", json={"days": 7}).status_code == 401
        assert client.post("/ops/sqlite/checkpoint").status_code == 401
        assert client.get("/ops/logs/daemon").status_code == 401
        assert client.post("/ops/audit/run").status_code == 401
        assert client.get("/ops/audit/status").status_code == 401
        assert client.get("/skills").status_code == 401
        assert client.post("/skills/reload").status_code == 401
        assert (
            client.post(
                "/skills",
                json={"slug": "demo-skill", "description": "Demo", "body": "# Demo"},
            ).status_code
            == 401
        )
        assert client.get("/skills/demo-skill").status_code == 401
        assert client.put("/skills/demo-skill", json={"description": "New"}).status_code == 401
        assert client.patch("/skills/demo-skill/toggle", json={"enabled": False}).status_code == 401
        assert client.delete("/skills/demo-skill").status_code == 401
        assert client.get("/data/files").status_code == 401
        assert client.get("/data/search?q=budget").status_code == 401
        assert client.post("/data/reindex").status_code == 401
        assert (
            client.post(
                "/data/upload",
                files={"file": ("a.txt", b"hello", "text/plain")},
            ).status_code
            == 401
        )
        assert client.delete("/data/files/docs/a.txt").status_code == 401
        assert client.get("/sessions/s1/workspace").status_code == 401
        assert (
            client.post(
                "/sessions/s1/attachments/file",
                files={"file": ("a.txt", b"hello", "text/plain")},
            ).status_code
            == 401
        )
        assert client.delete("/sessions/s1/attachments/att1").status_code == 401
        assert client.get("/workspace/attachments").status_code == 401
        assert client.delete("/workspace/attachments/att1").status_code == 401
        assert client.get("/workspace/repos").status_code == 401
        assert (
            client.post(
                "/workspace/repos/clone",
                json={"repo_url": "https://github.com/octocat/hello-world"},
            ).status_code
            == 401
        )
        assert client.post("/workspace/repos/r1/unshallow").status_code == 401
        assert client.delete("/sessions/s1/repos/r1").status_code == 401
        assert client.delete("/workspace/repos/r1").status_code == 401
        assert client.get("/connectors").status_code == 401
        assert (
            client.patch("/sessions/s1/skills", json={"pinned_skills": ["fedora-ops"]}).status_code
            == 401
        )
        assert client.get("/security/external-send").status_code == 401
        assert (
            client.put("/security/external-send/toggle", json={"enabled": True}).status_code == 401
        )
        assert client.post("/security/send-pin", json={"new_pin": "secret123"}).status_code == 401
        assert client.post("/security/send-pin/reset-polkit", json={}).status_code == 401
        assert client.get("/mcps/custom").status_code == 401
        assert (
            client.post(
                "/mcps/custom",
                json={"id": "my_mcp", "command": "/bin/true"},
            ).status_code
            == 401
        )
        assert client.put("/mcps/custom/my_mcp", json={"enabled": False}).status_code == 401
        assert client.post("/mcps/custom/my_mcp/reload").status_code == 401
        assert client.delete("/mcps/custom/my_mcp").status_code == 401
        assert client.get("/mcps/google").status_code == 401
        assert (
            client.post(
                "/mcps/google/client-secret",
                json={"installed": {"client_id": "id", "client_secret": "sec"}},
            ).status_code
            == 401
        )
        assert client.delete("/mcps/google/client-secret").status_code == 401
        assert client.post("/mcps/google/oauth/start", json={"name": "Personal"}).status_code == 401
        assert client.get("/mcps/google/oauth/status/sess-1").status_code == 401
        assert (
            client.patch("/mcps/google/accounts/personal", json={"name": "Work"}).status_code == 401
        )
        assert client.post("/mcps/google/accounts/personal/test").status_code == 401
        assert client.delete("/mcps/google/accounts/personal").status_code == 401
        assert client.get("/mcps/github").status_code == 401
        assert (
            client.post(
                "/mcps/github/accounts",
                json={"id": "personal", "name": "Personal", "token": "ghp_dummy123456"},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/mcps/github/accounts/import-gh",
                json={"id": "personal", "name": "Personal"},
            ).status_code
            == 401
        )
        assert (
            client.patch("/mcps/github/accounts/personal", json={"name": "Work"}).status_code == 401
        )
        assert (
            client.post(
                "/mcps/github/accounts/personal/token",
                json={"token": "ghp_rotated123456"},
            ).status_code
            == 401
        )
        assert client.post("/mcps/github/accounts/personal/test").status_code == 401
        assert client.delete("/mcps/github/accounts/personal").status_code == 401

        # Wrong bearer token returns 401.
        assert (
            client.post(
                "/sessions",
                json={"title": "bad"},
                headers={"Authorization": "Bearer wrong-token"},
            ).status_code
            == 401
        )

        # Valid bearer token succeeds.
        created = client.post("/sessions", json={"title": "authed"}, headers=auth_headers)
        assert created.status_code == 201
        sid = created.json()["id"]
        assert client.get("/sessions", headers=auth_headers).status_code == 200
        assert client.get(f"/sessions/{sid}/messages", headers=auth_headers).status_code == 200
        assert client.get("/audit", headers=auth_headers).status_code == 200
        assert client.get("/activity", headers=auth_headers).status_code == 200

        # WebSocket rejects missing or invalid token with 4401.
        with (
            pytest.raises(WebSocketDisconnect) as missing_exc,
            client.websocket_connect(f"/ws/sessions/{sid}"),
        ):
            pass
        assert missing_exc.value.code == 4401

        with (
            pytest.raises(WebSocketDisconnect) as invalid_exc,
            client.websocket_connect(f"/ws/sessions/{sid}?token=wrong-token"),
        ):
            pass
        assert invalid_exc.value.code == 4401

        # WebSocket accepts valid ?token=... query param or Authorization header.
        with client.websocket_connect(f"/ws/sessions/{sid}?token={token}") as ws_q:
            ws_q.send_json({"type": "chat", "content": "hello"})
            ev = ws_q.receive_json()
            if ev["type"] == "run_started":
                ev = ws_q.receive_json()
            assert ev["type"] == "turn_started"

        with client.websocket_connect(f"/ws/sessions/{sid}", headers=auth_headers) as ws_h:
            ws_h.send_json({"type": "chat", "content": "hello again"})
            ev = ws_h.receive_json()
            while ev["type"] in {"run_started", "run_finished"}:
                ev = ws_h.receive_json()
            assert ev["type"] == "turn_started"


def test_host_origin_rebinding_guard_and_security_headers(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "guard.db")
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_DummyLLM(),  # type: ignore[arg-type]
        mcp_hub=_DummyHub(),  # type: ignore[arg-type]
        api_token="guard-token",
    )

    with TestClient(app) as client:
        for bad_host in ("evil.com", "evil.example.com:8787", "127.0.0.1:9999"):
            resp = client.get("/health", headers={"Host": bad_host})
            assert resp.status_code == 403
            assert resp.headers["x-content-type-options"] == "nosniff"
            assert resp.headers["x-frame-options"] == "DENY"
            assert resp.headers["referrer-policy"] == "no-referrer"

        for ok_host in ("127.0.0.1:8787", "localhost:8787", "[::1]:8787"):
            resp = client.get("/health", headers={"Host": ok_host})
            assert resp.status_code == 200

        for bad_origin in ("https://evil.com", "http://127.0.0.1:9999", "http://192.168.1.5:8787"):
            resp = client.get("/health", headers={"Origin": bad_origin})
            assert resp.status_code == 403
            assert resp.headers["x-frame-options"] == "DENY"

        for ok_origin in (
            "http://127.0.0.1:8787",
            "http://localhost:8787",
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        ):
            resp = client.get("/health", headers={"Origin": ok_origin})
            assert resp.status_code == 200
            assert resp.headers["access-control-allow-origin"] == ok_origin

        with (
            pytest.raises(WebSocketDisconnect) as ws_origin_exc,
            client.websocket_connect(
                "/ws/sessions/s1?token=guard-token",
                headers={"Origin": "https://evil.com"},
            ),
        ):
            pass
        assert ws_origin_exc.value.code == 4403


def test_spa_root_injects_token_meta_and_security_headers(tmp_path: Path) -> None:
    dist_dir = tmp_path / "dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text(
        "<!doctype html><html><head><title>UI</title></head>"
        "<body><div id='root'></div></body></html>",
        encoding="utf-8",
    )
    (assets_dir / "bundle.js").write_text("console.log('ok');", encoding="utf-8")

    cfg = DaemonConfig(db_path=tmp_path / "spa.db")
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        static_dir=dist_dir,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_DummyLLM(),  # type: ignore[arg-type]
        mcp_hub=_DummyHub(),  # type: ignore[arg-type]
        api_token="spa-secret-token",
    )

    with TestClient(app) as client:
        root = client.get("/")
        assert root.status_code == 200
        assert '<meta name="assistant-token" content="spa-secret-token" />' in root.text
        assert root.headers["cache-control"] == "no-store"
        assert root.headers["x-content-type-options"] == "nosniff"
        assert root.headers["x-frame-options"] == "DENY"
        assert root.headers["referrer-policy"] == "no-referrer"

        asset = client.get("/assets/bundle.js")
        assert asset.status_code == 200
        assert asset.headers["x-content-type-options"] == "nosniff"
