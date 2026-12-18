"""Hermetic tests for Web-LLM DLP/PII, Tier 3 routing, @web_llm hybrid mode & profiles."""

from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from assistant_agent.agent import AgentOrchestrator
from assistant_agent.agent.prompts import DEFAULT_PROMPT_SECTIONS, compose_system_prompt
from assistant_agent.api import create_app
from assistant_agent.browser.client import AgentBrowserClient
from assistant_agent.browser.policy import BrowserPolicyStore
from assistant_agent.cloud import CloudProviderRegistry, CloudRouter
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse, LLMToolCall
from assistant_agent.mcp import canonical_to_wire_name
from assistant_agent.memory.dlp import clear_runtime_secrets
from assistant_agent.policy import PolicyEngine
from assistant_agent.storage import Database
from assistant_agent.web_llm import (
    BrowserProfileManager,
    WebLlmDriver,
    WebLlmNeedsHumanError,
    WebLlmQueryResult,
    WebLlmRegistry,
)

TEST_API_TOKEN = "test-web-llm-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}


@pytest.fixture(autouse=True)
def _clean_dlp() -> Any:
    clear_runtime_secrets()
    yield
    clear_runtime_secrets()


def _make_cfg(tmp_path: Path, name: str = "webllm") -> DaemonConfig:
    return DaemonConfig(
        db_path=tmp_path / "runtime" / f"{name}.db",
        token_path=tmp_path / "runtime" / "daemon.token",
        custom_mcps_path=tmp_path / "runtime" / "custom_mcps.json",
        skills_dir=tmp_path / "skills",
        data_dir=tmp_path / "data",
        uploads_dir=tmp_path / "runtime" / "uploads",
        google_credentials_dir=tmp_path / "runtime" / "credentials",
        github_credentials_dir=tmp_path / "runtime" / "credentials",
    )


class _FakeWebLlmDriver(WebLlmDriver):
    def __init__(
        self,
        *,
        runtime_dir: Path,
        registry: WebLlmRegistry,
        browser_client: AgentBrowserClient,
        responder: Any = None,
    ) -> None:
        super().__init__(
            runtime_dir=runtime_dir,
            registry=registry,
            browser_client=browser_client,
        )
        self.prompts_seen: list[tuple[str, str | None]] = []
        self._responder = responder
        self._fake_open = False
        self.closed_calls = 0
        self.open_signin_calls = 0

    @property
    def is_browser_open(self) -> bool:
        return self._fake_open

    async def open_sign_in_window(self, site: Any = None) -> Path:
        del site
        self.open_signin_calls += 1
        self._fake_open = True
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        return self.profile_dir

    async def focus_window(self) -> bool:
        return self._fake_open

    async def close_browser(self) -> bool:
        was_open = self._fake_open
        self.closed_calls += 1
        self._fake_open = False
        return was_open

    async def aclose(self) -> None:
        self.closed_calls += 1
        self._fake_open = False

    async def query(
        self,
        prompt: str,
        *,
        preferred_site: Any = None,
    ) -> WebLlmQueryResult:
        self.prompts_seen.append((prompt, preferred_site))
        self._fake_open = True
        if self._responder is not None:
            res = self._responder(prompt, preferred_site)
            if asyncio.iscoroutine(res):
                return await res
            return res
        site = preferred_site or self.registry.get_config().default_provider
        return WebLlmQueryResult(
            site=site,
            content=f"web_llm({site}): {prompt}",
            latency_ms=42,
            url=self.registry.get_config().providers[site].url,
        )


