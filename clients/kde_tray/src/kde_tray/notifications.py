"""Interactive org.freedesktop.Notifications D-Bus client for approval prompts."""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from dbus_fast import Message, MessageType, Variant
from dbus_fast.aio import MessageBus

from .config import TrayConfig
from .daemon_client import DaemonClient, DaemonClientError

NOTIFICATIONS_BUS_NAME = "org.freedesktop.Notifications"
NOTIFICATIONS_OBJECT_PATH = "/org/freedesktop/Notifications"
NOTIFICATIONS_INTERFACE = "org.freedesktop.Notifications"

MAX_PREVIEW_CHARS = 300
_TRUNCATION_MARKER = "... [truncated]"

OpenUrlFn = Callable[[str], None]
ActionCallback = Callable[[int, str], Awaitable[None]]
ClosedCallback = Callable[[int, int], None]


def open_console_url(url: str) -> None:
    """Open the local Web UI URL in the default browser via xdg-open (shell=False)."""
    subprocess.Popen(
        ["xdg-open", url],
        shell=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def truncate_preview(text: str, max_chars: int = MAX_PREVIEW_CHARS) -> str:
    """Normalize whitespace, strip null bytes, and truncate cleanly."""
    cleaned = " ".join(text.replace("\x00", "").split())
    if len(cleaned) <= max_chars:
        return cleaned
    keep = max(0, max_chars - len(_TRUNCATION_MARKER))
    return cleaned[:keep].rstrip() + _TRUNCATION_MARKER


class NotificationBackend(Protocol):
    """Abstract notification transport for DBus or hermetic test doubles."""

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
    ) -> int: ...

    async def close_notification(self, notification_id: int) -> None: ...


class DBusNotificationBackend:
    """Pure dbus-fast client for org.freedesktop.Notifications."""

    def __init__(self, bus: MessageBus) -> None:
        self._bus = bus
        self._tasks: set[asyncio.Task[None]] = set()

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
        reply = await self._bus.call(
            Message(
                destination=NOTIFICATIONS_BUS_NAME,
                path=NOTIFICATIONS_OBJECT_PATH,
                interface=NOTIFICATIONS_INTERFACE,
                member="Notify",
                signature="susssasa{sv}i",
                body=[
                    app_name,
                    replaces_id,
                    app_icon,
                    summary,
                    body,
                    actions,
                    hints,
                    expire_timeout,
                ],
            )
        )
        if reply.message_type == MessageType.ERROR:
            raise RuntimeError(f"D-Bus Notify failed: {reply.body}")
        return int(reply.body[0])

    async def close_notification(self, notification_id: int) -> None:
        await self._bus.call(
            Message(
                destination=NOTIFICATIONS_BUS_NAME,
                path=NOTIFICATIONS_OBJECT_PATH,
                interface=NOTIFICATIONS_INTERFACE,
                member="CloseNotification",
                signature="u",
                body=[notification_id],
            )
        )

    async def subscribe(
        self,
        on_action: ActionCallback,
        on_closed: ClosedCallback,
    ) -> None:
        """Subscribe to ActionInvoked and NotificationClosed signals."""
        for member in ("ActionInvoked", "NotificationClosed"):
            rule = (
                "type='signal',"
                f"interface='{NOTIFICATIONS_INTERFACE}',"
                f"member='{member}',"
                f"path='{NOTIFICATIONS_OBJECT_PATH}'"
            )
            await self._bus.call(
                Message(
                    destination="org.freedesktop.DBus",
                    path="/org/freedesktop/DBus",
                    interface="org.freedesktop.DBus",
                    member="AddMatch",
                    signature="s",
                    body=[rule],
                )
            )

        def _handler(msg: Message) -> bool:
            if msg.message_type != MessageType.SIGNAL:
                return False
            if msg.interface != NOTIFICATIONS_INTERFACE or msg.path != NOTIFICATIONS_OBJECT_PATH:
                return False
            if msg.member == "ActionInvoked" and len(msg.body) >= 2:
                notif_id = int(msg.body[0])
                action_key = str(msg.body[1])
                task = asyncio.get_running_loop().create_task(on_action(notif_id, action_key))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
                return False
            if msg.member == "NotificationClosed" and len(msg.body) >= 2:
                notif_id = int(msg.body[0])
                reason = int(msg.body[1])
                on_closed(notif_id, reason)
                return False
            return False

        self._bus.add_message_handler(_handler)


