"""Coordinator loop polling daemon health & pending approvals for KDE tray."""

from __future__ import annotations

import asyncio
import contextlib

from .config import TrayConfig
from .daemon_client import DaemonClient, DaemonClientError
from .notifications import ApprovalNotificationManager
from .sni import DBusMenuInterface, StatusNotifierItemInterface, TraySnapshot


class TrayApp:
    """Polls local daemon health and pending approvals, updating SNI and notifications."""

    def __init__(
        self,
        *,
        config: TrayConfig,
        daemon_client: DaemonClient,
        sni: StatusNotifierItemInterface,
        menu: DBusMenuInterface,
        notifications: ApprovalNotificationManager,
    ) -> None:
        self.config = config
        self.daemon_client = daemon_client
        self.sni = sni
        self.menu = menu
        self.notifications = notifications
        self._active_approval_ids: set[str] = set()

    async def poll_once(self) -> TraySnapshot:
        """Fetch /health and /approvals?status=pending and reconcile tray + notifications."""
        try:
            health = await self.daemon_client.get_health()
        except DaemonClientError:
            snapshot = TraySnapshot(
                daemon_ok=False,
                llm_reachable=False,
                mcp_count=0,
                pending_count=0,
                daemon_base_url=self.config.daemon_base_url,
            )
            self.sni.update_snapshot(snapshot)
            self.menu.update_status_label(snapshot.status_line)
            return snapshot

        try:
            pending = await self.daemon_client.list_pending_approvals()
        except DaemonClientError:
            pending = []

        mcp_servers = health.get("mcp_servers")
        mcp_count = len(mcp_servers) if isinstance(mcp_servers, dict) else 0
        snapshot = TraySnapshot(
            daemon_ok=True,
            llm_reachable=bool(health.get("llm_reachable")),
            mcp_count=mcp_count,
            pending_count=len(pending),
            daemon_base_url=self.config.daemon_base_url,
        )
        self.sni.update_snapshot(snapshot)
        self.menu.update_status_label(snapshot.status_line)

        current_ids: set[str] = set()
        for ap in pending:
            ap_id = str(ap.get("id") or "")
            if not ap_id:
                continue
            current_ids.add(ap_id)
            with contextlib.suppress(Exception):
                await self.notifications.notify_pending_approval(ap)

        for stale_id in list(self._active_approval_ids - current_ids):
            await self.notifications.dismiss_approval(stale_id)

        self._active_approval_ids = current_ids
        return snapshot

    async def run_loop(self, stop_event: asyncio.Event) -> None:
        """Poll periodically until stop_event is set."""
        while not stop_event.is_set():
            await self.poll_once()
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=self.config.poll_interval_seconds,
                )
            except TimeoutError:
                continue