def _setup_ready_web_llm(
    tmp_path: Path,
    *,
    responder: Any = None,
    redact_pii: bool = True,
) -> tuple[Path, WebLlmRegistry, _FakeWebLlmDriver]:
    runtime_dir = tmp_path / "runtime"
    reg = WebLlmRegistry(runtime_dir / "credentials" / "web_llm.json")
    reg.update_settings(enabled=True, default_provider="gemini", redact_pii=redact_pii)

    fake_bin = tmp_path / "agent-browser"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(fake_bin, 0o755)
    fake_chrome = tmp_path / "google-chrome-stable"
    fake_chrome.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(fake_chrome, 0o755)
    client = AgentBrowserClient(
        session_name="web_llm",
        policy_store=BrowserPolicyStore(runtime_dir / "browser_policy.json"),
        binary_path=fake_bin,
        chrome_executable=fake_chrome,
        profile_dir=runtime_dir / "browser-profiles" / "web_llm",
        repo_root=tmp_path,
    )
    driver = _FakeWebLlmDriver(
        runtime_dir=runtime_dir,
        registry=reg,
        browser_client=client,
        responder=responder,
    )
    return runtime_dir, reg, driver


class _StubHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._tools: list[tuple[str, str, dict[str, Any]]] = [
            (
                "google.gmail_list",
                "List Gmail messages.",
                {"type": "object", "properties": {"query": {"type": "string"}}},
            ),
            (
                "browser.close",
                "Close browser.",
                {"type": "object", "properties": {}},
            ),
        ]

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {"google": 1, "browser": 1}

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
        if canonical_name == "google.gmail_list":
            return json.dumps({"ok": True, "messages": [{"subject": "Invoice #104"}]})
        return json.dumps({"ok": True})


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
        self.calls.append({"profile": profile.model, "messages": messages, "tools": tools})
        res = self._handler(profile, messages, tools)
        if asyncio.iscoroutine(res):
            return await res
        return res


@pytest.mark.anyio
async def test_web_llm_dlp_and_pii_scrubbing_before_chrome(tmp_path: Path) -> None:
    db = Database(tmp_path / "runtime" / "dlp.db")
    cloud_reg = CloudProviderRegistry(tmp_path / "runtime" / "credentials" / "cloud.json")
    _, web_reg, driver = _setup_ready_web_llm(tmp_path, redact_pii=True)

    router = CloudRouter(registry=cloud_reg, db=db, web_llm_driver=driver)
    res = await router.consult(
        task="Inspect sk-proj-supersecretkey123456 for alice@example.com at /home/shivam/notes.txt",
        prefer_web_llm=True,
    )
    assert res["provider_id"] == "web_llm"
    assert res["pii_redacted"] is True
    sent_prompt, _ = driver.prompts_seen[0]
    assert "sk-proj-supersecretkey123456" not in sent_prompt
    assert "[REDACTED_SECRET]" in sent_prompt
    assert "alice@example.com" not in sent_prompt
    assert "[REDACTED_EMAIL]" in sent_prompt
    assert "/home/shivam/" not in sent_prompt
    assert "/home/[REDACTED_USER]/notes.txt" in sent_prompt

    # With redact_pii=False, exact-secret DLP STILL runs while PII remains
    web_reg.update_settings(redact_pii=False)
    res2 = await router.consult(
        task="Inspect sk-proj-anothersecret987654 for bob@example.com",
        prefer_web_llm=True,
    )
    assert res2["pii_redacted"] is False
    sent_prompt2, _ = driver.prompts_seen[1]
    assert "sk-proj-anothersecret987654" not in sent_prompt2
    assert "[REDACTED_SECRET]" in sent_prompt2
    assert "bob@example.com" in sent_prompt2
    await router.aclose()
    db.close()


