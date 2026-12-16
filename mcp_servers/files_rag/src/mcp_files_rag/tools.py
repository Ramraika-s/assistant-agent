"""Tiered file access, CoW workspace staging, and local RAG tools for mcp_files_rag."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from .rag_store import RagStore
from .sensitivity import (
    AccessLevel,
    classify_path,
    default_home_dir,
    default_repo_root,
)
from .workspace import WorkspaceManager

MAX_LIST_ENTRIES = 500
MAX_READ_LINES = 500
MAX_SEARCH_RESULTS = 100
MAX_LINE_OUTPUT_CHARS = 8000


def _clamp_int(value: int, *, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer.")
    return max(minimum, min(maximum, value))


def _truncate_text(text: str, limit: int = MAX_LINE_OUTPUT_CHARS) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    marker = "\n... [truncated]"
    return text[: max(0, limit - len(marker))].rstrip() + marker, True


def list_directory(
    path: str,
    max_entries: int = 100,
    dry_run: bool = False,
    *,
    home_dir: Path | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """List a directory with deterministic sensitivity classification and metadata dry_run."""
    cls = classify_path(path, home_dir=home_dir, repo_root=repo_root)
    if cls.access_level is AccessLevel.HARD_DENY:
        raise PermissionError(f"Access denied: {cls.reason}")

    clamped = _clamp_int(max_entries, name="max_entries", minimum=1, maximum=MAX_LIST_ENTRIES)
    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "path": str(cls.resolved_path),
            "access_level": cls.access_level.value,
            "reason": cls.reason,
            "message": "Approval required to list this directory."
            if cls.access_level is AccessLevel.TIER_1_ELEVATED
            else "Metadata preview only (dry_run=True).",
        }

    target = cls.resolved_path
    if not target.is_dir():
        raise NotADirectoryError(f"Directory does not exist: {target}")

    entries: list[dict[str, Any]] = []
    truncated = False
    for child in sorted(target.iterdir(), key=lambda p: p.name.lower()):
        if len(entries) >= clamped:
            truncated = True
            break
        child_cls = classify_path(child, home_dir=home_dir, repo_root=repo_root)
        if child_cls.access_level is AccessLevel.HARD_DENY:
            continue
        if (
            cls.access_level is AccessLevel.TIER_0_COMMON
            and child_cls.access_level is not AccessLevel.TIER_0_COMMON
        ):
            continue
        entries.append(
            {
                "name": child.name,
                "type": "dir" if child.is_dir() else "file",
                "size_bytes": child.stat().st_size if child.is_file() else None,
            }
        )

    return {
        "ok": True,
        "dry_run": False,
        "path": str(target),
        "access_level": cls.access_level.value,
        "count": len(entries),
        "truncated": truncated,
        "entries": entries,
    }


def read_file(
    path: str,
    start_line: int = 1,
    max_lines: int = 200,
    dry_run: bool = False,
    *,
    home_dir: Path | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Read bounded lines from a file, returning metadata only when dry_run=True."""
    cls = classify_path(path, home_dir=home_dir, repo_root=repo_root)
    if cls.access_level is AccessLevel.HARD_DENY:
        raise PermissionError(f"Access denied: {cls.reason}")

    start = _clamp_int(start_line, name="start_line", minimum=1, maximum=1_000_000)
    limit = _clamp_int(max_lines, name="max_lines", minimum=1, maximum=MAX_READ_LINES)

    target = cls.resolved_path
    size_bytes = target.stat().st_size if target.is_file() else None
    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "path": str(target),
            "size_bytes": size_bytes,
            "access_level": cls.access_level.value,
            "reason": cls.reason,
            "message": "Approval required to read this file."
            if cls.access_level is AccessLevel.TIER_1_ELEVATED
            else "Metadata preview only (dry_run=True).",
        }

    if not target.is_file():
        raise FileNotFoundError(f"File does not exist: {target}")

    raw = target.read_bytes()
    if b"\x00" in raw[:4096]:
        raise ValueError(f"Refusing to read binary file: {target}")

    all_lines = raw.decode("utf-8", errors="replace").splitlines()
    selected = all_lines[start - 1 : start - 1 + limit]
    content, char_truncated = _truncate_text("\n".join(selected))
    return {
        "ok": True,
        "dry_run": False,
        "path": str(target),
        "access_level": cls.access_level.value,
        "start_line": start,
        "returned_lines": len(selected),
        "total_lines": len(all_lines),
        "truncated": char_truncated or (start - 1 + limit) < len(all_lines),
        "content": content,
    }


