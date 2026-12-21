"""Secure atomic JSON config and credential store for Telegram integration."""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from assistant_agent.memory.dlp import register_runtime_secret, unregister_runtime_secret
from assistant_agent.utils import atomic_write_json

logger = logging.getLogger(__name__)

CodingMode = Literal["plan", "ask", "code"]
_UNSET: Any = object()


class TelegramValidationError(ValueError):
    """Raised when Telegram configuration violates fail-closed security rules."""


def format_token_hint(token: str | None) -> str | None:
    """Return a masked tail hint like ``...ab12`` without exposing the raw bot token."""
    if not isinstance(token, str):
        return None
    cleaned = token.strip()
    if not cleaned:
        return None
    if len(cleaned) <= 4:
        return "****"
    return f"...{cleaned[-4:]}"


def validate_allowed_user_ids(raw_ids: list[int] | tuple[int, ...]) -> list[int]:
    """Validate and deduplicate strict positive integer Telegram user IDs."""
    deduped: list[int] = []
    seen: set[int] = set()
    for item in raw_ids:
        if isinstance(item, bool) or not isinstance(item, int) or item <= 0:
            raise TelegramValidationError(
                f"Invalid Telegram user ID {item!r}: must be a positive integer."
            )
        if item not in seen:
            seen.add(item)
            deduped.append(item)
    return deduped


def normalize_bot_token(raw_token: str | None) -> str | None:
    """Strip and normalize an optional Telegram bot token."""
    if raw_token is None:
        return None
    if not isinstance(raw_token, str):
        raise TelegramValidationError("bot_token must be a string or null.")
    cleaned = raw_token.strip()
    if not cleaned:
        return None
    if any(ch.isspace() for ch in cleaned):
        raise TelegramValidationError("bot_token must not contain whitespace.")
    return cleaned


class TelegramConfig(BaseModel):
    """Persisted Telegram bot settings stored in runtime/credentials/telegram.json."""

    model_config = ConfigDict(extra="forbid")

    bot_token: str | None = None
    enabled: bool = False
    allowed_user_ids: list[int] = Field(default_factory=list)
    default_model_id: str | None = None
    default_coding_mode: CodingMode = "ask"
    chat_session_map: dict[str, str] = Field(default_factory=dict)

    @property
    def has_token(self) -> bool:
        return bool(isinstance(self.bot_token, str) and self.bot_token.strip())

    @property
    def token_hint(self) -> str | None:
        return format_token_hint(self.bot_token)

    @property
    def is_configured(self) -> bool:
        return self.has_token and len(self.allowed_user_ids) > 0

    def to_safe_dict(self) -> dict[str, Any]:
        """Serialize configuration without ever exposing ``bot_token``."""
        return {
            "configured": self.is_configured,
            "has_token": self.has_token,
            "token_hint": self.token_hint,
            "enabled": self.enabled,
            "allowed_user_ids": list(self.allowed_user_ids),
            "default_model_id": self.default_model_id,
            "default_coding_mode": self.default_coding_mode,
            "active_chat_count": len(self.chat_session_map),
        }


def validate_ready_to_enable(config: TelegramConfig) -> None:
    """Fail-closed check required before enabling or starting Telegram polling."""
    if not config.has_token:
        raise TelegramValidationError(
            "Telegram bot token is required before enabling or starting polling."
        )
    if not config.allowed_user_ids:
        raise TelegramValidationError(
            "At least one positive integer Telegram user ID is required in allowed_user_ids "
            "before enabling or starting polling."
        )


