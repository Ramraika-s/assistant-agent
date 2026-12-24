"""Hermetic route-parity and SPA precedence tests for Task 15A.3 APIRouter split."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from starlette.routing import Mount, Route, WebSocketRoute

from assistant_agent.api.app import create_app
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.policy import PolicyEngine

TEST_TOKEN = "phase15a3-test-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_TOKEN}"}


class _NoopLLM:
    async def health_check(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


class _NoopHub:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {}

    def list_openai_tools(self) -> list[dict[str, Any]]:
        return []


def _flatten_routes(app: Any) -> list[Any]:
    flat: list[Any] = []
    for route in app.routes:
        orig = getattr(route, "original_router", None)
        if orig is not None:
            flat.extend(orig.routes)
        else:
            flat.append(route)
    return flat


def _make_app(tmp_path: Path) -> Any:
    dist_dir = tmp_path / "dist"
    (dist_dir / "assets").mkdir(parents=True)
    (dist_dir / "index.html").write_text(
        "<!doctype html><html><head></head><body><div id='root'></div></body></html>",
        encoding="utf-8",
    )
    cfg = DaemonConfig(
        db_path=tmp_path / "routers.db",
        token_path=tmp_path / "routers.token",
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
        static_dir=dist_dir,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_NoopLLM(),  # type: ignore[arg-type]
        mcp_hub=_NoopHub(),  # type: ignore[arg-type]
        api_token=TEST_TOKEN,
    )


def test_router_extraction_route_parity_and_no_duplicates(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    flat = _flatten_routes(app)

    seen: set[tuple[str, str, str]] = set()
    dups: list[tuple[str, str, str]] = []
    for route in flat:
        if isinstance(route, Route):
            for method in route.methods or ():
                if method in {"HEAD", "OPTIONS"}:
                    continue
                key = ("HTTP", method, route.path)
                if key in seen:
                    dups.append(key)
                seen.add(key)
        elif isinstance(route, WebSocketRoute):
            key = ("WS", "WS", route.path)
            if key in seen:
                dups.append(key)
            seen.add(key)
        elif isinstance(route, Mount):
            key = ("MOUNT", "MOUNT", route.path)
            if key in seen:
                dups.append(key)
            seen.add(key)

    assert dups == [], f"Duplicate routes detected: {dups}"
    assert len(flat) == 192

    expected = {
        # Coding router
        ("HTTP", "GET", "/coding/policy"),
        ("HTTP", "PATCH", "/coding/policy"),
        ("HTTP", "PATCH", "/coding/policy/protected"),
        ("HTTP", "GET", "/coding/history"),
        ("HTTP", "DELETE", "/coding/history"),
        ("HTTP", "GET", "/coding/changes"),
        ("HTTP", "POST", "/coding/changes/accept-all"),
        ("HTTP", "POST", "/coding/changes/revert-all"),
        ("HTTP", "POST", "/coding/changes/{change_id}/accept"),
        ("HTTP", "POST", "/coding/changes/{change_id}/revert"),
        ("HTTP", "GET", "/coding/doctor"),
        ("HTTP", "POST", "/coding/cache/clear"),
        ("HTTP", "GET", "/coding/checkpoints"),
        ("HTTP", "POST", "/coding/checkpoints/{turn_id}/restore"),
        ("HTTP", "POST", "/coding/generate-commit-message"),
        # Models / Cloud / Web-LLM / Orchestrator router
        ("HTTP", "GET", "/models"),
        ("HTTP", "GET", "/cloud/overview"),
        ("HTTP", "GET", "/cloud/presets"),
        ("HTTP", "POST", "/cloud/providers"),
        ("HTTP", "POST", "/cloud/sync"),
        ("HTTP", "GET", "/cloud/usage"),
        ("HTTP", "GET", "/web-llm/status"),
        ("HTTP", "PATCH", "/web-llm/settings"),
        ("HTTP", "GET", "/orchestrator/settings"),
        ("HTTP", "PATCH", "/orchestrator/settings"),
        # Connectors / MCPs / Browser router
        ("HTTP", "GET", "/connectors"),
        ("HTTP", "GET", "/mcps/custom"),
        ("HTTP", "POST", "/mcps/custom"),
        ("HTTP", "GET", "/mcps/google"),
        ("HTTP", "GET", "/mcps/github"),
        ("HTTP", "GET", "/browser/status"),
        ("HTTP", "GET", "/browser/policy"),
        ("HTTP", "POST", "/browser/doctor"),
        # Core routes remaining in app.py
        ("HTTP", "GET", "/settings/prompts/preview"),
        ("HTTP", "GET", "/health"),
        ("HTTP", "GET", "/sessions"),
        ("HTTP", "POST", "/sessions"),
        ("HTTP", "GET", "/automations"),
        ("HTTP", "POST", "/automations"),
        ("HTTP", "GET", "/automations/templates"),
        ("HTTP", "GET", "/automations/runs"),
        ("HTTP", "GET", "/automations/runs/{run_id}"),
        ("HTTP", "POST", "/automations/runs/{run_id}/stop"),
        ("HTTP", "POST", "/automations/runs/{run_id}/continue-in-chat"),
        ("HTTP", "GET", "/automations/{automation_id}"),
        ("HTTP", "PATCH", "/automations/{automation_id}"),
        ("HTTP", "DELETE", "/automations/{automation_id}"),
        ("HTTP", "POST", "/automations/{automation_id}/run"),
        ("HTTP", "GET", "/activity"),
        ("WS", "WS", "/ws/events"),
        ("WS", "WS", "/ws/sessions/{session_id}"),
        ("MOUNT", "MOUNT", "/assets"),
        ("HTTP", "GET", "/"),
        ("HTTP", "GET", "/{full_path:path}"),
    }
    missing = sorted(expected - seen)
    assert not missing, f"Missing expected routes: {missing}"


def test_spa_fallback_registered_last_and_api_wins(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    flat = _flatten_routes(app)

    assert isinstance(flat[-1], Route)
    assert flat[-1].path == "/{full_path:path}"
    assert "GET" in (flat[-1].methods or set())

    with TestClient(app) as client:
        for api_path in ("/coding/doctor", "/models", "/mcps/custom", "/browser/policy"):
            resp = client.get(api_path, headers=AUTH_HEADERS)
            assert resp.status_code == 200, f"Expected 200 JSON on {api_path}"
            assert "application/json" in resp.headers["content-type"]

        for spa_path in ("/chat", "/settings/models"):
            resp = client.get(spa_path)
            assert resp.status_code == 200
            assert "text/html" in resp.headers["content-type"]
            assert "no-store" in resp.headers["cache-control"]
            assert "no-cache" in resp.headers["cache-control"]