def search_files(
    directory: str,
    query: str,
    glob: str = "*",
    max_results: int = 30,
    dry_run: bool = False,
    *,
    home_dir: Path | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Search filenames and text inside directory, skipping hard-denied/sensitive files."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string.")
    if not isinstance(glob, str) or not glob.strip():
        raise ValueError("glob must be a non-empty string.")

    cls = classify_path(directory, home_dir=home_dir, repo_root=repo_root)
    if cls.access_level is AccessLevel.HARD_DENY:
        raise PermissionError(f"Access denied: {cls.reason}")

    clamped = _clamp_int(max_results, name="max_results", minimum=1, maximum=MAX_SEARCH_RESULTS)
    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "directory": str(cls.resolved_path),
            "access_level": cls.access_level.value,
            "reason": cls.reason,
            "message": "Approval required to search this directory."
            if cls.access_level is AccessLevel.TIER_1_ELEVATED
            else "Metadata preview only (dry_run=True).",
        }

    root_dir = cls.resolved_path
    if not root_dir.is_dir():
        raise NotADirectoryError(f"Directory does not exist: {root_dir}")

    needle = query.strip().lower()
    matches: list[dict[str, Any]] = []
    truncated = False
    home = (home_dir or default_home_dir()).resolve(strict=False)
    repo = (repo_root or default_repo_root()).resolve(strict=False)

    for walk_root, dirs, files in os.walk(root_dir, followlinks=False):
        kept_dirs: list[str] = []
        for d in sorted(dirs):
            sub = Path(walk_root) / d
            if sub.is_symlink():
                continue
            sub_cls = classify_path(sub, home_dir=home, repo_root=repo)
            if sub_cls.access_level is AccessLevel.HARD_DENY:
                continue
            if (
                cls.access_level is AccessLevel.TIER_0_COMMON
                and sub_cls.access_level is not AccessLevel.TIER_0_COMMON
            ):
                continue
            kept_dirs.append(d)
        dirs[:] = kept_dirs

        for fname in sorted(files):
            fpath = Path(walk_root) / fname
            if not fpath.match(glob.strip()):
                continue
            f_cls = classify_path(fpath, home_dir=home, repo_root=repo)
            if f_cls.access_level is AccessLevel.HARD_DENY:
                continue
            if (
                cls.access_level is AccessLevel.TIER_0_COMMON
                and f_cls.access_level is not AccessLevel.TIER_0_COMMON
            ):
                continue
            if not f_cls.resolved_path.is_file():
                continue

            if needle in fname.lower():
                matches.append(
                    {"path": str(f_cls.resolved_path), "match_type": "filename", "line": None}
                )
            else:
                try:
                    raw = f_cls.resolved_path.read_bytes()
                except OSError:
                    continue
                if b"\x00" in raw[:4096] or len(raw) > 2 * 1024 * 1024:
                    continue
                for line_no, line in enumerate(
                    raw.decode("utf-8", errors="replace").splitlines(), start=1
                ):
                    if needle in line.lower():
                        snippet = line.strip()
                        if len(snippet) > 240:
                            snippet = snippet[:237].rstrip() + "..."
                        matches.append(
                            {
                                "path": str(f_cls.resolved_path),
                                "match_type": "content",
                                "line": line_no,
                                "snippet": snippet,
                            }
                        )
                        break

            if len(matches) >= clamped:
                truncated = True
                break
        if truncated:
            break

    return {
        "ok": True,
        "dry_run": False,
        "directory": str(root_dir),
        "access_level": cls.access_level.value,
        "query": query.strip(),
        "count": len(matches),
        "truncated": truncated,
        "matches": matches,
    }


def rag_index_directory(
    directory: str,
    *,
    home_dir: Path | None = None,
    repo_root: Path | None = None,
    db_path: Path | None = None,
    embedder: Callable[[list[str]], list[list[float]]] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Index supported non-sensitive Tier 0 documents into runtime/files_rag.db."""
    store = RagStore(
        db_path=db_path,
        home_dir=home_dir,
        repo_root=repo_root,
        embedder=embedder,
        transport=transport,
    )
    return store.index_directory(directory)


def rag_query(
    query: str,
    top_k: int = 5,
    *,
    home_dir: Path | None = None,
    repo_root: Path | None = None,
    db_path: Path | None = None,
    embedder: Callable[[list[str]], list[list[float]]] | None = None,
    transport: httpx.BaseTransport | None = None,
    use_embeddings: bool = True,
) -> dict[str, Any]:
    """Query indexed documents using hybrid FTS5 BM25 + sqlite-vec cosine RRF."""
    store = RagStore(
        db_path=db_path,
        home_dir=home_dir,
        repo_root=repo_root,
        embedder=embedder,
        transport=transport,
    )
    return store.search(query, top_k=top_k, use_embeddings=use_embeddings)


def write_or_edit_file(
    path: str,
    content: str,
    dry_run: bool = True,
    *,
    home_dir: Path | None = None,
    repo_root: Path | None = None,
    workspace_root: Path | None = None,
) -> dict[str, Any]:
    """Stage a file edit in CoW workspace (dry_run=True) or stage+apply (dry_run=False)."""
    mgr = WorkspaceManager(
        workspace_root=workspace_root,
        home_dir=home_dir,
        repo_root=repo_root,
    )
    staged = mgr.stage_file_edit(path, content)
    if dry_run:
        return staged
    applied = mgr.apply_job(staged["job_id"])
    applied["diff"] = staged["diff"]
    applied["diff_truncated"] = staged["diff_truncated"]
    return applied


def organize_directory(
    directory: str,
    moves: list[dict[str, str]],
    dry_run: bool = True,
    *,
    home_dir: Path | None = None,
    repo_root: Path | None = None,
    workspace_root: Path | None = None,
) -> dict[str, Any]:
    """Stage directory moves in CoW workspace (dry_run=True) or stage+apply (dry_run=False)."""
    mgr = WorkspaceManager(
        workspace_root=workspace_root,
        home_dir=home_dir,
        repo_root=repo_root,
    )
    staged = mgr.stage_directory_organize(directory, moves)
    if dry_run:
        return staged
    applied = mgr.apply_job(staged["job_id"])
    applied["moves"] = staged["moves"]
    return applied


def workspace_discard_or_restore(
    job_id: str,
    dry_run: bool = True,
    *,
    home_dir: Path | None = None,
    repo_root: Path | None = None,
    workspace_root: Path | None = None,
) -> dict[str, Any]:
    """Preview or execute discard (staged) / restore (applied) for a workspace job."""
    mgr = WorkspaceManager(
        workspace_root=workspace_root,
        home_dir=home_dir,
        repo_root=repo_root,
    )
    return mgr.discard_or_restore(job_id, dry_run=dry_run)
