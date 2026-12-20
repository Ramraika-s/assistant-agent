"""Deterministic path and file sensitivity classifier for mcp_files_rag."""

from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class AccessLevel(StrEnum):
    """Deterministic file/directory access tiers."""

    TIER_0_COMMON = "tier_0_common"
    TIER_1_ELEVATED = "tier_1_elevated"
    HARD_DENY = "hard_deny"


@dataclass(frozen=True, slots=True)
class PathClassification:
    """Resolved path classification result."""

    raw_path: str
    resolved_path: Path
    access_level: AccessLevel
    reason: str


COMMON_DIR_NAMES: tuple[str, ...] = ("Documents", "Downloads", "Desktop")

_HARD_DENY_EXACT_PATHS: frozenset[Path] = frozenset(
    {
        Path("/etc/shadow"),
        Path("/etc/gshadow"),
        Path("/etc/sudoers"),
    }
)
_HARD_DENY_DIR_PREFIXES: tuple[Path, ...] = (
    Path("/etc/sudoers.d"),
    Path("/dev"),
)
_HARD_DENY_BROWSER_DB_NAMES: frozenset[str] = frozenset(
    {
        "login data",
        "cookies",
        "web data",
        "cookies.sqlite",
        "logins.json",
        "key4.db",
        "cert9.db",
    }
)

_SENSITIVE_HOME_REL_DIRS: tuple[tuple[str, ...], ...] = (
    (".ssh",),
    (".gnupg",),
    (".aws",),
    (".kube",),
    (".pki",),
    (".config",),
    (".local", "share", "keyrings"),
    (".password-store",),
)

_SENSITIVE_NAME_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.kdbx",
    ".netrc",
    ".git-credentials",
    "id_rsa*",
    "id_ed25519*",
    "*secret*",
    "*credential*",
    "*password*",
    "*token*",
)


def default_repo_root() -> Path:
    """Return the repository root, or ASSISTANT_AGENT_REPO_ROOT override if set."""
    override = os.environ.get("ASSISTANT_AGENT_REPO_ROOT")
    if override:
        return Path(override).expanduser().resolve(strict=False)
    return Path(__file__).resolve().parents[4]


def default_home_dir() -> Path:
    """Return the user's home directory, or ASSISTANT_AGENT_HOME_DIR override if set."""
    override = os.environ.get("ASSISTANT_AGENT_HOME_DIR")
    if override:
        return Path(override).expanduser().resolve(strict=False)
    return Path.home().resolve(strict=False)


def resolve_path(path: str | Path, *, home_dir: Path | None = None) -> Path:
    """Reject null bytes and resolve symlinks deterministically."""
    raw = os.fspath(path)
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Path must be a non-empty string.")
    if "\x00" in raw:
        raise ValueError("Null byte in path is forbidden.")

    if home_dir is not None and (raw == "~" or raw.startswith("~/")):
        rel = raw[2:] if raw.startswith("~/") else ""
        candidate = home_dir / rel if rel else home_dir
    else:
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            base = home_dir if home_dir is not None else default_home_dir()
            candidate = base / candidate

    return candidate.resolve(strict=False)


def _is_hard_denied(resolved: Path, repo_root: Path) -> str | None:
    if resolved in _HARD_DENY_EXACT_PATHS:
        return f"Hard-denied system credential file: {resolved}"

    for prefix in _HARD_DENY_DIR_PREFIXES:
        if resolved == prefix or resolved.is_relative_to(prefix):
            return f"Hard-denied system path: {resolved}"

    parts = resolved.parts
    if len(parts) >= 4 and parts[1] == "proc" and parts[3] == "mem":
        return f"Hard-denied process memory path: {resolved}"

    if resolved.name.lower() in _HARD_DENY_BROWSER_DB_NAMES:
        return f"Hard-denied browser credential/cookie database: {resolved.name}"

    runtime_dir = (repo_root / "runtime").resolve(strict=False)
    searxng_dir = runtime_dir / "searxng"
    if resolved == searxng_dir or resolved.is_relative_to(searxng_dir):
        return "Hard-denied project runtime SearXNG secrets directory."

    if resolved.parent == runtime_dir and resolved.name.startswith("assistant_agent.db"):
        return f"Hard-denied project runtime database: {resolved.name}"

    return None


def _is_sensitive_pattern(resolved: Path, home: Path) -> str | None:
    for rel_parts in _SENSITIVE_HOME_REL_DIRS:
        sens_dir = home.joinpath(*rel_parts)
        if resolved == sens_dir or resolved.is_relative_to(sens_dir):
            return f"Sensitive directory matched ({'/'.join(rel_parts)})."

    lower_name = resolved.name.lower()
    for pattern in _SENSITIVE_NAME_PATTERNS:
        if fnmatch.fnmatch(lower_name, pattern):
            return f"Sensitive file pattern matched ({pattern})."

    if resolved.is_relative_to(home) and resolved != home:
        rel_parts = resolved.relative_to(home).parts
        if any(part.startswith(".") for part in rel_parts):
            return "Hidden dotfile or dot-directory inside user home."

    return None


def classify_path(
    path: str | Path,
    *,
    home_dir: Path | None = None,
    repo_root: Path | None = None,
) -> PathClassification:
    """Classify a path into TIER_0_COMMON, TIER_1_ELEVATED, or HARD_DENY."""
    home = (home_dir or default_home_dir()).resolve(strict=False)
    repo = (repo_root or default_repo_root()).resolve(strict=False)
    raw = os.fspath(path)
    resolved = resolve_path(raw, home_dir=home)

    hard_reason = _is_hard_denied(resolved, repo)
    if hard_reason is not None:
        return PathClassification(
            raw_path=raw,
            resolved_path=resolved,
            access_level=AccessLevel.HARD_DENY,
            reason=hard_reason,
        )

    sensitive_reason = _is_sensitive_pattern(resolved, home)
    if sensitive_reason is not None:
        return PathClassification(
            raw_path=raw,
            resolved_path=resolved,
            access_level=AccessLevel.TIER_1_ELEVATED,
            reason=sensitive_reason,
        )

    common_roots = [home / name for name in COMMON_DIR_NAMES]
    if any(resolved == root or resolved.is_relative_to(root) for root in common_roots):
        return PathClassification(
            raw_path=raw,
            resolved_path=resolved,
            access_level=AccessLevel.TIER_0_COMMON,
            reason="Non-sensitive path inside common folders (Documents/Downloads/Desktop).",
        )

    return PathClassification(
        raw_path=raw,
        resolved_path=resolved,
        access_level=AccessLevel.TIER_1_ELEVATED,
        reason="Path outside common folders (Documents/Downloads/Desktop).",
    )


def can_modify(
    path: str | Path,
    *,
    home_dir: Path | None = None,
    repo_root: Path | None = None,
) -> bool:
    """Return True only when resolved path is non-sensitive inside Tier 0 common folders."""
    classification = classify_path(path, home_dir=home_dir, repo_root=repo_root)
    return classification.access_level is AccessLevel.TIER_0_COMMON
