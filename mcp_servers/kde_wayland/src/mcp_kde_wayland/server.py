"""FastMCP stdio server exposing kde_wayland tools."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.fastmcp import FastMCP

from . import tools

mcp = FastMCP("kde_wayland")


@mcp.tool()
def audio_status() -> dict[str, Any]:
    """Inspect PipeWire default audio sink and source volume and mute state."""
    return tools.audio_status()


@mcp.tool()
def display_and_session_info() -> dict[str, Any]:
    """Return a structured KDE Wayland session, power profile, battery, and display snapshot."""
    return tools.display_and_session_info()


@mcp.tool()
def desktop_notify(
    title: str,
    body: str,
    urgency: Literal["low", "normal", "critical"] = "normal",
    timeout_ms: int = 5000,
) -> dict[str, Any]:
    """Send a local KDE desktop notification via notify-send."""
    return tools.desktop_notify(
        title=title,
        body=body,
        urgency=urgency,
        timeout_ms=timeout_ms,
    )


@mcp.tool()
def clipboard_read(dry_run: bool = True) -> dict[str, Any]:
    """Read the Wayland clipboard via wl-paste (metadata-only preview by default)."""
    return tools.clipboard_read(dry_run=dry_run)


@mcp.tool()
def clipboard_write(text: str, dry_run: bool = True) -> dict[str, Any]:
    """Write text to the Wayland clipboard via wl-copy (preview by default)."""
    return tools.clipboard_write(text=text, dry_run=dry_run)


@mcp.tool()
def screenshot_capture(
    mode: Literal["active_window", "fullscreen"] = "active_window",
    delay_seconds: int = 0,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Capture a Wayland screenshot via Spectacle into runtime/screenshots/ (preview by default)."""
    return tools.screenshot_capture(
        mode=mode,
        delay_seconds=delay_seconds,
        dry_run=dry_run,
    )


@mcp.tool()
def audio_set_control(
    action: Literal["set_volume", "toggle_mute", "set_mute"],
    target: Literal["sink", "source"] = "sink",
    volume_percent: int | None = None,
    muted: bool | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Set PipeWire volume or mute state via wpctl (preview by default)."""
    return tools.audio_set_control(
        action=action,
        target=target,
        volume_percent=volume_percent,
        muted=muted,
        dry_run=dry_run,
    )


@mcp.tool()
def power_profile_set(
    profile: Literal["power-saver", "balanced", "performance"],
    dry_run: bool = True,
) -> dict[str, Any]:
    """Set the active power profile via powerprofilesctl (preview by default)."""
    return tools.power_profile_set(profile=profile, dry_run=dry_run)


def main() -> None:
    """Run the kde_wayland MCP server over stdio."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
