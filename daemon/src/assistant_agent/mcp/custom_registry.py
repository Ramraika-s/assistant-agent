"""Declarative JSON registry for user-configured local stdio MCP servers."""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

CustomMcpDefaultTier = Literal[
    "tier_1_workspace_write",
    "tier_0_read_only",
    "tier_3_external_send",
]

ALLOWED_CUSTOM_MCP_TIERS: frozenset[str] = frozenset(
    {
        "tier_1_workspace_write",
        "tier_0_read_only",
        "tier_3_external_send",
    }
)
DEFAULT_CUSTOM_MCP_TIER: CustomMcpDefaultTier = "tier_1_workspace_write"

CUSTOM_MCP_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
CUSTOM_MCP_ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")
MAX_CUSTOM_MCP_ARGS = 32
MAX_CUSTOM_MCP_ENV_VARS = 64

RESERVED_SERVER_IDS: frozenset[str] = frozenset(
    {
        "fedora_sys",
        "dev_ops",
        "web_search",
        "files_rag",
        "coding",
        "browser",
        "kde_wayland",
        "google",
        "github",
        "data",
        "memory",
        "web",
        "file",
        "git",
        "screen",
        "vision",
        "skills",
    }
)


class CustomMcpError(Exception):
    """Base error for custom MCP registry operations."""


class CustomMcpValidationError(CustomMcpError, ValueError):
    """Raised when a custom MCP configuration violates validation rules."""


class CustomMcpAlreadyExistsError(CustomMcpError):
    """Raised when creating a custom MCP with an ID that already exists."""


class CustomMcpNotFoundError(CustomMcpError, KeyError):
    """Raised when a requested custom MCP ID does not exist."""


@dataclass(frozen=True, slots=True)
class CustomMcpServerRecord:
    """Validated custom stdio MCP server entry persisted in runtime/custom_mcps.json."""

    id: str
    label: str
    description: str
    command: str
    args: tuple[str, ...]
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    default_tier: CustomMcpDefaultTier = DEFAULT_CUSTOM_MCP_TIER
    untrusted_output: bool = True
    enabled: bool = True
    updated_at: str = ""

    @property
    def env_keys(self) -> list[str]:
        """Return sorted environment variable names without secret values."""
        return sorted(self.env.keys())

    def to_storage_dict(self) -> dict[str, Any]:
        """Serialize full record (including env) for atomic 0600 disk storage."""
        return {
            "id": self.id,
            "label": self.label,
            "description": self.description,
            "command": self.command,
            "args": list(self.args),
            "cwd": self.cwd,
            "env": dict(sorted(self.env.items())),
            "default_tier": self.default_tier,
            "untrusted_output": self.untrusted_output,
            "enabled": self.enabled,
            "updated_at": self.updated_at,
        }

    def to_safe_metadata(self) -> dict[str, Any]:
        """Return non-secret metadata safe for API responses and audit logs."""
        return {
            "id": self.id,
            "label": self.label,
            "description": self.description,
            "command": self.command,
            "args": list(self.args),
            "cwd": self.cwd,
            "env_keys": self.env_keys,
            "default_tier": self.default_tier,
            "untrusted_output": self.untrusted_output,
            "enabled": self.enabled,
            "updated_at": self.updated_at,
        }


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def validate_custom_mcp_id(raw_id: str) -> str:
    """Validate custom MCP server ID against strict regex and reserved names."""
    if not isinstance(raw_id, str):
        raise CustomMcpValidationError("Server id must be a string.")
    server_id = raw_id.strip()
    if not CUSTOM_MCP_ID_RE.fullmatch(server_id):
        raise CustomMcpValidationError(
            "Server id must match ^[a-z][a-z0-9_-]{1,31}$ (2-32 lowercase chars)."
        )
    if "__" in server_id:
        raise CustomMcpValidationError("Server id must not contain '__'.")
    if server_id in RESERVED_SERVER_IDS:
        raise CustomMcpValidationError(
            f"Server id {server_id!r} collides with a reserved built-in server or connector."
        )
    return server_id


def validate_custom_mcp_command(raw_command: str) -> str:
    """Validate single executable path/name without shell assumptions or control chars."""
    if not isinstance(raw_command, str):
        raise CustomMcpValidationError("command must be a string.")
    cmd = raw_command.strip()
    if not cmd:
        raise CustomMcpValidationError("command must not be empty.")
    if len(cmd) > 512:
        raise CustomMcpValidationError("command exceeds maximum length (512).")
    if any(ch in cmd for ch in ("\x00", "\n", "\r")):
        raise CustomMcpValidationError("command must not contain null bytes or newlines.")
    if any(ch.isspace() for ch in cmd) and not Path(cmd).expanduser().is_file():
        raise CustomMcpValidationError(
            "command must be a single executable path or name (put flags/arguments in 'args')."
        )
    return cmd


