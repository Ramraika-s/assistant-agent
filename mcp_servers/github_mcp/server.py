"""FastMCP stdio server exposing opt-in GitHub tools."""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from .client import GitHubClient

mcp = FastMCP("github")

_client: GitHubClient | None = None


def get_client() -> GitHubClient:
    """Return the lazily constructed GitHubClient singleton."""
    global _client
    if _client is None:
        _client = GitHubClient()
    return _client


@mcp.tool()
def list_repos(owner: str = "", max_results: int = 15) -> dict[str, Any]:
    """List repositories for the authenticated user or owner with untrusted content wrapped."""
    return get_client().list_repos(owner=owner, max_results=max_results)


@mcp.tool()
def list_issues(
    owner: str,
    repo: str,
    state: str = "open",
    max_results: int = 15,
) -> dict[str, Any]:
    """List repository issues with untrusted titles and bodies wrapped."""
    return get_client().list_issues(
        owner=owner,
        repo=repo,
        state=state,
        max_results=max_results,
    )


@mcp.tool()
def get_issue(
    owner: str,
    repo: str,
    issue_number: int,
    include_comments: bool = True,
) -> dict[str, Any]:
    """Read a GitHub issue and optional comments with untrusted content wrapped."""
    return get_client().get_issue(
        owner=owner,
        repo=repo,
        issue_number=issue_number,
        include_comments=include_comments,
    )


@mcp.tool()
def list_prs(
    owner: str,
    repo: str,
    state: str = "open",
    max_results: int = 15,
) -> dict[str, Any]:
    """List repository pull requests with untrusted titles and bodies wrapped."""
    return get_client().list_prs(
        owner=owner,
        repo=repo,
        state=state,
        max_results=max_results,
    )


@mcp.tool()
def get_pr_diff(
    owner: str,
    repo: str,
    pr_number: int,
    max_chars: int = 15000,
) -> dict[str, Any]:
    """Fetch PR metadata and bounded unified diff with untrusted content wrapped."""
    return get_client().get_pr_diff(
        owner=owner,
        repo=repo,
        pr_number=pr_number,
        max_chars=max_chars,
    )


@mcp.tool()
def get_ci_runs(
    owner: str,
    repo: str,
    branch: str = "",
    max_results: int = 10,
) -> dict[str, Any]:
    """List GitHub Actions workflow runs and status/conclusion with untrusted titles wrapped."""
    return get_client().get_ci_runs(
        owner=owner,
        repo=repo,
        branch=branch,
        max_results=max_results,
    )


@mcp.tool()
def search_issues_and_prs(query: str, max_results: int = 10) -> dict[str, Any]:
    """Search GitHub issues and pull requests with untrusted content wrapped."""
    return get_client().search_issues_and_prs(query=query, max_results=max_results)


@mcp.tool()
def create_issue(
    owner: str,
    repo: str,
    title: str,
    body: str = "",
    labels: list[str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Create a GitHub issue (Tier 3 external write; supports dry_run=True preview)."""
    return get_client().create_issue(
        owner=owner,
        repo=repo,
        title=title,
        body=body,
        labels=labels,
        dry_run=dry_run,
    )


@mcp.tool()
def create_comment(
    owner: str,
    repo: str,
    issue_number: int,
    body: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Post a comment on a GitHub issue or PR (Tier 3 external write; supports dry_run=True)."""
    return get_client().create_comment(
        owner=owner,
        repo=repo,
        issue_number=issue_number,
        body=body,
        dry_run=dry_run,
    )


@mcp.tool()
def create_pr(
    owner: str,
    repo: str,
    title: str,
    head: str,
    base: str = "main",
    body: str = "",
    draft: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Create a GitHub pull request (Tier 3 external write; supports dry_run=True preview)."""
    return get_client().create_pr(
        owner=owner,
        repo=repo,
        title=title,
        head=head,
        base=base,
        body=body,
        draft=draft,
        dry_run=dry_run,
    )


@mcp.tool()
def merge_pr(
    owner: str,
    repo: str,
    pr_number: int,
    merge_method: str = "squash",
    commit_title: str = "",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Merge a GitHub pull request (Tier 3 external write; supports dry_run=True preview)."""
    return get_client().merge_pr(
        owner=owner,
        repo=repo,
        pr_number=pr_number,
        merge_method=merge_method,
        commit_title=commit_title,
        dry_run=dry_run,
    )


def main() -> None:
    """Run the GitHub MCP server over stdio."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
