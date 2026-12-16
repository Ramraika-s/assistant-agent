#!/usr/bin/env python3
"""Verify mcp_servers/browser/run_browser_mcp.sh over real MCP stdio."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

REQUIRED_TOOLS = {
    "browser_navigate",
    "browser_snapshot",
    "browser_click",
    "browser_type",
}


async def _verify() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    wrapper = repo_root / "mcp_servers" / "browser" / "run_browser_mcp.sh"
    if not wrapper.is_file():
        raise FileNotFoundError(f"Wrapper script not found: {wrapper}")

    wayland_display = os.environ.get("WAYLAND_DISPLAY")
    print(f"WAYLAND_DISPLAY={wayland_display or '<unset>'}")

    server_params = StdioServerParameters(
        command=str(wrapper),
        args=[],
        env=dict(os.environ),
    )

    async with (
        stdio_client(server_params) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as session,
    ):
        await session.initialize()
        tools_resp = await session.list_tools()
        tool_names = sorted(tool.name for tool in tools_resp.tools)
        print(f"Exposed tool count: {len(tool_names)}")
        for name in tool_names:
            print(f"  - {name}")

        for tool in tools_resp.tools:
            if not isinstance(tool.inputSchema, dict):
                raise AssertionError(f"Tool {tool.name!r} missing dict inputSchema")

        missing = REQUIRED_TOOLS - set(tool_names)
        if missing:
            raise AssertionError(f"Missing required tools: {sorted(missing)}")

    print("Browser MCP stdio verification PASSED.")


def main() -> int:
    anyio.run(_verify)
    return 0


if __name__ == "__main__":
    sys.exit(main())
