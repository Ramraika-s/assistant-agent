"""FastMCP stdio server exposing web_search tools."""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from . import tools

mcp = FastMCP("web_search")


@mcp.tool()
def web_search(
    query: str,
    categories: str = "general",
    max_results: int = 5,
) -> dict[str, Any]:
    """Search the web via local loopback SearXNG after personal-data egress validation."""
    return tools.web_search(
        query=query,
        categories=categories,
        max_results=max_results,
    )


@mcp.tool()
def fetch_page(
    url: str,
    max_chars: int = 6000,
) -> dict[str, Any]:
    """Fetch a public web page with SSRF/redirect guards and extract readable text."""
    return tools.fetch_page(
        url=url,
        max_chars=max_chars,
    )


def main() -> None:
    """Run the web_search MCP server over stdio."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
