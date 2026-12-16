"""MCP stdio hub package for assistant-agent."""

from .hub import (
    MCPHub,
    MCPServerSpec,
    RegisteredTool,
    canonical_to_wire_name,
    default_server_specs,
    find_repo_root,
    wire_to_canonical_name,
)

__all__ = [
    "MCPHub",
    "MCPServerSpec",
    "RegisteredTool",
    "canonical_to_wire_name",
    "default_server_specs",
    "find_repo_root",
    "wire_to_canonical_name",
]
