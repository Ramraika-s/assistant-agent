"""Shared typed dependency context passed to extracted FastAPI domain routers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import Request

from .event_bus import EventBus

if TYPE_CHECKING:
    from assistant_agent.agent.prompt_registry import PromptRegistry

    from .app import AppState


@dataclass(frozen=True, slots=True)
class ApiContext:
    """Thin shared context exposing runtime state, auth guard, event bus, and config."""

    get_state: Callable[[], AppState]
    require_bearer_auth: Callable[[Request], None]
    broadcast_global_event: Callable[[str, dict[str, Any]], Awaitable[None]]
    event_bus: EventBus
    daemon_port: int
    api_token: str
    resolved_root: Path
    resolved_db_path: Path
    gh_cli_available: Callable[[], bool]
    prompt_registry: PromptRegistry | None = None
