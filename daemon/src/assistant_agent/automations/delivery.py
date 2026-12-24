"""Best-effort, non-fatal delivery handlers for automation run history, Telegram, and KDE."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

logger = logging.getLogger(__name__)

DesktopNotifier = Callable[[str, str, str], Awaitable[bool]]

_STATUS_EMOJI: dict[str, str] = {
    "completed": "✅",
    "failed": "❌",
    "cancelled": "🛑",
    "timed_out": "⏱",
    "awaiting_approval": "⏸",
}


async def send_desktop_notification(
    title: str,
    body: str,
    urgency: str = "normal",
    *,
    timeout_s: float = 3.0,
) -> bool:
    """Dispatch a non-blocking KDE Plasma desktop notification via notify-send.

    Gracefully no-ops in headless/test environments and never raises.
    """
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    if not (
        os.environ.get("DBUS_SESSION_BUS_ADDRESS")
        or os.environ.get("WAYLAND_DISPLAY")
        or os.environ.get("DISPLAY")
    ):
        return False
    binary = shutil.which("notify-send")
    if not binary:
        return False
    safe_urgency = urgency if urgency in {"low", "normal", "critical"} else "normal"
    safe_title = title.strip()[:120] or "Assistant Agent"
    safe_body = body.strip()[:600]
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            binary,
            "--app-name=Assistant Agent",
            f"--urgency={safe_urgency}",
            safe_title,
            safe_body,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), timeout=timeout_s)
        return proc.returncode == 0
    except TimeoutError:
        if proc is not None and proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
        logger.debug("notify-send timed out after %.1fs", timeout_s)
        return False
    except Exception as exc:
        logger.debug("notify-send failed: %s", exc)
        return False


class AutomationDeliveryService:
    """Dispatches default-ON best-effort notifications without ever failing the automation run."""

    def __init__(
        self,
        *,
        telegram_service: Any | None = None,
        desktop_notifier: DesktopNotifier | None = None,
    ) -> None:
        self._telegram_service = telegram_service
        self._desktop_notifier = desktop_notifier or send_desktop_notification

    async def _send_telegram_safe(self, text: str) -> bool:
        if self._telegram_service is None:
            return False
        fn = getattr(self._telegram_service, "send_notification", None)
        if not callable(fn):
            return False
        try:
            return bool(await fn(text))
        except Exception as exc:
            logger.debug("Automation Telegram delivery error (ignored): %s", exc)
            return False

    async def _send_desktop_safe(self, title: str, body: str, *, urgency: str = "normal") -> bool:
        try:
            return bool(await self._desktop_notifier(title, body, urgency))
        except Exception as exc:
            logger.debug("Automation desktop delivery error (ignored): %s", exc)
            return False

    async def notify_run_finished(self, automation: Any, run: Any) -> dict[str, bool]:
        """Send run completion/failure/timeout alerts honoring per-automation toggles."""
        status = str(getattr(run, "status", "completed"))
        name = str(getattr(automation, "name", "Automation"))
        emoji = _STATUS_EMOJI.get(status, "•")
        raw_summary = str(getattr(run, "summary", "") or getattr(run, "error", "") or status)
        snippet = " ".join(raw_summary.split())
        if len(snippet) > 400:
            snippet = snippet[:397] + "..."
        message = f"[Automation {emoji}] {name} — {snippet}"
        urgency = "normal" if status == "completed" else "critical"
        results = {"telegram": False, "desktop": False}
        if bool(getattr(automation, "notify_telegram", True)):
            results["telegram"] = await self._send_telegram_safe(message)
        if bool(getattr(automation, "notify_desktop", True)):
            results["desktop"] = await self._send_desktop_safe(
                f"Automation {status.replace('_', ' ').title()}: {name}",
                snippet,
                urgency=urgency,
            )
        return results

    async def notify_approval_needed(
        self,
        automation: Any,
        run: Any,
        *,
        step_name: str,
        tool_name: str,
        preview: str = "",
    ) -> dict[str, bool]:
        """Send pause_and_notify approval alerts over Telegram and KDE desktop."""
        del run
        name = str(getattr(automation, "name", "Automation"))
        snippet = " ".join((preview or tool_name).split())
        if len(snippet) > 300:
            snippet = snippet[:297] + "..."
        message = (
            f"[Automation ⏸] {name} — Approval needed for step '{step_name}' "
            f"({tool_name}): {snippet}"
        )
        results = {"telegram": False, "desktop": False}
        if bool(getattr(automation, "notify_telegram", True)):
            results["telegram"] = await self._send_telegram_safe(message)
        if bool(getattr(automation, "notify_desktop", True)):
            results["desktop"] = await self._send_desktop_safe(
                f"Approval Needed: {name}",
                f"Step '{step_name}' paused for {tool_name}",
                urgency="critical",
            )
        return results
