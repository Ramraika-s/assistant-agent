"""FastMCP stdio server exposing web_search tools."""

from __future__ import annotations

from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from . import tools

mcp = FastMCP("web_search")


@mcp.tool()
def web_search(
    query: Annotated[str, Field(description="Public search query (scrubbed by outbound DLP).")],
    categories: Annotated[
        str,
        Field(
            description=(
                "SearXNG category string: 'general', 'it', 'science', 'news', or 'files' "
                "(single or comma-separated; default 'general')."
            )
        ),
    ] = "general",
    max_results: Annotated[
        int,
        Field(description="Maximum search hits to return (clamped to 1..10, default 5)."),
    ] = 5,
) -> dict[str, Any]:
    """Search the web via local loopback SearXNG after personal-data egress validation.

    Preferred for plain static lookups.
    """
    return tools.web_search(
        query=query,
        categories=categories,
        max_results=max_results,
    )


@mcp.tool()
def fetch_page(
    url: Annotated[
        str,
        Field(description="Public http:// or https:// URL (no private/loopback IPs)."),
    ],
    max_chars: Annotated[
        int,
        Field(
            description="Maximum extracted characters to return (clamped 500..8000, default 6000)."
        ),
    ] = 6000,
) -> dict[str, Any]:
    """Fetch a static public http(s) web page with SSRF/redirect guards and extract text.

    Do NOT use for JS-rendered or interactive sites (use browser__run_task).
    """
    return tools.fetch_page(
        url=url,
        max_chars=max_chars,
    )


def main() -> None:
    """Run the web_search MCP server over stdio."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