def validate_custom_mcp_args(raw_args: list[str] | tuple[str, ...] | None) -> tuple[str, ...]:
    """Validate command-line argument list (max 32, no null bytes)."""
    if raw_args is None:
        return ()
    if not isinstance(raw_args, (list, tuple)):
        raise CustomMcpValidationError("args must be a list of strings.")
    if len(raw_args) > MAX_CUSTOM_MCP_ARGS:
        raise CustomMcpValidationError(
            f"args exceeds maximum count ({len(raw_args)} > {MAX_CUSTOM_MCP_ARGS})."
        )
    cleaned: list[str] = []
    for idx, item in enumerate(raw_args):
        if not isinstance(item, str):
            raise CustomMcpValidationError(f"args[{idx}] must be a string.")
        if "\x00" in item:
            raise CustomMcpValidationError(f"args[{idx}] must not contain null bytes.")
        if len(item) > 2048:
            raise CustomMcpValidationError(f"args[{idx}] exceeds maximum length (2048).")
        cleaned.append(item)
    return tuple(cleaned)


def validate_custom_mcp_cwd(raw_cwd: str | None, *, repo_root: Path) -> str | None:
    """Validate optional working directory path string."""
    if raw_cwd is None:
        return None
    if not isinstance(raw_cwd, str):
        raise CustomMcpValidationError("cwd must be a string or null.")
    cleaned = raw_cwd.strip()
    if not cleaned:
        return None
    if len(cleaned) > 1024:
        raise CustomMcpValidationError("cwd exceeds maximum length (1024).")
    if any(ch in cleaned for ch in ("\x00", "\n", "\r")):
        raise CustomMcpValidationError("cwd must not contain null bytes or newlines.")
    candidate = Path(cleaned).expanduser()
    if not candidate.is_absolute():
        candidate = repo_root / candidate
    resolved = candidate.resolve(strict=False)
    if not resolved.exists() or not resolved.is_dir():
        raise CustomMcpValidationError(f"cwd directory does not exist: {cleaned!r}")
    return str(resolved)


def validate_custom_mcp_env(raw_env: dict[str, str] | None) -> dict[str, str]:
    """Validate environment variable mapping (strict uppercase names, no null bytes)."""
    if raw_env is None:
        return {}
    if not isinstance(raw_env, dict):
        raise CustomMcpValidationError("env must be an object mapping strings to strings.")
    if len(raw_env) > MAX_CUSTOM_MCP_ENV_VARS:
        raise CustomMcpValidationError(
            f"env exceeds maximum entries ({len(raw_env)} > {MAX_CUSTOM_MCP_ENV_VARS})."
        )
    validated: dict[str, str] = {}
    for key, value in raw_env.items():
        if not isinstance(key, str) or not CUSTOM_MCP_ENV_KEY_RE.fullmatch(key):
            raise CustomMcpValidationError(
                f"Invalid env var name {key!r}; must match ^[A-Z][A-Z0-9_]{{0,127}}$."
            )
        if not isinstance(value, str):
            raise CustomMcpValidationError(f"env[{key!r}] value must be a string.")
        if "\x00" in value:
            raise CustomMcpValidationError(f"env[{key!r}] value must not contain null bytes.")
        if len(value) > 8192:
            raise CustomMcpValidationError(f"env[{key!r}] exceeds maximum length (8192).")
        validated[key] = value
    return dict(sorted(validated.items()))


def validate_custom_mcp_tier(raw_tier: str | None) -> CustomMcpDefaultTier:
    """Validate default_tier against allowed safe custom MCP defaults."""
    if raw_tier is None:
        return DEFAULT_CUSTOM_MCP_TIER
    if not isinstance(raw_tier, str):
        raise CustomMcpValidationError("default_tier must be a string.")
    cleaned = raw_tier.strip()
    if cleaned not in ALLOWED_CUSTOM_MCP_TIERS:
        raise CustomMcpValidationError(
            f"Unsupported default_tier {raw_tier!r}; allowed: "
            f"{', '.join(sorted(ALLOWED_CUSTOM_MCP_TIERS))}."
        )
    return cleaned  # type: ignore[return-value]


