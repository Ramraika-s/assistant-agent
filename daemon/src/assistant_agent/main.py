"""Entrypoint for running the local-first assistant-agent daemon."""

from __future__ import annotations

import uvicorn

from assistant_agent.api import create_app
from assistant_agent.config import DaemonConfig


def run() -> None:
    """Start the FastAPI daemon bound strictly to loopback (127.0.0.1:8787)."""
    config = DaemonConfig()
    app = create_app(config=config)
    uvicorn.run(app, host=config.daemon_host, port=config.daemon_port, log_level="info")


if __name__ == "__main__":
    run()
