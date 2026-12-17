"""FastMCP stdio server exposing opt-in multi-account GitHub tools."""

from __future__ import annotations

from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from .client import GitHubClient

mcp = FastMCP("github")

_client: GitHubClient | None = None


def get_client() -> GitHubClient:
    """Return the lazily constructed GitHubClient singleton."""
    global _client
    if _client is None:
        _client = GitHubClient()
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
    """List enabled GitHub accounts (id, name, username, default, read-only, scopes)."""
    return get_client().list_accounts()


@mcp.tool()
def list_repos(
    owner: str = "",
    max_results: int = 15,
    account: _COLLECTION_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """List repositories for default, specific, or 'all' enabled GitHub accounts."""
    return get_client().list_repos(
        owner=owner,
        max_results=max_results,
        account=account,
    )


@mcp.tool()
def list_issues(
    owner: str,
    repo: str,
    state: str = "open",
    max_results: int = 15,
    account: _COLLECTION_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """List repository issues for default, specific, or 'all' enabled accounts."""
    return get_client().list_issues(
        owner=owner,
        repo=repo,
        state=state,
        max_results=max_results,
        account=account,
    )


@mcp.tool()
def get_issue(
    owner: str,
    repo: str,
    issue_number: int,
    include_comments: bool = True,
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Read a GitHub issue and optional comments with untrusted content wrapped."""
    return get_client().get_issue(
        owner=owner,
        repo=repo,
        issue_number=issue_number,
        include_comments=include_comments,
        account=account,
    )


@mcp.tool()
def list_prs(
    owner: str,
    repo: str,
    state: str = "open",
    max_results: int = 15,
    account: _COLLECTION_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """List repository pull requests for default, specific, or 'all' enabled accounts."""
    return get_client().list_prs(
        owner=owner,
        repo=repo,
        state=state,
        max_results=max_results,
        account=account,
    )


@mcp.tool()
def get_pr_diff(
    owner: str,
    repo: str,
    pr_number: int,
    max_chars: int = 15000,
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Fetch PR metadata and bounded unified diff with untrusted content wrapped."""
    return get_client().get_pr_diff(
        owner=owner,
        repo=repo,
        pr_number=pr_number,
        max_chars=max_chars,
        account=account,
    )


@mcp.tool()
def get_ci_runs(
    owner: str,
    repo: str,
    branch: str = "",
    max_results: int = 10,
    account: _COLLECTION_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """List GitHub Actions workflow runs for default, specific, or 'all' enabled accounts."""
    return get_client().get_ci_runs(
        owner=owner,
        repo=repo,
        branch=branch,
        max_results=max_results,
        account=account,
    )


@mcp.tool()
def search_issues_and_prs(
    query: str,
    max_results: int = 10,
    account: _COLLECTION_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Search GitHub issues and PRs for default, specific, or 'all' enabled accounts."""
    return get_client().search_issues_and_prs(
        query=query,
        max_results=max_results,
        account=account,
    )


@mcp.tool()
def create_issue(
    owner: str,
    repo: str,
    title: str,
    body: str = "",
    labels: list[str] | None = None,
    dry_run: bool = False,
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Create a GitHub issue (Tier 3 external write; requires allow_writes=True)."""
    return get_client().create_issue(
        owner=owner,
        repo=repo,
        title=title,
        body=body,
        labels=labels,
        dry_run=dry_run,
        account=account,
    )


@mcp.tool()
def create_comment(
    owner: str,
    repo: str,
    issue_number: int,
    body: str,
    dry_run: bool = False,
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Post a comment on a GitHub issue or PR (Tier 3 external write; requires allow_writes=True)."""
    return get_client().create_comment(
        owner=owner,
        repo=repo,
        issue_number=issue_number,
        body=body,
        dry_run=dry_run,
        account=account,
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
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Create a GitHub pull request (Tier 3 external write; requires allow_writes=True)."""
    return get_client().create_pr(
        owner=owner,
        repo=repo,
        title=title,
        head=head,
        base=base,
        body=body,
        draft=draft,
        dry_run=dry_run,
        account=account,
    )


@mcp.tool()
def merge_pr(
    owner: str,
    repo: str,
    pr_number: int,
    merge_method: str = "squash",
    commit_title: str = "",
    dry_run: bool = False,
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Merge a GitHub pull request (Tier 3 external write; requires allow_writes=True)."""
    return get_client().merge_pr(
        owner=owner,
        repo=repo,
        pr_number=pr_number,
        merge_method=merge_method,
        commit_title=commit_title,
        dry_run=dry_run,
        account=account,
    )


def main() -> None:
    """Run the GitHub MCP server over stdio."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
