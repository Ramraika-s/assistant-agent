"""End-to-end MCP stdio transport tests for mcp_kde_wayland."""

from __future__ import annotations

import json
import sys

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

EXPECTED_TOOLS = {
    "audio_status",
    "display_and_session_info",
    "desktop_notify",
    "clipboard_read",
    "clipboard_write",
    "screenshot_capture",
    "audio_set_control",
    "power_profile_set",
}


async def _exercise_stdio_server() -> None:
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_kde_wayland.server"],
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

        call_resp = await session.call_tool("clipboard_read", {"dry_run": True})
        assert call_resp.isError is False
        assert call_resp.content
        payload = json.loads(call_resp.content[0].text)
        assert payload["ok"] is True
        assert payload["dry_run"] is True
        assert payload["requires_approval"] is True
        assert payload["argv"] == ["wl-paste", "--no-newline"]
        assert "text" not in payload


def test_mcp_stdio_list_tools_and_clipboard_read_dry_run() -> None:
    anyio.run(_exercise_stdio_server)
