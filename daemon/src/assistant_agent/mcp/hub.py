"""MCP stdio client hub managing local isolated MCP tool servers."""

from __future__ import annotations

import os
from collections.abc import Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

WIRE_SEPARATOR = "__"


def canonical_to_wire_name(canonical_name: str) -> str:
    """Convert canonical policy name ('server.tool') to OpenAI wire name ('server__tool')."""
    if "." not in canonical_name:
        raise ValueError(f"Canonical tool name must be '<server>.<tool>' (got {canonical_name!r})")
    server, tool = canonical_name.split(".", 1)
    if not server or not tool or "." in tool or WIRE_SEPARATOR in server:
        raise ValueError(f"Invalid canonical tool name: {canonical_name!r}")
    return f"{server}{WIRE_SEPARATOR}{tool}"


def wire_to_canonical_name(wire_name: str) -> str:
    """Convert OpenAI wire name ('server__tool') back to canonical policy name ('server.tool')."""
    if WIRE_SEPARATOR not in wire_name:
        raise ValueError(f"Wire tool name must be '<server>__<tool>' (got {wire_name!r})")
    server, tool = wire_name.split(WIRE_SEPARATOR, 1)
    if not server or not tool or "." in server or "." in tool:
        raise ValueError(f"Invalid wire tool name: {wire_name!r}")
    return f"{server}.{tool}"


@dataclass(frozen=True, slots=True)
class MCPServerSpec:
    """Launch specification for a local stdio MCP server."""

    name: str
    command: str
    args: tuple[str, ...]
    cwd: Path | None = None
    inherit_env: bool = True
    extra_env: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class RegisteredTool:
    """Tool metadata discovered from a connected MCP server."""

    server_name: str
    tool_name: str
    canonical_name: str
    wire_name: str
    description: str
    input_schema: dict[str, Any]


def find_repo_root() -> Path:
    """Locate the repository root containing mcp_servers/, falling back to cwd."""
    candidate = Path(__file__).resolve().parents[4]
    if (candidate / "mcp_servers").is_dir():
        return candidate
    cwd = Path.cwd()
    if (cwd / "mcp_servers").is_dir():
        return cwd
    return candidate


def default_server_specs(
    repo_root: Path | None = None,
    *,
    google_credentials_dir: Path | str | None = None,
    google_mcp_enabled: bool = False,
    github_credentials_dir: Path | str | None = None,
    github_mcp_enabled: bool = False,
) -> tuple[MCPServerSpec, ...]:
    """Return the default local stdio MCP server specs plus opt-in connectors."""
    root = repo_root if repo_root is not None else find_repo_root()
    specs: list[MCPServerSpec] = [
        MCPServerSpec(
            name="fedora_sys",
            command=str(root / "mcp_servers" / "fedora_sys" / ".venv" / "bin" / "python"),
            args=("-m", "mcp_fedora_sys.server"),
            cwd=root / "mcp_servers" / "fedora_sys",
        ),
        MCPServerSpec(
            name="dev_ops",
            command=str(root / "mcp_servers" / "dev_ops" / ".venv" / "bin" / "python"),
            args=("-m", "mcp_dev_ops.server"),
            cwd=root / "mcp_servers" / "dev_ops",
        ),
        MCPServerSpec(
            name="web_search",
            command=str(root / "mcp_servers" / "web_search" / ".venv" / "bin" / "python"),
            args=("-m", "mcp_web_search.server"),
            cwd=root / "mcp_servers" / "web_search",
        ),
        MCPServerSpec(
            name="files_rag",
            command=str(root / "mcp_servers" / "files_rag" / ".venv" / "bin" / "python"),
            args=("-m", "mcp_files_rag.server"),
            cwd=root / "mcp_servers" / "files_rag",
        ),
        MCPServerSpec(
            name="browser",
            command=str(root / "mcp_servers" / "browser" / "run_browser_mcp.sh"),
            args=(),
            cwd=root / "mcp_servers" / "browser",
            inherit_env=True,
        ),
        MCPServerSpec(
            name="kde_wayland",
            command=str(root / "mcp_servers" / "kde_wayland" / ".venv" / "bin" / "python"),
            args=("-m", "mcp_kde_wayland.server"),
            cwd=root / "mcp_servers" / "kde_wayland",
            inherit_env=True,
        ),
    ]

    raw_creds = (
        Path(google_credentials_dir)
        if google_credentials_dir is not None
        else Path("runtime/credentials")
    )
    creds_dir = (raw_creds if raw_creds.is_absolute() else (root / raw_creds)).resolve(strict=False)
    if google_mcp_enabled or (creds_dir / "google_token.json").is_file():
        specs.append(
            MCPServerSpec(
                name="google",
                command=str(root / "daemon" / ".venv" / "bin" / "python"),
                args=("-m", "mcp_servers.google_workspace.server"),
                cwd=root,
                inherit_env=True,
                extra_env=(("GOOGLE_CREDENTIALS_DIR", str(creds_dir)),),
            )
        )

    raw_github_creds = (
        Path(github_credentials_dir)
        if github_credentials_dir is not None
        else Path("runtime/credentials")
    )
    github_creds_dir = (
        raw_github_creds if raw_github_creds.is_absolute() else (root / raw_github_creds)
    ).resolve(strict=False)
    if github_mcp_enabled or (github_creds_dir / "github_token").is_file():
        specs.append(
            MCPServerSpec(
                name="github",
                command=str(root / "daemon" / ".venv" / "bin" / "python"),
                args=("-m", "mcp_servers.github_mcp.server"),
                cwd=root,
                inherit_env=True,
                extra_env=(("GITHUB_CREDENTIALS_DIR", str(github_creds_dir)),),
            )
        )

    return tuple(specs)


