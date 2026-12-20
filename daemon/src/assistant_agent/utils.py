"""Shared zero-dependency utilities for atomic writes, UTC timestamps, and model IDs."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

ModelIdKind = Literal["local", "cloud", "web_llm"]

CLOUD_MODEL_PREFIX = "cloud:"
WEB_LLM_MODEL_ID = "web_llm"
WEB_LLM_MODEL_PREFIX = "web_llm:"


def atomic_write_bytes(
    path: Path | str,
    data: bytes,
    *,
    dir_mode: int | None = None,
    file_mode: int | None = None,
    preserve_mode: bool = False,
) -> None:
    """Atomically write bytes to ``path`` via temp file + fsync + chmod + os.replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if dir_mode is not None:
        os.chmod(target.parent, dir_mode)

    resolved_mode = file_mode
    if resolved_mode is None and preserve_mode and target.exists():
        resolved_mode = target.stat().st_mode & 0o777

    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent),
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        # Apply target permissions before writing/replacing so there is no race window.
        if resolved_mode is not None:
            os.chmod(tmp_path, resolved_mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if resolved_mode is not None:
            os.chmod(tmp_path, resolved_mode)
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_text(
    path: Path | str,
    text: str,
    *,
    dir_mode: int | None = None,
    file_mode: int | None = None,
    encoding: str = "utf-8",
) -> None:
    """Atomically write UTF-8 text to ``path`` with optional directory/file permissions."""
    atomic_write_bytes(
        path,
        text.encode(encoding),
        dir_mode=dir_mode,
        file_mode=file_mode,
    )


def atomic_write_json(
    path: Path | str,
    payload: Mapping[str, Any] | dict[str, Any],
    *,
    dir_mode: int | None = None,
    file_mode: int | None = None,
    indent: int = 2,
    sort_keys: bool = False,
    trailing_newline: bool = True,
) -> None:
    """Serialize ``payload`` as JSON and persist atomically to ``path``."""
    encoded = json.dumps(payload, indent=indent, sort_keys=sort_keys)
    if trailing_newline:
        encoded += "\n"
    atomic_write_text(
        path,
        encoded,
        dir_mode=dir_mode,
        file_mode=file_mode,
    )


def utc_now_iso(*, z_suffix: bool = False, timespec: str = "auto") -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    value = datetime.now(UTC).isoformat(timespec=timespec)
    if z_suffix and value.endswith("+00:00"):
        return value[:-6] + "Z"
    return value


def is_cloud_model_id(model_id: str | None) -> bool:
    """Return True if ``model_id`` uses the canonical ``cloud:<provider>:<model>`` prefix."""
    if not isinstance(model_id, str):
        return False
    return model_id.strip().startswith(CLOUD_MODEL_PREFIX)


def is_web_llm_model_id(model_id: str | None) -> bool:
    """Return True if ``model_id`` identifies a ``web_llm`` or ``web_llm:<site>`` target."""
    if not isinstance(model_id, str):
        return False
    cleaned = model_id.strip()
    return cleaned == WEB_LLM_MODEL_ID or cleaned.startswith(WEB_LLM_MODEL_PREFIX)


def parse_cloud_model_id(model_id: str | None) -> tuple[str, str] | None:
    """Parse ``cloud:<provider_id>:<model_id>`` into ``(provider_id, model_id)``, or None."""
    if not isinstance(model_id, str):
        return None
    cleaned = model_id.strip()
    if not cleaned.startswith(CLOUD_MODEL_PREFIX):
        return None
    remainder = cleaned[len(CLOUD_MODEL_PREFIX) :]
    if ":" not in remainder:
        return None
    provider_id, model_slug = remainder.split(":", 1)
    provider_id = provider_id.strip()
    model_slug = model_slug.strip()
    if not provider_id or not model_slug:
        return None
    return (provider_id, model_slug)


def parse_web_llm_site(model_id: str | None) -> str | None:
    """Extract normalized site name from ``web_llm:<site>``, or None if bare/non-web_llm."""
    if not isinstance(model_id, str):
        return None
    cleaned = model_id.strip()
    if not cleaned.startswith(WEB_LLM_MODEL_PREFIX):
        return None
    site = cleaned[len(WEB_LLM_MODEL_PREFIX) :].strip().lower()
    return site or None


def classify_model_id(model_id: str | None) -> ModelIdKind:
    """Classify a canonical model identifier as ``'cloud'``, ``'web_llm'``, or ``'local'``."""
    if is_cloud_model_id(model_id):
        return "cloud"
    if is_web_llm_model_id(model_id):
        return "web_llm"
    return "local"
