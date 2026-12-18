"""Hermetic unit tests for WebLlmRegistry and BrowserSubagent-backed WebLlmDriver."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

import assistant_agent.agent.activity  # noqa: F401
from assistant_agent.browser.client import AgentBrowserClient
from assistant_agent.browser.policy import BrowserPolicyStore
from assistant_agent.config import ModelProfile
from assistant_agent.llm.client import LLMResponse, LLMToolCall
from assistant_agent.storage.db import Database
from assistant_agent.web_llm import (
    WebLlmBrowserClosedError,
    WebLlmDriver,
    WebLlmNeedsHumanError,
    WebLlmRegistry,
    WebLlmTransientError,
    WebLlmUnavailableError,
)


def _make_executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


class _MutableClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _FakeProcess:
    def __init__(self, stdout: bytes, stderr: bytes = b"", returncode: int = 0) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode

    async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
        self.stdin_received = input
        return (self._stdout, self._stderr)

    def kill(self) -> None:
        return None

    async def wait(self) -> int:
        return self.returncode


class _ScriptedWebLlmCli:
    """Fake agent-browser CLI state machine for hermetic BrowserSubagent + WebLlmDriver tests."""

    def __init__(self, site_behaviors: dict[str, dict[str, Any]]) -> None:
        self.site_behaviors = site_behaviors
        self.commands: list[list[str]] = []
        self.tabs: list[dict[str, Any]] = []
        self.active_idx: int = -1
        self.current_url: str = "about:blank"
        self.nudge_dismissed: bool = False
        self.submitted_text: str | None = None
        self.wait_count: int = 0
        self.closed_count: int = 0

    def _active_site_behavior(self) -> dict[str, Any]:
        for prefix, cfg in self.site_behaviors.items():
            if self.current_url.startswith(prefix):
                return cfg
        return {}

    async def exec_subprocess(self, *cmd: str, **_kwargs: Any) -> _FakeProcess:
        # Strip binary + global flags until the command verb
        args = list(cmd[1:])
        idx = 0
        while idx < len(args) and args[idx].startswith("--"):
            flag = args[idx]
            idx += 1
            if flag in {
                "--session",
                "--executable-path",
                "--profile",
                "--max-output",
                "--smooth-scrolling",
                "--idle-timeout",
            } or (flag == "--headed" and idx < len(args) and args[idx] in {"true", "false"}):
                idx += 1
        verb_args = args[idx:]
        self.commands.append(verb_args)
        verb = verb_args[0] if verb_args else ""

        def _ok(data: Any) -> _FakeProcess:
            return _FakeProcess(json.dumps({"success": True, "data": data}).encode("utf-8"))

        if verb == "open":
            url = verb_args[-1]
            self.current_url = url
            self.nudge_dismissed = False
            self.submitted_text = None
            self.wait_count = 0
            if not self.tabs:
                self.tabs = [{"id": "t1", "targetId": "tgt-1", "url": url, "active": True}]
                self.active_idx = 0
            else:
                self.tabs[self.active_idx]["url"] = url
            beh = self._active_site_behavior()
            final_url = str(beh.get("redirect_url") or url)
            self.current_url = final_url
            self.tabs[self.active_idx]["url"] = final_url
            return _ok({"url": final_url, "title": beh.get("title", "Mock Page")})

        if verb == "eval":
            js_b64 = verb_args[-1]
            import base64

            js = base64.b64decode(js_b64).decode("utf-8", errors="replace")
            if "window.location.assign(" in js:
                start = js.find("(") + 1
                end = js.rfind(")")
                url = json.loads(js[start:end])
                self.current_url = url
                self.nudge_dismissed = False
                self.submitted_text = None
                self.wait_count = 0
                if not self.tabs:
                    self.tabs = [{"id": "t1", "targetId": "tgt-1", "url": url, "active": True}]
                    self.active_idx = 0
                else:
                    self.tabs[self.active_idx]["url"] = url
                beh = self._active_site_behavior()
                final_url = str(beh.get("redirect_url") or url)
                self.current_url = final_url
                self.tabs[self.active_idx]["url"] = final_url
                return _ok({"value": True})
            if "window.focus()" in js:
                return _ok({"value": True})
            beh = self._active_site_behavior()
            if beh.get("use_eval_extractor"):
                if beh.get("has_stop_button") and self.wait_count == 0:
                    self.wait_count += 1
                    return _ok({"result": {"generating": True, "needs_human": None, "text": ""}})
                eval_seq = beh.get("eval_sequence")
                if isinstance(eval_seq, list) and eval_seq:
                    idx_seq = min(self.wait_count, len(eval_seq) - 1)
                    self.wait_count += 1
                    text_val = eval_seq[idx_seq]
                else:
                    text_val = beh.get("eval_markdown", "")
                return _ok(
                    {
                        "result": {
                            "generating": False,
                            "needs_human": None,
                            "text": text_val,
                            "fallback_read": False,
                        }
                    }
                )
            return _ok(
                {
                    "result": {
                        "generating": False,
                        "needs_human": None,
                        "text": "",
                        "fallback_read": True,
                    }
                }
            )

        if verb == "get":
            what = verb_args[1] if len(verb_args) > 1 else "url"
            beh = self._active_site_behavior()
            if what == "url":
                return _ok({"url": self.current_url})
            return _ok({"title": beh.get("title", "Mock Page")})

        if verb == "tab":
            sub = verb_args[1] if len(verb_args) > 1 else "list"
            if sub == "list":
                out_tabs = [
                    {**t, "active": (i == self.active_idx)} for i, t in enumerate(self.tabs)
                ]
                return _ok({"tabs": out_tabs})
            if sub == "new":
                new_id = f"t{len(self.tabs) + 1}"
                url = "about:blank"
                if "--" in verb_args:
                    url = verb_args[verb_args.index("--") + 1]
                self.tabs.append({"id": new_id, "targetId": f"tgt-{new_id}", "url": url})
                self.active_idx = len(self.tabs) - 1
                self.current_url = url
                return _ok({"id": new_id, "url": url})
            if sub == "close":
                if self.tabs:
                    self.tabs.pop(self.active_idx)
                    self.active_idx = min(self.active_idx, len(self.tabs) - 1)
                    self.current_url = (
                        self.tabs[self.active_idx]["url"] if self.active_idx >= 0 else "about:blank"
                    )
                return _ok({"closed": True})
            if sub == "--":
                target = verb_args[2]
                for i, t in enumerate(self.tabs):
                    if t["id"] == target or t["targetId"] == target:
                        self.active_idx = i
                        self.current_url = t["url"]
                        break
                return _ok({"url": self.current_url})

        if verb == "snapshot":
            beh = self._active_site_behavior()
            if beh.get("raise_closed_on_snapshot"):
                return _FakeProcess(
                    json.dumps(
                        {"success": False, "error": "Target closed by user", "code": "tab_gone"}
                    ).encode("utf-8")
                )
            if beh.get("captcha"):
                return _ok(
                    {
                        "snapshot": '- main:\n  - heading "Verify you are human" [ref=e1]\n',
                        "refs": {"@e1": {"role": "heading", "name": "Verify you are human"}},
                    }
                )
            if beh.get("soft_nudge") and not self.nudge_dismissed:
                return _ok(
                    {
                        "snapshot": (
                            '- dialog:\n  - button "Stay logged out" [ref=e1]\n'
                            '- textbox "Ask ChatGPT" [ref=e2]'
                        ),
                        "refs": {
                            "@e1": {"role": "button", "name": "Stay logged out"},
                            "@e2": {"role": "textbox", "name": "Ask ChatGPT"},
                        },
                    }
                )
            if (
                self.submitted_text is not None
                and self.wait_count == 0
                and beh.get("has_stop_button")
            ):
                return _ok(
                    {
                        "snapshot": '- button "Stop generating" [ref=e9]\n',
                        "refs": {"@e9": {"role": "button", "name": "Stop generating"}},
                    }
                )
            return _ok(
                {
                    "snapshot": '- main:\n  - textbox "Ask anything" [ref=e2]\n',
                    "refs": {"@e2": {"role": "textbox", "name": "Ask anything"}},
                }
            )

        if verb == "click":
            ref = verb_args[-1]
            if ref == "@e1":
                self.nudge_dismissed = True
            return _ok(
                {
                    "observation": {
                        "url": self.current_url,
                        "origin": self.current_url,
                        "snapshot": {
                            "kind": "full",
                            "tree": '- main:\n  - textbox "Ask anything" [ref=e2]\n',
                            "refs": {"@e2": {"role": "textbox", "name": "Ask anything"}},
                            "revision": 2,
                        },
                    }
                }
            )

        if verb == "batch":
            steps = json.loads((getattr(self, "_last_stdin", b"[]") or b"[]").decode("utf-8"))
            self.submitted_text = str(steps[0][3]) if steps else "prompt"
            return _FakeProcess(
                json.dumps(
                    [
                        {"success": True, "result": {"filled": True}},
                        {
                            "success": True,
                            "result": {
                                "observation": {
                                    "url": self.current_url,
                                    "origin": self.current_url,
                                    "snapshot": {
                                        "kind": "full",
                                        "tree": '- button "Stop generating" [ref=e9]',
                                        "refs": {
                                            "@e9": {"role": "button", "name": "Stop generating"}
                                        },
                                        "revision": 3,
                                    },
                                }
                            },
                        },
                    ]
                ).encode("utf-8")
            )

        if verb == "wait":
            self.wait_count += 1
            return _ok({"waited": True})

        if verb == "read":
            beh = self._active_site_behavior()
            return _ok({"url": self.current_url, "content": beh.get("read_markdown", "")})

        if verb == "close":
            self.closed_count += 1
            self.tabs.clear()
            self.active_idx = -1
            self.current_url = "about:blank"
            return _ok({"closed": True})

        return _ok({"ok": True})


class _ScriptedWebLlmAgentLLM:
    """Drives BrowserSubagent through realistic open -> snapshot -> fill/wait -> read cycles."""

    def __init__(self, cli: _ScriptedWebLlmCli, submit_summary: str = "SUBMITTED") -> None:
        self.cli = cli
        self.submit_summary = submit_summary
        self.calls: int = 0

    async def chat_completion(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        del profile, tools, reasoning_effort
        self.calls += 1

        mission = str(messages[1]["content"])
        start_tag = "<user_prompt>\n"
        end_tag = "\n</user_prompt>"
        u_start = mission.find(start_tag) + len(start_tag)
        u_end = mission.find(end_tag)
        user_prompt = mission[u_start:u_end] if u_start >= len(start_tag) and u_end != -1 else "hi"

        # Inspect last tool result if any
        last_tool_msg = next((m for m in reversed(messages) if m.get("role") == "tool"), None)
        if last_tool_msg is None:
            return LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id=f"tc_{self.calls}",
                        name="browser_snapshot",
                        arguments_raw=json.dumps({"interactive": True}),
                    ),
                ),
                model="fast",
                usage={},
            )

        last_name = str(last_tool_msg.get("name") or "")
        payload = json.loads(str(last_tool_msg.get("content") or "{}"))

        if last_name == "browser_snapshot":
            if payload.get("ok") is False:
                return LLMResponse(
                    content="",
                    reasoning_content=None,
                    tool_calls=(
                        LLMToolCall(
                            id=f"tc_{self.calls}",
                            name="browser_snapshot",
                            arguments_raw=json.dumps({"interactive": True}),
                        ),
                    ),
                    model="fast",
                    usage={},
                )
            snap_text = str(payload.get("snapshot") or payload.get("resolvedTree") or "")
            if "Verify you are human" in snap_text:
                return LLMResponse(
                    content="NEEDS_HUMAN_LOGIN: Cloudflare Turnstile challenge detected.",
                    reasoning_content=None,
                    tool_calls=(),
                    model="fast",
                    usage={},
                )
            if "Stay logged out" in snap_text:
                return LLMResponse(
                    content="",
                    reasoning_content=None,
                    tool_calls=(
                        LLMToolCall(
                            id=f"tc_{self.calls}",
                            name="browser_click",
                            arguments_raw=json.dumps({"ref": "@e1"}),
                        ),
                    ),
                    model="fast",
                    usage={},
                )
            return LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id=f"tc_{self.calls}",
                        name="browser_fill",
                        arguments_raw=json.dumps(
                            {"ref": "@e2", "text": user_prompt, "press_enter": True}
                        ),
                    ),
                ),
                model="fast",
                usage={},
            )

        if last_name == "browser_click":
            return LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id=f"tc_{self.calls}",
                        name="browser_fill",
                        arguments_raw=json.dumps(
                            {"ref": "@e2", "text": user_prompt, "press_enter": True}
                        ),
                    ),
                ),
                model="fast",
                usage={},
            )

        if last_name == "browser_fill":
            return LLMResponse(
                content=self.submit_summary,
                reasoning_content=None,
                tool_calls=(),
                model="fast",
                usage={},
            )

        return LLMResponse(
            content="Unexpected state",
            reasoning_content=None,
            tool_calls=(),
            model="fast",
            usage={},
        )


def _build_hermetic_driver(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    site_behaviors: dict[str, dict[str, Any]],
    *,
    enabled: bool = True,
    default_provider: str = "gemini",
) -> tuple[WebLlmRegistry, WebLlmDriver, _ScriptedWebLlmCli, _MutableClock, Database]:
    runtime_dir = tmp_path / "runtime"
    vault_path = runtime_dir / "credentials" / "web_llm.json"
    reg = WebLlmRegistry(vault_path)
    reg.update_settings(
        enabled=enabled,
        default_provider=default_provider,  # type: ignore[arg-type]
        idle_close_seconds=180,
    )

    bin_path = _make_executable(tmp_path / "bin" / "agent-browser")
    chrome_path = _make_executable(tmp_path / "bin" / "google-chrome-stable")
    policy = BrowserPolicyStore(runtime_dir / "browser_policy.json")
    db = Database(runtime_dir / "web_llm.db")

    cli = _ScriptedWebLlmCli(site_behaviors)

    async def _fake_exec(*cmd: str, **kwargs: Any) -> _FakeProcess:
        return await cli.exec_subprocess(*cmd, **kwargs)

    monkeypatch.setattr("asyncio.create_subprocess_exec", _fake_exec)

    # Capture stdin for batch calls cleanly
    client = AgentBrowserClient(
        session_name="web_llm",
        policy_store=policy,
        db=db,
        binary_path=bin_path,
        chrome_executable=chrome_path,
        profile_dir=runtime_dir / "browser-profiles" / "web_llm",
        profile_mode="isolated",
        headless=False,
        idle_close_seconds=180,
        repo_root=tmp_path,
    )
    orig_run_raw = client._run_raw

    async def _run_raw_with_stdin(
        command_args: Sequence[str],
        *,
        stdin_bytes: bytes | None = None,
        **kwargs: Any,
    ) -> Any:
        cli._last_stdin = stdin_bytes  # type: ignore[attr-defined]
        return await orig_run_raw(command_args, stdin_bytes=stdin_bytes, **kwargs)

    client._run_raw = _run_raw_with_stdin  # type: ignore[method-assign]

    llm = _ScriptedWebLlmAgentLLM(cli)
    clock = _MutableClock()
    driver = WebLlmDriver(
        runtime_dir=runtime_dir,
        registry=reg,
        policy_store=policy,
        db=db,
        llm_client=llm,  # type: ignore[arg-type]
        repo_root=tmp_path,
        browser_client=client,
        clock=clock,
        poll_interval_seconds=0.05,
    )
    return reg, driver, cli, clock, db


@pytest.mark.anyio
async def test_web_llm_registry_0600_and_driver_query_with_latex_and_disclaimer_trim(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    behaviors = {
        "https://gemini.google.com/app": {
            "use_eval_extractor": True,
            "has_stop_button": True,
            "eval_markdown": (
                "Gemini said\n\n"
                "KV caching reuses past keys $K_{1:t}$ for query $Q_t$.\n\n"
                "Google Terms and the Google Privacy Policy apply. "
                "Gemini is AI and can make mistakes."
            ),
        },
        "https://chatgpt.com": {
            "soft_nudge": True,
            "read_markdown": (
                "Python is a high-level programming language.\n\n"
                "ChatGPT can make mistakes. Check important info."
            ),
        },
    }
    reg, driver, cli, _, db = _build_hermetic_driver(tmp_path, monkeypatch, behaviors)

    assert stat.S_IMODE(os.stat(reg.path).st_mode) == 0o600
    snap = driver.status_snapshot()
    assert snap["engine"] == "agent-browser"
    assert snap["chrome_installed"] is True
    assert snap["chrome_initialized"] is True
    assert snap["browser_open"] is False
    assert driver._client is not None
    assert driver._client.session_name == "web_llm"
    assert driver._client.profile_dir == (tmp_path / "runtime" / "browser-profiles" / "web_llm")

    # 1. Gemini query preserves inline LaTeX and strips speaker/disclaimer chrome
    res_gem = await driver.query("Explain KV caching", preferred_site="gemini")
    assert res_gem.site == "gemini"
    assert res_gem.content == "KV caching reuses past keys $K_{1:t}$ for query $Q_t$."
    assert "Google Terms" not in res_gem.content
    assert driver.is_browser_open is True
    assert driver.active_tabs == 0

    # 2. ChatGPT query dismisses soft guest nudge ("Stay logged out") and returns clean text
    res_gpt = await driver.query("What is python", preferred_site="chatgpt")
    assert res_gpt.site == "chatgpt"
    assert res_gpt.content == "Python is a high-level programming language."
    assert cli.nudge_dismissed is True
    assert driver.active_tabs == 0

    # Domain history was recorded in shared Database
    history = db.list_domain_history(limit=20)
    domains = {h.domain for h in history}
    assert "gemini.google.com" in domains
    assert "chatgpt.com" in domains

    # idle_close_seconds updates sync to AgentBrowserClient
    reg.update_settings(idle_close_seconds=600)
    assert driver.status_snapshot()["idle_close_seconds"] == 600
    assert driver._client._explicit_idle_close_seconds == 600

    await driver.aclose()
    db.close()


@pytest.mark.anyio
async def test_web_llm_captcha_and_transient_error_failover_and_relaunch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    behaviors: dict[str, dict[str, Any]] = {
        "https://chatgpt.com": {
            "captcha": True,
        },
        "https://gemini.google.com/app": {
            "read_markdown": "4",
        },
    }
    reg, driver, cli, _, db = _build_hermetic_driver(
        tmp_path,
        monkeypatch,
        behaviors,
        default_provider="chatgpt",
    )

    # 1. ChatGPT hits Turnstile CAPTCHA -> leaves handoff tab & fails over to Gemini
    res = await driver.query("What is 2 + 2?")
    assert res.site == "gemini"
    assert res.content == "4"
    assert len(res.failover_attempts) == 1
    assert "chatgpt" in res.failover_attempts[0].lower()
    assert reg.get_effective_site_status("chatgpt")["status"] == "needs_human_login"
    assert driver.active_tabs >= 1

    # Focus window works while browser is open, and resume_site clears needs_human_login
    assert await driver.focus_window() is True
    resumed = driver.resume_site("chatgpt")
    assert resumed["status"] == "healthy"
    assert driver.active_tabs == 0

    # 2. Gemini emits transient site error -> marks cooling_down and fails over to ChatGPT
    behaviors["https://gemini.google.com/app"] = {
        "read_markdown": "Something went wrong. Please try again later.",
    }
    behaviors["https://chatgpt.com"] = {
        "read_markdown": "364",
    }
    res2 = await driver.query("What is 14 x 26 ?", preferred_site="gemini")
    assert res2.site == "chatgpt"
    assert res2.content == "364"
    assert len(res2.failover_attempts) == 1
    assert reg.get_effective_site_status("gemini")["status"] == "cooling_down"

    # 3. close_browser() + subsequent query relaunches cleanly without cooling down ChatGPT
    was_open = await driver.close_browser()
    assert was_open is True
    assert driver.is_browser_open is False
    res3 = await driver.query("What is 9 x 9 ?", preferred_site="chatgpt")
    assert res3.site == "chatgpt"
    assert res3.content == "364"
    assert reg.get_effective_site_status("chatgpt")["status"] == "healthy"

    # 4. Target closed error during query raises WebLlmBrowserClosedError without cooling down
    behaviors["https://chatgpt.com"] = {"raise_closed_on_snapshot": True}
    with pytest.raises((WebLlmBrowserClosedError, WebLlmUnavailableError)):
        await driver.query("Closed mid-flight", preferred_site="chatgpt")
    assert reg.get_effective_site_status("chatgpt")["status"] == "healthy"

    # 5. open_sign_in_window opens visible sign-in tabs cleanly
    pdir = await driver.open_sign_in_window("chatgpt")
    assert pdir == driver.profile_dir
    assert driver.is_browser_open is True
    assert driver.active_tabs >= 1

    await driver.aclose()
    db.close()


@pytest.mark.anyio
async def test_web_llm_missing_engine_or_disabled_fails_loudly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime_dir = tmp_path / "runtime"
    reg = WebLlmRegistry(runtime_dir / "credentials" / "web_llm.json")

    monkeypatch.setattr(
        "assistant_agent.web_llm.driver.resolve_agent_browser_binary",
        lambda **_kw: (_ for _ in ()).throw(FileNotFoundError("no binary")),
    )
    # Also test AgentBrowserNotFoundError specifically
    from assistant_agent.browser.client import AgentBrowserNotFoundError

    monkeypatch.setattr(
        "assistant_agent.web_llm.driver.resolve_agent_browser_binary",
        lambda **_kw: (_ for _ in ()).throw(AgentBrowserNotFoundError("missing agent-browser")),
    )

    driver = WebLlmDriver(runtime_dir=runtime_dir, registry=reg, repo_root=tmp_path)
    snap = driver.status_snapshot()
    assert snap["chrome_initialized"] is False
    ready, reason = driver.is_ready()
    assert ready is False
    assert reason and "disabled" in reason.lower()

    reg.update_settings(enabled=True)
    ready2, reason2 = driver.is_ready()
    assert ready2 is False
    assert reason2 and "agent-browser" in reason2.lower()

    with pytest.raises(WebLlmUnavailableError):
        await driver.query("Hello")

    with pytest.raises(WebLlmUnavailableError):
        await driver.open_sign_in_window()

    assert await driver.close_browser() is False
    await driver.aclose()


def test_parse_subagent_result_rejects_placeholders_and_detects_signals() -> None:
    from assistant_agent.browser.subagent import BrowserPendingApproval, BrowserSubagentResult
    from assistant_agent.web_llm.driver import _parse_subagent_result

    with pytest.raises(WebLlmNeedsHumanError):
        _parse_subagent_result(
            "gemini",
            BrowserSubagentResult(
                run_id="r1",
                status="completed",
                summary="NEEDS_HUMAN_LOGIN: Google sign-in page",
                steps_completed=2,
                step_limit=16,
                current_url="https://accounts.google.com",
            ),
        )

    with pytest.raises(WebLlmNeedsHumanError):
        _parse_subagent_result(
            "chatgpt",
            BrowserSubagentResult(
                run_id="r2",
                status="awaiting_approval",
                summary="Auth prompt",
                steps_completed=2,
                step_limit=16,
                current_url="https://chatgpt.com",
                pending_approval=BrowserPendingApproval(
                    kind="browser_action",
                    reason="Sign-in action requires confirmation.",
                    tool_name="browser_click",
                    arguments={"ref": "@e1"},
                    allowed_decisions=("approved", "denied"),
                ),
            ),
        )

    with pytest.raises(WebLlmTransientError):
        _parse_subagent_result(
            "gemini",
            BrowserSubagentResult(
                run_id="r3",
                status="completed",
                summary="TRANSIENT_SITE_ERROR: Rate limited",
                steps_completed=4,
                step_limit=16,
                current_url="https://gemini.google.com/app",
            ),
        )

    for placeholder in ("Gemini", "ChatGPT", "Thinking...", ""):
        with pytest.raises(WebLlmTransientError):
            _parse_subagent_result(
                "gemini",
                BrowserSubagentResult(
                    run_id="r4",
                    status="completed",
                    summary=placeholder,
                    steps_completed=3,
                    step_limit=16,
                    current_url="https://gemini.google.com/app",
                ),
            )


@pytest.mark.anyio
async def test_web_llm_driver_extracts_reply_when_subagent_narrates_and_waits_for_settle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    behaviors = {
        "https://chatgpt.com": {
            "use_eval_extractor": True,
            "eval_sequence": [
                "KV caching uses $K_",
                "KV caching uses $K_",
                "KV caching uses $K_{1:t}$ and $Q_t$.",
            ],
        }
    }
    _, driver, _, _, db = _build_hermetic_driver(tmp_path, monkeypatch, behaviors)
    assert driver.llm_client is not None
    driver.llm_client.submit_summary = (  # type: ignore[attr-defined]
        "The prompt has been submitted. Please wait while ChatGPT generates."
    )

    res = await driver.query("Explain KV caching", preferred_site="chatgpt")
    assert res.site == "chatgpt"
    assert res.content == "KV caching uses $K_{1:t}$ and $Q_t$."

    await driver.aclose()
    db.close()
