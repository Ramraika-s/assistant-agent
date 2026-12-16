"""FastMCP stdio server exposing opt-in Google Workspace tools."""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from .client import GoogleWorkspaceClient

mcp = FastMCP("google")

_client: GoogleWorkspaceClient | None = None


def get_client() -> GoogleWorkspaceClient:
    """Return the lazily constructed GoogleWorkspaceClient singleton."""
    global _client
    if _client is None:
        _client = GoogleWorkspaceClient()
    return _client


@mcp.tool()
def gmail_list(
    query: str = "",
    max_results: int = 10,
    label: str = "INBOX",
) -> dict[str, Any]:
    """List Gmail messages matching optional query/label with untrusted content wrapped."""
    return get_client().gmail_list(query=query, max_results=max_results, label=label)


@mcp.tool()
def gmail_read(message_id: str) -> dict[str, Any]:
    """Read a full Gmail message with untrusted headers and body wrapped."""
    return get_client().gmail_read(message_id=message_id)


@mcp.tool()
def calendar_list_events(
    time_min: str = "",
    time_max: str = "",
    max_results: int = 15,
    calendar_id: str = "primary",
) -> dict[str, Any]:
    """List Google Calendar events with untrusted titles and descriptions wrapped."""
    return get_client().calendar_list_events(
        time_min=time_min,
        time_max=time_max,
        max_results=max_results,
        calendar_id=calendar_id,
    )


@mcp.tool()
def drive_list(
    query: str = "",
    max_results: int = 15,
) -> dict[str, Any]:
    """List Google Drive files with untrusted file names wrapped."""
    return get_client().drive_list(query=query, max_results=max_results)


@mcp.tool()
def drive_read(
    file_id: str,
    max_chars: int = 12000,
) -> dict[str, Any]:
    """Read or export a Google Drive document or text file with untrusted content wrapped."""
    return get_client().drive_read(file_id=file_id, max_chars=max_chars)


@mcp.tool()
def gmail_create_draft(
    to: str,
    subject: str,
    body: str,
    cc: str = "",
    bcc: str = "",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Create a Gmail draft (supports dry_run=True preview)."""
    return get_client().gmail_create_draft(
        to=to,
        subject=subject,
        body=body,
        cc=cc,
        bcc=bcc,
        dry_run=dry_run,
    )


@mcp.tool()
def gmail_send(
    to: str,
    subject: str,
    body: str,
    cc: str = "",
    bcc: str = "",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Send an email via Gmail (Tier 3 external send; supports dry_run=True preview)."""
    return get_client().gmail_send(
        to=to,
        subject=subject,
        body=body,
        cc=cc,
        bcc=bcc,
        dry_run=dry_run,
    )


@mcp.tool()
def gmail_send_draft(
    draft_id: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Send an existing Gmail draft (Tier 3 external send; supports dry_run=True preview)."""
    return get_client().gmail_send_draft(draft_id=draft_id, dry_run=dry_run)


@mcp.tool()
def calendar_create_event(
    summary: str,
    start_iso: str,
    end_iso: str,
    description: str = "",
    attendees: list[str] | None = None,
    calendar_id: str = "primary",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Create a Google Calendar event (Tier 3 external write; supports dry_run=True preview)."""
    return get_client().calendar_create_event(
        summary=summary,
        start_iso=start_iso,
        end_iso=end_iso,
        description=description,
        attendees=attendees,
        calendar_id=calendar_id,
        dry_run=dry_run,
    )


@mcp.tool()
def calendar_update_event(
    event_id: str,
    summary: str = "",
    start_iso: str = "",
    end_iso: str = "",
    description: str = "",
    calendar_id: str = "primary",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Update a Google Calendar event (Tier 3 external write; supports dry_run=True preview)."""
    return get_client().calendar_update_event(
        event_id=event_id,
        summary=summary,
        start_iso=start_iso,
        end_iso=end_iso,
        description=description,
        calendar_id=calendar_id,
        dry_run=dry_run,
    )


@mcp.tool()
def drive_share(
    file_id: str,
    email: str,
    role: str = "reader",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Share a Google Drive file with a recipient (Tier 3 external write; supports dry_run=True)."""
    return get_client().drive_share(
        file_id=file_id,
        email=email,
        role=role,
        dry_run=dry_run,
    )


def main() -> None:
    """Run the Google Workspace MCP server over stdio."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
