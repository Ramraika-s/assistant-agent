"""Unified diff generation and exact +/- line-stat helpers."""

from __future__ import annotations

import difflib
import os
from pathlib import Path

DEFAULT_MAX_DIFF_PREVIEW_CHARS = 16 * 1024


def decode_text_safe(raw: bytes | None) -> str | None:
    """Decode raw bytes to UTF-8 text (replacing invalid bytes); None stays None."""
    if raw is None:
        return None
    return raw.decode("utf-8", errors="replace")


def compute_rel_path(canonical_path: str | Path, workspace_path: str | Path | None) -> str:
    """Compute POSIX relative path inside workspace_path when possible, else basename."""
    target = Path(canonical_path)
    if workspace_path:
        try:
            ws = Path(workspace_path).expanduser().resolve(strict=False)
            resolved = target.expanduser().resolve(strict=False)
            rel = os.path.relpath(str(resolved), str(ws))
            if rel and rel != "." and not rel.startswith("..") and not os.path.isabs(rel):
                return rel.replace(os.sep, "/")
        except (OSError, ValueError):
            pass
    return target.name or str(target)


def count_unified_diff_stats(unified_diff: str) -> tuple[int, int]:
    """Count exact added and deleted lines in a unified diff (ignoring +++ / --- headers)."""
    if not unified_diff:
        return (0, 0)
    additions = 0
    deletions = 0
    for line in unified_diff.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            additions += 1
        elif line.startswith("-"):
            deletions += 1
    return (additions, deletions)


def compute_unified_diff_stats(
    before: str | None,
    after: str | None,
    rel_path: str,
    *,
    context_lines: int = 3,
    max_diff_chars: int = DEFAULT_MAX_DIFF_PREVIEW_CHARS,
) -> tuple[str, int, int]:
    """Generate a unified diff and exact (additions, deletions) counts.

    Pass ``max_diff_chars=0`` to return the full untruncated unified diff.
    """
    before_missing = before is None
    after_missing = after is None
    if before_missing and after_missing:
        return ("", 0, 0)
    if before == after:
        return ("", 0, 0)

    clean_rel = (rel_path or "file").lstrip("/").replace("\\", "/")
    from_file = "/dev/null" if before_missing else f"a/{clean_rel}"
    to_file = "/dev/null" if after_missing else f"b/{clean_rel}"

    before_lines = [] if before_missing else before.splitlines()
    after_lines = [] if after_missing else after.splitlines()

    diff_lines = list(
        difflib.unified_diff(
            before_lines,
            after_lines,
            fromfile=from_file,
            tofile=to_file,
            n=max(0, context_lines),
            lineterm="",
        )
    )
    if not diff_lines:
        return ("", 0, 0)

    additions = 0
    deletions = 0
    for line in diff_lines:
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            additions += 1
        elif line.startswith("-"):
            deletions += 1

    diff_text = "\n".join(diff_lines)
    if max_diff_chars > 0 and len(diff_text) > max_diff_chars:
        diff_text = diff_text[:max_diff_chars] + "\n... [diff truncated]"
    return (diff_text, additions, deletions)
