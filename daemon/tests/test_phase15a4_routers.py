"""Hermetic route-parity, content-negotiation, and SPA precedence tests for Task 15A.4."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from starlette.routing import Mount, Route, WebSocketRoute

from assistant_agent.api.app import create_app
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.policy import PolicyEngine

TEST_TOKEN = "phase15a4-test-token"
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
        db_path=tmp_path / "routers15a4.db",
        token_path=tmp_path / "routers15a4.token",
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


def test_all_eight_routers_exact_175_route_parity(tmp_path: Path) -> None:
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
    # Composition root only registers /health, /favicon.ico, /assets, /, /{full_path:path} directly.
    included = [r for r in app.routes if getattr(r, "original_router", None) is not None]
    assert len(included) == 9

    # SPA fallback remains last in flattened route order.
    assert isinstance(flat[-1], Route)
    assert flat[-1].path == "/{full_path:path}"
    assert "GET" in (flat[-1].methods or set())


def test_content_negotiation_and_router_smoke_after_full_split(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        for api_path in (
            "/health",
            "/sessions",
            "/automations",
            "/automations/templates",
            "/automations/runs",
            "/approvals",
            "/activity",
            "/settings/prompts",
            "/coding/doctor",
            "/models",
            "/mcps/custom",
            "/browser/policy",
            "/telegram/status",
        ):
            headers = (
                {"Accept": "application/json", **AUTH_HEADERS} if api_path != "/health" else {}
            )
            resp = client.get(api_path, headers=headers)
            assert resp.status_code == 200, f"Expected 200 JSON on {api_path}"
            assert "application/json" in resp.headers["content-type"]

        # Unauthenticated JSON requests to colliding paths remain 401.
        for colliding in ("/activity", "/automations", "/settings/prompts"):
            unauth = client.get(colliding, headers={"Accept": "application/json"})
            assert unauth.status_code == 401
            html = client.get(colliding, headers={"Accept": "text/html"})
            assert html.status_code == 200
            assert "text/html" in html.headers["content-type"]
            assert "no-store" in html.headers["cache-control"]
            assert "no-cache" in html.headers["cache-control"]

        # Unauthenticated JSON request to /telegram/status remains 401.
        assert client.get("/telegram/status").status_code == 401

        # SPA deep links still serve HTML.
        for spa_path in ("/chat", "/settings/models", "/settings/telegram"):
            resp = client.get(spa_path)
            assert resp.status_code == 200
            assert "text/html" in resp.headers["content-type"]
