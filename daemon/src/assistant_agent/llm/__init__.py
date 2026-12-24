"""Local LLM client package for assistant-agent."""

from .client import (
    LLMResponse,
    LLMToolCall,
    LocalLLMClient,
    LocalLLMUnavailableError,
    LocalToolCallJsonParseError,
    is_tool_call_json_parse_error,
    sanitize_messages_tool_calls,
    sanitize_tool_arguments_json,
)

__all__ = [
    "LLMResponse",
    "LLMToolCall",
    "LocalLLMClient",
    "LocalLLMUnavailableError",
    "LocalToolCallJsonParseError",
    "is_tool_call_json_parse_error",
    "sanitize_messages_tool_calls",
    "sanitize_tool_arguments_json",
]
