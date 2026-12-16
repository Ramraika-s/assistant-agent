"""Opt-in local stdio MCP server for Google Workspace (Gmail, Calendar, Drive)."""

from __future__ import annotations

from .client import GoogleAPIError, GoogleAuthError, GoogleWorkspaceClient

__all__ = [
    "GoogleAPIError",
    "GoogleAuthError",
    "GoogleWorkspaceClient",
]
