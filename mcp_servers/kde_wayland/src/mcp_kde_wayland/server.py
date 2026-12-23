"""FastMCP stdio server exposing kde_wayland tools."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from . import tools

mcp = FastMCP("kde_wayland")


@mcp.tool()
def audio_status() -> dict[str, Any]:
    """Inspect PipeWire default audio sink and source volume and mute state (read-only)."""
    return tools.audio_status()


@mcp.tool()
def display_and_session_info() -> dict[str, Any]:
    """Return a structured KDE Wayland session, power profile, battery, and display snapshot."""
    return tools.display_and_session_info()


@mcp.tool()
def desktop_notify(
    title: Annotated[str, Field(description="Non-blank notification title (1..120 chars).")],
    body: Annotated[str, Field(description="Non-blank notification body (1..500 chars).")],
    urgency: Annotated[
        Literal["low", "normal", "critical"],
        Field(description="Notification urgency level: 'low', 'normal', or 'critical'."),
    ] = "normal",
    timeout_ms: Annotated[
        int,
        Field(description="Expire timeout in milliseconds (clamped to 1000..15000, default 5000)."),
    ] = 5000,
) -> dict[str, Any]:
    """Send a local KDE desktop notification via notify-send."""
    return tools.desktop_notify(
        title=title,
        body=body,
        urgency=urgency,
        timeout_ms=timeout_ms,
    )


@mcp.tool()
def clipboard_read(
    dry_run: Annotated[
        bool,
        Field(
            description="Return metadata-only preview without clipboard contents (default true)."
        ),
    ] = True,
) -> dict[str, Any]:
    """Read the Wayland clipboard via wl-paste (metadata-only preview by default)."""
    return tools.clipboard_read(dry_run=dry_run)


@mcp.tool()
def clipboard_write(
    text: Annotated[str, Field(description="UTF-8 text to copy to clipboard (1..16000 chars).")],
    dry_run: Annotated[
        bool,
        Field(description="Preview clipboard write without modifying clipboard (default true)."),
    ] = True,
) -> dict[str, Any]:
    """Write text to the Wayland clipboard via wl-copy (preview by default; Tier 1 approval)."""
    return tools.clipboard_write(text=text, dry_run=dry_run)


@mcp.tool()
def screenshot_capture(
    mode: Annotated[
        Literal["active_window", "fullscreen"],
        Field(
            description="Capture mode: 'active_window' or 'fullscreen' (default 'active_window')."
        ),
    ] = "active_window",
    delay_seconds: Annotated[
        int,
        Field(description="Delay before capture in integer seconds (0..10, default 0)."),
    ] = 0,
    dry_run: Annotated[
        bool,
        Field(description="Preview screenshot command without capturing (default true)."),
    ] = True,
) -> dict[str, Any]:
    """Capture a Wayland screenshot via Spectacle into runtime/screenshots/ (preview by default)."""
    return tools.screenshot_capture(
        mode=mode,
        delay_seconds=delay_seconds,
        dry_run=dry_run,
    )


@mcp.tool()
def audio_set_control(
    action: Annotated[
        Literal["set_volume", "toggle_mute", "set_mute"],
        Field(description="Audio control action: 'set_volume', 'toggle_mute', or 'set_mute'."),
    ],
    target: Annotated[
        Literal["sink", "source"],
        Field(description="PipeWire target: 'sink' (speakers) or 'source' (mic; default 'sink')."),
    ] = "sink",
    volume_percent: Annotated[
        int | None,
        Field(description="Target volume 0..100 (required when action='set_volume')."),
    ] = None,
    muted: Annotated[
        bool | None,
        Field(description="Mute state boolean (required when action='set_mute')."),
    ] = None,
    dry_run: Annotated[
        bool,
        Field(description="Preview PipeWire change without executing (default true)."),
    ] = True,
) -> dict[str, Any]:
    """Set PipeWire volume or mute state via wpctl (preview by default; Tier 1 approval)."""
    return tools.audio_set_control(
        action=action,
        target=target,
        volume_percent=volume_percent,
        muted=muted,
        dry_run=dry_run,
    )


@mcp.tool()
def power_profile_set(
    profile: Annotated[
        Literal["power-saver", "balanced", "performance"],
        Field(description="Power profile: 'power-saver', 'balanced', or 'performance'."),
    ],
    dry_run: Annotated[
        bool,
        Field(description="Preview power profile change without executing (default true)."),
    ] = True,
) -> dict[str, Any]:
    """Set the active power profile via powerprofilesctl (preview by default; Tier 1 approval)."""
    return tools.power_profile_set(profile=profile, dry_run=dry_run)


def main() -> None:
    """Run the kde_wayland MCP server over stdio."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
