"""Hermetic unit tests for KRunnerConfig, DaemonClient, and AssistantKRunnerInterface."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from kde_krunner.config import KRunnerConfig
from kde_krunner.daemon_client import DaemonClient, DaemonClientError
from kde_krunner.runner import (
    MAX_NOTIFY_BODY_CHARS,
    AssistantKRunnerInterface,
    open_console_url,
    send_notification,
    truncate_notification,
)


def test_config_enforces_loopback_only() -> None:
    cfg = KRunnerConfig(daemon_base_url="http://127.0.0.1:8787/")
    assert cfg.daemon_base_url == "http://127.0.0.1:8787"
    assert cfg.token_path.name == "daemon.token"
    assert cfg.token_path.parent.name == "runtime"
    assert KRunnerConfig(daemon_base_url="http://localhost:8787").daemon_base_url == (
        "http://localhost:8787"
    )
    assert KRunnerConfig(daemon_base_url="http://[::1]:8787").daemon_base_url == "http://[::1]:8787"

    for bad_url in (
        "http://0.0.0.0:8787",
        "https://api.openai.com/v1",
        "http://192.168.1.50:8787",
        "http://user:pass@127.0.0.1:8787",
        "ftp://127.0.0.1:8787",
    ):
        with pytest.raises(ValueError):
            KRunnerConfig(daemon_base_url=bad_url)


@pytest.mark.anyio
async def test_daemon_client_ask_and_error_handling(tmp_path: Path) -> None:
    seen_requests: list[tuple[str, str, dict[str, Any], str | None]] = []
    token_file = tmp_path / "daemon.token"
    token_file.write_text("krunner-secret-token\n", encoding="utf-8")

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_requests.append(
            (request.method, request.url.path, body, request.headers.get("authorization"))
        )
        if request.url.path == "/sessions":
            return httpx.Response(201, json={"id": "sess_123"})
        if request.url.path == "/sessions/sess_123/chat":
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "assistant_message": {"content": "Battery is at 85%."},
                },
            )
        return httpx.Response(404)

    cfg = KRunnerConfig(token_path=token_file)
    client = DaemonClient(cfg, transport=httpx.MockTransport(_ok_handler))
    try:
        res = await client.ask("check battery", model_profile="fast")
    finally:
        await client.aclose()

    assert res["status"] == "completed"
    assert seen_requests == [
        (
            "POST",
            "/sessions",
            {"title": "KRunner: check battery", "model_profile": "fast"},
            "Bearer krunner-secret-token",
        ),
        (
            "POST",
            "/sessions/sess_123/chat",
            {"content": "check battery", "model_profile": "fast"},
            "Bearer krunner-secret-token",
        ),
    ]

    def _503_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sessions":
            return httpx.Response(201, json={"id": "sess_down"})
        return httpx.Response(503, json={"detail": "llama-swap not running"})

    down_client = DaemonClient(cfg, transport=httpx.MockTransport(_503_handler))
    try:
        with pytest.raises(DaemonClientError, match="503"):
            await down_client.ask("hello")
    finally:
        await down_client.aclose()


def test_krunner_introspection_actions_and_match_is_pure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _forbid_http(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Match() must never make HTTP calls")

    monkeypatch.setattr(httpx.AsyncClient, "post", _forbid_http)

    cfg = KRunnerConfig()
    client = DaemonClient(cfg)
    iface = AssistantKRunnerInterface(cfg, client)

    # Verify dbus-fast accepts all D-Bus signatures on introspect()
    introspection = iface.introspect()
    method_names = {m.name for m in introspection.methods}
    assert method_names == {"Actions", "Match", "Run"}

    actions = iface.get_actions()
    assert actions == [
        ["open-console", "Open Web UI", "internet-web-browser"],
        ["run-primary", "Ask with Primary (gpt-oss-20b)", "system-run"],
    ]

    assert iface.match_query("firefox") == []
    assert iface.match_query("a") == []

    bare = iface.match_query("ai")
    assert len(bare) == 1
    assert bare[0][0] == "open-console"

    bare_space = iface.match_query("ai   ")
    assert len(bare_space) == 1
    assert bare_space[0][0] == "open-console"

    ask_matches = iface.match_query("ai check battery")
    assert len(ask_matches) == 2
    assert ask_matches[0][0].startswith("ask:")
    assert ask_matches[0][1] == "Ask Assistant (fast): check battery"
    assert ask_matches[0][5]["actions"].value == ["run-primary", "open-console"]
    assert ask_matches[1][0] == "open-console"


@pytest.mark.anyio
async def test_krunner_run_profiles_notifications_and_open_console() -> None:
    ask_calls: list[tuple[str, str]] = []
    notifications: list[tuple[str, str, str]] = []
    opened_urls: list[str] = []

    class _StubDaemonClient:
        def __init__(self, responses: list[dict[str, Any] | Exception]) -> None:
            self._responses = list(responses)

        async def ask(self, prompt: str, model_profile: str = "fast") -> dict[str, Any]:
            ask_calls.append((prompt, model_profile))
            item = self._responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

    def _rec_notify(title: str, body: str, *, urgency: str = "normal", timeout_ms: int = 8000):
        notifications.append((title, truncate_notification(body), urgency))

    def _rec_open(url: str) -> None:
        opened_urls.append(url)

    long_reply = "A" * 500
    stub_client = _StubDaemonClient(
        [
            {"status": "completed", "assistant_message": {"content": long_reply}},
            {
                "status": "awaiting_approval",
                "pending_approvals": [{"tool_name": "kde_wayland.clipboard_read"}],
            },
            DaemonClientError("Local LLM unavailable (HTTP 503)"),
        ]
    )
    iface = AssistantKRunnerInterface(
        KRunnerConfig(),
        stub_client,  # type: ignore[arg-type]
        notify_fn=_rec_notify,
        open_url_fn=_rec_open,
    )

    # Open console directly and via secondary action
    iface.run_match("open-console", "")
    matches = iface.match_query("ai check battery")
    match_id = matches[0][0]
    iface.run_match(match_id, "open-console")
    assert opened_urls == ["http://127.0.0.1:8787/", "http://127.0.0.1:8787/"]

    # Run default (fast) -> completed with 400-char truncation
    iface.run_match(match_id, "")
    await asyncio.gather(*list(iface._tasks))
    assert ask_calls[-1] == ("check battery", "fast")
    assert notifications[-1][0] == "Assistant (fast)"
    assert notifications[-1][2] == "normal"
    assert len(notifications[-1][1]) <= MAX_NOTIFY_BODY_CHARS
    assert notifications[-1][1].endswith("... [truncated]")

    # Run with actionId="run-primary" -> awaiting_approval
    iface.run_match(match_id, "run-primary")
    await asyncio.gather(*list(iface._tasks))
    assert ask_calls[-1] == ("check battery", "primary")
    assert notifications[-1][0] == "Assistant Approval Required"
    assert "kde_wayland.clipboard_read" in notifications[-1][1]
    assert "http://127.0.0.1:8787/" in notifications[-1][1]

    # Run on daemon error -> critical notification
    iface.run_match(match_id, "")
    await asyncio.gather(*list(iface._tasks))
    assert notifications[-1][0] == "Assistant Error"
    assert notifications[-1][2] == "critical"
    assert "503" in notifications[-1][1]


def test_notify_send_and_xdg_open_use_safe_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    run_calls: list[tuple[list[str], dict[str, Any]]] = []
    popen_calls: list[tuple[list[str], dict[str, Any]]] = []

    def _fake_run(argv: list[str], **kwargs: Any) -> Any:
        run_calls.append((argv, kwargs))
        return None

    def _fake_popen(argv: list[str], **kwargs: Any) -> Any:
        popen_calls.append((argv, kwargs))
        return None

    monkeypatch.setattr(subprocess, "run", _fake_run)
    monkeypatch.setattr(subprocess, "Popen", _fake_popen)

    send_notification("-title", "body\x00text", urgency="normal", timeout_ms=5000)
    assert len(run_calls) == 1
    argv, kwargs = run_calls[0]
    assert argv[:4] == [
        "notify-send",
        "--app-name=assistant-agent",
        "--urgency=normal",
        "--expire-time=5000",
    ]
    assert argv[4:] == ["--", "-title", "bodytext"]
    assert kwargs["shell"] is False

    open_console_url("http://127.0.0.1:8787/")
    assert popen_calls[0][0] == ["xdg-open", "http://127.0.0.1:8787/"]
    assert popen_calls[0][1]["shell"] is False
    assert popen_calls[0][1]["stdout"] is subprocess.DEVNULL
    assert popen_calls[0][1]["stderr"] is subprocess.DEVNULL
