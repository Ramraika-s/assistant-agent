"""FastMCP stdio server exposing files_rag tools."""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from . import tools

mcp = FastMCP("files_rag")


@mcp.tool()
def list_directory(
    path: str,
    max_entries: int = 100,
    dry_run: bool = False,
) -> dict[str, Any]:
    """List directory entries with sensitivity classification (metadata-only if dry_run=True)."""
    return tools.list_directory(path=path, max_entries=max_entries, dry_run=dry_run)


@mcp.tool()
def read_file(
    path: str,
    start_line: int = 1,
    max_lines: int = 200,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Read bounded lines from a file (metadata-only if dry_run=True)."""
    return tools.read_file(
        path=path,
        start_line=start_line,
        max_lines=max_lines,
        dry_run=dry_run,
    )


@mcp.tool()
def search_files(
    directory: str,
    query: str,
    glob: str = "*",
    max_results: int = 30,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Search filenames and file text inside directory (metadata-only if dry_run=True)."""
    return tools.search_files(
        directory=directory,
        query=query,
        glob=glob,
        max_results=max_results,
        dry_run=dry_run,
    )


@mcp.tool()
def rag_index_directory(directory: str) -> dict[str, Any]:
    """Index supported non-sensitive Tier 0 documents into runtime/files_rag.db."""
    return tools.rag_index_directory(directory=directory)


@mcp.tool()
def rag_query(query: str, top_k: int = 5) -> dict[str, Any]:
    """Search indexed local documents using hybrid FTS5 BM25 + vector similarity."""
    return tools.rag_query(query=query, top_k=top_k)


@mcp.tool()
def write_or_edit_file(
    path: str,
    content: str,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Write or edit a Tier 0 file via CoW workspace staging (preview by default)."""
    return tools.write_or_edit_file(path=path, content=content, dry_run=dry_run)


@mcp.tool()
def organize_directory(
    directory: str,
    moves: list[dict[str, str]],
    dry_run: bool = True,
) -> dict[str, Any]:
    """Reorganize files inside a Tier 0 directory via CoW workspace staging (preview by default)."""
    return tools.organize_directory(directory=directory, moves=moves, dry_run=dry_run)


@mcp.tool()
def workspace_discard_or_restore(
    job_id: str,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Discard an unapplied staged job or restore original backup for an applied job."""
    return tools.workspace_discard_or_restore(job_id=job_id, dry_run=dry_run)


def main() -> None:
    """Run the files_rag MCP server over stdio."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
