#!/usr/bin/env python3
"""On-demand SQLite online backup, verification, retention cleanup, and runtime status CLI."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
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
    }
)
SAFE_CLEANUP_WORKSPACE_STATUSES: frozenset[str] = frozenset({"discarded", "restored"})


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


def _collect_cleanup_targets(runtime_dir: Path, cutoff: float) -> list[dict[str, Any]]:
    targets: list[dict[str, Any]] = []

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
                    }
                )

    workspace_dir = runtime_dir / "workspace"
    if workspace_dir.is_dir() and not workspace_dir.is_symlink():
        for job_dir in sorted(workspace_dir.iterdir(), key=lambda p: p.name):
            if job_dir.is_symlink() or not job_dir.is_dir():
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
            if manifest_path.stat().st_mtime < cutoff:
                size_bytes, _ = _tree_size_and_latest_mtime(job_dir)
                targets.append(
                    {
                        "category": f"workspace_{status}",
                        "path": job_dir,
                        "size_bytes": size_bytes,
                    }
                )

    return targets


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
        rel_parts[0] not in {"screenshots", "browser-artifacts", "workspace"}
        or len(rel_parts) < 2
    ):
        raise RuntimeError(f"Refusing to delete non-ephemeral path: {target}")


def cmd_cleanup(runtime_dir: Path, days: float, apply: bool) -> dict[str, Any]:
    if days < 0:
        raise ValueError("--days must be non-negative")

    cutoff = time.time() - (days * 86400.0)
    targets = _collect_cleanup_targets(runtime_dir, cutoff)
    reclaimed_bytes = 0
    items: list[dict[str, Any]] = []

    for item in targets:
        target: Path = item["path"]
        _assert_safe_delete_target(runtime_dir, target)
        if apply:
            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
        reclaimed_bytes += int(item["size_bytes"])
        items.append(
            {
                "category": item["category"],
                "path": str(target),
                "size_bytes": item["size_bytes"],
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