def validate_custom_mcp_label(raw_label: str | None, *, fallback_id: str) -> str:
    """Validate human-readable label (defaults to server id if omitted)."""
    if raw_label is None:
        return fallback_id
    if not isinstance(raw_label, str):
        raise CustomMcpValidationError("label must be a string.")
    cleaned = raw_label.strip()
    if not cleaned:
        raise CustomMcpValidationError("label must not be empty or whitespace-only.")
    if len(cleaned) > 80:
        raise CustomMcpValidationError("label exceeds maximum length (80).")
    if any(ch in cleaned for ch in ("\x00", "\n", "\r")):
        raise CustomMcpValidationError("label must not contain null bytes or newlines.")
    return cleaned


def validate_custom_mcp_description(raw_description: str | None) -> str:
    """Validate optional description text."""
    if raw_description is None:
        return ""
    if not isinstance(raw_description, str):
        raise CustomMcpValidationError("description must be a string.")
    cleaned = raw_description.strip()
    if len(cleaned) > 500:
        raise CustomMcpValidationError("description exceeds maximum length (500).")
    if "\x00" in cleaned:
        raise CustomMcpValidationError("description must not contain null bytes.")
    return cleaned


class CustomMcpRegistry:
    """Reads, validates, and atomically persists runtime/custom_mcps.json (0600)."""

    def __init__(
        self,
        path: Path | str = Path("runtime/custom_mcps.json"),
        *,
        repo_root: Path | None = None,
    ) -> None:
        self.repo_root = (repo_root if repo_root is not None else Path.cwd()).resolve(strict=False)
        raw = Path(path)
        if raw.is_absolute():
            self.path = raw.resolve(strict=False)
        else:
            self.path = (self.repo_root / raw).resolve(strict=False)

    def _parse_record(self, raw: Any) -> CustomMcpServerRecord:
        if not isinstance(raw, dict):
            raise CustomMcpValidationError("Custom MCP entry must be a JSON object.")
        server_id = validate_custom_mcp_id(raw.get("id", ""))
        label = validate_custom_mcp_label(raw.get("label"), fallback_id=server_id)
        description = validate_custom_mcp_description(raw.get("description"))
        command = validate_custom_mcp_command(raw.get("command", ""))
        args = validate_custom_mcp_args(raw.get("args"))
        cwd = validate_custom_mcp_cwd(raw.get("cwd"), repo_root=self.repo_root)
        env = validate_custom_mcp_env(raw.get("env"))
        default_tier = validate_custom_mcp_tier(raw.get("default_tier"))
        raw_untrusted = raw.get("untrusted_output", True)
        if not isinstance(raw_untrusted, bool):
            raise CustomMcpValidationError("untrusted_output must be a boolean.")
        raw_enabled = raw.get("enabled", True)
        if not isinstance(raw_enabled, bool):
            raise CustomMcpValidationError("enabled must be a boolean.")
        updated_at = str(raw.get("updated_at") or _utc_now_iso())
        return CustomMcpServerRecord(
            id=server_id,
            label=label,
            description=description,
            command=command,
            args=args,
            cwd=cwd,
            env=env,
            default_tier=default_tier,
            untrusted_output=raw_untrusted,
            enabled=raw_enabled,
            updated_at=updated_at,
        )

    def list_servers(self) -> list[CustomMcpServerRecord]:
        """Return configured custom MCP servers (returns [] cleanly if file does not exist)."""
        if not self.path.exists():
            return []
        try:
            raw_text = self.path.read_text(encoding="utf-8")
        except OSError as exc:
            raise CustomMcpValidationError(f"Failed to read {self.path}: {exc}") from exc
        if not raw_text.strip():
            return []
        try:
            payload = json.loads(raw_text)
        except ValueError as exc:
            raise CustomMcpValidationError(f"Invalid JSON in {self.path}: {exc}") from exc
        if not isinstance(payload, dict) or payload.get("version") != 1:
            raise CustomMcpValidationError(f"{self.path} must contain an object with 'version': 1.")
        raw_servers = payload.get("servers")
        if not isinstance(raw_servers, list):
            raise CustomMcpValidationError(f"{self.path} 'servers' field must be a list.")

        records: list[CustomMcpServerRecord] = []
        seen_ids: set[str] = set()
        for item in raw_servers:
            rec = self._parse_record(item)
            if rec.id in seen_ids:
                raise CustomMcpValidationError(f"Duplicate custom MCP server id {rec.id!r}.")
            seen_ids.add(rec.id)
            records.append(rec)
        return records

    def get_server(self, server_id: str) -> CustomMcpServerRecord | None:
        """Return a configured custom MCP server by ID, or None if not found."""
        for rec in self.list_servers():
            if rec.id == server_id:
                return rec
        return None

    def _write_all(self, records: list[CustomMcpServerRecord]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "servers": [rec.to_storage_dict() for rec in records],
        }
        serialized = json.dumps(payload, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            prefix=".custom_mcps.",
            suffix=".tmp",
            dir=str(self.path.parent),
            text=True,
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self.path)
            os.chmod(self.path, 0o600)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

    def create_server(
        self,
        *,
        server_id: str,
        label: str | None = None,
        description: str = "",
        command: str,
        args: list[str] | tuple[str, ...] | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        default_tier: str | None = None,
        untrusted_output: bool = True,
        enabled: bool = True,
    ) -> CustomMcpServerRecord:
        """Validate and persist a new custom MCP server entry."""
        clean_id = validate_custom_mcp_id(server_id)
        existing = self.list_servers()
        if any(rec.id == clean_id for rec in existing):
            raise CustomMcpAlreadyExistsError(f"Custom MCP server {clean_id!r} already exists.")

        record = CustomMcpServerRecord(
            id=clean_id,
            label=validate_custom_mcp_label(label, fallback_id=clean_id),
            description=validate_custom_mcp_description(description),
            command=validate_custom_mcp_command(command),
            args=validate_custom_mcp_args(args),
            cwd=validate_custom_mcp_cwd(cwd, repo_root=self.repo_root),
            env=validate_custom_mcp_env(env),
            default_tier=validate_custom_mcp_tier(default_tier),
            untrusted_output=bool(untrusted_output),
            enabled=bool(enabled),
            updated_at=_utc_now_iso(),
        )
        existing.append(record)
        self._write_all(existing)
        return record

    def update_server(
        self,
        server_id: str,
        *,
        label: str | None = None,
        description: str | None = None,
        command: str | None = None,
        args: list[str] | tuple[str, ...] | None = None,
        cwd: str | None = None,
        clear_cwd: bool = False,
        env: dict[str, str] | None = None,
        replace_env: bool = False,
        clear_env_keys: list[str] | tuple[str, ...] | None = None,
        default_tier: str | None = None,
        untrusted_output: bool | None = None,
        enabled: bool | None = None,
    ) -> CustomMcpServerRecord:
        """Update an existing custom MCP server entry atomically."""
        records = self.list_servers()
        target_idx = next((i for i, r in enumerate(records) if r.id == server_id), None)
        if target_idx is None:
            raise CustomMcpNotFoundError(f"Custom MCP server not found: {server_id!r}")
        current = records[target_idx]

        next_env = {} if replace_env else dict(current.env)
        if clear_env_keys:
            for raw_key in clear_env_keys:
                if isinstance(raw_key, str):
                    next_env.pop(raw_key.strip(), None)
        if env is not None:
            validated_updates = validate_custom_mcp_env(env)
            next_env.update(validated_updates)
        next_env = validate_custom_mcp_env(next_env)

        if clear_cwd:
            next_cwd: str | None = None
        elif cwd is not None:
            next_cwd = validate_custom_mcp_cwd(cwd, repo_root=self.repo_root)
        else:
            next_cwd = current.cwd

        updated = CustomMcpServerRecord(
            id=current.id,
            label=(
                validate_custom_mcp_label(label, fallback_id=current.id)
                if label is not None
                else current.label
            ),
            description=(
                validate_custom_mcp_description(description)
                if description is not None
                else current.description
            ),
            command=(
                validate_custom_mcp_command(command) if command is not None else current.command
            ),
            args=validate_custom_mcp_args(args) if args is not None else current.args,
            cwd=next_cwd,
            env=next_env,
            default_tier=(
                validate_custom_mcp_tier(default_tier)
                if default_tier is not None
                else current.default_tier
            ),
            untrusted_output=(
                bool(untrusted_output) if untrusted_output is not None else current.untrusted_output
            ),
            enabled=bool(enabled) if enabled is not None else current.enabled,
            updated_at=_utc_now_iso(),
        )
        records[target_idx] = updated
        self._write_all(records)
        return updated

    def delete_server(self, server_id: str) -> CustomMcpServerRecord:
        """Remove a custom MCP server entry atomically."""
        records = self.list_servers()
        target_idx = next((i for i, r in enumerate(records) if r.id == server_id), None)
        if target_idx is None:
            raise CustomMcpNotFoundError(f"Custom MCP server not found: {server_id!r}")
        removed = records.pop(target_idx)
        self._write_all(records)
        return removed
