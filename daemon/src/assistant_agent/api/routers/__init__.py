"""Domain APIRouter builders for the assistant-agent daemon HTTP and WebSocket API."""

from __future__ import annotations

from .approvals import build_approvals_router
from .automations import build_automations_router
from .coding import build_coding_router
from .connectors import build_connectors_router
from .models import build_models_router
from .sessions import build_sessions_router
from .settings import build_settings_router
from .telegram import build_telegram_router
from .ws import build_ws_router

__all__ = [
    "build_approvals_router",
    "build_automations_router",
    "build_coding_router",
    "build_connectors_router",
    "build_models_router",
    "build_sessions_router",
    "build_settings_router",
    "build_telegram_router",
    "build_ws_router",
]
