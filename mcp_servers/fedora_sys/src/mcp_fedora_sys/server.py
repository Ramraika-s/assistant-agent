"""FastMCP stdio server exposing fedora_sys tools."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.fastmcp import FastMCP

from . import tools

mcp = FastMCP("fedora_sys")


@mcp.tool()
def get_current_time() -> dict[str, Any]:
    """Return the current local system date, time, weekday, and timezone."""
    return tools.get_current_time()


@mcp.tool()
def systemd_status(
    unit: str,
    scope: Literal["system", "user"] = "system",
) -> dict[str, Any]:
    """Inspect status of a systemd unit in system or user scope."""
    return tools.systemd_status(unit=unit, scope=scope)


@mcp.tool()
def journalctl_query(
    unit: str | None = None,
    scope: Literal["system", "user"] = "system",
    lines: int = 50,
    since: str | None = None,
    priority: str | None = None,
) -> dict[str, Any]:
    """Query bounded systemd journal logs."""
    return tools.journalctl_query(
        unit=unit,
        scope=scope,
        lines=lines,
        since=since,
        priority=priority,
    )


@mcp.tool()
def dnf_check_update() -> dict[str, Any]:
    """Check available dnf5 package updates using the local metadata cache."""
    return tools.dnf_check_update()


@mcp.tool()
def disk_usage(path: str = "/") -> dict[str, Any]:
    """Inspect filesystem disk usage for a given path."""
    return tools.disk_usage(path=path)


@mcp.tool()
def system_health() -> dict[str, Any]:
    """Return a structured host health snapshot (RAM, load, power, network)."""
    return tools.system_health()


@mcp.tool()
def systemd_user_action(
    unit: str,
    action: Literal["start", "stop", "restart"],
    dry_run: bool = True,
) -> dict[str, Any]:
    """Start, stop, or restart a systemd --user service (preview by default)."""
    return tools.systemd_user_action(unit=unit, action=action, dry_run=dry_run)


@mcp.tool()
def systemd_system_action(
    unit: str,
    action: Literal["start", "stop", "restart"],
    dry_run: bool = True,
) -> dict[str, Any]:
    """Start, stop, or restart a system systemd service via pkexec (preview by default)."""
    return tools.systemd_system_action(unit=unit, action=action, dry_run=dry_run)


@mcp.tool()
def dnf_install_upgrade(
    action: Literal["install", "upgrade"] = "upgrade",
    packages: list[str] | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Install or upgrade Fedora packages via pkexec dnf5 (preview by default)."""
    return tools.dnf_install_upgrade(action=action, packages=packages, dry_run=dry_run)


def main() -> None:
    """Run the fedora_sys MCP server over stdio."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
