"""Local-controlled cloud LLM gateway: registry, privacy DLP, adapters, and router."""

from .adapters import (
    AnthropicMessagesAdapter,
    CloudAdapterError,
    CloudProbeResult,
    OpenAICompatibleAdapter,
    resolve_cloud_thinking_config,
)
from .privacy import (
    REDACTED_EMAIL_PLACEHOLDER,
    REDACTED_USER_PLACEHOLDER,
    OutboundSanitizationResult,
    contains_outbound_secret,
    redact_pii_text,
    sanitize_outbound_messages,
)
from .registry import (
    CLOUD_PROVIDER_PRESETS,
    CloudBudgetConfig,
    CloudModelNotFoundError,
    CloudModelRecord,
    CloudProviderAlreadyExistsError,
    CloudProviderNotFoundError,
    CloudProviderPreset,
    CloudProviderRecord,
    CloudProviderRegistry,
    CloudValidationError,
    mask_api_key,
)
from .router import (
    CloudBudgetExceededError,
    CloudModelHealth,
    CloudRouter,
    CloudUnavailableError,
)

__all__ = [
    "AnthropicMessagesAdapter",
    "CLOUD_PROVIDER_PRESETS",
    "CloudAdapterError",
    "CloudBudgetConfig",
    "CloudBudgetExceededError",
    "CloudModelHealth",
    "CloudModelNotFoundError",
    "CloudModelRecord",
    "CloudProbeResult",
    "CloudProviderAlreadyExistsError",
    "CloudProviderNotFoundError",
    "CloudProviderPreset",
    "CloudProviderRecord",
    "CloudProviderRegistry",
    "CloudRouter",
    "CloudUnavailableError",
    "CloudValidationError",
    "OpenAICompatibleAdapter",
    "OutboundSanitizationResult",
    "REDACTED_EMAIL_PLACEHOLDER",
    "REDACTED_USER_PLACEHOLDER",
    "contains_outbound_secret",
    "mask_api_key",
    "resolve_cloud_thinking_config",
    "redact_pii_text",
    "sanitize_outbound_messages",
]
