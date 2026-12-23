"""FastMCP stdio server exposing files_rag tools."""

from __future__ import annotations

from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from . import tools

mcp = FastMCP("files_rag")


@mcp.tool()
def list_directory(
    path: Annotated[str, Field(description="Personal directory path (e.g. '~/Documents').")],
    max_entries: Annotated[
        int,
        Field(description="Maximum entries to return (1..500, default 100)."),
    ] = 100,
    dry_run: Annotated[
        bool,
        Field(description="If true, return sensitivity metadata preview only without listing."),
    ] = False,
) -> dict[str, Any]:
    """List personal directory entries (e.g. ~/Documents, ~/Downloads).

    Do NOT use for software projects (use coding__*) or the curated data/ vault (use data__*).
    """
    return tools.list_directory(path=path, max_entries=max_entries, dry_run=dry_run)


@mcp.tool()
def read_file(
    path: Annotated[str, Field(description="Personal text file path to read.")],
    start_line: Annotated[
        int,
        Field(description="1-based starting line number (default 1)."),
    ] = 1,
    max_lines: Annotated[
        int,
        Field(description="Maximum lines to return (1..500, default 200)."),
    ] = 200,
    dry_run: Annotated[
        bool,
        Field(description="If true, return size and sensitivity metadata preview only."),
    ] = False,
) -> dict[str, Any]:
    """Read bounded lines from a personal file (~/Documents, ~/Downloads).

    Do NOT use for software projects (use coding__code_read) or data/ vault (use data__read).
    """
    return tools.read_file(
        path=path,
        start_line=start_line,
        max_lines=max_lines,
        dry_run=dry_run,
    )


@mcp.tool()
def search_files(
    directory: Annotated[str, Field(description="Personal directory path to search.")],
    query: Annotated[str, Field(description="Case-insensitive filename or content search text.")],
    glob: Annotated[
        str,
        Field(description="Optional filename glob filter (default '*')."),
    ] = "*",
    max_results: Annotated[
        int,
        Field(description="Maximum matches to return (1..100, default 30)."),
    ] = 30,
    dry_run: Annotated[
        bool,
        Field(description="If true, return sensitivity metadata preview only without searching."),
    ] = False,
) -> dict[str, Any]:
    """Search personal filenames and text (~/Documents, ~/Downloads).

    Do NOT use for software projects (use coding__code_glob/code_grep) or data/ (use data__search).
    """
    return tools.search_files(
        directory=directory,
        query=query,
        glob=glob,
        max_results=max_results,
        dry_run=dry_run,
    )


@mcp.tool()
def rag_index_directory(
    directory: Annotated[
        str,
        Field(description="Non-sensitive Tier 0 personal directory to index into files_rag.db."),
    ],
) -> dict[str, Any]:
    """Index supported non-sensitive Tier 0 personal documents into runtime/files_rag.db."""
    return tools.rag_index_directory(directory=directory)


@mcp.tool()
def rag_query(
    query: Annotated[str, Field(description="Natural-language or keyword search query.")],
    top_k: Annotated[
        int,
        Field(description="Maximum ranked document chunks to return (default 5)."),
    ] = 5,
) -> dict[str, Any]:
    """Search indexed personal documents using hybrid FTS5 BM25 + vector similarity."""
    return tools.rag_query(query=query, top_k=top_k)


@mcp.tool()
def write_or_edit_file(
    path: Annotated[str, Field(description="Target Tier 0 personal file path to stage/write.")],
    content: Annotated[str, Field(description="Full UTF-8 file content to write.")],
    dry_run: Annotated[
        bool,
        Field(description="Stage in CoW workspace and return diff preview only (default true)."),
    ] = True,
) -> dict[str, Any]:
    """Write or edit a personal Tier 0 file via CoW staging (preview by default).

    Do NOT use for software projects (use coding__code_edit/code_write) or data/ vault.
    """
    return tools.write_or_edit_file(path=path, content=content, dry_run=dry_run)


@mcp.tool()
def organize_directory(
    directory: Annotated[str, Field(description="Tier 0 personal directory to reorganize.")],
    moves: Annotated[
        list[dict[str, str]],
        Field(description="List of move objects mapping source to destination inside directory."),
    ],
    dry_run: Annotated[
        bool,
        Field(description="Stage moves in CoW workspace and preview only (default true)."),
    ] = True,
) -> dict[str, Any]:
    """Reorganize files in a Tier 0 personal directory via CoW staging (preview by default)."""
    return tools.organize_directory(directory=directory, moves=moves, dry_run=dry_run)


@mcp.tool()
def workspace_discard_or_restore(
    job_id: Annotated[str, Field(description="CoW workspace staging job ID (8..64 chars).")],
    dry_run: Annotated[
        bool,
        Field(description="Preview discard or restore without applying changes (default true)."),
    ] = True,
) -> dict[str, Any]:
    """Discard an unapplied staged job or restore backup for an applied job (preview by default)."""
    return tools.workspace_discard_or_restore(job_id=job_id, dry_run=dry_run)


def main() -> None:
    """Run the files_rag MCP server over stdio."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
