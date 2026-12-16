"""End-to-end MCP stdio transport tests for mcp_web_search."""

from __future__ import annotations

import sys

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

EXPECTED_TOOLS = {
    "web_search",
    "fetch_page",
}


async def _exercise_stdio_server() -> None:
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_web_search.server"],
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

        ssrf_resp = await session.call_tool("fetch_page", {"url": "http://127.0.0.1:8787/health"})
        assert ssrf_resp.isError is True

        dlp_resp = await session.call_tool("web_search", {"query": "/home/shivam/secret.txt"})
        assert dlp_resp.isError is True


def test_mcp_stdio_list_tools_and_guards() -> None:
    anyio.run(_exercise_stdio_server)
