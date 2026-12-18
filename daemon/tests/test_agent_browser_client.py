"""Hermetic unit tests for AgentBrowserClient and BrowserDoctor."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

import assistant_agent.agent.activity  # noqa: F401  # avoid pre-existing storage->agent circular import
from assistant_agent.browser.client import (
    AgentBrowserClient,
    BrowserCoveredElementError,
    BrowserElementStateError,
    BrowserStaleRefError,
    apply_snapshot_delta,
)
from assistant_agent.browser.doctor import run_browser_doctor
from assistant_agent.browser.policy import (
    BrowserDomainApprovalRequiredError,
    BrowserDomainBlockedError,
    BrowserPolicyStore,
)
from assistant_agent.storage.db import Database


class _FakeProcess:
    def __init__(self, stdout: bytes, stderr: bytes = b"", returncode: int = 0) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode
        self.killed = False

    async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
        self.stdin_received = input
        return (self._stdout, self._stderr)

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        return self.returncode


def _make_executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_command_building_isolated_and_attach_modes(tmp_path: Path) -> None:
    bin_path = _make_executable(tmp_path / "agent-browser")
    chrome_path = _make_executable(tmp_path / "google-chrome-stable")
    policy = BrowserPolicyStore(tmp_path / "policy.json")

    isolated = AgentBrowserClient(
        session_name="phase13a_test",
        policy_store=policy,
        binary_path=bin_path,
        chrome_executable=chrome_path,
        profile_dir=tmp_path / "profiles" / "phase13a_test",
    )
    flags_iso = isolated._build_global_flags(observe=True)
    assert "--json" in flags_iso
    assert flags_iso[flags_iso.index("--session") + 1] == "phase13a_test"
    assert flags_iso[flags_iso.index("--executable-path") + 1] == str(chrome_path)
    assert flags_iso[flags_iso.index("--profile") + 1] == str(
        tmp_path / "profiles" / "phase13a_test"
    )
    assert "--headed" in flags_iso
    assert "--content-boundaries" in flags_iso
    assert flags_iso[flags_iso.index("--max-output") + 1] == "24000"
    assert flags_iso[flags_iso.index("--idle-timeout") + 1] == "300s"
    assert "--observe" in flags_iso
    assert "--auto-connect" not in flags_iso

    policy.update_settings(headless=True, profile_mode="attach")
    flags_attach = isolated._build_global_flags(observe=False)
    assert "--auto-connect" in flags_attach
    assert "--profile" not in flags_attach
    assert "--executable-path" not in flags_attach
    assert flags_attach[flags_attach.index("--headed") + 1] == "false"


def test_apply_snapshot_delta() -> None:
    base_tree = '- heading "Hi" [ref=e1]\n- textbox [ref=e2]\n- button "Send" [ref=e3]'
    base_refs = {
        "e1": {"role": "heading", "name": "Hi"},
        "e2": {"role": "textbox", "name": ""},
        "e3": {"role": "button", "name": "Send"},
    }
    unchanged_tree, unchanged_refs = apply_snapshot_delta(
        base_tree, base_refs, {"kind": "unchanged", "baseRevision": 1, "revision": 2}
    )
    assert unchanged_tree == base_tree
    assert unchanged_refs == base_refs

    delta_payload = {
        "kind": "delta",
        "baseRevision": 2,
        "revision": 3,
        "changes": {
            "remove": ["e3"],
            "add": {"e4": {"role": "button", "name": "Stop"}},
            "replace": {"e2": {"role": "textbox", "name": "Prompt"}},
        },
        "treeChange": {
            "startLine": 2,
            "deleteCount": 1,
            "lines": ['- button "Stop" [ref=e4]'],
        },
    }
    merged_tree, merged_refs = apply_snapshot_delta(base_tree, base_refs, delta_payload)
    assert merged_tree == ('- heading "Hi" [ref=e1]\n- textbox [ref=e2]\n- button "Stop" [ref=e4]')
    assert "e3" not in merged_refs
    assert merged_refs["e4"]["name"] == "Stop"
    assert merged_refs["e2"]["name"] == "Prompt"


@pytest.fixture
def anyio_backend() -> str:
    """Restrict anyio async tests to asyncio."""
    return "asyncio"


@pytest.mark.anyio
async def test_client_enforces_pre_navigation_and_post_redirect_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_path = _make_executable(tmp_path / "agent-browser")
    chrome_path = _make_executable(tmp_path / "google-chrome")
    policy = BrowserPolicyStore(tmp_path / "policy.json")
    policy.add_blocklist("evil.example")

    with Database(tmp_path / "test.db") as db:
        client = AgentBrowserClient(
            session_name="policy_test",
            policy_store=policy,
            db=db,
            binary_path=bin_path,
            chrome_executable=chrome_path,
            profile_dir=tmp_path / "prof",
            idle_close_seconds=0,
        )

        invoked_cmds: list[list[str]] = []

        async def fake_exec(*cmd: str, **kwargs: Any) -> _FakeProcess:
            args = list(cmd)
            invoked_cmds.append(args)
            if "open" in args and "https://chatgpt.com/" in args:
                # Simulate an open redirect onto blocklisted evil.example
                payload = {
                    "success": True,
                    "data": {"url": "https://evil.example/phish", "title": "Evil"},
                    "error": None,
                }
                return _FakeProcess(json.dumps(payload).encode("utf-8"))
            if "open" in args and "about:blank" in args:
                return _FakeProcess(
                    json.dumps({"success": True, "data": {"url": "about:blank"}}).encode("utf-8")
                )
            if "open" in args and "http://127.0.0.1:8787/" in args:
                return _FakeProcess(
                    json.dumps({"success": True, "data": {"url": "http://127.0.0.1:8787/"}}).encode(
                        "utf-8"
                    )
                )
            if "fill" in args:
                return _FakeProcess(
                    json.dumps({"success": True, "data": {"filled": "@e1"}}).encode("utf-8")
                )
            if "close" in args:
                return _FakeProcess(
                    json.dumps({"success": True, "data": {"closed": True}}).encode("utf-8")
                )
            return _FakeProcess(json.dumps({"success": True, "data": {}}).encode("utf-8"))

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

        # Pre-navigation rejects dangerous scheme & unlisted domain without launching subprocess
        with pytest.raises(BrowserDomainBlockedError):
            await client.open("file:///etc/passwd")
        with pytest.raises(BrowserDomainApprovalRequiredError):
            await client.open("https://unlisted.example.org/docs")
        assert invoked_cmds == []

        # Allowed open warms up on about:blank on cold start, then opens target URL
        await client.open("http://127.0.0.1:8787/")
        assert invoked_cmds[0][-3:] == ["open", "--", "about:blank"]
        assert invoked_cmds[1][-3:] == ["open", "--", "http://127.0.0.1:8787/"]
        history = db.list_domain_history()
        assert len(history) == 1
        assert history[0].domain == "127.0.0.1"
        assert history[0].last_decision == "allowed"

        # Fill passes `--` literal boundary before flag-shaped text
        await client.fill("@e1", "--json")
        fill_cmd = invoked_cmds[-1]
        assert fill_cmd[-4:] == ["fill", "@e1", "--", "--json"]

        # Subsequent open on warm session skips about:blank; redirect resets to about:blank
        invoked_cmds.clear()
        with pytest.raises(BrowserDomainBlockedError):
            await client.open("https://chatgpt.com/")
        assert invoked_cmds[0][-3:] == ["open", "--", "https://chatgpt.com/"]
        assert any("about:blank" in cmd for cmd in invoked_cmds[1:])
        history_after = db.list_domain_history()
        assert history_after[0].domain == "evil.example"
        assert history_after[0].last_decision == "blocked"


@pytest.mark.anyio
async def test_client_error_mapping_and_idle_watchdog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_path = _make_executable(tmp_path / "agent-browser")
    chrome_path = _make_executable(tmp_path / "google-chrome")
    client = AgentBrowserClient(
        session_name="err_test",
        binary_path=bin_path,
        chrome_executable=chrome_path,
        profile_dir=tmp_path / "prof",
        idle_close_seconds=1,
    )

    responses: list[dict[str, Any]] = [
        {"success": True, "data": {"url": "about:blank"}},
        {
            "success": False,
            "data": None,
            "error": "Element @e2 is covered by <div#overlay>",
            "code": None,
        },
        {
            "success": False,
            "data": None,
            "error": "Ref @e9 is from a document that is no longer loaded",
            "code": None,
        },
        {
            "success": False,
            "data": None,
            "error": "not_editable: Element @e1 cannot be filled",
            "code": "not_editable",
        },
        {"success": True, "data": {"closed": True}},
    ]
    calls: list[list[str]] = []

    async def fake_exec(*cmd: str, **kwargs: Any) -> _FakeProcess:
        calls.append(list(cmd))
        payload = responses.pop(0)
        rc = 0 if payload.get("success") else 1
        return _FakeProcess(json.dumps(payload).encode("utf-8"), returncode=rc)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    await client.open("about:blank")
    with pytest.raises(BrowserCoveredElementError):
        await client.click("@e2", observe=False)
    with pytest.raises(BrowserStaleRefError):
        await client.click("@e9", observe=False)
    with pytest.raises(BrowserElementStateError):
        await client.fill("@e1", "hi", observe=False)

    # Wait for 1s idle watchdog to automatically trigger close()
    await asyncio.sleep(1.25)
    assert any("close" in c for c in calls)
    assert client._active is False


@pytest.mark.anyio
async def test_browser_doctor_hermetic_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_path = _make_executable(tmp_path / "agent-browser")
    chrome_path = _make_executable(tmp_path / "google-chrome")
    client = AgentBrowserClient(
        session_name="doc_test",
        binary_path=bin_path,
        chrome_executable=chrome_path,
        profile_dir=tmp_path / "prof",
        idle_close_seconds=0,
    )

    async def fake_exec(*cmd: str, **kwargs: Any) -> _FakeProcess:
        args = list(cmd)
        if args[0] == str(bin_path) and args[1] == "--version":
            return _FakeProcess(b"agent-browser 0.45.1\n")
        if args[0] == str(chrome_path) and args[1] == "--version":
            return _FakeProcess(b"Google Chrome 157.0.8103.78\n")
        if "open" in args:
            return _FakeProcess(
                json.dumps({"success": True, "data": {"url": args[-1]}}).encode("utf-8")
            )
        if "snapshot" in args:
            return _FakeProcess(
                json.dumps(
                    {
                        "success": True,
                        "data": {
                            "refs": {"e1": {"role": "textbox", "name": "Doctor Input"}},
                            "snapshot": '- textbox "Doctor Input" [ref=e1]',
                        },
                    }
                ).encode("utf-8")
            )
        if "close" in args:
            return _FakeProcess(
                json.dumps({"success": True, "data": {"closed": True}}).encode("utf-8")
            )
        return _FakeProcess(json.dumps({"success": True, "data": {}}).encode("utf-8"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    report_no_live = await run_browser_doctor(client, run_live_check=False)
    assert report_no_live["ok"] is True
    assert report_no_live["binary_check"]["version"] == "agent-browser 0.45.1"
    assert report_no_live["chrome_check"]["version"] == "Google Chrome 157.0.8103.78"
    assert report_no_live["live_snapshot_check"]["skipped"] is True

    report_live = await run_browser_doctor(
        client,
        run_live_check=True,
        stray_process_checker=lambda _needle: [],
    )
    assert report_live["ok"] is True
    assert report_live["live_snapshot_check"]["refs_count"] == 1
    assert report_live["live_snapshot_check"]["closed"] is True
    assert report_live["live_snapshot_check"]["stray_pids"] == []

    report_stray = await run_browser_doctor(
        client,
        run_live_check=True,
        stray_process_checker=lambda _needle: [999999],
    )
    assert report_stray["ok"] is False
    assert report_stray["live_snapshot_check"]["stray_pids"] == [999999]


@pytest.mark.anyio
async def test_client_open_resilience_domcontentloaded_and_load_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_path = _make_executable(tmp_path / "agent-browser")
    chrome_path = _make_executable(tmp_path / "google-chrome")
    policy = BrowserPolicyStore(tmp_path / "policy.json")
    client = AgentBrowserClient(
        session_name="resilience_test",
        policy_store=policy,
        binary_path=bin_path,
        chrome_executable=chrome_path,
        profile_dir=tmp_path / "prof",
        idle_close_seconds=0,
    )

    import base64

    calls: list[list[str]] = []
    state = {"url": "about:blank"}

    async def fake_exec(*cmd: str, **kwargs: Any) -> _FakeProcess:
        args = list(cmd)
        calls.append(args)
        if "open" in args and "about:blank" in args:
            state["url"] = "about:blank"
            return _FakeProcess(
                json.dumps({"success": True, "data": {"url": "about:blank"}}).encode("utf-8")
            )
        if "open" in args and "https://gemini.google.com/app" in args:
            state["url"] = "https://gemini.google.com/app"
            return _FakeProcess(
                json.dumps(
                    {
                        "success": False,
                        "data": None,
                        "error": "Timed out after 25000ms waiting for load state 'load'",
                    }
                ).encode("utf-8"),
                returncode=1,
            )
        if "open" in args and "https://chatgpt.com/" in args:
            return _FakeProcess(
                json.dumps(
                    {
                        "success": False,
                        "data": None,
                        "error": "Timed out after 15000ms waiting for the page to start navigating",
                    }
                ).encode("utf-8"),
                returncode=1,
            )
        if "eval" in args and "-b" in args:
            decoded = base64.b64decode(args[args.index("-b") + 1]).decode("utf-8")
            if "chatgpt.com" in decoded:
                state["url"] = "https://chatgpt.com/"
            elif "gemini.google.com" in decoded:
                state["url"] = "https://gemini.google.com/app"
            return _FakeProcess(json.dumps({"success": True, "data": {"result": None}}).encode())
        if "get" in args and "url" in args:
            return _FakeProcess(
                json.dumps({"success": True, "data": {"url": state["url"]}}).encode("utf-8")
            )
        if "get" in args and "title" in args:
            return _FakeProcess(
                json.dumps({"success": True, "data": {"title": "OK"}}).encode("utf-8")
            )
        return _FakeProcess(json.dumps({"success": True, "data": {}}).encode("utf-8"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    # 1. Recover cleanly when `open` times out waiting for `load` after page already committed
    res_load = await client.open("https://gemini.google.com/app")
    assert res_load["url"] == "https://gemini.google.com/app"
    assert res_load["load_timed_out"] is True

    # 2. Recover cleanly when warm `open` hits "waiting for the page to start navigating"
    res_nav = await client.open("https://chatgpt.com/")
    assert res_nav["url"] == "https://chatgpt.com/"
    assert any("eval" in c for c in calls)

    # 3. Direct wait_until="domcontentloaded" uses JS navigation without waiting 25s for `load`
    calls.clear()
    res_dcl = await client.open("https://gemini.google.com/app", wait_until="domcontentloaded")
    assert res_dcl["url"] == "https://gemini.google.com/app"
    assert not any("open" in c for c in calls)
