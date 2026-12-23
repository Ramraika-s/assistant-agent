"""FastMCP stdio server exposing dev_ops tools."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from . import tools

mcp = FastMCP("dev_ops")


@mcp.tool()
def git_status(
    repo_path: Annotated[str, Field(description="Path to an existing git repository worktree.")],
) -> dict[str, Any]:
    """Inspect git working tree status for a repository (read-only)."""
    return tools.git_status(repo_path=repo_path)


@mcp.tool()
def git_diff(
    repo_path: Annotated[str, Field(description="Path to an existing git repository worktree.")],
    staged: Annotated[
        bool,
        Field(description="If true, inspect staged index diff instead of unstaged changes."),
    ] = False,
    pathspec: Annotated[
        str | None,
        Field(description="Optional relative file/dir pathspec inside the repo (no '..')."),
    ] = None,
) -> dict[str, Any]:
    """Inspect git diff (working tree or staged) with optional relative pathspec (read-only)."""
    return tools.git_diff(repo_path=repo_path, staged=staged, pathspec=pathspec)


@mcp.tool()
def git_log(
    repo_path: Annotated[str, Field(description="Path to an existing git repository worktree.")],
    limit: Annotated[
        int,
        Field(description="Maximum commits to return (1..50, default 10)."),
    ] = 10,
) -> dict[str, Any]:
    """Inspect bounded git commit history for a repository (read-only)."""
    return tools.git_log(repo_path=repo_path, limit=limit)


@mcp.tool()
def podman_ps(
    all: Annotated[
        bool,
        Field(description="If true, include stopped containers as well as running ones."),
    ] = False,
) -> dict[str, Any]:
    """List rootless Podman containers (read-only)."""
    return tools.podman_ps(all=all)


@mcp.tool()
def podman_logs(
    container: Annotated[str, Field(description="Rootless Podman container name or ID.")],
    tail: Annotated[
        int,
        Field(description="Maximum trailing log lines to return (1..500, default 100)."),
    ] = 100,
) -> dict[str, Any]:
    """Read bounded logs from a rootless Podman container (read-only)."""
    return tools.podman_logs(container=container, tail=tail)


@mcp.tool()
def git_commit(
    repo_path: Annotated[str, Field(description="Path to an existing git repository worktree.")],
    message: Annotated[str, Field(description="Non-empty commit message (max 4096 chars).")],
    paths: Annotated[
        list[str] | None,
        Field(
            description=(
                "Explicit relative paths to stage before committing "
                "(never stage unrelated dirty files or secrets)."
            )
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        Field(description="Preview staged files and commit without writing (default true)."),
    ] = True,
) -> dict[str, Any]:
    """Stage explicit relative paths and commit changes (preview by default; Tier 1 approval)."""
    return tools.git_commit(repo_path=repo_path, message=message, paths=paths, dry_run=dry_run)


@mcp.tool()
def podman_container_action(
    container: Annotated[str, Field(description="Rootless Podman container name or ID.")],
    action: Annotated[
        Literal["start", "stop", "restart"],
        Field(description="Container lifecycle action: 'start', 'stop', or 'restart'."),
    ],
    dry_run: Annotated[
        bool,
        Field(description="Preview action without executing (default true)."),
    ] = True,
) -> dict[str, Any]:
    """Start, stop, or restart a rootless Podman container (preview by default; Tier 1 approval)."""
    return tools.podman_container_action(container=container, action=action, dry_run=dry_run)


@mcp.tool()
def podman_sandbox_run(
    image: Annotated[
        str,
        Field(description="Container image reference (e.g. 'docker.io/library/python:3.13-slim')."),
    ],
    command: Annotated[
        list[str],
        Field(description="Non-empty argv list to run inside the container (no sudo/host flags)."),
    ],
    workdir_mount: Annotated[
        str | None,
        Field(description="Optional host directory to mount read-only inside the container."),
    ] = None,
    dry_run: Annotated[
        bool,
        Field(description="Preview container invocation without executing (default true)."),
    ] = True,
) -> dict[str, Any]:
    """Run a command inside a network-isolated rootless Podman container (preview by default).

    Use coding__code_run for normal workspace builds/tests.
    """
    return tools.podman_sandbox_run(
        image=image,
        command=command,
        workdir_mount=workdir_mount,
        dry_run=dry_run,
    )


def main() -> None:
    """Run the dev_ops MCP server over stdio."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