@pytest.mark.anyio
async def test_cloud_router_tier3_fallback_and_prefer_web_llm_order(tmp_path: Path) -> None:
    db = Database(tmp_path / "runtime" / "tier3.db")
    cloud_reg = CloudProviderRegistry(tmp_path / "runtime" / "credentials" / "cloud.json")
    groq = cloud_reg.create_provider(
        preset="groq",
        api_key="gsk-test-key-1234567890",
        rpm_limit_enabled=False,
    )
    groq_m = cloud_reg.create_model(
        provider_id=groq.id,
        model_id="llama-3.3-70b-versatile",
        display_name="Groq",
        pool="free",
        priority=1,
    )

    cloud_calls = 0
    cloud_should_fail = True

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal cloud_calls
        cloud_calls += 1
        if cloud_should_fail:
            return httpx.Response(429, json={"error": "rate limited"})
        return httpx.Response(
            200,
            json={
                "model": groq_m.model_id,
                "choices": [{"message": {"role": "assistant", "content": "from-groq-cloud"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    _, _, driver = _setup_ready_web_llm(tmp_path)
    router = CloudRouter(
        registry=cloud_reg,
        db=db,
        transport=httpx.MockTransport(handler),
        enable_background_probes=False,
        web_llm_driver=driver,
    )

    # 1. Free cloud API fails -> Tier 3 automatic fallback to web_llm ($0.00 logged!)
    r1 = await router.consult(task="Explain RADV Vulkan")
    assert r1["provider_id"] == "web_llm"
    assert r1["model_slug"] == "web_llm:gemini"
    assert r1["estimated_cost_usd"] == 0.0
    assert "web_llm(gemini):" in r1["content"]

    usage_rows = db.list_cloud_usage(days=1, limit=20)
    web_rows = [u for u in usage_rows if u.provider_id == "web_llm"]
    assert len(web_rows) == 1
    assert web_rows[0].model_slug == "web_llm:gemini"
    assert web_rows[0].estimated_cost_usd == 0.0
    assert web_rows[0].status == "ok"

    # 2. prefer_web_llm=True runs web_llm BEFORE Cloud APIs (even when Groq is healthy!)
    cloud_should_fail = False
    router.reset_key_health(groq.id, groq.api_keys[0].id)
    prev_cloud_calls = cloud_calls
    r2 = await router.consult(
        task="Prefer ChatGPT web",
        prefer_web_llm=True,
        preferred_web_llm_site="chatgpt",
    )
    assert cloud_calls == prev_cloud_calls
    assert r2["provider_id"] == "web_llm"
    assert r2["model_slug"] == "web_llm:chatgpt"

    # 2b. Sibling failover attempts from WebLlmQueryResult propagate into CloudRouter result
    def sibling_failover_responder(_prompt: str, _site: Any) -> WebLlmQueryResult:
        return WebLlmQueryResult(
            site="chatgpt",
            content="from-chatgpt-after-failover",
            latency_ms=42,
            url="https://chatgpt.com/",
            failover_attempts=("gemini: Something went wrong",),
        )

    driver._responder = sibling_failover_responder
    r2b = await router.consult(task="Explain failover", prefer_web_llm=True)
    assert r2b["provider_id"] == "web_llm"
    assert r2b["model_slug"] == "web_llm:chatgpt"
    assert "gemini: Something went wrong" in r2b["failover_attempts"]

    # 3. If web_llm fails under prefer_web_llm=True, fall back to Cloud API cleanly!
    def failing_responder(_prompt: str, _site: Any) -> WebLlmQueryResult:
        raise WebLlmNeedsHumanError("gemini", "CAPTCHA detected")

    driver._responder = failing_responder
    r3 = await router.consult(task="Fallback to Groq", prefer_web_llm=True)
    assert r3["provider_id"] == groq.id
    assert r3["content"] == "from-groq-cloud"
    await router.aclose()
    db.close()


@pytest.mark.anyio
async def test_smart_hybrid_web_llm_solo_and_orchestrator_modes(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path, "hybrid")
    db = Database(cfg.db_path)
    hub = _StubHub()
    policy = PolicyEngine(repo_root=tmp_path)
    cloud_reg = CloudProviderRegistry(tmp_path / "runtime" / "credentials" / "cloud.json")
    _, _, driver = _setup_ready_web_llm(tmp_path)

    # Add a tool-capable cloud provider so MCP-tool subagent uses Cloud API!
    nim = cloud_reg.create_provider(preset="nvidia_nim", api_key="nvapi-test-1234567890")
    cloud_reg.create_model(
        provider_id=nim.id,
        model_id="meta/llama-3.3-70b-instruct",
        display_name="NIM Llama",
        pool="free",
        priority=1,
        supports_tools=True,
    )

    def cloud_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        msgs = body["messages"]
        if any(m.get("role") == "tool" for m in msgs):
            return httpx.Response(
                200,
                json={
                    "model": body["model"],
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "Gmail summary: Invoice #104 found.",
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
                },
            )
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_gmail_1",
                                    "type": "function",
                                    "function": {
                                        "name": "google__gmail_list",
                                        "arguments": json.dumps({"query": "invoice"}),
                                    },
                                }
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
            },
        )

    router = CloudRouter(
        registry=cloud_reg,
        db=db,
        transport=httpx.MockTransport(cloud_handler),
        enable_background_probes=False,
        web_llm_driver=driver,
    )

    def llm_handler(
        _profile: ModelProfile,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> LLMResponse:
        sys_prompt = messages[0]["content"]
        # Verify static core prompt stays byte-identical when @web_llm is absent
        if "Priority Web-LLM routing active" not in str(messages[-1].get("content") or ""):
            expected_core = compose_system_prompt(DEFAULT_PROMPT_SECTIONS)
            assert sys_prompt.startswith(expected_core)

        if "Orchestrator Mode (Coordinator)" in sys_prompt:
            if any(m.get("role") == "tool" for m in messages):
                return LLMResponse(
                    content="Unified hybrid report ready.",
                    reasoning_content=None,
                    tool_calls=(),
                    model="primary",
                    usage={},
                )
            return LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="del_1",
                        name="subagent__delegate",
                        arguments_raw=json.dumps(
                            {
                                "tasks": [
                                    {
                                        "role": "Researcher",
                                        "goal": "Compare Vulkan vs ROCm",
                                        "connectors": [],
                                    },
                                    {
                                        "role": "Gmail Analyst",
                                        "goal": "Find recent invoice emails",
                                        "connectors": ["google"],
                                    },
                                ]
                            }
                        ),
                    ),
                ),
                model="primary",
                usage={},
            )

        # Solo mode: call cloud__consult when @web_llm is tagged
        tool_names = {(t.get("function") or {}).get("name") for t in (tools or [])}
        assert "cloud__consult" in tool_names
        if any(m.get("role") == "tool" for m in messages):
            last_tool = json.loads(messages[-1]["content"])
            return LLMResponse(
                content=f"Solo answered via {last_tool['model_slug']}: {last_tool['content']}",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            )
        return LLMResponse(
            content="",
            reasoning_content=None,
            tool_calls=(
                LLMToolCall(
                    id="solo_consult_1",
                    name="cloud__consult",
                    arguments_raw=json.dumps({"task": "Explain RDNA3"}),
                ),
            ),
            model="primary",
            usage={},
        )

    llm = _CallbackLLM(llm_handler)
    orch = AgentOrchestrator(
        config=cfg,
        db=db,
        policy=policy,
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=hub,  # type: ignore[arg-type]
        cloud_router=router,
        enable_auto_summarize=False,
    )

    # 1. Solo mode with @web_llm:chatgpt executes deterministically via cloud.consult
    s_solo = db.create_session("Solo WebLLM", mode="solo")
    events_solo: list[tuple[str, dict[str, Any]]] = []

    async def _cap_ev(ev_type: str, payload: dict[str, Any]) -> None:
        events_solo.append((ev_type, payload))

    res_solo = await orch.run_turn(
        s_solo.id,
        "@web_llm:chatgpt Explain RDNA3",
        connectors=["web_llm:chatgpt"],
        on_event=_cap_ev,
    )
    assert res_solo.connector_warnings == ()
    assert res_solo.assistant_message is not None
    assert "web_llm(chatgpt): Explain RDNA3" in res_solo.assistant_message.content
    assert len(res_solo.tool_trace) == 1
    assert res_solo.tool_trace[0]["tool_name"] == "cloud.consult"
    assert any(ev == "tool_call_started" for ev, _ in events_solo)
    assert any(ev == "tool_call_finished" for ev, _ in events_solo)

    # 2. Orchestrator mode Smart Hybrid with @web_llm:gemini
    s_orch = db.create_session("Orch WebLLM", mode="orchestrator")
    res_orch = await orch.run_turn(
        s_orch.id,
        "Run research and check Gmail @web_llm:gemini",
    )
    assert res_orch.connector_warnings == ()
    assert len(res_orch.subagent_batches) == 1
    _, runs = res_orch.subagent_batches[0]
    runs_by_role = {r.role: r for r in runs}

    # Pure research worker (connectors=[]) ran directly on web_llm:gemini
    assert runs_by_role["Researcher"].provider_id == "web_llm"
    assert runs_by_role["Researcher"].model_profile == "web_llm:gemini"
    assert "Compare Vulkan vs ROCm" in (runs_by_role["Researcher"].summary or "")

    # MCP-connector worker (connectors=["google"]) stayed on tool-capable Cloud API!
    assert runs_by_role["Gmail Analyst"].provider_id == nim.id
    assert "Invoice #104" in (runs_by_role["Gmail Analyst"].summary or "")
    assert any(call[0] == "google.gmail_list" for call in hub.calls)

    await router.aclose()
    db.close()


