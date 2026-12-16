"""Plug-and-play @ connector registry and turn-context resolvers."""

from .registry import (
    BUILTIN_SLASH_COMMANDS,
    GIT_CONNECTOR_TIMEOUT_SECONDS,
    MAX_CONNECTORS_PER_TURN,
    MAX_FILE_CONNECTOR_CHARS,
    MAX_GIT_CONNECTOR_CHARS,
    ConnectorDescriptor,
    ConnectorRegistry,
    ResolvedConnectorsResult,
    SlashCommandDescriptor,
)

__all__ = [
    "BUILTIN_SLASH_COMMANDS",
    "ConnectorDescriptor",
    "ConnectorRegistry",
    "GIT_CONNECTOR_TIMEOUT_SECONDS",
    "MAX_CONNECTORS_PER_TURN",
    "MAX_FILE_CONNECTOR_CHARS",
    "MAX_GIT_CONNECTOR_CHARS",
    "ResolvedConnectorsResult",
    "SlashCommandDescriptor",
]
