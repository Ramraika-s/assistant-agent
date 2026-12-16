"""End-to-end MCP stdio transport tests for mcp_dev_ops."""

from __future__ import annotations

import json
import sys

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

EXPECTED_TOOLS = {
    "git_status",
    "git_diff",
    "git_log",
    "podman_ps",
    "podman_logs",
    "git_commit",
    "podman_container_action",
    "podman_sandbox_run",
}


async def _exercise_stdio_server() -> None:
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_dev_ops.server"],
    )
    async with (
        stdio_client(server_params) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as session,
    ):
        await session.initialize()

        tools_resp = await session.list_tools()
        tool_names = {tool.name for tool in tools_resp.tools}
        assert tool_names == EXPECTED_TOOLS
        for tool in tools_resp.tools:
            assert isinstance(tool.inputSchema, dict)

        call_resp = await session.call_tool("podman_ps", {"all": True})
        assert call_resp.isError is False
        assert call_resp.content
        payload = json.loads(call_resp.content[0].text)
        assert payload["ok"] is True
        assert isinstance(payload["containers"], list)


def test_mcp_stdio_list_tools_and_podman_ps() -> None:
    anyio.run(_exercise_stdio_server)
