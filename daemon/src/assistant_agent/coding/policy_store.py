"""Atomic JSON-backed policy store and runtime directory manager for Phase 14 coding tools."""

from __future__ import annotations

import json
import os
import shutil
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from assistant_agent.utils import atomic_write_json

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
PermissionMode = Literal["request_review", "auto", "turbo"]
ALLOWED_PERMISSION_MODES: frozenset[str] = frozenset({"request_review", "auto", "turbo"})
_LEGACY_IGNORED_POLICY_KEYS: frozenset[str] = frozenset({"zed_window_mode", "active_workspace"})

_IMMUTABLE_SYSTEM_PROTECTED_DIRS: tuple[Path, ...] = (
    Path("/etc"),
    Path("/root"),
    Path("/proc"),
    Path("/sys"),
    Path("/dev"),
)
_IMMUTABLE_HOME_PROTECTED_REL: tuple[tuple[str, ...], ...] = (
    (".ssh",),
    (".gnupg",),
    (".aws",),
    (".kube",),
    (".pki",),
    (".config",),
    (".local", "share", "keyrings"),
    (".password-store",),
)


def _expand_with_home(raw: Path | str, home_dir: Path | None = None) -> Path:
    home = home_dir if home_dir is not None else Path.home()
    text = str(raw).strip()
    if text == "~":
        return home
    if text.startswith("~/"):
        return home / text[2:]
    return Path(text).expanduser()


def _lexical_abs(path: Path) -> Path:
    if not path.is_absolute():
        return Path(os.path.normpath(os.path.abspath(str(path))))
    return Path(os.path.normpath(str(path)))


def is_path_within_protected_dirs(
    target: Path | str,
    protected_dirs: Iterable[Path | str] = (),
    *,
    home_dir: Path | None = None,
    repo_root: Path | None = None,
) -> bool:
    """Return True if target (lexical OR resolved symlink) falls inside any protected path.

    Always enforces the immutable Protected Blocklist (system credential dirs, home secret dirs,
    and ``runtime/credentials``) in addition to configured ``protected_dirs``.
    """
    home = (home_dir if home_dir is not None else Path.home()).resolve(strict=False)
    expanded = _expand_with_home(target, home_dir=home)
    lexical = _lexical_abs(expanded)
    resolved = expanded.resolve(strict=False)

    roots: list[Path] = list(_IMMUTABLE_SYSTEM_PROTECTED_DIRS)
    for rel_parts in _IMMUTABLE_HOME_PROTECTED_REL:
        sens = home.joinpath(*rel_parts)
        roots.append(_lexical_abs(sens))
        roots.append(sens.resolve(strict=False))
    if repo_root is not None:
        creds = Path(repo_root).resolve(strict=False) / "runtime" / "credentials"
        roots.append(_lexical_abs(creds))
        roots.append(creds.resolve(strict=False))
    for entry in protected_dirs:
        p = _expand_with_home(entry, home_dir=home)
        roots.append(_lexical_abs(p))
        roots.append(p.resolve(strict=False))

    for root in roots:
        if (
            resolved == root
            or resolved.is_relative_to(root)
            or lexical == root
            or lexical.is_relative_to(root)
        ):
            return True
    return False


def is_path_within_allowed_dirs(
    target: Path | str,
    allowed_dirs: Iterable[Path | str],
    *,
    protected_dirs: Iterable[Path | str] | None = None,
    home_dir: Path | None = None,
    repo_root: Path | None = None,
) -> bool:
    """Return True if target resolves inside any allowed directory (recursive) and is not protected.

    Protected Blocklist checks run FIRST and fail closed even if a protected path or symlink
    escape sits underneath an allowed parent directory.
    """
    home = (home_dir if home_dir is not None else Path.home()).resolve(strict=False)
    expanded = _expand_with_home(target, home_dir=home)
    if protected_dirs is not None and is_path_within_protected_dirs(
        expanded,
        protected_dirs,
        home_dir=home,
        repo_root=repo_root,
    ):
        return False
    resolved_target = expanded.resolve(strict=False)
    for entry in allowed_dirs:
        root_str = str(entry).strip()
        if not root_str:
            continue
        resolved_root = _expand_with_home(root_str, home_dir=home).resolve(strict=False)
        if resolved_target == resolved_root or resolved_target.is_relative_to(resolved_root):
            return True
    return False


def validate_workspace_path(
    raw_path: str,
    *,
    protected_dirs: Iterable[Path | str] = (),
    home_dir: Path | None = None,
    repo_root: Path | None = None,
) -> str:
    """Validate and resolve a session workspace directory.

    Raises:
        PermissionError: If the path (or its symlink target) hits the Protected Blocklist.
        ValueError: If empty, missing, or not a directory.
    """
    cleaned = raw_path.strip()
    if not cleaned:
        raise ValueError("workspace_path must not be empty")
    home = (home_dir if home_dir is not None else Path.home()).resolve(strict=False)
    expanded = _expand_with_home(cleaned, home_dir=home)
    if is_path_within_protected_dirs(
        expanded,
        protected_dirs,
        home_dir=home,
        repo_root=repo_root,
    ):
        raise PermissionError(
            f"workspace_path {raw_path!r} is inside a protected directory and is forbidden."
        )
    resolved = expanded.resolve(strict=False)
    if not resolved.exists() or not resolved.is_dir():
        raise ValueError(f"workspace_path {raw_path!r} does not exist or is not a directory.")
    return str(resolved)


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
    default_permission_mode: PermissionMode = "request_review"
    default_auto_apply_edits: bool = False


def _ensure_dir_0700(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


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
        self.checkpoints_dir = self.runtime_dir / "checkpoints"
        self._lock = threading.RLock()
        self._provision_runtime_dirs()
        self._config = self._load_or_init()

    def _provision_runtime_dirs(self) -> None:
        for directory in (
            self.ipc_dir,
            self.sandbox_cache_dir,
            self.staging_dir,
            self.checkpoints_dir,
        ):
            _ensure_dir_0700(directory)

    def _default_config(self) -> CodingPolicyConfig:
        return CodingPolicyConfig(
            allowed_directories=_default_allowed_directories(self.home_dir),
            protected_directories=_default_protected_directories(self.repo_root, self.home_dir),
        )

    def _atomic_write(self, config: CodingPolicyConfig) -> None:
        atomic_write_json(
            self.path,
            config.model_dump(mode="json"),
            file_mode=0o600,
            indent=2,
            sort_keys=True,
        )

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
            changes = {k: v for k, v in changes.items() if k not in _LEGACY_IGNORED_POLICY_KEYS}
            changes = {
                k: v for k, v in changes.items() if k not in _LEGACY_IGNORED_POLICY_KEYS
            }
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