def test_dual_browser_profiles_and_web_llm_rest_endpoints(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path, "api")
    runtime_dir = tmp_path / "runtime"
    reg = WebLlmRegistry(runtime_dir / "credentials" / "web_llm.json")

    # Ensure 0600 permissions on web_llm.json
    assert stat.S_IMODE(os.stat(reg.path).st_mode) == 0o600

    fake_bin = tmp_path / "agent-browser"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(fake_bin, 0o755)
    fake_chrome = tmp_path / "google-chrome-stable"
    fake_chrome.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(fake_chrome, 0o755)
    browser_cli = AgentBrowserClient(
        session_name="web_llm",
        policy_store=BrowserPolicyStore(runtime_dir / "browser_policy.json"),
        binary_path=fake_bin,
        chrome_executable=fake_chrome,
        profile_dir=runtime_dir / "browser-profiles" / "web_llm",
        repo_root=tmp_path,
    )
    driver = _FakeWebLlmDriver(
        runtime_dir=runtime_dir,
        registry=reg,
        browser_client=browser_cli,
    )
    hub = _StubHub()
    mcp_profile_dir = runtime_dir / "browser-profile"
    profile_mgr = BrowserProfileManager(
        repo_root=tmp_path,
        runtime_dir=runtime_dir,
        registry=reg,
        driver=driver,
        mcp_hub=hub,
        browser_mcp_profile_dir=mcp_profile_dir,
        close_wait_seconds=0.0,
    )

    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        mcp_hub=hub,  # type: ignore[arg-type]
        web_llm_registry=reg,
        web_llm_driver=driver,
        browser_profile_manager=profile_mgr,
        enable_cloud_auto_sync=False,
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app) as client:
        # 1. Initial status (agent-browser + system Chrome ready, no separate install/init)
        r_status = client.get("/web-llm/status", headers=AUTH_HEADERS)
        assert r_status.status_code == 200
        st0 = r_status.json()
        assert st0["enabled"] is False
        assert st0["engine"] == "agent-browser"
        assert st0["chrome_installed"] is True
        assert st0["chrome_initialized"] is True
        assert st0["providers"]["gemini"]["status"] == "healthy"

        # Legacy Playwright/diagnostics routes are cleanly gone (404)
        for dead_path in (
            "/web-llm/diagnostics",
            "/web-llm/chrome/install",
            "/web-llm/chrome/open-init",
            "/web-llm/chrome/complete-init",
        ):
            assert client.post(dead_path, headers=AUTH_HEADERS).status_code == 404

        # 2. Open sign-in window, focus, and close browser
        r_open = client.post("/web-llm/open-signin", headers=AUTH_HEADERS)
        assert r_open.status_code == 200
        assert driver.open_signin_calls == 1
        assert r_open.json()["status"]["browser_open"] is True

        r_focus = client.post("/web-llm/focus", headers=AUTH_HEADERS)
        assert r_focus.status_code == 200
        assert r_focus.json()["focused"] is True

        r_close = client.post("/web-llm/close-browser", headers=AUTH_HEADERS)
        assert r_close.status_code == 200
        assert r_close.json()["closed"] is True
        assert r_close.json()["status"]["browser_open"] is False

        # Re-open for active profile assertions below
        client.post("/web-llm/open-signin", headers=AUTH_HEADERS)

        # 3. Patch settings + provider resume
        r_patch = client.patch(
            "/web-llm/settings",
            headers=AUTH_HEADERS,
            json={
                "enabled": True,
                "default_provider": "chatgpt",
                "idle_close_seconds": 180,
                "redact_pii": True,
                "providers": {"gemini": {"enabled": False}},
            },
        )
        assert r_patch.status_code == 200
        patched = r_patch.json()
        assert patched["enabled"] is True
        assert patched["default_provider"] == "chatgpt"
        assert patched["idle_close_seconds"] == 180
        assert patched["providers"]["gemini"]["status"] == "disabled"

        reg.mark_site_needs_human_login("chatgpt", error="Turnstile")
        assert (
            client.get("/web-llm/status", headers=AUTH_HEADERS).json()["providers"]["chatgpt"][
                "status"
            ]
            == "needs_human_login"
        )
        r_res = client.post("/web-llm/providers/chatgpt/resume", headers=AUTH_HEADERS)
        assert r_res.status_code == 200
        assert r_res.json()["provider"]["status"] == "healthy"

        # 4. Populate both profiles with cookies/storage + cache dirs
        for pdir in (driver.profile_dir, mcp_profile_dir):
            (pdir / "Default" / "Cache").mkdir(parents=True, exist_ok=True)
            (pdir / "Default" / "Code Cache").mkdir(parents=True, exist_ok=True)
            (pdir / "Default" / "Local Storage").mkdir(parents=True, exist_ok=True)
            (pdir / "ShaderCache").mkdir(parents=True, exist_ok=True)
            (pdir / "Default" / "Cookies").write_bytes(b"COOKIE_DATA_12345")
            (pdir / "Default" / "Local Storage" / "ls.ldb").write_bytes(b"LS_DATA")
            (pdir / "Default" / "Cache" / "c0").write_bytes(b"X" * 200)
            (pdir / "Default" / "Code Cache" / "c1").write_bytes(b"Y" * 100)
            (pdir / "ShaderCache" / "s0").write_bytes(b"Z" * 50)

        r_profs = client.get("/profile/browser-profiles", headers=AUTH_HEADERS)
        assert r_profs.status_code == 200
        by_id = {p["id"]: p for p in r_profs.json()["profiles"]}
        assert by_id["web_llm"]["cache_bytes"] == 350
        assert by_id["browser_mcp"]["cache_bytes"] == 350
        assert by_id["web_llm"]["is_active"] is True

        # Clear cache on web_llm -> closes browser, deletes caches, preserves Cookies & LocalStorage
        r_cc_web = client.post(
            "/profile/browser-profiles/web_llm/clear-cache", headers=AUTH_HEADERS
        )
        assert r_cc_web.status_code == 200
        assert r_cc_web.json()["cleared_bytes"] == 350
        assert driver.closed_calls >= 1
        assert (driver.profile_dir / "Default" / "Cookies").read_bytes() == b"COOKIE_DATA_12345"
        assert (driver.profile_dir / "Default" / "Local Storage" / "ls.ldb").is_file()
        assert not (driver.profile_dir / "Default" / "Cache").exists()

        # Clear cache on browser_mcp -> calls browser.close, deletes caches, preserves Cookies
        r_cc_mcp = client.post(
            "/profile/browser-profiles/browser_mcp/clear-cache", headers=AUTH_HEADERS
        )
        assert r_cc_mcp.status_code == 200
        assert r_cc_mcp.json()["cleared_bytes"] == 350
        assert any(call[0] == "browser.close" for call in hub.calls)
        assert (mcp_profile_dir / "Default" / "Cookies").read_bytes() == b"COOKIE_DATA_12345"
        assert not (mcp_profile_dir / "Default" / "Cache").exists()

        # Reset data on web_llm -> wipes directory cleanly
        r_reset = client.post("/profile/browser-profiles/web_llm/reset-data", headers=AUTH_HEADERS)
        assert r_reset.status_code == 200
        assert r_reset.json()["cleared_bytes"] > 0
        assert driver.profile_dir.is_dir()
        assert not (driver.profile_dir / "Default" / "Cookies").exists()


