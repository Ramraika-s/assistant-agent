"""Multi-layer local AI memory package with DLP scrubbing and hybrid FTS5+vector search."""

from .dlp import REDACTED_PLACEHOLDER, contains_secret, redact_secrets
from .store import (
    MEMORY_SOURCES,
    MEMORY_TYPES,
    MemoryManager,
    MemoryRecord,
    MemorySecretRejectedError,
    MemoryValidationError,
)

__all__ = [
    "MEMORY_SOURCES",
    "MEMORY_TYPES",
    "MemoryManager",
    "MemoryRecord",
    "MemorySecretRejectedError",
    "MemoryValidationError",
    "REDACTED_PLACEHOLDER",
    "contains_secret",
    "redact_secrets",
]
