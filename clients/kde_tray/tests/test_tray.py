"""Hermetic unit tests for TrayConfig, DaemonClient, SNI, DBusMenu, and Notifications."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest
from dbus_fast import Variant

from kde_tray.app import TrayApp
from kde_tray.config import TrayConfig
from kde_tray.daemon_client import DaemonClient, DaemonClientError
from kde_tray.notifications import ApprovalNotificationManager, open_console_url
from kde_tray.sni import DBusMenuInterface, StatusNotifierItemInterface


class FakeNotificationBackend:
    """In-memory notification backend recording Notify and CloseNotification calls."""

    def __init__(self) -> None:
        self._next_id = 100
        self.sent: list[dict[str, Any]] = []
        self.closed: list[int] = []

    async def notify(
        self,
        *,
        app_name: str,
        replaces_id: int,
        app_icon: str,
        summary: str,
        body: str,
        actions: list[str],
        hints: dict[str, Variant],
        expire_timeout: int,
    ) -> int:
        self._next_id += 1
        notif_id = self._next_id
        self.sent.append(
            {
                "id": notif_id,
                "app_name": app_name,
                "replaces_id": replaces_id,
                "app_icon": app_icon,
                "summary": summary,
                "body": body,
                "actions": actions,
                "hints": hints,
                "expire_timeout": expire_timeout,
            }
        )
        return notif_id

    async def close_notification(self, notification_id: int) -> None:
        self.closed.append(notification_id)


def test_tray_config_enforces_loopback_and_poll_bounds() -> None:
    cfg = TrayConfig(daemon_base_url="http://127.0.0.1:8787/", poll_interval_seconds=2.5)
    assert cfg.daemon_base_url == "http://127.0.0.1:8787"
    assert cfg.token_path.name == "daemon.token"
    assert cfg.token_path.parent.name == "runtime"
    assert TrayConfig(daemon_base_url="http://localhost:8787").daemon_base_url == (
        "http://localhost:8787"
    )

    for bad_url in (
        "http://0.0.0.0:8787",
        "https://api.openai.com/v1",
        "http://192.168.1.5:8787",
        "http://user:pass@127.0.0.1:8787",
    ):
        with pytest.raises(ValueError):
            TrayConfig(daemon_base_url=bad_url)

    for bad_poll in (0.1, 31.0):
        with pytest.raises(ValueError):
            TrayConfig(poll_interval_seconds=bad_poll)


@pytest.mark.anyio
async def test_daemon_client_health_pending_and_resolve(tmp_path: Path) -> None:
    seen: list[tuple[str, str, str | None]] = []
    token_file = tmp_path / "daemon.token"
    token_file.write_text("tray-secret-token\n", encoding="utf-8")

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.headers.get("authorization")))
        if request.url.path == "/health":
            return httpx.Response(
                200,
                json={"status": "ok", "llm_reachable": True, "mcp_servers": {"fedora_sys": 8}},
            )
        if request.url.path == "/approvals":
            return httpx.Response(200, json=[{"id": "ap_1", "tool_name": "dev_ops.git_commit"}])
        if request.url.path == "/approvals/ap_1/resolve":
            body = json.loads(request.content.decode("utf-8"))
            assert body == {"decision": "approved", "approved_by": "kde_notification"}
            return httpx.Response(
                200, json={"approval": {"status": "approved"}, "result_summary": "ok"}
            )
        return httpx.Response(500)

    cfg = TrayConfig(token_path=token_file)
    client = DaemonClient(cfg, transport=httpx.MockTransport(_handler))
    try:
        health = await client.get_health()
        assert health["llm_reachable"] is True
        pending = await client.list_pending_approvals()
        assert len(pending) == 1
        resolved = await client.resolve_approval("ap_1", "approved")
        assert resolved["approval"]["status"] == "approved"
    finally:
        await client.aclose()

    assert seen == [
        ("GET", "/health", "Bearer tray-secret-token"),
        ("GET", "/approvals", "Bearer tray-secret-token"),
        ("POST", "/approvals/ap_1/resolve", "Bearer tray-secret-token"),
    ]

    def _err_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    err_client = DaemonClient(TrayConfig(), transport=httpx.MockTransport(_err_handler))
    try:
        with pytest.raises(DaemonClientError):
            await err_client.get_health()
    finally:
        await err_client.aclose()


def test_sni_and_dbusmenu_introspection_and_activate() -> None:
    opened: list[str] = []
    sni = StatusNotifierItemInterface(open_url_fn=opened.append)
    menu = DBusMenuInterface(open_url_fn=opened.append)

    sni_intro = sni.introspect()
    assert {m.name for m in sni_intro.methods} == {
        "Activate",
        "SecondaryActivate",
        "ContextMenu",
        "Scroll",
    }
    assert {p.name for p in sni_intro.properties} >= {"Status", "IconName", "ToolTip", "Menu"}

    menu_intro = menu.introspect()
    assert {m.name for m in menu_intro.methods} == {
        "GetLayout",
        "GetGroupProperties",
        "GetProperty",
        "Event",
        "AboutToShow",
    }

    sni.handle_activate()
    menu.handle_event(2, "clicked")
    assert opened == ["http://127.0.0.1:8787/", "http://127.0.0.1:8787/"]


@pytest.mark.anyio
async def test_tray_poll_transitions_notifications_and_dismissal(tmp_path: Path) -> None:
    state: dict[str, Any] = {
        "online": True,
        "pending": [],
    }
    token_file = tmp_path / "daemon.token"
    token_file.write_text("tray-poll-token\n", encoding="utf-8")

    def _handler(request: httpx.Request) -> httpx.Response:
        if not state["online"]:
            raise httpx.ConnectError("daemon down", request=request)
        assert request.headers.get("authorization") == "Bearer tray-poll-token"
        if request.url.path == "/health":
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "llm_reachable": True,
                    "mcp_servers": {f"s{i}": 1 for i in range(6)},
                },
            )
        if request.url.path == "/approvals":
            return httpx.Response(200, json=state["pending"])
        return httpx.Response(404)

    cfg = TrayConfig(token_path=token_file)
    client = DaemonClient(cfg, transport=httpx.MockTransport(_handler))
    backend = FakeNotificationBackend()
    notifications = ApprovalNotificationManager(
        config=cfg,
        daemon_client=client,
        backend=backend,
    )
    sni = StatusNotifierItemInterface()
    menu = DBusMenuInterface()
    app = TrayApp(
        config=cfg,
        daemon_client=client,
        sni=sni,
        menu=menu,
        notifications=notifications,
    )

    try:
        # 1) Healthy, 0 pending -> Active / utilities-terminal
        snap1 = await app.poll_once()
        assert snap1.status == "Active"
        assert snap1.icon_name == "utilities-terminal"
        assert backend.sent == []

        # 2) New Tier 2 pending approval -> NeedsAttention / dialog-warning + persistent Notify
        state["pending"] = [
            {
                "id": "ap_t2",
                "tool_name": "fedora_sys.dnf_install_upgrade",
                "policy_tier": "tier_2_privileged",
                "dry_run_preview": "pkexec dnf5 install -y ripgrep",
            }
        ]
        snap2 = await app.poll_once()
        assert snap2.status == "NeedsAttention"
        assert snap2.icon_name == "dialog-warning"
        assert len(backend.sent) == 1
        notif = backend.sent[0]
        assert "Tier 2 / pkexec" in notif["summary"]
        assert notif["actions"] == [
            "approve",
            "Approve & Execute",
            "deny",
            "Deny",
            "open",
            "Open Web UI",
        ]
        assert notif["hints"]["urgency"].value == 2
        assert notif["expire_timeout"] == 0

        # 3) Polling again with same pending approval MUST NOT re-notify
        await app.poll_once()
        assert len(backend.sent) == 1

        # 4) Approval resolved externally -> CloseNotification called & returns to Active
        state["pending"] = []
        snap3 = await app.poll_once()
        assert snap3.status == "Active"
        assert backend.closed == [notif["id"]]

        # 5) Daemon unreachable -> NeedsAttention / network-offline
        state["online"] = False
        snap4 = await app.poll_once()
        assert snap4.status == "NeedsAttention"
        assert snap4.icon_name == "network-offline"
    finally:
        await client.aclose()


@pytest.mark.anyio
async def test_action_invoked_approve_deny_open_and_duplicate_guard() -> None:
    resolve_calls: list[tuple[str, str]] = []
    opened_urls: list[str] = []

    class _SlowClient:
        async def resolve_approval(self, approval_id: str, decision: str) -> dict[str, Any]:
            resolve_calls.append((approval_id, decision))
            await asyncio.sleep(0.02)
            return {"approval": {"status": decision}, "result_summary": "Done"}

    cfg = TrayConfig()
    backend = FakeNotificationBackend()
    mgr = ApprovalNotificationManager(
        config=cfg,
        daemon_client=_SlowClient(),  # type: ignore[arg-type]
        backend=backend,
        open_url_fn=opened_urls.append,
    )

    nid1 = await mgr.notify_pending_approval(
        {
            "id": "ap_clip",
            "tool_name": "kde_wayland.clipboard_read",
            "policy_tier": "tier_1_local_write",
            "dry_run_preview": "wl-paste --no-newline",
        }
    )
    assert nid1 is not None

    # Open Web UI action
    await mgr.handle_action_invoked(nid1, "open")
    assert opened_urls == ["http://127.0.0.1:8787/"]

    # Approve + duplicate click guard
    await asyncio.gather(
        mgr.handle_action_invoked(nid1, "approve"),
        mgr.handle_action_invoked(nid1, "approve"),
    )
    assert resolve_calls == [("ap_clip", "approved")]
    assert len(backend.sent) == 2  # original + follow-up

    # Deny flow
    nid2 = await mgr.notify_pending_approval(
        {
            "id": "ap_power",
            "tool_name": "kde_wayland.power_profile_set",
            "policy_tier": "tier_1_local_write",
            "dry_run_preview": "powerprofilesctl set performance",
        }
    )
    assert nid2 is not None
    await mgr.handle_action_invoked(nid2, "deny")
    assert resolve_calls[-1] == ("ap_power", "denied")


def test_open_console_url_uses_safe_popen(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def _fake_popen(argv: list[str], **kwargs: Any) -> Any:
        calls.append((argv, kwargs))
        return None

    monkeypatch.setattr(subprocess, "Popen", _fake_popen)
    open_console_url("http://127.0.0.1:8787/")
    assert calls[0][0] == ["xdg-open", "http://127.0.0.1:8787/"]
    assert calls[0][1]["shell"] is False
    assert calls[0][1]["stdout"] is subprocess.DEVNULL
    assert calls[0][1]["stderr"] is subprocess.DEVNULL