class TelegramConfigStore:
    """Thread-safe atomic 0600 JSON store for Telegram credentials and chat mappings.

    Reading a missing file returns safe defaults without touching disk.
    """

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path).resolve(strict=False)
        self._lock = threading.RLock()
        self._registered_token: str | None = None
        self._loaded_mtime_ns: int | None = None
        self._config = self._load_without_creating()
        self._sync_dlp_token(self._config.bot_token)

    def _current_mtime_ns(self) -> int | None:
        try:
            return self.path.stat().st_mtime_ns
        except OSError:
            return None

    def _reload_if_changed_locked(self) -> None:
        current_mtime = self._current_mtime_ns()
        if current_mtime == self._loaded_mtime_ns:
            return
        reloaded = self._load_without_creating()
        self._config = reloaded
        self._sync_dlp_token(reloaded.bot_token)

    def _sync_dlp_token(self, next_token: str | None) -> None:
        old = self._registered_token
        if old and old != next_token:
            unregister_runtime_secret(old)
        if next_token:
            register_runtime_secret(next_token)
        self._registered_token = next_token

    def _load_without_creating(self) -> TelegramConfig:
        with self._lock:
            if not self.path.exists():
                self._loaded_mtime_ns = None
                return TelegramConfig()
            self._loaded_mtime_ns = self._current_mtime_ns()
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                logger.warning("Failed to read Telegram config at %s: %s", self.path, exc)
                return TelegramConfig()
            if not isinstance(raw, dict):
                return TelegramConfig()
            token = normalize_bot_token(raw.get("bot_token"))
            raw_ids = raw.get("allowed_user_ids", [])
            allowed_ids: list[int] = []
            if isinstance(raw_ids, list):
                try:
                    allowed_ids = validate_allowed_user_ids(raw_ids)
                except TelegramValidationError as exc:
                    logger.warning("Ignoring invalid allowed_user_ids in %s: %s", self.path, exc)
                    allowed_ids = []
            raw_model = raw.get("default_model_id")
            default_model_id = (
                raw_model.strip() if isinstance(raw_model, str) and raw_model.strip() else None
            )
            raw_mode = raw.get("default_coding_mode", "ask")
            default_coding_mode: CodingMode = (
                raw_mode if raw_mode in {"plan", "ask", "code"} else "ask"
            )
            raw_map = raw.get("chat_session_map", {})
            chat_session_map: dict[str, str] = {}
            if isinstance(raw_map, dict):
                for key, val in raw_map.items():
                    if isinstance(key, (str, int)) and not isinstance(key, bool):
                        skey = str(key).strip()
                        if skey and isinstance(val, str) and val.strip():
                            chat_session_map[skey] = val.strip()
            enabled = bool(raw.get("enabled", False))
            if enabled and (not token or not allowed_ids):
                logger.warning(
                    "Telegram config at %s has enabled=true without token/whitelist; "
                    "failing closed to disabled.",
                    self.path,
                )
                enabled = False
            return TelegramConfig(
                bot_token=token,
                enabled=enabled,
                allowed_user_ids=allowed_ids,
                default_model_id=default_model_id,
                default_coding_mode=default_coding_mode,
                chat_session_map=chat_session_map,
            )

    def _persist(self, config: TelegramConfig) -> None:
        atomic_write_json(
            self.path,
            config.model_dump(mode="json"),
            dir_mode=0o700,
            file_mode=0o600,
            indent=2,
            sort_keys=False,
        )
        # Ensure directory stays 0700 and file stays 0600 even on existing files.
        os.chmod(self.path.parent, 0o700)
        os.chmod(self.path, 0o600)
        self._loaded_mtime_ns = self._current_mtime_ns()

    def exists(self) -> bool:
        """Return True if the credentials JSON file exists on disk."""
        return self.path.exists()

    def get(self) -> TelegramConfig:
        """Return a deep copy of the current Telegram configuration (reloading on mtime change)."""
        with self._lock:
            self._reload_if_changed_locked()
            return self._config.model_copy(deep=True)

    def update(
        self,
        *,
        bot_token: str | None = _UNSET,
        enabled: bool | None = _UNSET,
        allowed_user_ids: list[int] | None = _UNSET,
        default_model_id: str | None = _UNSET,
        default_coding_mode: CodingMode = _UNSET,
    ) -> TelegramConfig:
        """Validate and atomically persist updated Telegram configuration."""
        with self._lock:
            self._reload_if_changed_locked()
            current = self._config
            next_token = (
                current.bot_token if bot_token is _UNSET else normalize_bot_token(bot_token)
            )
            next_ids = (
                list(current.allowed_user_ids)
                if allowed_user_ids is _UNSET
                else validate_allowed_user_ids(allowed_user_ids)
            )
            if default_model_id is _UNSET:
                next_model_id = current.default_model_id
            elif default_model_id is None:
                next_model_id = None
            else:
                cleaned = default_model_id.strip()
                next_model_id = cleaned or None
            if default_coding_mode is _UNSET:
                next_mode = current.default_coding_mode
            else:
                if default_coding_mode not in {"plan", "ask", "code"}:
                    raise TelegramValidationError(
                        f"Invalid default_coding_mode: {default_coding_mode!r}"
                    )
                next_mode = default_coding_mode
            next_enabled = current.enabled if enabled is _UNSET else bool(enabled)

            candidate = TelegramConfig(
                bot_token=next_token,
                enabled=next_enabled,
                allowed_user_ids=next_ids,
                default_model_id=next_model_id,
                default_coding_mode=next_mode,
                chat_session_map=dict(current.chat_session_map),
            )
            if candidate.enabled:
                validate_ready_to_enable(candidate)

            self._persist(candidate)
            self._config = candidate
            self._sync_dlp_token(candidate.bot_token)
            return candidate.model_copy(deep=True)

    def clear_token(self) -> TelegramConfig:
        """Remove stored bot token, force enabled=False, and persist with 0600 mode."""
        with self._lock:
            candidate = TelegramConfig(
                bot_token=None,
                enabled=False,
                allowed_user_ids=list(self._config.allowed_user_ids),
                default_model_id=self._config.default_model_id,
                default_coding_mode=self._config.default_coding_mode,
                chat_session_map=dict(self._config.chat_session_map),
            )
            self._persist(candidate)
            self._config = candidate
            self._sync_dlp_token(None)
            return candidate.model_copy(deep=True)

    def get_active_session_id(self, chat_id: int | str) -> str | None:
        """Return the persisted active daemon session_id for a Telegram chat, if any."""
        with self._lock:
            return self._config.chat_session_map.get(str(chat_id))

    def set_active_session_id(self, chat_id: int | str, session_id: str) -> None:
        """Persist the mapping between a Telegram chat_id and daemon session_id."""
        key = str(chat_id).strip()
        sid = session_id.strip()
        if not key or not sid:
            return
        with self._lock:
            if self._config.chat_session_map.get(key) == sid:
                return
            next_map = dict(self._config.chat_session_map)
            next_map[key] = sid
            candidate = self._config.model_copy(update={"chat_session_map": next_map})
            self._persist(candidate)
            self._config = candidate

    def get_chats_for_session(self, session_id: str) -> list[int]:
        """Return integer Telegram chat_ids currently mapped to ``session_id``."""
        if not session_id:
            return []
        result: list[int] = []
        with self._lock:
            for raw_chat_id, mapped_sid in self._config.chat_session_map.items():
                if mapped_sid != session_id:
                    continue
                try:
                    result.append(int(raw_chat_id))
                except ValueError:
                    continue
        return result