@pytest.mark.anyio
async def test_solo_web_llm_deterministic_and_cotagged_hybrid_loop(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path, "solo_det")
    db = Database(cfg.db_path)
    hub = _StubHub()
    policy = PolicyEngine(repo_root=tmp_path)
    cloud_reg = CloudProviderRegistry(tmp_path / "runtime" / "credentials" / "cloud.json")
    _, web_reg, driver = _setup_ready_web_llm(tmp_path)

    cloud_calls = 0

    def cloud_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal cloud_calls
        cloud_calls += 1
        return httpx.Response(
            200,
            json={
                "model": "meta/llama-3.3-70b-instruct",
                "choices": [{"message": {"role": "assistant", "content": "cloud-fallback"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
            },
        )

    nim = cloud_reg.create_provider(preset="nvidia_nim", api_key="nvapi-test-1234567890")
    cloud_reg.create_model(
        provider_id=nim.id,
        model_id="meta/llama-3.3-70b-instruct",
        display_name="NIM Llama",
        pool="free",
        priority=1,
    )

    router = CloudRouter(
        registry=cloud_reg,
        db=db,
        transport=httpx.MockTransport(cloud_handler),
        enable_background_probes=False,
        web_llm_driver=driver,
    )

    llm_calls: list[list[dict[str, Any]]] = []

    class _TrackingLLM:
        async def chat_completion(
            self,
            _profile: ModelProfile,
            messages: list[dict[str, Any]],
            *,
            tools: list[dict[str, Any]] | None = None,
            reasoning_effort: str | None = None,
        ) -> LLMResponse:
            _ = tools, reasoning_effort
            llm_calls.append(messages)
            if any(m.get("role") == "tool" for m in messages):
                return LLMResponse(
                    content="Hybrid answer using GitHub + Web-LLM.",
                    reasoning_content=None,
                    tool_calls=(),
                    model="primary",
                    usage={},
                )
            return LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="hybrid_consult_1",
                        name="cloud__consult",
                        arguments_raw=json.dumps({"task": "Summarize PR #1"}),
                    ),
                ),
                model="primary",
                usage={},
            )

    orch = AgentOrchestrator(
        config=cfg,
        db=db,
        policy=policy,
        llm_client=_TrackingLLM(),  # type: ignore[arg-type]
        mcp_hub=hub,  # type: ignore[arg-type]
        cloud_router=router,
        enable_auto_summarize=False,
    )

    # 1. Solo @web_llm (no other connectors): deterministic execution, 0 local LLM calls
    s_solo = db.create_session("Deterministic Solo", mode="solo")
    events: list[tuple[str, dict[str, Any]]] = []

    async def _cap(ev_type: str, payload: dict[str, Any]) -> None:
        events.append((ev_type, payload))

    res = await orch.run_turn(s_solo.id, "@web_llm what is 2 x 6 ?", on_event=_cap)
    assert len(llm_calls) == 0
    assert cloud_calls == 0
    assert driver.prompts_seen[-1] == ("what is 2 x 6 ?", None)
    assert res.assistant_message is not None
    assert res.assistant_message.content == "web_llm(gemini): what is 2 x 6 ?"
    assert len(res.tool_trace) == 1
    assert res.tool_trace[0]["tool_name"] == "cloud.consult"
    assert res.tool_trace[0]["tier"] == "tier_0_read_only"
    assert res.tool_trace[0]["status"] == "completed"
    persisted_msgs = db.get_messages(s_solo.id)
    assert persisted_msgs[-1].tool_trace_json is not None
    assert json.loads(persisted_msgs[-1].tool_trace_json)[0]["tool_name"] == "cloud.consult"
    ev_types = [ev for ev, _ in events]
    assert "tool_call_started" in ev_types
    assert "tool_call_finished" in ev_types
    assert "assistant_message" in ev_types

    # Follow-up turn passes concise previous turn context
    await orch.run_turn(s_solo.id, "@web_llm:chatgpt now double it")
    assert len(llm_calls) == 0
    followup_prompt, followup_site = driver.prompts_seen[-1]
    assert followup_site == "chatgpt"
    assert "now double it" in followup_prompt
    assert "what is 2 x 6 ?" in followup_prompt

    # 2. If Web-LLM is disabled on explicit @web_llm, NO silent fallback to NIM/Cloud!
    web_reg.update_settings(enabled=False)
    res_disabled = await orch.run_turn(s_solo.id, "@web_llm test disabled")
    assert cloud_calls == 0
    assert res_disabled.assistant_message is not None
    assert "APIs -> Web-LLM Browser Fallback" in res_disabled.assistant_message.content
    assert res_disabled.tool_trace[0]["status"] == "error"

    # 3. Co-tagged connector (@web_llm @github) keeps hybrid tool loop via local LLM
    web_reg.update_settings(enabled=True)
    s_hybrid = db.create_session("Hybrid CoTag", mode="solo")
    res_hybrid = await orch.run_turn(
        s_hybrid.id,
        "@web_llm @github summarize PR #1",
        connectors=["web_llm", "github"],
    )
    assert len(llm_calls) >= 1
    assert any(
        "you MUST invoke a fresh `cloud__consult(task=...)`" in str(m.get("content") or "")
        for m in llm_calls[0]
    )
    assert res_hybrid.assistant_message is not None
    assert res_hybrid.assistant_message.content == "Hybrid answer using GitHub + Web-LLM."

    await router.aclose()
    db.close()


