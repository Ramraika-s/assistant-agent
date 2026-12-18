"""Hermetic unit, API, and CLI tests for Phase C Web-LLM live diagnostics."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from assistant_agent.api.app import create_app
from assistant_agent.config import DaemonConfig
from assistant_agent.web_llm.chrome_manager import ChromeManager
from assistant_agent.web_llm.diagnostics import (
    WebLlmDiagnosticsConflictError,
    run_web_llm_diagnostics,
)
from assistant_agent.web_llm.driver import (
    WebLlmDriver,
    WebLlmDriverError,
    WebLlmQueryResult,
)
from assistant_agent.web_llm.registry import WebLlmRegistry, WebLlmSiteId

TEST_API_TOKEN = "test-web-llm-diag-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}


def _load_smoke_module() -> Any:
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "smoke_web_llm.py"
    spec = importlib.util.spec_from_file_location("smoke_web_llm_under_test", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class _StubHub:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {}

    def list_openai_tools(
        self, allowed_canonical_names: set[str] | None = None
    ) -> list[dict[str, Any]]:
        return []


class _FakeDiagDriver(WebLlmDriver):
    def __init__(
        self,
        *,
        runtime_dir: Path,
        registry: WebLlmRegistry,
        chrome_manager: ChromeManager,
        responder: Any = None,
    ) -> None:
        super().__init__(
            runtime_dir=runtime_dir,
            registry=registry,
            chrome_manager=chrome_manager,
        )
        self._responder = responder
        self._fake_open = False
        self._fake_active_tabs = 0
        self.close_browser_calls = 0
        self.queries: list[tuple[str, WebLlmSiteId | None]] = []

    @property
    def is_browser_open(self) -> bool:
        return self._fake_open

    @property
    def active_tabs(self) -> int:
        return self._fake_active_tabs

    async def close_browser(self) -> bool:
        self.close_browser_calls += 1
        was_open = self._fake_open
        self._fake_open = False
        return was_open

    async def aclose(self) -> None:
        await self.close_browser()

    async def query(
        self,
        prompt: str,
        *,
        preferred_site: WebLlmSiteId | None = None,
    ) -> WebLlmQueryResult:
        self.queries.append((prompt, preferred_site))
        self._fake_open = True
        if self._responder is not None:
            res = self._responder(prompt, preferred_site)
            if asyncio.iscoroutine(res):
                return await res
            return res
        site = preferred_site or self.registry.get_config().default_provider
        return WebLlmQueryResult(
            site=site,
            content=f"ok({site}): {prompt}",
            latency_ms=25,
            url=self.registry.get_config().providers[site].url,
        )


def _setup_env(
    tmp_path: Path,
    *,
    enabled: bool = True,
    chrome_installed: bool = True,
    chrome_initialized: bool = True,
    needs_chrome_init: bool = False,
    responder: Any = None,
) -> tuple[Path, WebLlmRegistry, ChromeManager, _FakeDiagDriver]:
    runtime_dir = tmp_path / "runtime"
    reg = WebLlmRegistry(runtime_dir / "credentials" / "web_llm.json")
    reg.update_settings(enabled=enabled, default_provider="gemini")
    if chrome_initialized:
        reg.mark_complete_init()
    if needs_chrome_init:
        reg.mark_open_init()

    fake_chrome = tmp_path / "bin" / "google-chrome"
    if chrome_installed:
        fake_chrome.parent.mkdir(parents=True, exist_ok=True)
        fake_chrome.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake_chrome.chmod(0o755)

    cm = ChromeManager(
        repo_root=tmp_path,
        runtime_dir=runtime_dir,
        registry=reg,
        system_chrome_paths=(fake_chrome,) if chrome_installed else (tmp_path / "missing",),
        which_fn=lambda _name: None,
    )
    driver = _FakeDiagDriver(
        runtime_dir=runtime_dir,
        registry=reg,
        chrome_manager=cm,
        responder=responder,
    )
    return runtime_dir, reg, cm, driver


def _make_app_cfg(tmp_path: Path) -> DaemonConfig:
    runtime_dir = tmp_path / "runtime"
    return DaemonConfig(
        db_path=runtime_dir / "assistant.db",
        token_path=runtime_dir / "daemon.token",
        custom_mcps_path=runtime_dir / "custom_mcps.json",
        skills_dir=tmp_path / "skills",
        data_dir=tmp_path / "data",
        uploads_dir=runtime_dir / "uploads",
        google_credentials_dir=runtime_dir / "credentials",
        github_credentials_dir=runtime_dir / "credentials",
    )


def _all_pass_responder(prompt: str, preferred_site: WebLlmSiteId | None) -> WebLlmQueryResult:
    if "14 x 26" in prompt and "Recent conversation" not in prompt:
        site = preferred_site or "gemini"
        return WebLlmQueryResult(
            site=site,
            content="14 x 26 equals 364.",
            latency_ms=110,
            url=f"https://{site}.example",
        )
    if "KV caching" in prompt:
        site = preferred_site or "gemini"
        return WebLlmQueryResult(
            site=site,
            content=(
                "KV caching stores past key vectors $K_{1:t}$ so each new query $Q_t$ avoids "
                "recomputing prior attention projections across every decoding step."
            ),
            latency_ms=180,
            url=f"https://{site}.example",
        )
    if "Now add 36" in prompt:
        return WebLlmQueryResult(
            site="gemini",
            content="Adding 36 to 364 gives 400.",
            latency_ms=95,
            url="https://gemini.google.com/app",
        )
    if "9 x 9" in prompt:
        return WebLlmQueryResult(
            site="gemini",
            content="9 x 9 is 81.",
            latency_ms=90,
            url="https://gemini.google.com/app",
        )
    raise AssertionError(f"Unexpected prompt: {prompt}")


@pytest.mark.anyio
async def test_run_web_llm_diagnostics_all_pass_and_relaunch(tmp_path: Path) -> None:
    _rt, _reg, _cm, driver = _setup_env(tmp_path, responder=_all_pass_responder)

    report = await run_web_llm_diagnostics(driver, include_relaunch=True, close_browser_after=True)

    assert report["ok"] is True
    assert report["error"] is None
    assert report["passed"] == 5
    assert report["failover_passed"] == 0
    assert report["failed"] == 0
    assert report["skipped"] == 0
    assert [c["id"] for c in report["checks"]] == [
        "chatgpt_arithmetic",
        "chatgpt_latex",
        "gemini_arithmetic",
        "gemini_latex",
        "multiturn_and_relaunch",
    ]
    assert all(c["status"] == "pass" for c in report["checks"])
    assert len(driver.queries) == 6
    # Close called once for relaunch inside check 5, and once in finally
    assert driver.close_browser_calls == 2
    assert driver.is_browser_open is False
    assert report["status"]["browser_open"] is False


@pytest.mark.anyio
async def test_run_web_llm_diagnostics_gemini_failover_pass(tmp_path: Path) -> None:
    def responder(prompt: str, preferred_site: WebLlmSiteId | None) -> WebLlmQueryResult:
        if preferred_site == "gemini" and "14 x 26" in prompt:
            return WebLlmQueryResult(
                site="chatgpt",
                content="364",
                latency_ms=130,
                url="https://chatgpt.com",
                failover_attempts=("gemini: transient site error reply (Something went wrong)",),
            )
        if preferred_site == "gemini" and "KV caching" in prompt:
            return WebLlmQueryResult(
                site="chatgpt",
                content=(
                    "KV caching reuses cached $K_{1:t}$ states when attending with $Q_t$ during "
                    "autoregressive token generation."
                ),
                latency_ms=150,
                url="https://chatgpt.com",
                failover_attempts=("gemini: cooling_down",),
            )
        return _all_pass_responder(prompt, preferred_site)

    _rt, _reg, _cm, driver = _setup_env(tmp_path, responder=responder)
    report = await run_web_llm_diagnostics(driver, include_relaunch=False, close_browser_after=True)

    assert report["ok"] is True
    assert report["passed"] == 3
    assert report["failover_passed"] == 2
    assert report["failed"] == 0
    by_id = {c["id"]: c for c in report["checks"]}
    assert by_id["gemini_arithmetic"]["status"] == "failover_pass"
    assert by_id["gemini_arithmetic"]["actual_site"] == "chatgpt"
    assert by_id["gemini_arithmetic"]["failover_attempts"]
    assert by_id["gemini_latex"]["status"] == "failover_pass"
    assert by_id["gemini_latex"]["actual_site"] == "chatgpt"


@pytest.mark.anyio
async def test_run_web_llm_diagnostics_failures_mark_ok_false(tmp_path: Path) -> None:
    def bad_responder(prompt: str, preferred_site: WebLlmSiteId | None) -> WebLlmQueryResult:
        if preferred_site == "chatgpt" and "14 x 26" in prompt:
            return WebLlmQueryResult(
                site="chatgpt",
                content="364\nChatGPT can make mistakes. Check important info.",
                latency_ms=50,
                url="https://chatgpt.com",
            )
        if preferred_site == "chatgpt" and "KV caching" in prompt:
            return WebLlmQueryResult(
                site="chatgpt",
                content="KV caching uses Q Q_t and K K_{1:t} to speed up decoding.",
                latency_ms=60,
                url="https://chatgpt.com",
            )
        if preferred_site == "gemini" and "14 x 26" in prompt:
            raise WebLlmDriverError("gemini: prompt textbox not found")
        if preferred_site == "gemini" and "KV caching" in prompt:
            return WebLlmQueryResult(
                site="gemini",
                content="KV caching stores keys. Opens in a new window",
                latency_ms=70,
                url="https://gemini.google.com/app",
            )
        return WebLlmQueryResult(
            site="gemini",
            content="I did not catch the previous number.",
            latency_ms=40,
            url="https://gemini.google.com/app",
        )

    _rt, _reg, _cm, driver = _setup_env(tmp_path, responder=bad_responder)
    report = await run_web_llm_diagnostics(driver, include_relaunch=True, close_browser_after=True)

    assert report["ok"] is False
    assert report["failed"] == 5
    assert report["passed"] == 0
    assert all(c["status"] == "fail" and c["error"] for c in report["checks"])
    assert driver.close_browser_calls == 1
    assert driver.is_browser_open is False


@pytest.mark.anyio
async def test_run_web_llm_diagnostics_refuses_when_disabled_or_uninitialized(
    tmp_path: Path,
) -> None:
    _, _, _, d_disabled = _setup_env(tmp_path / "d1", enabled=False)
    r_disabled = await run_web_llm_diagnostics(d_disabled)
    assert r_disabled["ok"] is False
    assert "disabled" in (r_disabled["error"] or "").lower()
    assert r_disabled["checks"] == []
    assert d_disabled.queries == []

    _, _, _, d_missing = _setup_env(tmp_path / "d2", enabled=True, chrome_installed=False)
    r_missing = await run_web_llm_diagnostics(d_missing)
    assert r_missing["ok"] is False
    assert "not installed" in (r_missing["error"] or "").lower()
    assert d_missing.queries == []

    _, _, _, d_uninit = _setup_env(
        tmp_path / "d3",
        enabled=True,
        chrome_installed=True,
        chrome_initialized=False,
        needs_chrome_init=True,
    )
    r_uninit = await run_web_llm_diagnostics(d_uninit)
    assert r_uninit["ok"] is False
    assert "initialization" in (r_uninit["error"] or "").lower()
    assert d_uninit.queries == []


@pytest.mark.anyio
async def test_real_driver_close_browser_returns_bool_and_allows_relaunch(tmp_path: Path) -> None:
    class _FakePage:
        def __init__(self, url: str = "about:blank") -> None:
            self.url = url
            self._closed = False

        def is_closed(self) -> bool:
            return self._closed

        async def goto(self, url: str, **_kwargs: Any) -> None:
            self.url = url

        async def close(self) -> None:
            self._closed = True

    class _FakeCtx:
        def __init__(self) -> None:
            self.pages = [_FakePage("about:blank")]
            self.closed = False
            self.close_calls = 0

        def is_closed(self) -> bool:
            return self.closed

        def on(self, *_args: Any) -> None:
            return None

        async def add_init_script(self, *_args: Any) -> None:
            return None

        async def new_page(self) -> _FakePage:
            p = _FakePage()
            self.pages.append(p)
            return p

        async def close(self) -> None:
            self.close_calls += 1
            self.closed = True
            for p in self.pages:
                p._closed = True

    class _FakePlaywright:
        def __init__(self) -> None:
            self.contexts: list[_FakeCtx] = []
            self.stop_calls = 0
            self.chromium = self

        async def launch_persistent_context(self, **_kwargs: Any) -> _FakeCtx:
            ctx = _FakeCtx()
            self.contexts.append(ctx)
            return ctx

        async def stop(self) -> None:
            self.stop_calls += 1

    pws: list[_FakePlaywright] = []

    async def _pw_factory() -> _FakePlaywright:
        pw = _FakePlaywright()
        pws.append(pw)
        return pw

    runtime_dir, reg, cm, _ = _setup_env(tmp_path)
    driver = WebLlmDriver(
        runtime_dir=runtime_dir,
        registry=reg,
        chrome_manager=cm,
        playwright_factory=_pw_factory,
        idle_check_interval_seconds=60.0,
    )

    assert await driver.close_browser() is False
    ctx1 = await driver._ensure_context()
    assert driver.is_browser_open is True
    assert await driver.close_browser() is True
    assert driver.is_browser_open is False
    assert ctx1.close_calls == 1
    assert pws[0].stop_calls == 1
    assert await driver.close_browser() is False

    # Relaunches cleanly on next _ensure_context()
    ctx2 = await driver._ensure_context()
    assert ctx2 is not ctx1
    assert driver.is_browser_open is True
    await driver.aclose()


def test_web_llm_close_browser_and_diagnostics_endpoints(tmp_path: Path) -> None:
    _, reg, cm, driver = _setup_env(tmp_path, responder=_all_pass_responder)
    cfg = _make_app_cfg(tmp_path)
    hub = _StubHub()
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        mcp_hub=hub,  # type: ignore[arg-type]
        web_llm_registry=reg,
        web_llm_chrome_manager=cm,
        web_llm_driver=driver,
        enable_cloud_auto_sync=False,
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app) as client:
        # Initially closed
        r_close_0 = client.post("/web-llm/close-browser", headers=AUTH_HEADERS)
        assert r_close_0.status_code == 200
        assert r_close_0.json()["ok"] is True
        assert r_close_0.json()["closed"] is False
        assert r_close_0.json()["status"]["browser_open"] is False

        # Open via fake state and close via endpoint
        driver._fake_open = True
        r_close_1 = client.post("/web-llm/close-browser", headers=AUTH_HEADERS)
        assert r_close_1.status_code == 200
        assert r_close_1.json()["closed"] is True
        assert r_close_1.json()["status"]["browser_open"] is False

        # Empty body POST /web-llm/diagnostics defaults both flags to True
        r_diag = client.post("/web-llm/diagnostics", headers=AUTH_HEADERS)
        assert r_diag.status_code == 200
        body = r_diag.json()
        assert body["ok"] is True
        assert body["passed"] == 5
        assert len(body["checks"]) == 5
        assert body["status"]["browser_open"] is False

        # Keep open + no relaunch
        r_diag_keep = client.post(
            "/web-llm/diagnostics",
            headers=AUTH_HEADERS,
            json={"include_relaunch": False, "close_browser_after": False},
        )
        assert r_diag_keep.status_code == 200
        assert r_diag_keep.json()["status"]["browser_open"] is True

        # Disabled guard returns structured ok=False cleanly
        reg.update_settings(enabled=False)
        r_diag_dis = client.post("/web-llm/diagnostics", headers=AUTH_HEADERS)
        assert r_diag_dis.status_code == 200
        assert r_diag_dis.json()["ok"] is False
        assert "disabled" in (r_diag_dis.json()["error"] or "").lower()


@pytest.mark.anyio
async def test_web_llm_diagnostics_409_overlap_guard(tmp_path: Path) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_responder(prompt: str, preferred_site: WebLlmSiteId | None) -> WebLlmQueryResult:
        entered.set()
        await release.wait()
        return _all_pass_responder(prompt, preferred_site)

    _, reg, cm, driver = _setup_env(tmp_path, responder=slow_responder)
    cfg = _make_app_cfg(tmp_path)
    hub = _StubHub()
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        mcp_hub=hub,  # type: ignore[arg-type]
        web_llm_registry=reg,
        web_llm_chrome_manager=cm,
        web_llm_driver=driver,
        enable_cloud_auto_sync=False,
        api_token=TEST_API_TOKEN,
    )

    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        task1 = asyncio.create_task(client.post("/web-llm/diagnostics", headers=AUTH_HEADERS))
        await entered.wait()

        with pytest.raises(WebLlmDiagnosticsConflictError):
            await run_web_llm_diagnostics(driver)

        resp2 = await client.post("/web-llm/diagnostics", headers=AUTH_HEADERS)
        assert resp2.status_code == 409
        assert "already running" in resp2.json()["detail"].lower()

        release.set()
        resp1 = await task1
        assert resp1.status_code == 200
        assert resp1.json()["ok"] is True


def test_smoke_web_llm_cli_formatting_and_exit_codes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    smoke = _load_smoke_module()
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    (runtime_dir / "daemon.token").write_text("cli-secret-token\n", encoding="utf-8")

    seen_requests: list[tuple[str, str, dict[str, Any] | None, str | None]] = []

    def handler_pass(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        seen_requests.append(
            (request.method, request.url.path, body, request.headers.get("authorization"))
        )
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/web-llm/diagnostics":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "error": None,
                    "started_at": "2026-12-18T00:00:00+00:00",
                    "finished_at": "2026-12-18T00:00:05+00:00",
                    "duration_ms": 5000,
                    "passed": 4,
                    "failover_passed": 1,
                    "failed": 0,
                    "skipped": 0,
                    "checks": [
                        {
                            "id": "chatgpt_arithmetic",
                            "label": "ChatGPT Arithmetic",
                            "target_site": "chatgpt",
                            "actual_site": "chatgpt",
                            "status": "pass",
                            "latency_ms": 1100,
                            "snippet": "364",
                            "failover_attempts": [],
                            "error": None,
                        },
                        {
                            "id": "gemini_arithmetic",
                            "label": "Gemini Arithmetic",
                            "target_site": "gemini",
                            "actual_site": "chatgpt",
                            "status": "failover_pass",
                            "latency_ms": 1900,
                            "snippet": "364",
                            "failover_attempts": ["gemini: transient error"],
                            "error": None,
                        },
                    ],
                    "status": {"browser_open": False},
                },
            )
        return httpx.Response(404, json={"detail": "not found"})

    payload = smoke.run_via_daemon(
        daemon_url="http://127.0.0.1:8787",
        runtime_dir=runtime_dir,
        include_relaunch=False,
        close_browser_after=False,
        transport=httpx.MockTransport(handler_pass),
    )
    assert payload["ok"] is True
    assert seen_requests[0][:2] == ("GET", "/health")
    assert seen_requests[1] == (
        "POST",
        "/web-llm/diagnostics",
        {"include_relaunch": False, "close_browser_after": False},
        "Bearer cli-secret-token",
    )

    rc_ok = smoke.main(
        ["--runtime-dir", str(runtime_dir), "--no-relaunch", "--keep-open"],
        daemon_runner=lambda **_kw: payload,
    )
    out_ok = capsys.readouterr().out
    assert rc_ok == 0
    assert "PASS" in out_ok
    assert "FAILOVER" in out_ok
    assert "gemini->chatgpt" in out_ok

    rc_fail = smoke.main(
        ["--runtime-dir", str(runtime_dir), "--json"],
        daemon_runner=lambda **_kw: {
            "ok": False,
            "error": None,
            "passed": 0,
            "failover_passed": 0,
            "failed": 1,
            "skipped": 0,
            "duration_ms": 200,
            "checks": [
                {
                    "id": "chatgpt_arithmetic",
                    "status": "fail",
                    "target_site": "chatgpt",
                    "actual_site": None,
                    "latency_ms": 200,
                    "snippet": "",
                    "failover_attempts": [],
                    "error": "boom",
                }
            ],
        },
    )
    out_fail_json = capsys.readouterr().out
    assert rc_fail == 1
    assert json.loads(out_fail_json)["ok"] is False

    # Standalone mode must never modify or create runtime/credentials/*
    creds_dir = runtime_dir / "credentials"
    assert not creds_dir.exists()
    rc_standalone = asyncio.run(
        smoke.run_standalone(
            repo_root=tmp_path,
            runtime_dir=runtime_dir,
            driver_factory=lambda reg, cm, rd: _FakeDiagDriver(
                runtime_dir=rd,
                registry=reg,
                chrome_manager=cm,
                responder=_all_pass_responder,
            ),
        )
    )
    assert rc_standalone["ok"] is False  # disabled in default temp registry
    assert not creds_dir.exists()
