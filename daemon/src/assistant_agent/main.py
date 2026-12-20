"""Entrypoint for running the local-first assistant-agent daemon."""

from __future__ import annotations

import asyncio

from assistant_agent.api import create_app
from assistant_agent.api.uds_auth import resolve_ipc_socket_path, run_dual_servers
from assistant_agent.config import DaemonConfig
from assistant_agent.mcp import find_repo_root


def run() -> None:
    """Start the FastAPI daemon on 127.0.0.1:8787 and SO_PEERCRED-gated IPC Unix socket."""
    config = DaemonConfig()
    repo_root = find_repo_root().resolve(strict=False)
    uds_path = resolve_ipc_socket_path(config.ipc_socket_path, repo_root=repo_root)
    app = create_app(config=config, repo_root=repo_root)
    asyncio.run(
        run_dual_servers(
            app,
            tcp_host=config.daemon_host,
            tcp_port=config.daemon_port,
            uds_path=uds_path,
            log_level="info",
        )
    )


if __name__ == "__main__":
    run()
