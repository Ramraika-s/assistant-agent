"""FastMCP stdio server exposing opt-in multi-account Google Workspace tools."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from .client import GoogleWorkspaceClient

mcp = FastMCP("google")

_client: GoogleWorkspaceClient | None = None


def get_client() -> GoogleWorkspaceClient:
    """Return the lazily constructed GoogleWorkspaceClient singleton."""
    global _client
    if _client is None:
        _client = GoogleWorkspaceClient()
    return _client


_COLLECTION_ACCOUNT_PARAM = Annotated[
    str,
    Field(
        description=(
            "Account id, display name, or email/@handle. "
            "Omit for default account; pass 'all' to query all enabled accounts."
        )
    ),
]
_SINGLE_ACCOUNT_PARAM = Annotated[
    str,
    Field(
        description=(
            "Account id, display name, or email/@handle. "
            "Omit for default account. Must target a single account ('all' is not allowed)."
        )
    ),
]


@mcp.tool()
def list_accounts() -> dict[str, Any]:
    """List enabled Google Workspace accounts (id, name, email, default, read-only, services)."""
    return get_client().list_accounts()


@mcp.tool()
def gmail_list(
    query: Annotated[
        str,
        Field(
            description="Optional Gmail search query syntax (e.g. 'from:boss is:unread')."
        ),
    ] = "",
    max_results: Annotated[
        int,
        Field(description="Maximum messages to return per account (default 10)."),
    ] = 10,
    label: Annotated[
        str,
        Field(
            description="Gmail label filter (default 'INBOX'; empty for all labels)."
        ),
    ] = "INBOX",
    account: _COLLECTION_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """List Gmail messages for default, specific, or 'all' enabled accounts (read-only)."""
    return get_client().gmail_list(
        query=query,
        max_results=max_results,
        label=label,
        account=account,
    )


@mcp.tool()
def gmail_read(
    message_id: Annotated[str, Field(description="Gmail message ID from gmail_list.")],
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Read a full Gmail message on a single account with untrusted content wrapped."""
    return get_client().gmail_read(message_id=message_id, account=account)


