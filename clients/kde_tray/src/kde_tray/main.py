"""Entrypoint for the assistant-agent KDE Plasma 6 System Tray service."""

from __future__ import annotations

import asyncio
import contextlib
import signal

from dbus_fast import BusType
from dbus_fast.aio import MessageBus

from .app import TrayApp
from .config import TrayConfig
from .daemon_client import DaemonClient
from .notifications import ApprovalNotificationManager, DBusNotificationBackend
from .sni import (
    MENU_OBJECT_PATH,
    SNI_OBJECT_PATH,
    TRAY_BUS_NAME,
    DBusMenuInterface,
    StatusNotifierItemInterface,
    register_with_watcher,
)


async def serve(config: TrayConfig | None = None) -> None:
    """Connect to the user D-Bus session, export SNI/Menu, and run the poll loop."""
    cfg = config if config is not None else TrayConfig()
    daemon_client = DaemonClient(cfg)
    bus = await MessageBus(bus_type=BusType.SESSION).connect()

    backend = DBusNotificationBackend(bus)
    notifications = ApprovalNotificationManager(
        config=cfg,
        daemon_client=daemon_client,
        backend=backend,
    )
    sni = StatusNotifierItemInterface(daemon_base_url=cfg.daemon_base_url)

    app_holder: list[TrayApp] = []

    async def _refresh_now() -> None:
        if app_holder:
            await app_holder[0].poll_once()

    menu = DBusMenuInterface(
        daemon_base_url=cfg.daemon_base_url,
        on_refresh=_refresh_now,
    )
    app = TrayApp(
        config=cfg,
        daemon_client=daemon_client,
        sni=sni,
        menu=menu,
        notifications=notifications,
    )
    app_holder.append(app)

    bus.export(SNI_OBJECT_PATH, sni)
    bus.export(MENU_OBJECT_PATH, menu)
    await bus.request_name(TRAY_BUS_NAME)

    with contextlib.suppress(Exception):
        await backend.subscribe(
            notifications.handle_action_invoked,
            notifications.handle_notification_closed,
        )

    await register_with_watcher(bus, TRAY_BUS_NAME)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    try:
        await app.run_loop(stop_event)
    finally:
        await daemon_client.aclose()
        bus.disconnect()


def run() -> None:
    """Console script entrypoint: assistant-tray."""
    asyncio.run(serve())


if __name__ == "__main__":
    run()
