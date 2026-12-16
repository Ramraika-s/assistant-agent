"""End-to-end MCP stdio transport tests for mcp_files_rag."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

EXPECTED_TOOLS = {
    "list_directory",
    "read_file",
    "search_files",
    "rag_index_directory",
    "rag_query",
    "write_or_edit_file",
    "organize_directory",
    "workspace_discard_or_restore",
}


async def _exercise_stdio_server(tmp_path: Path) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    docs = home / "Documents"
    docs.mkdir(parents=True)
    target = docs / "sample.txt"
    target.write_text("SECRET_SHOULD_NOT_APPEAR_IN_DRY_RUN", encoding="utf-8")

    env = dict(os.environ)
    env["ASSISTANT_AGENT_HOME_DIR"] = str(home)
    env["ASSISTANT_AGENT_REPO_ROOT"] = str(repo)

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_files_rag.server"],
        env=env,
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

        call_resp = await session.call_tool(
            "read_file",
            {"path": str(target), "dry_run": True},
        )
        assert call_resp.isError is False
        payload = json.loads(call_resp.content[0].text)
        assert payload["ok"] is True
        assert payload["dry_run"] is True
        assert payload["access_level"] == "tier_0_common"
        assert "content" not in payload
        assert "SECRET_SHOULD_NOT_APPEAR_IN_DRY_RUN" not in call_resp.content[0].text


def test_mcp_stdio_list_tools_and_dry_run_read_file(tmp_path: Path) -> None:
    anyio.run(_exercise_stdio_server, tmp_path)