@mcp.tool()
def calendar_list_events(
    time_min: Annotated[
        str,
        Field(
            description="Optional RFC 3339 lower bound timestamp (e.g. '2026-12-01T00:00:00Z')."
        ),
    ] = "",
    time_max: Annotated[
        str,
        Field(description="Optional RFC 3339 upper bound timestamp."),
    ] = "",
    max_results: Annotated[
        int,
        Field(description="Maximum events to return per account (default 15)."),
    ] = 15,
    calendar_id: Annotated[
        str,
        Field(description="Calendar ID to query (default 'primary')."),
    ] = "primary",
    account: _COLLECTION_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """List Google Calendar events for default, specific, or 'all' enabled accounts."""
    return get_client().calendar_list_events(
        time_min=time_min,
        time_max=time_max,
        max_results=max_results,
        calendar_id=calendar_id,
        account=account,
    )


@mcp.tool()
def drive_list(
    query: Annotated[
        str,
        Field(description="Optional Google Drive search query or filename text."),
    ] = "",
    max_results: Annotated[
        int,
        Field(description="Maximum files to return per account (default 15)."),
    ] = 15,
    account: _COLLECTION_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """List Google Drive files for default, specific, or 'all' enabled accounts."""
    return get_client().drive_list(
        query=query, max_results=max_results, account=account
    )


@mcp.tool()
def drive_read(
    file_id: Annotated[str, Field(description="Google Drive file ID from drive_list.")],
    max_chars: Annotated[
        int,
        Field(
            description="Maximum characters to return from file text/export (default 12000)."
        ),
    ] = 12000,
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Read or export a Google Drive doc/text file on a single account (untrusted wrapped)."""
    return get_client().drive_read(
        file_id=file_id,
        max_chars=max_chars,
        account=account,
    )


@mcp.tool()
def gmail_create_draft(
    to: Annotated[str, Field(description="Recipient email address(es).")],
    subject: Annotated[str, Field(description="Email subject line.")],
    body: Annotated[str, Field(description="Plain-text email body.")],
    cc: Annotated[str, Field(description="Optional CC email address(es).")] = "",
    bcc: Annotated[str, Field(description="Optional BCC email address(es).")] = "",
    dry_run: Annotated[
        bool,
        Field(
            description="If true, return preview payload without creating the draft."
        ),
    ] = False,
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Create a Gmail draft on a single writable account (supports dry_run=True preview)."""
    return get_client().gmail_create_draft(
        to=to,
        subject=subject,
        body=body,
        cc=cc,
        bcc=bcc,
        dry_run=dry_run,
        account=account,
    )


@mcp.tool()
def gmail_send(
    to: Annotated[str, Field(description="Recipient email address(es).")],
    subject: Annotated[str, Field(description="Email subject line.")],
    body: Annotated[str, Field(description="Plain-text email body.")],
    cc: Annotated[str, Field(description="Optional CC email address(es).")] = "",
    bcc: Annotated[str, Field(description="Optional BCC email address(es).")] = "",
    dry_run: Annotated[
        bool,
        Field(description="If true, return preview payload without sending."),
    ] = False,
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Send an email via Gmail on a single writable account (Tier 3 external send)."""
    return get_client().gmail_send(
        to=to,
        subject=subject,
        body=body,
        cc=cc,
        bcc=bcc,
        dry_run=dry_run,
        account=account,
    )


@mcp.tool()
def gmail_send_draft(
    draft_id: Annotated[str, Field(description="Existing Gmail draft ID to send.")],
    dry_run: Annotated[
        bool,
        Field(description="If true, return preview payload without sending."),
    ] = False,
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Send an existing Gmail draft on a single writable account (Tier 3 external send)."""
    return get_client().gmail_send_draft(
        draft_id=draft_id,
        dry_run=dry_run,
        account=account,
    )


@mcp.tool()
def calendar_create_event(
    summary: Annotated[str, Field(description="Event title/summary.")],
    start_iso: Annotated[
        str,
        Field(description="Start date ('YYYY-MM-DD') or RFC 3339 timestamp."),
    ],
    end_iso: Annotated[
        str,
        Field(description="End date ('YYYY-MM-DD') or RFC 3339 timestamp."),
    ],
    description: Annotated[
        str, Field(description="Optional event description/notes.")
    ] = "",
    attendees: Annotated[
        list[str] | None,
        Field(description="Optional attendee email addresses."),
    ] = None,
    calendar_id: Annotated[
        str,
        Field(description="Target calendar ID (default 'primary')."),
    ] = "primary",
    dry_run: Annotated[
        bool,
        Field(
            description="If true, return preview payload without creating the event."
        ),
    ] = False,
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Create a Google Calendar event on a single writable account (Tier 3 external write)."""
    return get_client().calendar_create_event(
        summary=summary,
        start_iso=start_iso,
        end_iso=end_iso,
        description=description,
        attendees=attendees,
        calendar_id=calendar_id,
        dry_run=dry_run,
        account=account,
    )


@mcp.tool()
def calendar_update_event(
    event_id: Annotated[
        str, Field(description="Existing Calendar event ID to update.")
    ],
    summary: Annotated[
        str, Field(description="Optional replacement event title.")
    ] = "",
    start_iso: Annotated[
        str,
        Field(description="Optional replacement start date or RFC 3339 timestamp."),
    ] = "",
    end_iso: Annotated[
        str,
        Field(description="Optional replacement end date or RFC 3339 timestamp."),
    ] = "",
    description: Annotated[
        str, Field(description="Optional replacement event description.")
    ] = "",
    calendar_id: Annotated[
        str,
        Field(description="Target calendar ID (default 'primary')."),
    ] = "primary",
    dry_run: Annotated[
        bool,
        Field(
            description="If true, return preview payload without updating the event."
        ),
    ] = False,
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Update a Google Calendar event on a single writable account (Tier 3 external write)."""
    return get_client().calendar_update_event(
        event_id=event_id,
        summary=summary,
        start_iso=start_iso,
        end_iso=end_iso,
        description=description,
        calendar_id=calendar_id,
        dry_run=dry_run,
        account=account,
    )


@mcp.tool()
def drive_share(
    file_id: Annotated[str, Field(description="Google Drive file ID to share.")],
    email: Annotated[str, Field(description="Grantee email address.")],
    role: Annotated[
        Literal["reader", "commenter", "writer"],
        Field(description="Drive permission role: 'reader', 'commenter', or 'writer'."),
    ] = "reader",
    dry_run: Annotated[
        bool,
        Field(description="If true, return preview payload without sharing."),
    ] = False,
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Share a Google Drive file on a single writable account (Tier 3 external write)."""
    return get_client().drive_share(
        file_id=file_id,
        email=email,
        role=role,
        dry_run=dry_run,
        account=account,
    )


def main() -> None:
    """Run the Google Workspace MCP server over stdio."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
