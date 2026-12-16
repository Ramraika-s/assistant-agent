"""Hot-indexed root data/ personal knowledge vault."""

from .store import (
    DEFAULT_VAULT_SUBDIRS,
    MAX_UPLOAD_BYTES,
    DataFileRecord,
    DataSearchHit,
    DataSyncSummary,
    DataVault,
    DataVaultNotFoundError,
    DataVaultValidationError,
)

__all__ = [
    "DEFAULT_VAULT_SUBDIRS",
    "MAX_UPLOAD_BYTES",
    "DataFileRecord",
    "DataSearchHit",
    "DataSyncSummary",
    "DataVault",
    "DataVaultNotFoundError",
    "DataVaultValidationError",
]
