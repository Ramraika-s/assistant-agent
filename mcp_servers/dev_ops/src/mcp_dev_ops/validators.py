"""Strict deterministic input validators and output truncation for dev_ops."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

MAX_OUTPUT_CHARS = 8000
TRUNCATION_MARKER = "\n... [truncated]"
MAX_COMMIT_MESSAGE_CHARS = 4096

_CONTAINER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_IMAGE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,255}$")
_FORBIDDEN_SANDBOX_FLAGS = frozenset(
    {
        "sudo",
        "--privileged",
        "--network=host",
        "--pid=host",
        "--ipc=host",
    }
)
PODMAN_ACTIONS = frozenset({"start", "stop", "restart"})


def truncate_output(text: str, max_chars: int = MAX_OUTPUT_CHARS) -> tuple[str, bool]:
    """Truncate text cleanly to max_chars with a clear marker when exceeded."""
    if len(text) <= max_chars:
        return text, False
    keep = max(0, max_chars - len(TRUNCATION_MARKER))
    return text[:keep] + TRUNCATION_MARKER, True


def validate_repo_path(repo_path: str) -> Path:
    """Resolve repo_path, verify it is an existing directory, and confirm git worktree."""
    if not isinstance(repo_path, str) or not repo_path.strip():
        raise ValueError("repo_path must be a non-empty string")
    if "\x00" in repo_path:
        raise ValueError("repo_path must not contain null bytes")
    if repo_path.startswith("-"):
        raise ValueError("repo_path must not start with '-'")

    resolved = Path(repo_path).expanduser().resolve()
    if not resolved.is_dir():
        raise ValueError(f"repo_path does not exist or is not a directory: {resolved}")

    proc = subprocess.run(
        ["git", "-C", str(resolved), "rev-parse", "--is-inside-work-tree"],
        shell=False,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if proc.returncode != 0 or proc.stdout.strip() != "true":
        raise ValueError(f"repo_path is not inside a git worktree: {resolved}")
    return resolved


def validate_relative_git_path(path: str) -> str:
    """Validate a relative git pathspec without traversal, flags, or magic prefixes."""
    if not isinstance(path, str) or not path.strip():
        raise ValueError("git path must be a non-empty string")
    if "\x00" in path or "\n" in path or "\r" in path:
        raise ValueError("git path contains forbidden control characters")
    if path.startswith("-"):
        raise ValueError(f"git path must not start with '-': {path!r}")
    if path.startswith(":("):
        raise ValueError(f"git magic pathspec is forbidden: {path!r}")
    if path.startswith("~") or Path(path).is_absolute():
        raise ValueError(f"git path must be relative, not absolute: {path!r}")
    if ".." in Path(path).parts:
        raise ValueError(f"git path must not contain '..' traversal: {path!r}")
    return path


def validate_commit_paths(paths: Sequence[str] | None) -> list[str]:
    """Validate optional list of relative paths for git staging/commit."""
    if paths is None:
        return []
    if isinstance(paths, (str, bytes)):
        raise ValueError("paths must be a list of relative paths, not a string")
    return [validate_relative_git_path(p) for p in paths]


def validate_commit_message(message: str) -> str:
    """Validate a non-empty git commit message."""
    if not isinstance(message, str) or not message.strip():
        raise ValueError("commit message must be a non-empty string")
    if "\x00" in message:
        raise ValueError("commit message must not contain null bytes")
    if len(message) > MAX_COMMIT_MESSAGE_CHARS:
        raise ValueError(f"commit message exceeds {MAX_COMMIT_MESSAGE_CHARS} characters")
    return message


def validate_git_log_limit(limit: int) -> int:
    """Validate git log limit is an integer in [1, 50]."""
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ValueError("limit must be an integer")
    if not (1 <= limit <= 50):
        raise ValueError(f"limit must be between 1 and 50 (got {limit})")
    return limit


def validate_podman_tail(tail: int) -> int:
    """Validate podman logs tail is an integer in [1, 500]."""
    if isinstance(tail, bool) or not isinstance(tail, int):
        raise ValueError("tail must be an integer")
    if not (1 <= tail <= 500):
        raise ValueError(f"tail must be between 1 and 500 (got {tail})")
    return tail


def validate_container_name(container: str) -> str:
    """Validate a Podman container name or ID."""
    if not isinstance(container, str) or not _CONTAINER_NAME_RE.fullmatch(container):
        raise ValueError(
            f"Invalid container name/ID {container!r}: "
            "must match ^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$"
        )
    return container


def validate_podman_action(action: str) -> Literal["start", "stop", "restart"]:
    """Validate Podman container lifecycle action."""
    if action not in PODMAN_ACTIONS:
        raise ValueError(f"Invalid podman action {action!r}: expected start, stop, or restart")
    return action  # type: ignore[return-value]


def validate_image_ref(image: str) -> str:
    """Validate a container image reference against a strict allowlist."""
    if not isinstance(image, str) or ".." in image or not _IMAGE_REF_RE.fullmatch(image):
        raise ValueError(
            f"Invalid container image {image!r}: "
            "must match ^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,255}$ without '..'"
        )
    return image


def validate_workdir_mount(workdir_mount: str | None) -> Path | None:
    """Resolve and validate an optional host directory to mount read-only."""
    if workdir_mount is None:
        return None
    if not isinstance(workdir_mount, str) or not workdir_mount.strip():
        raise ValueError("workdir_mount must be a non-empty string")
    if "\x00" in workdir_mount:
        raise ValueError("workdir_mount must not contain null bytes")
    if workdir_mount.startswith("-"):
        raise ValueError("workdir_mount must not start with '-'")
    resolved = Path(workdir_mount).expanduser().resolve()
    if not resolved.is_dir():
        raise ValueError(f"workdir_mount does not exist or is not a directory: {resolved}")
    return resolved


def validate_sandbox_command(command: Sequence[str]) -> list[str]:
    """Validate non-empty container command argv and block forbidden flags/hosts."""
    if isinstance(command, (str, bytes)) or not command:
        raise ValueError("command must be a non-empty list of strings")
    validated: list[str] = []
    for token in command:
        if not isinstance(token, str) or not token:
            raise ValueError("every command element must be a non-empty string")
        if "\x00" in token:
            raise ValueError("command elements must not contain null bytes")
        lowered = token.lower()
        if lowered in _FORBIDDEN_SANDBOX_FLAGS or Path(lowered).name == "sudo":
            raise ValueError(f"Forbidden token in sandbox command: {token!r}")
        if "0.0.0.0" in token:
            raise ValueError("Binding to 0.0.0.0 is forbidden")
        validated.append(token)
    return validated
