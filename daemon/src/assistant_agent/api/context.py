"""Shared typed dependency context passed to extracted FastAPI domain routers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import Request

if TYPE_CHECKING:
    from .app import AppState


@dataclass(frozen=True, slots=True)
class ApiContext:
    """Thin shared context exposing runtime state, auth guard, and event dispatch."""

    get_state: Callable[[], AppState]
    require_bearer_auth: Callable[[Request], None]
    broadcast_global_event: Callable[[str, dict[str, Any]], Awaitable[None]]
    resolved_root: Path
    resolved_db_path: Path
    gh_cli_available: Callable[[], bool]
