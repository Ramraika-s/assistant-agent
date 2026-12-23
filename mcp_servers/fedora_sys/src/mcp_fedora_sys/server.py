"""FastMCP stdio server exposing fedora_sys tools."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from . import tools

mcp = FastMCP("fedora_sys")


@mcp.tool()
def get_current_time() -> dict[str, Any]:
    """Return the current local system date, time, weekday, and timezone."""
    return tools.get_current_time()


@mcp.tool()
def systemd_status(
    unit: Annotated[str, Field(description="Systemd unit name (e.g. 'NetworkManager.service').")],
    scope: Annotated[
        Literal["system", "user"],
        Field(description="Systemd manager scope: 'system' or 'user' (default 'system')."),
    ] = "system",
) -> dict[str, Any]:
    """Inspect status of a systemd unit in system or user scope (read-only)."""
    return tools.systemd_status(unit=unit, scope=scope)


@mcp.tool()
def journalctl_query(
    unit: Annotated[
        str | None,
        Field(description="Optional systemd unit filter (e.g. 'assistant-agent-daemon.service')."),
    ] = None,
    scope: Annotated[
        Literal["system", "user"],
        Field(description="Journal scope: 'system' or 'user' (default 'system')."),
    ] = "system",
    lines: Annotated[
        int,
        Field(description="Maximum trailing log lines to return (1..200, default 50)."),
    ] = 50,
    since: Annotated[
        str | None,
        Field(
            description=(
                "Optional journalctl --since timestamp (e.g. '1 hour ago', no leading '-')."
            )
        ),
    ] = None,
    priority: Annotated[
        Literal[
            "emerg",
            "alert",
            "crit",
            "err",
            "warning",
            "notice",
            "info",
            "debug",
            "0",
            "1",
            "2",
            "3",
            "4",
            "5",
            "6",
            "7",
        ]
        | None,
        Field(description="Optional syslog priority filter (emerg..debug or 0..7)."),
    ] = None,
) -> dict[str, Any]:
    """Query bounded systemd journal logs (read-only).

    Do NOT use coding__code_run for journalctl.
    """
    return tools.journalctl_query(
        unit=unit,
        scope=scope,
        lines=lines,
        since=since,
        priority=priority,
    )


@mcp.tool()
def dnf_check_update() -> dict[str, Any]:
    """Check available dnf5 package updates using the local metadata cache (read-only)."""
    return tools.dnf_check_update()


@mcp.tool()
def disk_usage(
    path: Annotated[
        str,
        Field(description="Filesystem path to inspect (default '/', no '..' traversal)."),
    ] = "/",
) -> dict[str, Any]:
    """Inspect filesystem disk usage for a given path (read-only)."""
    return tools.disk_usage(path=path)


@mcp.tool()
def system_health() -> dict[str, Any]:
    """Return a structured host health snapshot (RAM, load, power, network)."""
    return tools.system_health()


@mcp.tool()
def systemd_user_action(
    unit: Annotated[str, Field(description="User systemd unit name to control.")],
    action: Annotated[
        Literal["start", "stop", "restart"],
        Field(description="Lifecycle action: 'start', 'stop', or 'restart'."),
    ],
    dry_run: Annotated[
        bool,
        Field(
            description="Preview action without executing (default true; Tier 1 approval required)."
        ),
    ] = True,
) -> dict[str, Any]:
    """Start, stop, or restart a systemd --user service (preview by default; Tier 1 approval)."""
    return tools.systemd_user_action(unit=unit, action=action, dry_run=dry_run)


@mcp.tool()
def systemd_system_action(
    unit: Annotated[str, Field(description="System-wide systemd unit name to control.")],
    action: Annotated[
        Literal["start", "stop", "restart"],
        Field(description="Lifecycle action: 'start', 'stop', or 'restart'."),
    ],
    dry_run: Annotated[
        bool,
        Field(description="Preview action without executing (default true; Tier 2 pkexec Polkit)."),
    ] = True,
) -> dict[str, Any]:
    """Start, stop, or restart a system systemd service via pkexec Polkit (Tier 2).

    Preview by default (`dry_run=True`).
    """
    return tools.systemd_system_action(unit=unit, action=action, dry_run=dry_run)


@mcp.tool()
def dnf_install_upgrade(
    action: Annotated[
        Literal["install", "upgrade"],
        Field(description="Package operation: 'install' or 'upgrade' (default 'upgrade')."),
    ] = "upgrade",
    packages: Annotated[
        list[str] | None,
        Field(description="dnf5 package names (required and non-empty when action='install')."),
    ] = None,
    dry_run: Annotated[
        bool,
        Field(description="Preview action without executing (default true; Tier 2 pkexec Polkit)."),
    ] = True,
) -> dict[str, Any]:
    """Install or upgrade Fedora packages via pkexec dnf5 Polkit (Tier 2; preview by default)."""
    return tools.dnf_install_upgrade(action=action, packages=packages, dry_run=dry_run)


def main() -> None:
    """Run the fedora_sys MCP server over stdio."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
