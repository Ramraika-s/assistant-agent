"""Entrypoint for the assistant-agent Plasma 6 KRunner D-Bus service."""

from __future__ import annotations

import asyncio
import signal

from dbus_fast import BusType
from dbus_fast.aio import MessageBus

from .config import KRunnerConfig
from .daemon_client import DaemonClient
from .runner import BUS_NAME, OBJECT_PATH, AssistantKRunnerInterface


async def serve(config: KRunnerConfig | None = None) -> None:
    """Connect to the user D-Bus session, export /KRunner, and wait for shutdown."""
    cfg = config if config is not None else KRunnerConfig()
    client = DaemonClient(cfg)
    interface = AssistantKRunnerInterface(cfg, client)
    bus = await MessageBus(bus_type=BusType.SESSION).connect()
    bus.export(OBJECT_PATH, interface)
    await bus.request_name(BUS_NAME)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    try:
        await stop_event.wait()
    finally:
        await interface.shutdown()
        await client.aclose()
        bus.disconnect()


def run() -> None:
    """Console script entrypoint: assistant-krunner."""
    asyncio.run(serve())


if __name__ == "__main__":
    run()
