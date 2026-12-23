"""FastMCP stdio server exposing opt-in multi-account GitHub tools."""

from __future__ import annotations

from typing import Annotated, Any, Literal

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
    owner: Annotated[
        str,
        Field(
            description="Optional GitHub user/org slug; omit to list authenticated user repos."
        ),
    ] = "",
    max_results: Annotated[
        int,
        Field(
            description="Maximum repositories to return per account (1..50, default 15)."
        ),
    ] = 15,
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
    owner: Annotated[str, Field(description="Repository owner user/org slug.")],
    repo: Annotated[str, Field(description="Repository name slug.")],
    state: Annotated[
        Literal["open", "closed", "all"],
        Field(
            description="Issue state filter: 'open', 'closed', or 'all' (default 'open')."
        ),
    ] = "open",
    max_results: Annotated[
        int,
        Field(description="Maximum issues to return per account (default 15)."),
    ] = 15,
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
    owner: Annotated[str, Field(description="Repository owner user/org slug.")],
    repo: Annotated[str, Field(description="Repository name slug.")],
    issue_number: Annotated[int, Field(description="Issue number to fetch.")],
    include_comments: Annotated[
        bool,
        Field(
            description="If true, include issue comments in the response (default true)."
        ),
    ] = True,
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Read a GitHub issue on a single account with untrusted content wrapped."""
    return get_client().get_issue(
        owner=owner,
        repo=repo,
        issue_number=issue_number,
        include_comments=include_comments,
        account=account,
    )


@mcp.tool()
def list_prs(
    owner: Annotated[str, Field(description="Repository owner user/org slug.")],
    repo: Annotated[str, Field(description="Repository name slug.")],
    state: Annotated[
        Literal["open", "closed", "all"],
        Field(
            description="Pull request state filter: 'open', 'closed', or 'all' (default 'open')."
        ),
    ] = "open",
    max_results: Annotated[
        int,
        Field(description="Maximum PRs to return per account (default 15)."),
    ] = 15,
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
    owner: Annotated[str, Field(description="Repository owner user/org slug.")],
    repo: Annotated[str, Field(description="Repository name slug.")],
    pr_number: Annotated[int, Field(description="Pull request number to fetch.")],
    max_chars: Annotated[
        int,
        Field(description="Maximum diff characters to return (default 15000)."),
    ] = 15000,
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Fetch PR metadata and bounded unified diff on a single account (untrusted wrapped)."""
    return get_client().get_pr_diff(
        owner=owner,
        repo=repo,
        pr_number=pr_number,
        max_chars=max_chars,
        account=account,
    )


@mcp.tool()
def get_ci_runs(
    owner: Annotated[str, Field(description="Repository owner user/org slug.")],
    repo: Annotated[str, Field(description="Repository name slug.")],
    branch: Annotated[str, Field(description="Optional branch name filter.")] = "",
    max_results: Annotated[
        int,
        Field(description="Maximum workflow runs to return per account (default 10)."),
    ] = 10,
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
    query: Annotated[
        str, Field(description="GitHub issue/PR search query (e.g. 'is:open bug').")
    ],
    max_results: Annotated[
        int,
        Field(description="Maximum results to return per account (default 10)."),
    ] = 10,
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
    owner: Annotated[str, Field(description="Repository owner user/org slug.")],
    repo: Annotated[str, Field(description="Repository name slug.")],
    title: Annotated[str, Field(description="Issue title.")],
    body: Annotated[str, Field(description="Optional Markdown issue body.")] = "",
    labels: Annotated[
        list[str] | None,
        Field(description="Optional label names to apply."),
    ] = None,
    dry_run: Annotated[
        bool,
        Field(
            description="If true, return preview payload without creating the issue."
        ),
    ] = False,
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Create a GitHub issue on a single writable account (Tier 3; requires allow_writes=True)."""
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
    owner: Annotated[str, Field(description="Repository owner user/org slug.")],
    repo: Annotated[str, Field(description="Repository name slug.")],
    issue_number: Annotated[
        int, Field(description="Issue or PR number to comment on.")
    ],
    body: Annotated[str, Field(description="Markdown comment body.")],
    dry_run: Annotated[
        bool,
        Field(
            description="If true, return preview payload without posting the comment."
        ),
    ] = False,
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Post an issue/PR comment on a single writable account (Tier 3; requires allow_writes=True)."""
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
    owner: Annotated[str, Field(description="Repository owner user/org slug.")],
    repo: Annotated[str, Field(description="Repository name slug.")],
    title: Annotated[str, Field(description="Pull request title.")],
    head: Annotated[str, Field(description="Source branch name containing changes.")],
    base: Annotated[
        str, Field(description="Target base branch name (default 'main').")
    ] = "main",
    body: Annotated[str, Field(description="Optional Markdown PR description.")] = "",
    draft: Annotated[
        bool,
        Field(description="If true, open the PR as a draft (default false)."),
    ] = False,
    dry_run: Annotated[
        bool,
        Field(description="If true, return preview payload without creating the PR."),
    ] = False,
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Create a GitHub PR on a single writable account (Tier 3; requires allow_writes=True)."""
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
    owner: Annotated[str, Field(description="Repository owner user/org slug.")],
    repo: Annotated[str, Field(description="Repository name slug.")],
    pr_number: Annotated[int, Field(description="Pull request number to merge.")],
    merge_method: Annotated[
        Literal["merge", "squash", "rebase"],
        Field(
            description="Merge strategy: 'merge', 'squash', or 'rebase' (default 'squash')."
        ),
    ] = "squash",
    commit_title: Annotated[
        str,
        Field(description="Optional custom merge commit title."),
    ] = "",
    dry_run: Annotated[
        bool,
        Field(description="If true, return preview payload without merging the PR."),
    ] = False,
    account: _SINGLE_ACCOUNT_PARAM = "",
) -> dict[str, Any]:
    """Merge a GitHub PR on a single writable account (Tier 3; requires allow_writes=True)."""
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