@pytest.mark.anyio
async def test_cloud_consult_places_failover_attempts_before_long_content(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "runtime" / "field_order.db")
    cloud_reg = CloudProviderRegistry(tmp_path / "runtime" / "credentials" / "cloud.json")
    nim = cloud_reg.create_provider(preset="nvidia_nim", api_key="nvapi-test-1234567890")
    cloud_reg.create_model(
        provider_id=nim.id,
        model_id="nvidia/nemotron-3-ultra-550b-a55b",
        display_name="NIM Nemotron",
        pool="free",
        priority=1,
    )

    long_answer = "KV caching explanation. " + ("Detailed math and memory analysis. " * 80)

    def cloud_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "nvidia/nemotron-3-ultra-550b-a55b",
                "choices": [{"message": {"role": "assistant", "content": long_answer}}],
                "usage": {"prompt_tokens": 41, "completion_tokens": 1254, "total_tokens": 1295},
            },
        )

    def failing_responder(_prompt: str, _site: Any) -> WebLlmQueryResult:
        raise WebLlmNeedsHumanError("gemini", "Session expired")

    _, _, driver = _setup_ready_web_llm(tmp_path, responder=failing_responder)
    router = CloudRouter(
        registry=cloud_reg,
        db=db,
        transport=httpx.MockTransport(cloud_handler),
        enable_background_probes=False,
        web_llm_driver=driver,
    )

    res = await router.consult(task="What is KV caching", prefer_web_llm=True)
    serialized = json.dumps(res)
    failover_idx = serialized.index('"failover_attempts"')
    content_idx = serialized.index('"content"')
    assert failover_idx < content_idx
    assert failover_idx < 1000
    assert "web_llm:" in serialized[:1000]
    assert "Session expired" in serialized[:1000]

    await router.aclose()
    db.close()
