"""Opt-in local stdio MCP server for GitHub (repos, issues, PRs, CI, and search)."""

from __future__ import annotations

from .client import GitHubAPIError, GitHubAuthError, GitHubClient

__all__ = [
    "GitHubAPIError",
    "GitHubAuthError",
    "GitHubClient",
]
