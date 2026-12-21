#!/usr/bin/env python3
"""On-demand SQLite online backup, verification, retention cleanup, and runtime status CLI."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RUNTIME_DIR = REPO_ROOT / "runtime"
CANDIDATE_DBS: tuple[str, ...] = ("assistant_agent.db", "files_rag.db")
PROTECTED_NAMES: frozenset[str] = frozenset(
    {
        "daemon.token",
        "searxng",
        "browser-profile",
        "playwright-browsers",
        "checkpoints",
        "vscode-data",
        "vscode-extensions",
    }
)
SAFE_CLEANUP_WORKSPACE_STATUSES: frozenset[str] = frozenset({"discarded", "restored"})
BACKUP_NAME_RE = re.compile(r"^backup_\d{8}_\d{6}Z$")


def validate_backup_name(backup_name: str) -> str:
    """Strictly validate a backup directory name (no path traversal or extra suffixes)."""
    if (
        not isinstance(backup_name, str)
        or BACKUP_NAME_RE.fullmatch(backup_name) is None
    ):
        raise ValueError(
            f"Invalid backup name {backup_name!r}; expected format backup_YYYYMMDD_HHMMSSZ"
        )
    return backup_name


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def _integrity_check(db_path: Path) -> str:
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    try:
        rows = conn.execute("PRAGMA integrity_check;").fetchall()
    finally:
        conn.close()
    if len(rows) == 1 and rows[0][0] == "ok":
        return "ok"
    joined = "; ".join(str(row[0]) for row in rows) or "no result"
    raise RuntimeError(f"SQLite integrity_check failed for {db_path}: {joined}")


def _list_backup_dirs(backups_root: Path) -> list[Path]:
    if not backups_root.is_dir():
        return []
    return sorted(
        (
            entry
            for entry in backups_root.iterdir()
            if not entry.is_symlink()
            and entry.is_dir()
            and entry.name.startswith("backup_")
        ),
        key=lambda p: p.name,
        reverse=True,
    )


def _create_unique_backup_dir(backups_root: Path) -> tuple[Path, str]:
    now_utc = datetime.now(UTC)
    stamp = now_utc.strftime("%Y%m%d_%H%M%SZ")
    base_name = f"backup_{stamp}"
    existing_same_sec = [
        p.name
        for p in _list_backup_dirs(backups_root)
        if p.name == base_name or p.name.startswith(f"{base_name}_")
    ]
    if not existing_same_sec:
        candidate = backups_root / base_name
    else:
        max_suffix = 0
        for name in existing_same_sec:
            if name == base_name:
                continue
            tail = name.removeprefix(f"{base_name}_")
            if tail.isdigit():
                max_suffix = max(max_suffix, int(tail))
        candidate = backups_root / f"{base_name}_{max_suffix + 1:02d}"
    candidate.mkdir(mode=0o700, parents=False, exist_ok=False)
    os.chmod(candidate, 0o700)
    return candidate, now_utc.isoformat()


def _db_stats(runtime_dir: Path) -> dict[str, dict[str, Any]]:
    stats: dict[str, dict[str, Any]] = {}
    for db_name in CANDIDATE_DBS:
        db_path = runtime_dir / db_name
        wal_path = runtime_dir / f"{db_name}-wal"
        shm_path = runtime_dir / f"{db_name}-shm"
        exists = db_path.is_file()
        main_bytes = db_path.stat().st_size if exists else 0
        wal_bytes = wal_path.stat().st_size if wal_path.is_file() else 0
        shm_bytes = shm_path.stat().st_size if shm_path.is_file() else 0
        stats[db_name] = {
            "exists": exists,
            "size_bytes": main_bytes,
            "wal_bytes": wal_bytes,
            "shm_bytes": shm_bytes,
            "total_bytes": main_bytes + wal_bytes + shm_bytes,
        }
    return stats


def _dir_summary(path: Path) -> dict[str, Any]:
    if not path.is_dir():
        return {"exists": False, "size_bytes": 0, "item_count": 0}
    total_bytes = 0
    item_count = 0
    try:
        entries = list(path.iterdir())
    except PermissionError:
        return {
            "exists": True,
            "size_bytes": 0,
            "item_count": 0,
            "permission_error": True,
        }
    item_count = len(entries)
    for root, _dirs, files in os.walk(path, followlinks=False, onerror=lambda _e: None):
        root_path = Path(root)
        for fname in files:
            fpath = root_path / fname
            if fpath.is_symlink():
                continue
            try:
                total_bytes += fpath.stat().st_size
            except OSError:
                continue
    return {"exists": True, "size_bytes": total_bytes, "item_count": item_count}


def _tree_size_and_latest_mtime(path: Path) -> tuple[int, float]:
    if path.is_symlink():
        return 0, 0.0
    if path.is_file():
        st = path.stat()
        return st.st_size, st.st_mtime
    total_bytes = 0
    latest_mtime = path.stat().st_mtime
    for root, dirs, files in os.walk(path, followlinks=False):
        root_path = Path(root)
        for dname in dirs:
            dpath = root_path / dname
            if not dpath.is_symlink():
                latest_mtime = max(latest_mtime, dpath.stat().st_mtime)
        for fname in files:
            fpath = root_path / fname
            if not fpath.is_symlink():
                st = fpath.stat()
                total_bytes += st.st_size
                latest_mtime = max(latest_mtime, st.st_mtime)
    return total_bytes, latest_mtime


def cmd_backup(runtime_dir: Path, keep: int) -> dict[str, Any]:
    if keep < 1:
        raise ValueError("--keep must be at least 1")
    if not runtime_dir.is_dir():
        raise FileNotFoundError(f"Runtime directory does not exist: {runtime_dir}")

    source_dbs = [
        runtime_dir / name for name in CANDIDATE_DBS if (runtime_dir / name).is_file()
    ]
    if not source_dbs:
        raise FileNotFoundError(
            f"No SQLite databases ({', '.join(CANDIDATE_DBS)}) found in {runtime_dir}"
        )

    backups_root = runtime_dir / "backups"
    backups_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(backups_root, 0o700)

    backup_dir, created_at_utc = _create_unique_backup_dir(backups_root)
    db_records: list[dict[str, Any]] = []

    try:
        for src_db in source_dbs:
            dest_db = backup_dir / src_db.name
            conn = sqlite3.connect(str(src_db), timeout=30.0)
            try:
                conn.execute("PRAGMA busy_timeout=30000;")
                conn.execute("VACUUM INTO ?", (str(dest_db),))
            finally:
                conn.close()

            os.chmod(dest_db, 0o600)
            integrity = _integrity_check(dest_db)
            db_records.append(
                {
                    "filename": dest_db.name,
                    "size_bytes": dest_db.stat().st_size,
                    "sha256": _sha256_file(dest_db),
                    "integrity_check": integrity,
                }
            )

        manifest = {
            "created_at_utc": created_at_utc,
            "backup_dir": backup_dir.name,
            "databases": db_records,
        }
        manifest_path = backup_dir / "manifest.json"
        fd = os.open(manifest_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle, indent=2)
            handle.write("\n")
        os.chmod(manifest_path, 0o600)
    except Exception:
        shutil.rmtree(backup_dir, ignore_errors=True)
        raise

    existing_backups = _list_backup_dirs(backups_root)
    pruned: list[str] = []
    for old_dir in existing_backups[keep:]:
        shutil.rmtree(old_dir)
        pruned.append(old_dir.name)

    return {
        "ok": True,
        "backup_dir": str(backup_dir),
        "created_at_utc": created_at_utc,
        "databases": db_records,
        "kept_backups": [p.name for p in existing_backups[:keep]],
        "pruned_backups": pruned,
    }


def cmd_verify(runtime_dir: Path, backup_dir: Path | None) -> dict[str, Any]:
    backups_root = runtime_dir / "backups"
    if backup_dir is None:
        candidates = _list_backup_dirs(backups_root)
        if not candidates:
            raise FileNotFoundError(f"No backup_* directories found in {backups_root}")
        target_dir = candidates[0]
    else:
        target_dir = backup_dir.resolve(strict=False)

    if not target_dir.is_dir():
        raise FileNotFoundError(f"Backup directory not found: {target_dir}")

    manifest_path = target_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing manifest.json in {target_dir}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries = manifest.get("databases")
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"Manifest in {target_dir} has no database entries")

    verified: list[dict[str, Any]] = []
    for item in entries:
        if not isinstance(item, dict):
            raise TypeError(f"Invalid database entry in manifest: {item!r}")
        filename = item.get("filename")
        expected_sha = item.get("sha256")
        if (
            not isinstance(filename, str)
            or not filename
            or Path(filename).name != filename
            or filename in {".", ".."}
        ):
            raise ValueError(f"Invalid database filename in manifest: {filename!r}")
        if not isinstance(expected_sha, str) or not expected_sha:
            raise ValueError(f"Missing sha256 for {filename!r} in manifest")

        db_file = target_dir / filename
        if not db_file.is_file():
            raise FileNotFoundError(f"Missing backed-up database: {db_file}")

        actual_size = db_file.stat().st_size
        expected_size = item.get("size_bytes")
        if isinstance(expected_size, int) and actual_size != expected_size:
            raise RuntimeError(
                f"Size mismatch for {filename}: expected {expected_size}, got {actual_size}"
            )

        actual_sha = _sha256_file(db_file)
        if not hmac.compare_digest(actual_sha, expected_sha):
            raise RuntimeError(
                f"SHA-256 checksum mismatch for {filename}: expected {expected_sha}, got {actual_sha}"
            )

        integrity = _integrity_check(db_file)
        verified.append(
            {
                "filename": filename,
                "size_bytes": actual_size,
                "sha256": actual_sha,
                "integrity_check": integrity,
            }
        )

    return {
        "ok": True,
        "backup_dir": str(target_dir),
        "created_at_utc": manifest.get("created_at_utc"),
        "verified_databases": verified,
    }


def list_backups(runtime_dir: Path) -> list[dict[str, Any]]:
    """List all backup_* directories (newest first) with manifest metadata and size."""
    backups_root = runtime_dir / "backups"
    results: list[dict[str, Any]] = []
    for bdir in _list_backup_dirs(backups_root):
        manifest_path = bdir / "manifest.json"
        created_at_utc: str | None = None
        databases: list[dict[str, Any]] = []
        manifest_valid = False
        if manifest_path.is_file() and not manifest_path.is_symlink():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                manifest = None
            if isinstance(manifest, dict):
                raw_created = manifest.get("created_at_utc")
                if isinstance(raw_created, str):
                    created_at_utc = raw_created
                entries = manifest.get("databases")
                if isinstance(entries, list) and entries:
                    all_entries_valid = True
                    normalized: list[dict[str, Any]] = []
                    for entry in entries:
                        if not isinstance(entry, dict):
                            all_entries_valid = False
                            break
                        filename = entry.get("filename")
                        expected_sha = entry.get("sha256")
                        size_bytes = entry.get("size_bytes")
                        if (
                            not isinstance(filename, str)
                            or not filename
                            or Path(filename).name != filename
                            or filename in {".", ".."}
                            or not isinstance(expected_sha, str)
                            or not expected_sha
                            or not isinstance(size_bytes, int)
                            or isinstance(size_bytes, bool)
                            or not (bdir / filename).is_file()
                        ):
                            all_entries_valid = False
                            break
                        normalized.append(
                            {
                                "filename": filename,
                                "size_bytes": size_bytes,
                                "sha256": expected_sha,
                                "integrity_check": entry.get("integrity_check"),
                            }
                        )
                    if all_entries_valid:
                        databases = normalized
                        manifest_valid = True

        total_size_bytes = _dir_summary(bdir)["size_bytes"]
        results.append(
            {
                "name": bdir.name,
                "path": str(bdir),
                "created_at_utc": created_at_utc,
                "total_size_bytes": total_size_bytes,
                "databases": databases,
                "manifest_valid": manifest_valid,
            }
        )
    return results


def cmd_list_backups(runtime_dir: Path) -> dict[str, Any]:
    backups = list_backups(runtime_dir)
    return {
        "ok": True,
        "count": len(backups),
        "backups": backups,
    }


def delete_backup(runtime_dir: Path, backup_name: str) -> dict[str, Any]:
    """Safely validate and delete a named backup directory inside runtime/backups."""
    validate_backup_name(backup_name)
    backups_dir = (runtime_dir / "backups").resolve(strict=False)
    raw_target = backups_dir / backup_name
    if raw_target.is_symlink():
        raise ValueError(f"Refusing to delete symlink backup target: {backup_name!r}")
    target = raw_target.resolve(strict=False)
    if target.parent != backups_dir:
        raise ValueError(f"Invalid backup target path for {backup_name!r}")
    if not target.is_dir():
        raise FileNotFoundError(f"Backup directory not found: {backup_name}")

    reclaimed_bytes = _dir_summary(target)["size_bytes"]
    shutil.rmtree(target)
    remaining_backups = [p.name for p in _list_backup_dirs(backups_dir)]
    return {
        "ok": True,
        "deleted": True,
        "name": backup_name,
        "reclaimed_bytes": reclaimed_bytes,
        "remaining_backups": remaining_backups,
    }


def _find_referenced_uploads(runtime_dir: Path) -> tuple[set[str], set[str]]:
    """Inspect runtime/assistant_agent.db read-only for uploads referenced in messages."""
    referenced_basenames: set[str] = set()
    referenced_resolved_paths: set[str] = set()
    db_path = runtime_dir / "assistant_agent.db"
    if not db_path.is_file():
        return referenced_basenames, referenced_resolved_paths

    uri = f"{db_path.resolve(strict=False).as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        cols = {
            row[1]
            for row in conn.execute("PRAGMA table_info(messages);").fetchall()
            if len(row) > 1
        }
        if "attachments_json" not in cols:
            return referenced_basenames, referenced_resolved_paths
        rows = conn.execute(
            "SELECT attachments_json FROM messages "
            "WHERE attachments_json IS NOT NULL AND attachments_json != ''"
        ).fetchall()
        for (raw_json,) in rows:
            try:
                parsed = json.loads(raw_json)
            except (TypeError, ValueError):
                continue
            if not isinstance(parsed, list):
                continue
            for item in parsed:
                if not isinstance(item, str):
                    continue
                cleaned = item.strip()
                if not cleaned:
                    continue
                att_path = Path(cleaned)
                referenced_basenames.add(att_path.name)
                if att_path.is_absolute():
                    referenced_resolved_paths.add(str(att_path.resolve(strict=False)))
                else:
                    referenced_resolved_paths.add(
                        str((runtime_dir.parent / att_path).resolve(strict=False))
                    )
                    referenced_resolved_paths.add(
                        str((runtime_dir / att_path).resolve(strict=False))
                    )
    finally:
        conn.close()
    return referenced_basenames, referenced_resolved_paths


def _find_referenced_workspace_assets(runtime_dir: Path) -> tuple[set[str], set[str]]:
    """Inspect runtime/assistant_agent.db read-only for referenced workspace attachments & repos."""
    referenced_attachments: set[str] = set()
    referenced_repos: set[str] = set()
    db_path = runtime_dir / "assistant_agent.db"
    if not db_path.is_file():
        return referenced_attachments, referenced_repos

    uri = f"{db_path.resolve(strict=False).as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table';"
            ).fetchall()
            if row and isinstance(row[0], str)
        }
        if "session_attachments" in tables:
            for abs_path, rel_path in conn.execute(
                "SELECT abs_path, rel_path FROM session_attachments"
            ).fetchall():
                if isinstance(abs_path, str) and abs_path.strip():
                    referenced_attachments.add(
                        str(Path(abs_path.strip()).resolve(strict=False))
                    )
                if isinstance(rel_path, str) and rel_path.strip():
                    referenced_attachments.add(rel_path.strip().replace("\\", "/"))

        if "workspace_repos" in tables:
            for local_path, slug in conn.execute(
                "SELECT local_path, slug FROM workspace_repos"
            ).fetchall():
                if isinstance(local_path, str) and local_path.strip():
                    referenced_repos.add(
                        str(Path(local_path.strip()).resolve(strict=False))
                    )
                if isinstance(slug, str) and slug.strip():
                    referenced_repos.add(slug.strip())
    finally:
        conn.close()
    return referenced_attachments, referenced_repos


def _collect_cleanup_targets(
    runtime_dir: Path, cutoff: float
) -> tuple[list[dict[str, Any]], int, int]:
    targets: list[dict[str, Any]] = []
    skipped_referenced_uploads = 0
    skipped_referenced_workspace_assets = 0

    screenshots_dir = runtime_dir / "screenshots"
    if screenshots_dir.is_dir() and not screenshots_dir.is_symlink():
        for entry in sorted(screenshots_dir.iterdir(), key=lambda p: p.name):
            if (
                entry.is_symlink()
                or not entry.is_file()
                or entry.suffix.lower() != ".png"
            ):
                continue
            st = entry.stat()
            if st.st_mtime < cutoff:
                targets.append(
                    {
                        "category": "screenshot",
                        "path": entry,
                        "size_bytes": st.st_size,
                        "mtime": st.st_mtime,
                        "kind": "file",
                    }
                )

    artifacts_dir = runtime_dir / "browser-artifacts"
    if artifacts_dir.is_dir() and not artifacts_dir.is_symlink():
        for entry in sorted(artifacts_dir.iterdir(), key=lambda p: p.name):
            if entry.is_symlink():
                continue
            size_bytes, latest_mtime = _tree_size_and_latest_mtime(entry)
            if latest_mtime < cutoff:
                targets.append(
                    {
                        "category": "browser_artifact",
                        "path": entry,
                        "size_bytes": size_bytes,
                        "mtime": latest_mtime,
                        "kind": "dir" if entry.is_dir() else "file",
                    }
                )

    workspace_dir = runtime_dir / "workspace"
    if workspace_dir.is_dir() and not workspace_dir.is_symlink():
        for job_dir in sorted(workspace_dir.iterdir(), key=lambda p: p.name):
            if (
                job_dir.is_symlink()
                or not job_dir.is_dir()
                or job_dir.name in {"attachments", "repos"}
            ):
                continue
            manifest_path = job_dir / "manifest.json"
            if manifest_path.is_symlink() or not manifest_path.is_file():
                continue
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(manifest, dict):
                continue
            status = manifest.get("status")
            if status not in SAFE_CLEANUP_WORKSPACE_STATUSES:
                continue
            manifest_mtime = manifest_path.stat().st_mtime
            if manifest_mtime < cutoff:
                size_bytes, _ = _tree_size_and_latest_mtime(job_dir)
                targets.append(
                    {
                        "category": f"workspace_{status}",
                        "path": job_dir,
                        "size_bytes": size_bytes,
                        "mtime": manifest_mtime,
                        "kind": "dir",
                    }
                )

    uploads_dir = runtime_dir / "uploads"
    if uploads_dir.is_dir() and not uploads_dir.is_symlink():
        ref_names, ref_paths = _find_referenced_uploads(runtime_dir)
        for entry in sorted(uploads_dir.iterdir(), key=lambda p: p.name):
            if entry.is_symlink() or not entry.is_file():
                continue
            st = entry.stat()
            if st.st_mtime < cutoff:
                resolved_entry = str(entry.resolve(strict=False))
                if entry.name in ref_names or resolved_entry in ref_paths:
                    skipped_referenced_uploads += 1
                    continue
                targets.append(
                    {
                        "category": "upload",
                        "path": entry,
                        "size_bytes": st.st_size,
                        "mtime": st.st_mtime,
                        "kind": "file",
                    }
                )

    ws_attachments_dir = workspace_dir / "attachments"
    ws_repos_dir = workspace_dir / "repos"
    if (ws_attachments_dir.is_dir() and not ws_attachments_dir.is_symlink()) or (
        ws_repos_dir.is_dir() and not ws_repos_dir.is_symlink()
    ):
        ref_ws_attachments, ref_ws_repos = _find_referenced_workspace_assets(
            runtime_dir
        )

        if ws_attachments_dir.is_dir() and not ws_attachments_dir.is_symlink():
            for root, _dirs, files in os.walk(ws_attachments_dir, followlinks=False):
                root_path = Path(root)
                for fname in sorted(files):
                    fpath = root_path / fname
                    if fpath.is_symlink() or not fpath.is_file():
                        continue
                    st = fpath.stat()
                    if st.st_mtime < cutoff:
                        resolved_fpath = str(fpath.resolve(strict=False))
                        rel_fpath = fpath.relative_to(ws_attachments_dir).as_posix()
                        if (
                            resolved_fpath in ref_ws_attachments
                            or rel_fpath in ref_ws_attachments
                        ):
                            skipped_referenced_workspace_assets += 1
                            continue
                        targets.append(
                            {
                                "category": "workspace_orphan_attachment",
                                "path": fpath,
                                "size_bytes": st.st_size,
                                "mtime": st.st_mtime,
                                "kind": "file",
                            }
                        )

        if ws_repos_dir.is_dir() and not ws_repos_dir.is_symlink():
            for entry in sorted(ws_repos_dir.iterdir(), key=lambda p: p.name):
                if entry.is_symlink() or not entry.is_dir():
                    continue
                size_bytes, latest_mtime = _tree_size_and_latest_mtime(entry)
                if latest_mtime < cutoff:
                    resolved_repo = str(entry.resolve(strict=False))
                    if resolved_repo in ref_ws_repos or entry.name in ref_ws_repos:
                        skipped_referenced_workspace_assets += 1
                        continue
                    targets.append(
                        {
                            "category": "workspace_orphan_repo",
                            "path": entry,
                            "size_bytes": size_bytes,
                            "mtime": latest_mtime,
                            "kind": "dir",
                        }
                    )

    return targets, skipped_referenced_uploads, skipped_referenced_workspace_assets


def _assert_safe_delete_target(runtime_dir: Path, target: Path) -> None:
    resolved_runtime = runtime_dir.resolve(strict=False)
    resolved_target = target.resolve(strict=False)
    if resolved_target == resolved_runtime or not resolved_target.is_relative_to(
        resolved_runtime
    ):
        raise RuntimeError(f"Refusing to delete path outside runtime_dir: {target}")
    rel_parts = resolved_target.relative_to(resolved_runtime).parts
    if not rel_parts or rel_parts[0] in PROTECTED_NAMES:
        raise RuntimeError(f"Refusing to delete protected runtime path: {target}")
    if (
        rel_parts[0] not in {"screenshots", "browser-artifacts", "workspace", "uploads"}
        or len(rel_parts) < 2
    ):
        raise RuntimeError(f"Refusing to delete non-ephemeral path: {target}")
    if rel_parts in {("workspace", "attachments"), ("workspace", "repos")}:
        raise RuntimeError(f"Refusing to delete workspace container path: {target}")


def cmd_cleanup(runtime_dir: Path, days: float, apply: bool) -> dict[str, Any]:
    if days < 0:
        raise ValueError("--days must be non-negative")

    now = time.time()
    cutoff = now - (days * 86400.0)
    resolved_runtime = runtime_dir.resolve(strict=False)
    targets, skipped_referenced_uploads, skipped_referenced_workspace_assets = (
        _collect_cleanup_targets(runtime_dir, cutoff)
    )
    reclaimed_bytes = 0
    items: list[dict[str, Any]] = []
    summary_by_category: dict[str, dict[str, int]] = {}

    for item in targets:
        target: Path = item["path"]
        _assert_safe_delete_target(runtime_dir, target)
        if apply:
            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
        size_bytes = int(item["size_bytes"])
        category = str(item["category"])
        reclaimed_bytes += size_bytes

        cat_summary = summary_by_category.setdefault(
            category, {"count": 0, "size_bytes": 0}
        )
        cat_summary["count"] += 1
        cat_summary["size_bytes"] += size_bytes

        relative_path = (
            target.resolve(strict=False).relative_to(resolved_runtime).as_posix()
        )
        age_days = round(max(0.0, (now - float(item["mtime"])) / 86400.0), 2)
        items.append(
            {
                "category": category,
                "path": str(target),
                "relative_path": relative_path,
                "size_bytes": size_bytes,
                "age_days": age_days,
                "kind": item["kind"],
                "deleted": apply,
            }
        )

    return {
        "ok": True,
        "dry_run": not apply,
        "days": days,
        "count": len(items),
        "reclaimed_bytes": reclaimed_bytes,
        "items": items,
        "summary_by_category": summary_by_category,
        "protected_paths": sorted(PROTECTED_NAMES | set(CANDIDATE_DBS) | {"backups"}),
        "skipped_referenced_uploads": skipped_referenced_uploads,
        "skipped_referenced_workspace_assets": skipped_referenced_workspace_assets,
        "db_stats": _db_stats(runtime_dir),
    }


def cmd_status(runtime_dir: Path) -> dict[str, Any]:
    backups_root = runtime_dir / "backups"
    backup_dirs = _list_backup_dirs(backups_root)
    latest_backup_name = backup_dirs[0].name if backup_dirs else None
    latest_backup_utc: str | None = None
    if backup_dirs:
        manifest_path = backup_dirs[0] / "manifest.json"
        if manifest_path.is_file():
            try:
                latest_backup_utc = json.loads(
                    manifest_path.read_text(encoding="utf-8")
                ).get("created_at_utc")
            except (OSError, ValueError):
                latest_backup_utc = None

    token_path = runtime_dir / "daemon.token"
    token_exists = token_path.is_file()
    token_mode = (
        f"{stat.S_IMODE(token_path.stat().st_mode):04o}" if token_exists else None
    )

    return {
        "ok": True,
        "runtime_dir": str(runtime_dir),
        "databases": _db_stats(runtime_dir),
        "directories": {
            "backups": _dir_summary(backups_root),
            "screenshots": _dir_summary(runtime_dir / "screenshots"),
            "uploads": _dir_summary(runtime_dir / "uploads"),
            "workspace": _dir_summary(runtime_dir / "workspace"),
            "browser-artifacts": _dir_summary(runtime_dir / "browser-artifacts"),
            "browser-profile": _dir_summary(runtime_dir / "browser-profile"),
        },
        "backups": {
            "count": len(backup_dirs),
            "latest_backup": latest_backup_name,
            "latest_backup_utc": latest_backup_utc,
        },
        "daemon_token": {
            "exists": token_exists,
            "mode": token_mode,
        },
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Maintain assistant-agent runtime SQLite backups and ephemeral artifacts."
    )
    parser.add_argument(
        "--runtime-dir",
        type=Path,
        default=None,
        help=f"Runtime directory path (default: {DEFAULT_RUNTIME_DIR})",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_backup = sub.add_parser(
        "backup", help="Create an online SQLite backup via VACUUM INTO."
    )
    p_backup.add_argument(
        "--runtime-dir",
        type=Path,
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )
    p_backup.add_argument(
        "--keep",
        type=int,
        default=7,
        help="Number of newest backup directories to retain (default: 7, min: 1).",
    )

    p_verify = sub.add_parser(
        "verify", help="Verify backup SHA-256 checksums and integrity."
    )
    p_verify.add_argument(
        "--runtime-dir",
        type=Path,
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )
    p_verify.add_argument(
        "--backup-dir",
        type=Path,
        default=None,
        help="Specific backup directory to verify (default: latest backup_*).",
    )

    p_cleanup = sub.add_parser("cleanup", help="Prune old ephemeral runtime artifacts.")
    p_cleanup.add_argument(
        "--runtime-dir",
        type=Path,
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )
    p_cleanup.add_argument(
        "--days",
        type=float,
        default=7.0,
        help="Minimum age in days for ephemeral artifact deletion (default: 7).",
    )
    p_cleanup.add_argument(
        "--apply",
        action="store_true",
        help="Actually delete planned targets (default is dry-run).",
    )

    p_status = sub.add_parser(
        "status", help="Print JSON summary of runtime disk usage & backups."
    )
    p_status.add_argument(
        "--runtime-dir",
        type=Path,
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )

    p_list_backups = sub.add_parser(
        "list-backups", help="List available backup_* directories and metadata."
    )
    p_list_backups.add_argument(
        "--runtime-dir",
        type=Path,
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )

    p_delete_backup = sub.add_parser(
        "delete-backup", help="Safely delete a named backup_* directory."
    )
    p_delete_backup.add_argument(
        "--runtime-dir",
        type=Path,
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )
    p_delete_backup.add_argument(
        "backup_name",
        help="Exact backup directory name (backup_YYYYMMDD_HHMMSSZ).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    runtime_dir = (
        args.runtime_dir if args.runtime_dir is not None else DEFAULT_RUNTIME_DIR
    ).resolve(strict=False)

    try:
        if args.command == "backup":
            result = cmd_backup(runtime_dir, keep=args.keep)
        elif args.command == "verify":
            result = cmd_verify(runtime_dir, backup_dir=args.backup_dir)
        elif args.command == "cleanup":
            result = cmd_cleanup(runtime_dir, days=args.days, apply=args.apply)
        elif args.command == "status":
            result = cmd_status(runtime_dir)
        elif args.command == "list-backups":
            result = cmd_list_backups(runtime_dir)
        elif args.command == "delete-backup":
            result = delete_backup(runtime_dir, args.backup_name)
        else:
            parser.error(f"Unknown command: {args.command}")
            return 2
    except (OSError, ValueError, TypeError, RuntimeError, sqlite3.Error) as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 1

    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
