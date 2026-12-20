"""Domain APIRouter builders for the assistant-agent daemon HTTP API."""

from __future__ import annotations

from .coding import build_coding_router
from .connectors import build_connectors_router
from .models import build_models_router

__all__ = [
    "build_coding_router",
    "build_connectors_router",
    "build_models_router",
]
