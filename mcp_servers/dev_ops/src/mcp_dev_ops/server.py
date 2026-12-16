"""FastMCP stdio server exposing dev_ops tools."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.fastmcp import FastMCP

from . import tools

mcp = FastMCP("dev_ops")


@mcp.tool()
def git_status(repo_path: str) -> dict[str, Any]:
    """Inspect git working tree status for a repository."""
    return tools.git_status(repo_path=repo_path)


@mcp.tool()
def git_diff(
    repo_path: str,
    staged: bool = False,
    pathspec: str | None = None,
) -> dict[str, Any]:
    """Inspect git diff (working tree or staged) with optional relative pathspec."""
    return tools.git_diff(repo_path=repo_path, staged=staged, pathspec=pathspec)


@mcp.tool()
def git_log(repo_path: str, limit: int = 10) -> dict[str, Any]:
    """Inspect bounded git commit history."""
    return tools.git_log(repo_path=repo_path, limit=limit)


@mcp.tool()
def podman_ps(all: bool = False) -> dict[str, Any]:
    """List rootless Podman containers."""
    return tools.podman_ps(all=all)


@mcp.tool()
def podman_logs(container: str, tail: int = 100) -> dict[str, Any]:
    """Read bounded logs from a rootless Podman container."""
    return tools.podman_logs(container=container, tail=tail)


@mcp.tool()
def git_commit(
    repo_path: str,
    message: str,
    paths: list[str] | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Stage optional relative paths and commit changes (preview by default)."""
    return tools.git_commit(repo_path=repo_path, message=message, paths=paths, dry_run=dry_run)


@mcp.tool()
def podman_container_action(
    container: str,
    action: Literal["start", "stop", "restart"],
    dry_run: bool = True,
) -> dict[str, Any]:
    """Start, stop, or restart a rootless Podman container (preview by default)."""
    return tools.podman_container_action(container=container, action=action, dry_run=dry_run)


@mcp.tool()
def podman_sandbox_run(
    image: str,
    command: list[str],
    workdir_mount: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Run a command inside a hardened, network-isolated rootless Podman container."""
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
