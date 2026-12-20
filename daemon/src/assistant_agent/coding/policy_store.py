"""Atomic JSON-backed policy store and runtime directory manager for Phase 14 coding tools."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

DEFAULT_ALLOWED_COMMANDS: tuple[str, ...] = (
    "ls",
    "pwd",
    "cat",
    "head",
    "tail",
    "wc",
    "rg",
    "find",
    "which",
    "git status",
    "git diff",
    "git log",
)

CodingMode = Literal["plan", "ask", "code"]
_LEGACY_IGNORED_POLICY_KEYS: frozenset[str] = frozenset({"zed_window_mode"})


def _default_allowed_directories(home_dir: Path | None = None) -> list[str]:
    home = home_dir if home_dir is not None else Path.home()
    dirs = [str(home / "Desktop")]
    projects = home / "Projects"
    if projects.exists():
        dirs.append(str(projects))
    return dirs


def _default_protected_directories(repo_root: Path, home_dir: Path | None = None) -> list[str]:
    home = home_dir if home_dir is not None else Path.home()
    return [
        str((repo_root / "runtime" / "credentials").resolve(strict=False)),
        str(home / ".ssh"),
        str(home / ".gnupg"),
        str(home / ".aws"),
        str(home / ".config"),
    ]


class CodingPolicyConfig(BaseModel):
    """Persisted policy schema shared between daemon and Rust assistant-code/assistant-policy."""

    model_config = ConfigDict(extra="forbid")

    allowed_directories: list[str] = Field(default_factory=list)
    protected_directories: list[str] = Field(default_factory=list)
    block_git_hooks_write: bool = True
    allowed_commands: list[str] = Field(default_factory=lambda: list(DEFAULT_ALLOWED_COMMANDS))
    blocked_commands: list[str] = Field(default_factory=list)
    sandbox_enabled: bool = True
    sandbox_network_enabled: bool = True
    default_coding_mode: CodingMode = "ask"
    active_workspace: str | None = None


def _ensure_dir_0700(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def _atomic_write_json(path: Path, payload: dict[str, Any], *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(encoded)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


class CodingPolicyStore:
    """Thread-safe atomic JSON store for coding policy and 0700 runtime directories."""

    def __init__(
        self,
        repo_root: Path | str = Path("."),
        *,
        policy_path: Path | str | None = None,
        runtime_dir: Path | str | None = None,
        home_dir: Path | str | None = None,
    ) -> None:
        self.repo_root = Path(repo_root).resolve(strict=False)
        self.runtime_dir = (
            Path(runtime_dir).resolve(strict=False)
            if runtime_dir is not None
            else (self.repo_root / "runtime")
        )
        self.path = (
            Path(policy_path).resolve(strict=False)
            if policy_path is not None
            else (self.runtime_dir / "coding_policy.json")
        )
        self.home_dir = Path(home_dir) if home_dir is not None else Path.home()
        self.ipc_dir = self.runtime_dir / "ipc"
        self.sandbox_cache_dir = self.runtime_dir / "sandbox-cache"
        self.staging_dir = self.runtime_dir / "staging"
        self._lock = threading.RLock()
        self._provision_runtime_dirs()
        self._config = self._load_or_init()

    def _provision_runtime_dirs(self) -> None:
        for directory in (
            self.ipc_dir,
            self.sandbox_cache_dir,
            self.staging_dir,
        ):
            _ensure_dir_0700(directory)

    def _default_config(self) -> CodingPolicyConfig:
        return CodingPolicyConfig(
            allowed_directories=_default_allowed_directories(self.home_dir),
            protected_directories=_default_protected_directories(self.repo_root, self.home_dir),
        )

    def _atomic_write(self, config: CodingPolicyConfig) -> None:
        _atomic_write_json(self.path, config.model_dump(mode="json"), mode=0o600)

    def _load_or_init(self) -> CodingPolicyConfig:
        with self._lock:
            if not self.path.exists():
                cfg = self._default_config()
                self._atomic_write(cfg)
                return cfg
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw = {k: v for k, v in raw.items() if k not in _LEGACY_IGNORED_POLICY_KEYS}
            cfg = CodingPolicyConfig.model_validate(raw)
            return cfg

    def get(self) -> CodingPolicyConfig:
        """Return a copy of the current coding policy."""
        with self._lock:
            return self._config.model_copy(deep=True)

    def update(
        self,
        *,
        confirm_protected_override: bool = False,
        **changes: Any,
    ) -> CodingPolicyConfig:
        """Atomically update coding policy fields.

        Modifying ``protected_directories`` or disabling ``block_git_hooks_write`` requires
        ``confirm_protected_override=True``.
        """
        with self._lock:
            current = self._config.model_dump(mode="python")

            modifies_protected = (
                "protected_directories" in changes
                and changes["protected_directories"] != current["protected_directories"]
            )
            disables_hooks_guard = (
                "block_git_hooks_write" in changes
                and changes["block_git_hooks_write"] is False
                and current["block_git_hooks_write"] is True
            )
            if (modifies_protected or disables_hooks_guard) and not confirm_protected_override:
                raise ValueError(
                    "Modifying protected_directories or disabling block_git_hooks_write "
                    "requires explicit confirm_protected_override=True"
                )

            merged = {**current, **changes}
            updated = CodingPolicyConfig.model_validate(merged)
            self._atomic_write(updated)
            self._config = updated
            return updated.model_copy(deep=True)

    def allow_command_pattern(self, pattern: str) -> CodingPolicyConfig:
        """Persist a normalized command pattern into allowed_commands (and remove from blocked)."""
        clean = pattern.strip()
        if not clean:
            raise ValueError("Command pattern must not be empty")
        with self._lock:
            allowed = list(self._config.allowed_commands)
            if clean not in allowed:
                allowed.append(clean)
            blocked = [p for p in self._config.blocked_commands if p != clean]
            return self.update(allowed_commands=allowed, blocked_commands=blocked)

    def block_command_pattern(self, pattern: str) -> CodingPolicyConfig:
        """Persist a normalized command pattern into blocked_commands (and remove from allowed)."""
        clean = pattern.strip()
        if not clean:
            raise ValueError("Command pattern must not be empty")
        with self._lock:
            blocked = list(self._config.blocked_commands)
            if clean not in blocked:
                blocked.append(clean)
            allowed = [p for p in self._config.allowed_commands if p != clean]
            return self.update(allowed_commands=allowed, blocked_commands=blocked)

    def add_allowed_directory(self, directory: str) -> CodingPolicyConfig:
        """Add a resolved directory to allowed_directories atomically."""
        clean = directory.strip()
        if not clean:
            raise ValueError("Directory path must not be empty")
        resolved = str(Path(clean).expanduser().resolve(strict=False))
        with self._lock:
            allowed = list(self._config.allowed_directories)
            if resolved not in allowed:
                allowed.append(resolved)
            return self.update(allowed_directories=allowed)

    def clear_sandbox_cache(self) -> int:
        """Safely wipe only contents of runtime/sandbox-cache/, returning entries removed."""
        with self._lock:
            _ensure_dir_0700(self.sandbox_cache_dir)
            removed = 0
            for child in list(self.sandbox_cache_dir.iterdir()):
                # Guarantee we never follow symlinks outside sandbox_cache_dir.
                if child.is_symlink() or child.is_file():
                    child.unlink()
                    removed += 1
                elif child.is_dir():
                    shutil.rmtree(child)
                    removed += 1
            return removed
