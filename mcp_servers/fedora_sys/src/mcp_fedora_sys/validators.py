"""Strict deterministic input validators and output truncation for fedora_sys."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

MAX_OUTPUT_CHARS = 8000
TRUNCATION_MARKER = "\n... [truncated]"

_SYSTEMD_UNIT_RE = re.compile(r"^[A-Za-z0-9@._:-]{1,128}$")
_DNF_PACKAGE_RE = re.compile(r"^[A-Za-z0-9._+-]{1,128}$")
_SHELL_META_CHARS = frozenset({";", "|", "&", "`", "$", "<", ">", "\\", "\n", "\r", "\x00"})

JOURNAL_PRIORITIES = frozenset(
    {
        "emerg",
        "alert",
        "crit",
        "err",
        "warning",
        "notice",
        "info",
        "debug",
        "0",
        "1",
        "2",
        "3",
        "4",
        "5",
        "6",
        "7",
    }
)
SYSTEMD_SCOPES = frozenset({"system", "user"})
SYSTEMD_ACTIONS = frozenset({"start", "stop", "restart"})
DNF_ACTIONS = frozenset({"install", "upgrade"})


def truncate_output(text: str, max_chars: int = MAX_OUTPUT_CHARS) -> tuple[str, bool]:
    """Truncate text cleanly to max_chars with a clear marker when exceeded."""
    if len(text) <= max_chars:
        return text, False
    keep = max(0, max_chars - len(TRUNCATION_MARKER))
    return text[:keep] + TRUNCATION_MARKER, True


def validate_systemd_unit(unit: str) -> str:
    """Validate a systemd unit name against a strict character allowlist."""
    if not isinstance(unit, str):
        raise ValueError("unit must be a string")
    if not unit or unit.startswith("-") or ".." in unit or not _SYSTEMD_UNIT_RE.fullmatch(unit):
        raise ValueError(
            f"Invalid systemd unit {unit!r}: must match ^[A-Za-z0-9@._:-]{{1,128}}$ "
            "and must not start with '-' or contain '..'"
        )
    return unit


def validate_systemd_scope(scope: str) -> Literal["system", "user"]:
    """Validate systemd scope ('system' or 'user')."""
    if scope not in SYSTEMD_SCOPES:
        raise ValueError(f"Invalid scope {scope!r}: expected 'system' or 'user'")
    return scope  # type: ignore[return-value]


def validate_systemd_action(action: str) -> Literal["start", "stop", "restart"]:
    """Validate systemd lifecycle action."""
    if action not in SYSTEMD_ACTIONS:
        raise ValueError(f"Invalid systemd action {action!r}: expected start, stop, or restart")
    return action  # type: ignore[return-value]


def validate_dnf_package(package: str) -> str:
    """Validate a dnf5 package name against a strict character allowlist."""
    if not isinstance(package, str):
        raise ValueError("package name must be a string")
    if (
        not package
        or package.startswith("-")
        or ".." in package
        or not _DNF_PACKAGE_RE.fullmatch(package)
    ):
        raise ValueError(
            f"Invalid dnf5 package {package!r}: must match ^[A-Za-z0-9._+-]{{1,128}}$ "
            "and must not start with '-' or contain '..'"
        )
    return package


def validate_dnf_packages(
    packages: Sequence[str] | None,
    *,
    required: bool = False,
) -> list[str]:
    """Validate a list of dnf5 package names."""
    if packages is None:
        if required:
            raise ValueError("packages must be a non-empty list for dnf5 install")
        return []
    if isinstance(packages, (str, bytes)):
        raise ValueError("packages must be a list of package names, not a string")
    validated = [validate_dnf_package(pkg) for pkg in packages]
    if required and not validated:
        raise ValueError("packages must be a non-empty list for dnf5 install")
    return validated


def validate_dnf_action(action: str) -> Literal["install", "upgrade"]:
    """Validate dnf5 action ('install' or 'upgrade')."""
    if action not in DNF_ACTIONS:
        raise ValueError(f"Invalid dnf5 action {action!r}: expected 'install' or 'upgrade'")
    return action  # type: ignore[return-value]


def validate_journal_lines(lines: int) -> int:
    """Validate journalctl line count is an integer in [1, 200]."""
    if isinstance(lines, bool) or not isinstance(lines, int):
        raise ValueError("lines must be an integer")
    if not (1 <= lines <= 200):
        raise ValueError(f"lines must be between 1 and 200 (got {lines})")
    return lines


def validate_journal_priority(priority: str | None) -> str | None:
    """Validate journalctl priority against systemd syslog levels."""
    if priority is None:
        return None
    if not isinstance(priority, str) or priority not in JOURNAL_PRIORITIES:
        raise ValueError(f"Invalid journalctl priority {priority!r}: must be emerg..debug or 0..7")
    return priority


def validate_journal_since(since: str | None) -> str | None:
    """Validate journalctl --since argument without leading '-' or shell metacharacters."""
    if since is None:
        return None
    if not isinstance(since, str) or not since.strip() or len(since) > 64:
        raise ValueError("since must be a non-empty string of at most 64 characters")
    if since.startswith("-"):
        raise ValueError("since must not start with '-'")
    if any(ch in _SHELL_META_CHARS for ch in since):
        raise ValueError("since contains forbidden shell metacharacters")
    return since


def validate_disk_path(path: str) -> str:
    """Validate a filesystem path argument for disk_usage."""
    if not isinstance(path, str) or not path.strip():
        raise ValueError("path must be a non-empty string")
    if path.startswith("-"):
        raise ValueError("path must not start with '-'")
    if any(ch in _SHELL_META_CHARS for ch in path):
        raise ValueError("path contains forbidden characters")
    if ".." in Path(path).parts:
        raise ValueError("path must not contain '..' traversal segments")
    return path