class MCPHub:
    """Manages lifecycle and tool dispatch across local stdio MCP servers."""

    def __init__(self, server_specs: Sequence[MCPServerSpec] | None = None) -> None:
        self._specs: tuple[MCPServerSpec, ...] = (
            tuple(server_specs) if server_specs is not None else default_server_specs()
        )
        self._exit_stack: AsyncExitStack | None = None
        self._sessions: dict[str, ClientSession] = {}
        self._server_tool_counts: dict[str, int] = {}
        self._tools_by_canonical: dict[str, RegisteredTool] = {}

    async def start(self) -> None:
        """Spawn and initialize all configured stdio MCP servers cleanly."""
        if self._exit_stack is not None:
            return
        stack = AsyncExitStack()
        try:
            for spec in self._specs:
                env = dict(os.environ) if spec.inherit_env else None
                if spec.extra_env:
                    env = dict(env or {})
                    env.update(spec.extra_env)
                params = StdioServerParameters(
                    command=spec.command,
                    args=list(spec.args),
                    cwd=str(spec.cwd) if spec.cwd is not None else None,
                    env=env,
                )
                read_stream, write_stream = await stack.enter_async_context(stdio_client(params))
                session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
                await session.initialize()
                tools_resp = await session.list_tools()

                self._sessions[spec.name] = session
                self._server_tool_counts[spec.name] = len(tools_resp.tools)
                for tool in tools_resp.tools:
                    canonical = f"{spec.name}.{tool.name}"
                    wire = canonical_to_wire_name(canonical)
                    self._tools_by_canonical[canonical] = RegisteredTool(
                        server_name=spec.name,
                        tool_name=tool.name,
                        canonical_name=canonical,
                        wire_name=wire,
                        description=tool.description or "",
                        input_schema=(
                            dict(tool.inputSchema)
                            if isinstance(tool.inputSchema, dict)
                            else {"type": "object", "properties": {}}
                        ),
                    )
            self._exit_stack = stack
        except Exception:
            await stack.aclose()
            self._sessions.clear()
            self._server_tool_counts.clear()
            self._tools_by_canonical.clear()
            raise

    async def stop(self) -> None:
        """Shut down all MCP stdio sessions and terminate child processes."""
        if self._exit_stack is not None:
            try:
                await self._exit_stack.aclose()
            finally:
                self._exit_stack = None
                self._sessions.clear()
                self._server_tool_counts.clear()
                self._tools_by_canonical.clear()

    def list_connected_servers(self) -> dict[str, int]:
        """Return mapping of connected server name to discovered tool count."""
        return dict(self._server_tool_counts)

    def list_openai_tools(
        self,
        allowed_canonical_names: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Return discovered tools formatted for OpenAI-compatible chat completions."""
        return [
            {
                "type": "function",
                "function": {
                    "name": entry.wire_name,
                    "description": entry.description,
                    "parameters": entry.input_schema,
                },
            }
            for entry in self._tools_by_canonical.values()
            if allowed_canonical_names is None or entry.canonical_name in allowed_canonical_names
        ]

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        """Invoke a discovered MCP tool by canonical '<server>.<tool>' name."""
        entry = self._tools_by_canonical.get(canonical_name)
        if entry is None:
            raise KeyError(f"Tool not registered in MCPHub: {canonical_name!r}")
        session = self._sessions.get(entry.server_name)
        if session is None:
            raise RuntimeError(f"MCP server {entry.server_name!r} is not connected")

        result = await session.call_tool(entry.tool_name, arguments)
        parts: list[str] = []
        for item in result.content:
            text = getattr(item, "text", None)
            parts.append(text if isinstance(text, str) else str(item))
        rendered = "\n".join(parts)
        if result.isError:
            raise RuntimeError(rendered or f"MCP tool {canonical_name!r} returned an error")
        return rendered
