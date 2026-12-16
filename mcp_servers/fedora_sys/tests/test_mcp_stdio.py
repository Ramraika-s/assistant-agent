"""End-to-end MCP stdio transport tests for mcp_fedora_sys."""

from __future__ import annotations

import json
import sys

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

EXPECTED_TOOLS = {
    "get_current_time",
    "systemd_status",
    "journalctl_query",
    "dnf_check_update",
    "disk_usage",
    "system_health",
    "systemd_user_action",
    "systemd_system_action",
    "dnf_install_upgrade",
}


async def _exercise_stdio_server() -> None:
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_fedora_sys.server"],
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

        call_resp = await session.call_tool("disk_usage", {"path": "/"})
        assert call_resp.isError is False
        assert call_resp.content
        payload = json.loads(call_resp.content[0].text)
        assert payload["ok"] is True
        assert payload["path"] == "/"
        assert payload["total_gib"] > 0

        time_resp = await session.call_tool("get_current_time", {})
        assert time_resp.isError is False
        assert time_resp.content
        time_payload = json.loads(time_resp.content[0].text)
        assert time_payload["ok"] is True
        assert "date" in time_payload


def test_mcp_stdio_list_tools_and_disk_usage() -> None:
    anyio.run(_exercise_stdio_server)
