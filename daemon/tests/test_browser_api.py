"""Hermetic REST API tests for /browser/* endpoints, /browser routing, and 3-choice approvals."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import assistant_agent.agent.activity  # noqa: F401
from assistant_agent.api import create_app
from assistant_agent.browser.client import AgentBrowserClient
from assistant_agent.browser.policy import BrowserPolicyStore
from assistant_agent.browser.service import BrowserService
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse, LLMToolCall
from assistant_agent.storage.db import Database

TEST_API_TOKEN = "browser-api-test-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}


class _FakeProcess:
    def __init__(self, stdout: bytes, stderr: bytes = b"", returncode: int = 0) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode

    async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
        del input
        return (self._stdout, self._stderr)

    def kill(self) -> None:
        return None

    async def wait(self) -> int:
        return self.returncode


class _ScriptedLLM:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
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
        self.calls.append({"profile": profile.model, "messages": list(messages), "tools": tools})
        if not self._responses:
            raise AssertionError("ScriptedLLM ran out of responses")
        return self._responses.pop(0)


class _EmptyMCPHub:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {"fedora_sys": 1}

    def list_openai_tools(
        self, allowed_canonical_names: set[str] | None = None
    ) -> list[dict[str, Any]]:
        del allowed_canonical_names
        return []

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        return json.dumps({"ok": True, "tool": canonical_name, "arguments": arguments})


def _make_executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _build_hermetic_browser_app(
    tmp_path: Path,
    llm: _ScriptedLLM,
) -> tuple[Any, BrowserService, AgentBrowserClient, Path, Path]:
    runtime_dir = tmp_path / "runtime"
    bin_path = _make_executable(runtime_dir / "tools" / "agent-browser")
    chrome_path = _make_executable(tmp_path / "bin" / "google-chrome-stable")
    policy_store = BrowserPolicyStore(runtime_dir / "browser_policy.json")
    client = AgentBrowserClient(
        session_name="browser_agent",
        policy_store=policy_store,
        binary_path=bin_path,
        chrome_executable=chrome_path,
        profile_dir=runtime_dir / "browser-profiles" / "browser_agent",
        idle_close_seconds=0,
        repo_root=tmp_path,
    )
    cfg = DaemonConfig(
        db_path=runtime_dir / "assistant_agent.db",
        token_path=runtime_dir / "daemon.token",
        uploads_dir=runtime_dir / "uploads",
        google_credentials_dir=runtime_dir / "credentials",
        github_credentials_dir=runtime_dir / "credentials",
        skills_dir=tmp_path / "skills",
        data_dir=tmp_path / "data",
    )
    svc = BrowserService(
        policy_store=policy_store,
        db=None,
        llm_client=llm,  # type: ignore[arg-type]
        repo_root=tmp_path,
        runtime_dir=runtime_dir,
        default_profile=cfg.get_profile("primary"),
        browser_client=client,
    )
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=_EmptyMCPHub(),  # type: ignore[arg-type]
        browser_service=svc,
        enable_cloud_auto_sync=False,
        api_token=TEST_API_TOKEN,
    )
    return app, svc, client, bin_path, chrome_path


def _install_fake_exec(
    monkeypatch: pytest.MonkeyPatch,
    bin_path: Path,
    chrome_path: Path,
) -> list[list[str]]:
    calls: list[list[str]] = []

    async def fake_exec(*cmd: str, **kwargs: Any) -> _FakeProcess:
        del kwargs
        args = list(cmd)
        calls.append(args)
        if args[0] == str(bin_path) and len(args) > 1 and args[1] == "--version":
            return _FakeProcess(b"agent-browser 0.45.1\n")
        if args[0] == str(chrome_path) and len(args) > 1 and args[1] == "--version":
            return _FakeProcess(b"Google Chrome 157.0.0.1\n")
        if "eval" in args:
            return _FakeProcess(json.dumps({"success": True, "data": {"result": None}}).encode())
        if "get" in args and "url" in args:
            return _FakeProcess(
                json.dumps(
                    {"success": True, "data": {"url": "https://docs.python.org/3/"}}
                ).encode()
            )
        if "get" in args and "title" in args:
            return _FakeProcess(
                json.dumps({"success": True, "data": {"title": "Python Docs"}}).encode()
            )
        if "open" in args:
            target = args[-1]
            return _FakeProcess(
                json.dumps({"success": True, "data": {"url": target, "title": "Page"}}).encode()
            )
        if "snapshot" in args:
            return _FakeProcess(
                json.dumps(
                    {
                        "success": True,
                        "data": {
                            "refs": {"e1": {"role": "heading", "name": "Python Docs"}},
                            "snapshot": '- heading "Python Docs" [ref=e1]',
                        },
                    }
                ).encode()
            )
        if "scroll" in args:
            return _FakeProcess(json.dumps({"success": True, "data": {"scrolled": True}}).encode())
        if "read" in args:
            return _FakeProcess(
                json.dumps(
                    {
                        "success": True,
                        "data": {"url": "https://docs.python.org/3/", "markdown": "Docs"},
                    }
                ).encode()
            )
        if "close" in args:
            return _FakeProcess(json.dumps({"success": True, "data": {"closed": True}}).encode())
        return _FakeProcess(json.dumps({"success": True, "data": {}}).encode())

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    return calls


def test_browser_rest_endpoints_status_settings_policy_history_close_doctor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = _ScriptedLLM([])
    app, svc, client, bin_path, chrome_path = _build_hermetic_browser_app(tmp_path, llm)
    _install_fake_exec(monkeypatch, bin_path, chrome_path)

    with TestClient(app, headers=AUTH_HEADERS) as tc:
        # Unauthenticated rejected
        assert TestClient(app).get("/browser/status").status_code == 401

        # /health reports unified browser toolset
        h = tc.get("/health")
        assert h.status_code == 200
        assert h.json()["mcp_servers"]["browser"] == 8

        # /connectors includes @browser and /browser slash command
        conns = tc.get("/connectors").json()
        assert any(c["id"] == "browser" for c in conns["connectors"])
        assert any(cmd["command"] == "/browser" for cmd in conns["commands"])

        # GET /browser/status
        st0 = tc.get("/browser/status")
        assert st0.status_code == 200
        d0 = st0.json()
        assert d0["ready"] is True
        assert d0["profile_mode"] == "isolated"
        assert d0["headless"] is False
        assert d0["step_checkpoint"] == 25
        assert d0["max_identical_failures"] == 4
        assert d0["action_guardrails"]["confirm_uploads"] is True

        # PATCH /browser/settings
        patched = tc.patch(
            "/browser/settings",
            json={
                "headless": True,
                "profile_mode": "attach",
                "idle_close_seconds": 120,
                "step_checkpoint": 12,
                "max_identical_failures": 3,
                "action_guardrails": {"confirm_uploads": False},
            },
        )
        assert patched.status_code == 200
        dp = patched.json()
        assert dp["headless"] is True
        assert dp["profile_mode"] == "attach"
        assert dp["idle_close_seconds"] == 120
        assert dp["step_checkpoint"] == 12
        assert dp["max_identical_failures"] == 3
        assert dp["action_guardrails"]["confirm_uploads"] is False
        assert dp["action_guardrails"]["confirm_downloads"] is True

        # Restore isolated mode so doctor checks stray pids cleanly
        tc.patch("/browser/settings", json={"profile_mode": "isolated", "headless": False})

        # Allowlist / Blocklist CRUD
        r_allow = tc.post("/browser/policy/allowlist", json={"domain": "docs.python.org"})
        assert r_allow.status_code == 200
        assert "docs.python.org" in r_allow.json()["allowlist"]

        r_del_allow = tc.delete("/browser/policy/allowlist/docs.python.org")
        assert r_del_allow.status_code == 200
        assert "docs.python.org" not in r_del_allow.json()["allowlist"]

        r_block = tc.post("/browser/policy/blocklist", json={"domain": "evil.example"})
        assert r_block.status_code == 200
        assert "evil.example" in r_block.json()["blocklist"]

        r_del_block = tc.delete("/browser/policy/blocklist/evil.example")
        assert r_del_block.status_code == 200
        assert "evil.example" not in r_del_block.json()["blocklist"]

        assert (
            tc.post("/browser/policy/allowlist", json={"domain": "bad domain"}).status_code == 422
        )

        # History CRUD (write from a separate SQLite connection on this test thread; WAL mode lets
        # TestClient's portal connection see committed rows without cross-thread sqlite3 errors)
        with Database(tmp_path / "runtime" / "assistant_agent.db") as test_db:
            test_db.record_domain_visit(
                domain="docs.python.org",
                url="https://docs.python.org/3/",
                mode="isolated",
                decision="allowed",
            )
            test_db.record_domain_visit(
                domain="example.com",
                url="https://example.com/",
                mode="isolated",
                decision="allowed",
            )
        pol = tc.get("/browser/policy").json()
        assert len(pol["history"]) == 2

        del_one = tc.delete("/browser/history/example.com")
        assert del_one.status_code == 200
        assert del_one.json()["deleted"] is True
        assert len(tc.get("/browser/policy").json()["history"]) == 1

        del_all = tc.delete("/browser/history")
        assert del_all.status_code == 200
        assert del_all.json()["deleted_count"] == 1
        assert tc.get("/browser/policy").json()["history"] == []

        # POST /browser/close
        client._active = True
        r_close = tc.post("/browser/close")
        assert r_close.status_code == 200
        assert r_close.json()["closed"] is True
        assert r_close.json()["status"]["browser_open"] is False

        # POST /browser/doctor
        r_doc = tc.post("/browser/doctor", json={"run_live_check": True})
        assert r_doc.status_code == 200
        doc = r_doc.json()
        assert doc["ok"] is True
        assert doc["binary_check"]["version"] == "agent-browser 0.45.1"
        assert doc["chrome_check"]["version"] == "Google Chrome 157.0.0.1"
        assert doc["live_snapshot_check"]["refs_count"] == 1


def test_browser_domain_3_choice_approvals_and_checkpoint_continue_takeover(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _tc_resp(cid: str, name: str, args: dict[str, Any]) -> LLMResponse:
        return LLMResponse(
            "",
            None,
            (LLMToolCall(id=cid, name=name, arguments_raw=json.dumps(args)),),
            "primary",
            {},
        )

    llm = _ScriptedLLM(
        [
            # Run 1 (/browser): open unknown domain -> pauses -> resolved allow_once -> completes
            _tc_resp("b1", "browser_open", {"url": "https://docs.python.org/3/"}),
            LLMResponse("Summarized Python Docs via allow_once.", None, (), "primary", {}),
            # Run 2 (@browser): open unknown domain -> pause -> always_allow -> complete
            _tc_resp("b2", "browser_open", {"url": "https://fastapi.tiangolo.com/"}),
            LLMResponse("Summarized FastAPI via always_allow.", None, (), "primary", {}),
            # Run 3 (/browser): open unlisted domain -> pause -> block -> blocked
            _tc_resp("b3", "browser_open", {"url": "https://spam.example/"}),
            # Run 4 (/browser, step_checkpoint=2): checkpoint -> continue +15 -> complete
            _tc_resp("c1", "browser_snapshot", {}),
            _tc_resp("c2", "browser_scroll", {"direction": "down"}),
            _tc_resp("c3", "browser_read", {}),
            LLMResponse("Completed after checkpoint continue.", None, (), "primary", {}),
            # Run 5 (/browser with step_checkpoint=1): 1 step -> checkpoint -> takeover
            _tc_resp("t1", "browser_snapshot", {}),
        ]
    )

    app, svc, _, bin_path, chrome_path = _build_hermetic_browser_app(tmp_path, llm)
    _install_fake_exec(monkeypatch, bin_path, chrome_path)

    with TestClient(app, headers=AUTH_HEADERS) as tc:
        sid = tc.post(
            "/sessions", json={"title": "Browser Mission", "model_profile": "primary"}
        ).json()["id"]

        # 1. allow_once
        chat1 = tc.post(
            f"/sessions/{sid}/chat",
            json={"content": "/browser Open https://docs.python.org/3/ and summarize."},
        )
        assert chat1.status_code == 200
        c1 = chat1.json()
        assert c1["status"] == "awaiting_approval"
        ap1 = c1["pending_approvals"][0]
        assert ap1["payload_preview"]["kind"] == "browser_domain"
        assert ap1["payload_preview"]["domain"] == "docs.python.org"
        assert ap1["payload_preview"]["allowed_decisions"] == [
            "allow_once",
            "always_allow",
            "block",
        ]

        res1 = tc.post(f"/approvals/{ap1['id']}/resolve", json={"decision": "allow_once"})
        assert res1.status_code == 200
        assert res1.json()["approval"]["status"] == "approved"
        assert "Summarized Python Docs" in res1.json()["assistant_message"]["content"]
        assert "docs.python.org" not in svc.policy_store.get().allowlist

        # 2. always_allow via @browser mention
        chat2 = tc.post(
            f"/sessions/{sid}/chat",
            json={"content": "@browser Check https://fastapi.tiangolo.com/"},
        )
        assert chat2.status_code == 200
        ap2 = chat2.json()["pending_approvals"][0]
        res2 = tc.post(f"/approvals/{ap2['id']}/resolve", json={"decision": "always_allow"})
        assert res2.status_code == 200
        assert "fastapi.tiangolo.com" in svc.policy_store.get().allowlist

        # 3. block
        chat3 = tc.post(
            f"/sessions/{sid}/chat",
            json={"content": "/browser Visit https://spam.example/"},
        )
        assert chat3.status_code == 200
        ap3 = chat3.json()["pending_approvals"][0]
        res3 = tc.post(f"/approvals/{ap3['id']}/resolve", json={"decision": "block"})
        assert res3.status_code == 200
        assert res3.json()["approval"]["status"] == "denied"
        assert "spam.example" in svc.policy_store.get().blocklist

        # 4. Soft checkpoint (step_checkpoint=2) -> POST /browser/runs/{run_id}/continue (+15)
        tc.patch("/browser/settings", json={"step_checkpoint": 2})
        chat4 = tc.post(
            f"/sessions/{sid}/chat",
            json={"content": "/browser Scroll and read"},
        )
        assert chat4.status_code == 200
        assert chat4.json()["status"] == "completed"
        tool_out4 = json.loads(chat4.json()["tool_trace"][0]["output"])
        assert tool_out4["status"] == "checkpoint_reached"
        run_id4 = tool_out4["run_id"]

        cont = tc.post(f"/browser/runs/{run_id4}/continue")
        assert cont.status_code == 200
        assert cont.json()["status"] == "completed"
        assert cont.json()["step_limit"] == 17  # 2 + 15
        assert "Completed after checkpoint continue" in cont.json()["summary"]

        # 5. Soft checkpoint -> POST /browser/runs/{run_id}/takeover
        tc.patch("/browser/settings", json={"step_checkpoint": 1})
        chat5 = tc.post(
            f"/sessions/{sid}/chat",
            json={"content": "/browser Inspect and pause"},
        )
        assert chat5.status_code == 200
        tool_out5 = json.loads(chat5.json()["tool_trace"][0]["output"])
        assert tool_out5["status"] == "checkpoint_reached"
        run_id5 = tool_out5["run_id"]

        to_resp = tc.post(f"/browser/runs/{run_id5}/takeover")
        assert to_resp.status_code == 200
        assert to_resp.json()["status"] == "takeover_requested"

        # 404 on unknown run_id
        assert tc.post("/browser/runs/missing_id/continue").status_code == 404
        assert tc.post("/browser/runs/missing_id/takeover").status_code == 404


def test_web_llm_test_endpoint_hermetic(tmp_path: Path) -> None:
    from assistant_agent.web_llm.driver import WebLlmQueryResult, WebLlmUnavailableError
    from assistant_agent.web_llm.registry import WEB_LLM_SITES, WebLlmRegistry

    runtime_dir = tmp_path / "runtime"
    chrome_path = _make_executable(tmp_path / "bin" / "chrome" / "chrome")
    registry = WebLlmRegistry(runtime_dir / "credentials" / "web_llm.json")
    registry.update_settings(enabled=True)

    class _FakeWebLlmDriver:
        def __init__(self) -> None:
            self.registry = registry
            self.profile_dir = runtime_dir / "browser-profiles" / "web_llm"
            self.is_browser_open = False
            self.active_tabs = 0
            self.close_calls = 0
            self.queries: list[str] = []
            self.mode: str = "ok"

        def status_snapshot(self) -> dict[str, Any]:
            cfg = self.registry.get_config()
            return {
                "enabled": cfg.enabled,
                "default_provider": cfg.default_provider,
                "idle_close_seconds": cfg.idle_close_seconds,
                "max_concurrent_tabs": cfg.max_concurrent_tabs,
                "redact_pii": cfg.redact_pii,
                "engine": "agent-browser",
                "chrome_installed": True,
                "chrome_path": str(chrome_path),
                "chrome_initialized": True,
                "browser_open": self.is_browser_open,
                "active_tabs": self.active_tabs,
                "profile_path": str(self.profile_dir),
                "providers": {
                    site: self.registry.get_effective_site_status(site) for site in WEB_LLM_SITES
                },
            }

        async def query(self, prompt: str) -> WebLlmQueryResult:
            self.queries.append(prompt)
            self.is_browser_open = True
            if self.mode == "error":
                raise WebLlmUnavailableError("All enabled Web-LLM providers failed: timeout")
            if self.mode == "failover":
                return WebLlmQueryResult(
                    site="chatgpt",
                    content="4",
                    latency_ms=420,
                    url="https://chatgpt.com",
                    failover_attempts=("gemini: cooling down",),
                )
            return WebLlmQueryResult(
                site="gemini",
                content="4",
                latency_ms=185,
                url="https://gemini.google.com/app",
                failover_attempts=(),
            )

        async def close_browser(self) -> bool:
            self.close_calls += 1
            was_open = self.is_browser_open
            self.is_browser_open = False
            return was_open

        async def aclose(self) -> None:
            return None

    fake_driver = _FakeWebLlmDriver()
    cfg = DaemonConfig(
        db_path=runtime_dir / "assistant_agent.db",
        token_path=runtime_dir / "daemon.token",
        uploads_dir=runtime_dir / "uploads",
        google_credentials_dir=runtime_dir / "credentials",
        github_credentials_dir=runtime_dir / "credentials",
        skills_dir=tmp_path / "skills",
        data_dir=tmp_path / "data",
    )
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        llm_client=_ScriptedLLM([]),  # type: ignore[arg-type]
        mcp_hub=_EmptyMCPHub(),  # type: ignore[arg-type]
        web_llm_registry=registry,
        web_llm_driver=fake_driver,  # type: ignore[arg-type]
        enable_cloud_auto_sync=False,
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as tc:
        assert TestClient(app).post("/web-llm/test").status_code == 401
        assert tc.post("/web-llm/diagnostics").status_code == 404

        # 1. Default close_browser_after=True closes browser when active_tabs == 0
        r1 = tc.post("/web-llm/test")
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["ok"] is True
        assert d1["site"] == "gemini"
        assert d1["latency_ms"] == 185
        assert d1["snippet"] == "4"
        assert d1["failover_attempts"] == []
        assert d1["error"] is None
        assert d1["status"]["browser_open"] is False
        assert fake_driver.close_calls == 1
        assert fake_driver.queries[-1] == "Reply with just the number: what is 2 + 2?"

        # 2. close_browser_after=False leaves browser open; failover attempts surfaced
        fake_driver.mode = "failover"
        r2 = tc.post("/web-llm/test", json={"close_browser_after": False})
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["ok"] is True
        assert d2["site"] == "chatgpt"
        assert d2["failover_attempts"] == ["gemini: cooling down"]
        assert d2["status"]["browser_open"] is True
        assert fake_driver.close_calls == 1

        # 3. active_tabs > 0 prevents closing underneath other tabs
        fake_driver.active_tabs = 1
        r3 = tc.post("/web-llm/test", json={"close_browser_after": True})
        assert r3.status_code == 200
        assert fake_driver.close_calls == 1
        fake_driver.active_tabs = 0

        # 4. Driver exception returns structured ok=False payload and closes browser
        fake_driver.mode = "error"
        r4 = tc.post("/web-llm/test")
        assert r4.status_code == 200
        d4 = r4.json()
        assert d4["ok"] is False
        assert d4["site"] is None
        assert "timeout" in (d4["error"] or "")
        assert fake_driver.close_calls == 2