class ApprovalNotificationManager:
    """Manages interactive Approve/Deny desktop notifications for pending approvals."""

    def __init__(
        self,
        *,
        config: TrayConfig,
        daemon_client: DaemonClient,
        backend: NotificationBackend,
        open_url_fn: OpenUrlFn = open_console_url,
    ) -> None:
        self.config = config
        self.daemon_client = daemon_client
        self.backend = backend
        self._open_url = open_url_fn

        self._approval_to_notif: dict[str, int] = {}
        self._notif_to_approval: dict[int, str] = {}
        self._approval_tools: dict[str, str] = {}
        self._notified_approvals: set[str] = set()
        self._resolving_approvals: set[str] = set()

    @staticmethod
    def build_summary(tool_name: str, policy_tier: str) -> str:
        """Build a clear notification summary showing tier and tool name."""
        if policy_tier == "tier_2_privileged":
            return f"Approval Required (Tier 2 / pkexec): {tool_name}"
        return f"Approval Required (Tier 1): {tool_name}"

    async def notify_pending_approval(self, approval: dict[str, Any]) -> int | None:
        """Show an interactive notification for a newly discovered pending approval."""
        approval_id = str(approval.get("id") or "")
        if not approval_id or approval_id in self._notified_approvals:
            return None

        tool_name = str(approval.get("tool_name") or "unknown_tool")
        policy_tier = str(approval.get("policy_tier") or "tier_1_local_write")
        preview_raw = str(
            approval.get("dry_run_preview")
            or approval.get("arguments_json")
            or "Open Web UI to review."
        )

        is_tier_2 = policy_tier == "tier_2_privileged"
        summary = self.build_summary(tool_name, policy_tier)
        body = truncate_preview(preview_raw, MAX_PREVIEW_CHARS)
        actions = [
            "approve",
            "Approve & Execute",
            "deny",
            "Deny",
            "open",
            "Open Web UI",
        ]
        hints = {
            "urgency": Variant("y", 2 if is_tier_2 else 1),
            "category": Variant("s", "device"),
        }

        notif_id = await self.backend.notify(
            app_name="assistant-agent",
            replaces_id=0,
            app_icon="dialog-warning",
            summary=summary,
            body=body,
            actions=actions,
            hints=hints,
            expire_timeout=0,
        )
        self._notified_approvals.add(approval_id)
        self._approval_tools[approval_id] = tool_name
        self._approval_to_notif[approval_id] = notif_id
        self._notif_to_approval[notif_id] = approval_id
        return notif_id

    async def handle_action_invoked(self, notification_id: int, action_key: str) -> None:
        """Handle user clicking Approve, Deny, or Open Web UI on a notification."""
        approval_id = self._notif_to_approval.get(notification_id)
        if not approval_id:
            return

        if action_key == "open":
            self._open_url(f"{self.config.daemon_base_url}/")
            return

        if action_key not in {"approve", "deny"}:
            return

        if approval_id in self._resolving_approvals:
            return

        self._resolving_approvals.add(approval_id)
        self._notif_to_approval.pop(notification_id, None)
        self._approval_to_notif.pop(approval_id, None)
        tool_name = self._approval_tools.get(approval_id, "tool")

        try:
            decision = "approved" if action_key == "approve" else "denied"
            res = await self.daemon_client.resolve_approval(
                approval_id,
                decision,  # type: ignore[arg-type]
            )
            if decision == "denied":
                await self._send_followup(
                    f"Denied: {tool_name}",
                    "Tool execution was denied.",
                    urgency=1,
                )
            else:
                err_text = res.get("error_text")
                if err_text:
                    await self._send_followup(
                        f"Executed with Error: {tool_name}",
                        truncate_preview(str(err_text), MAX_PREVIEW_CHARS),
                        urgency=2,
                    )
                else:
                    summary_txt = res.get("result_summary") or "Completed successfully."
                    await self._send_followup(
                        f"Approved & Executed: {tool_name}",
                        truncate_preview(str(summary_txt), MAX_PREVIEW_CHARS),
                        urgency=1,
                    )
        except DaemonClientError as exc:
            await self._send_followup(
                f"Approval Resolution Failed: {tool_name}",
                truncate_preview(str(exc), MAX_PREVIEW_CHARS),
                urgency=2,
            )
        finally:
            self._resolving_approvals.discard(approval_id)

    def handle_notification_closed(self, notification_id: int, reason: int) -> None:
        """Clean up active notification mapping when closed by user or server."""
        del reason
        approval_id = self._notif_to_approval.pop(notification_id, None)
        if approval_id is not None:
            self._approval_to_notif.pop(approval_id, None)

    async def dismiss_approval(self, approval_id: str) -> None:
        """Dismiss notification if the approval was resolved externally (e.g. Web UI)."""
        self._notified_approvals.discard(approval_id)
        self._approval_tools.pop(approval_id, None)
        notif_id = self._approval_to_notif.pop(approval_id, None)
        if notif_id is not None:
            self._notif_to_approval.pop(notif_id, None)
            with contextlib.suppress(Exception):
                await self.backend.close_notification(notif_id)

    async def _send_followup(self, summary: str, body: str, *, urgency: int) -> None:
        with contextlib.suppress(Exception):
            await self.backend.notify(
                app_name="assistant-agent",
                replaces_id=0,
                app_icon="utilities-terminal",
                summary=summary,
                body=body,
                actions=[],
                hints={"urgency": Variant("y", urgency)},
                expire_timeout=8000,
            )
