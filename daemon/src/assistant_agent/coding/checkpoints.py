"""Hash-verified per-turn file checkpoints for auto-applied coding edits."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from assistant_agent.coding.policy_store import _ensure_dir_0700
from assistant_agent.utils import (
    atomic_write_bytes,
    atomic_write_json,
    utc_now_iso,
)

DEFAULT_MAX_CHECKPOINTS_PER_SESSION = 20
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _sanitize_segment(raw: str, label: str) -> str:
    cleaned = raw.strip()
    if not cleaned or _SAFE_ID_RE.fullmatch(cleaned) is None:
        safe = "".join(ch for ch in cleaned if ch.isalnum() or ch in {"-", "_"})[:128]
        if not safe:
            raise ValueError(f"Invalid {label}: {raw!r}")
        return safe
    return cleaned


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str | None:
    if not path.is_file() or path.is_symlink():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class CheckpointFileEntry:
    """Snapshot metadata for a single file touched during a turn."""

    path: str
    existed: bool
    pre_sha256: str | None
    post_sha256: str | None
    backup_name: str | None = None

    def to_dict(self, *, include_backup_name: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "path": self.path,
            "existed": self.existed,
            "pre_sha256": self.pre_sha256,
            "post_sha256": self.post_sha256,
        }
        if include_backup_name and self.backup_name is not None:
            payload["backup_name"] = self.backup_name
        return payload

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CheckpointFileEntry:
        return cls(
            path=str(raw["path"]),
            existed=bool(raw["existed"]),
            pre_sha256=str(raw["pre_sha256"]) if raw.get("pre_sha256") is not None else None,
            post_sha256=str(raw["post_sha256"]) if raw.get("post_sha256") is not None else None,
            backup_name=str(raw["backup_name"]) if raw.get("backup_name") else None,
        )


@dataclass(frozen=True, slots=True)
class CheckpointRecord:
    """Manifest metadata for a single turn checkpoint under runtime/checkpoints/."""

    turn_id: str
    session_id: str
    created_at: str
    restored_at: str | None
    files: tuple[CheckpointFileEntry, ...]

    def to_dict(self, *, include_backup_name: bool = True) -> dict[str, Any]:
        return {
            "turn_id": self.turn_id,
            "session_id": self.session_id,
            "created_at": self.created_at,
            "restored_at": self.restored_at,
            "files": [f.to_dict(include_backup_name=include_backup_name) for f in self.files],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CheckpointRecord:
        raw_files = raw.get("files") or []
        files = tuple(
            CheckpointFileEntry.from_dict(item) for item in raw_files if isinstance(item, dict)
        )
        return cls(
            turn_id=str(raw["turn_id"]),
            session_id=str(raw["session_id"]),
            created_at=str(raw["created_at"]),
            restored_at=str(raw["restored_at"]) if raw.get("restored_at") else None,
            files=files,
        )


class CheckpointStore:
    """Manages 0700/0600 hash-verified turn checkpoints for auto_apply_edits turns.

    Layout: ``runtime/checkpoints/<session_id>/<turn_id>/{manifest.json, 0000.bak, ...}``.
    Retains at most ``max_turns_per_session`` newest checkpoints per session.
    """

    def __init__(
        self,
        checkpoints_dir: Path | str,
        *,
        max_turns_per_session: int = DEFAULT_MAX_CHECKPOINTS_PER_SESSION,
    ) -> None:
        self.checkpoints_dir = Path(checkpoints_dir).resolve(strict=False)
        self.max_turns_per_session = max(1, int(max_turns_per_session))
        self._lock = threading.RLock()
        _ensure_dir_0700(self.checkpoints_dir)

    def _session_dir(self, session_id: str) -> Path:
        return self.checkpoints_dir / _sanitize_segment(session_id, "session_id")

    def _turn_dir(self, session_id: str, turn_id: str) -> Path:
        return self._session_dir(session_id) / _sanitize_segment(turn_id, "turn_id")

    def _manifest_path(self, session_id: str, turn_id: str) -> Path:
        return self._turn_dir(session_id, turn_id) / "manifest.json"

    def _read_manifest_unlocked(self, session_id: str, turn_id: str) -> CheckpointRecord | None:
        manifest_path = self._manifest_path(session_id, turn_id)
        if not manifest_path.is_file() or manifest_path.is_symlink():
            return None
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict):
            return None
        try:
            return CheckpointRecord.from_dict(raw)
        except (KeyError, TypeError, ValueError):
            return None

    def _write_manifest_unlocked(self, record: CheckpointRecord) -> None:
        tdir = self._turn_dir(record.session_id, record.turn_id)
        _ensure_dir_0700(self._session_dir(record.session_id))
        _ensure_dir_0700(tdir)
        atomic_write_json(
            tdir / "manifest.json",
            record.to_dict(include_backup_name=True),
            file_mode=0o600,
            indent=2,
            sort_keys=True,
        )

    def _prune_session_unlocked(self, session_id: str) -> int:
        sdir = self._session_dir(session_id)
        if not sdir.is_dir():
            return 0
        records: list[tuple[CheckpointRecord, Path]] = []
        for entry in sdir.iterdir():
            if entry.is_symlink() or not entry.is_dir():
                continue
            rec = self._read_manifest_unlocked(session_id, entry.name)
            if rec is not None:
                records.append((rec, entry))
        if len(records) <= self.max_turns_per_session:
            return 0
        # Sort oldest first so we remove the oldest excess turns.
        records.sort(key=lambda pair: (pair[0].created_at, pair[0].turn_id))
        to_remove = records[: len(records) - self.max_turns_per_session]
        removed = 0
        for _rec, tdir in to_remove:
            shutil.rmtree(tdir, ignore_errors=True)
            removed += 1
        return removed

    def capture_pre_turn_file(
        self,
        *,
        session_id: str,
        turn_id: str,
        target_path: Path | str,
        existed: bool,
        pre_bytes: bytes | None,
    ) -> CheckpointRecord:
        """Snapshot original pre-turn bytes the FIRST time a file is written in a turn."""
        safe_session = _sanitize_segment(session_id, "session_id")
        safe_turn = _sanitize_segment(turn_id, "turn_id")
        resolved = str(Path(target_path).expanduser().resolve(strict=False))

        with self._lock:
            existing_rec = self._read_manifest_unlocked(safe_session, safe_turn)
            if existing_rec is not None:
                if any(f.path == resolved for f in existing_rec.files):
                    return existing_rec
                entries = list(existing_rec.files)
                created_at = existing_rec.created_at
                restored_at = existing_rec.restored_at
            else:
                entries = []
                created_at = utc_now_iso()
                restored_at = None

            sdir = self._session_dir(safe_session)
            tdir = self._turn_dir(safe_session, safe_turn)
            _ensure_dir_0700(sdir)
            _ensure_dir_0700(tdir)

            backup_name: str | None = None
            pre_sha256: str | None = None
            if existed and pre_bytes is not None:
                pre_sha256 = _sha256_bytes(pre_bytes)
                backup_name = f"{len(entries):04d}.bak"
                backup_path = tdir / backup_name
                atomic_write_bytes(backup_path, pre_bytes, file_mode=0o600)
                os.chmod(backup_path, 0o600)

            entries.append(
                CheckpointFileEntry(
                    path=resolved,
                    existed=bool(existed),
                    pre_sha256=pre_sha256,
                    post_sha256=None,
                    backup_name=backup_name,
                )
            )
            updated = CheckpointRecord(
                turn_id=safe_turn,
                session_id=safe_session,
                created_at=created_at,
                restored_at=restored_at,
                files=tuple(entries),
            )
            self._write_manifest_unlocked(updated)
            return updated

    def record_post_write(
        self,
        *,
        session_id: str,
        turn_id: str,
        target_path: Path | str,
        post_sha256: str | None = None,
    ) -> CheckpointRecord:
        """Record the post-write SHA-256 of a file and prune excess session checkpoints."""
        safe_session = _sanitize_segment(session_id, "session_id")
        safe_turn = _sanitize_segment(turn_id, "turn_id")
        resolved_path = Path(target_path).expanduser().resolve(strict=False)
        resolved = str(resolved_path)

        computed_post = post_sha256 if post_sha256 else _sha256_file(resolved_path)
        with self._lock:
            existing_rec = self._read_manifest_unlocked(safe_session, safe_turn)
            if existing_rec is None:
                raise KeyError(
                    f"Checkpoint manifest not found for session={safe_session!r} turn={safe_turn!r}"
                )
            updated_entries: list[CheckpointFileEntry] = []
            matched = False
            for entry in existing_rec.files:
                if entry.path == resolved:
                    updated_entries.append(
                        CheckpointFileEntry(
                            path=entry.path,
                            existed=entry.existed,
                            pre_sha256=entry.pre_sha256,
                            post_sha256=computed_post,
                            backup_name=entry.backup_name,
                        )
                    )
                    matched = True
                else:
                    updated_entries.append(entry)
            if not matched:
                raise KeyError(
                    f"File {resolved!r} not snapshotted in checkpoint "
                    f"session={safe_session!r} turn={safe_turn!r}"
                )
            updated = CheckpointRecord(
                turn_id=existing_rec.turn_id,
                session_id=existing_rec.session_id,
                created_at=existing_rec.created_at,
                restored_at=existing_rec.restored_at,
                files=tuple(updated_entries),
            )
            self._write_manifest_unlocked(updated)
            self._prune_session_unlocked(safe_session)
            return updated

    def delete_session(self, session_id: str) -> bool:
        """Delete all checkpoint files belonging to session_id."""
        safe_session = _sanitize_segment(session_id, "session_id")
        with self._lock:
            sdir = self.checkpoints_dir / safe_session
            if sdir.is_dir() and not sdir.is_symlink():
                shutil.rmtree(sdir, ignore_errors=True)
                return True
            return False

    def get_checkpoint(self, session_id: str, turn_id: str) -> CheckpointRecord | None:
        """Return a single turn checkpoint record, or None if missing."""
        safe_session = _sanitize_segment(session_id, "session_id")
        safe_turn = _sanitize_segment(turn_id, "turn_id")
        with self._lock:
            return self._read_manifest_unlocked(safe_session, safe_turn)

    def list_checkpoints(self, *, session_id: str | None = None) -> list[CheckpointRecord]:
        """List recent turn checkpoints newest-first, optionally filtered by session_id."""
        with self._lock:
            if not self.checkpoints_dir.is_dir():
                return []
            session_dirs: list[Path]
            if session_id is not None:
                sdir = self._session_dir(session_id)
                session_dirs = [sdir] if sdir.is_dir() and not sdir.is_symlink() else []
            else:
                session_dirs = sorted(
                    d for d in self.checkpoints_dir.iterdir() if d.is_dir() and not d.is_symlink()
                )
            records: list[CheckpointRecord] = []
            for sdir in session_dirs:
                for tdir in sdir.iterdir():
                    if not tdir.is_dir() or tdir.is_symlink():
                        continue
                    rec = self._read_manifest_unlocked(sdir.name, tdir.name)
                    if rec is not None:
                        records.append(rec)
            records.sort(key=lambda r: (r.created_at, r.turn_id), reverse=True)
            return records

    def restore(
        self,
        *,
        session_id: str,
        turn_id: str,
        force: bool = False,
        is_protected_path: Callable[[Path], bool] | None = None,
    ) -> dict[str, Any]:
        """Restore disk state to before a turn after verifying SHA-256 drift unless force=True."""
        safe_session = _sanitize_segment(session_id, "session_id")
        safe_turn = _sanitize_segment(turn_id, "turn_id")
        with self._lock:
            rec = self._read_manifest_unlocked(safe_session, safe_turn)
            if rec is None:
                return {
                    "ok": False,
                    "not_found": True,
                    "error": f"Checkpoint not found: session={safe_session!r} turn={safe_turn!r}",
                }

            # Re-check Protected Blocklist before any disk operation (fail closed).
            if is_protected_path is not None:
                for entry in rec.files:
                    target = Path(entry.path).expanduser().resolve(strict=False)
                    if is_protected_path(target):
                        return {
                            "ok": False,
                            "protected": True,
                            "error": (f"Refusing to restore protected path: {entry.path}"),
                        }

            # Drift verification against post_sha256 before modifying disk.
            if not force:
                drifted_files: list[str] = []
                for entry in rec.files:
                    target = Path(entry.path)
                    current_sha = _sha256_file(target)
                    if entry.post_sha256 is None:
                        if (entry.existed and current_sha != entry.pre_sha256) or (
                            not entry.existed and target.exists()
                        ):
                            drifted_files.append(entry.path)
                    elif current_sha != entry.post_sha256:
                        drifted_files.append(entry.path)
                if drifted_files:
                    return {
                        "ok": False,
                        "conflict": True,
                        "message": (
                            "One or more files were modified manually after this turn. "
                            "Pass force=true to overwrite current disk contents."
                        ),
                        "drifted_files": drifted_files,
                    }

            tdir = self._turn_dir(safe_session, safe_turn)
            restored_files: list[str] = []
            removed_files: list[str] = []

            for entry in rec.files:
                target = Path(entry.path).expanduser().resolve(strict=False)
                if is_protected_path is not None and is_protected_path(target):
                    return {
                        "ok": False,
                        "protected": True,
                        "error": f"Refusing to restore protected path: {entry.path}",
                    }
                if entry.existed:
                    if not entry.backup_name:
                        return {
                            "ok": False,
                            "error": f"Missing backup blob reference for {entry.path}",
                        }
                    backup_path = tdir / entry.backup_name
                    if not backup_path.is_file() or backup_path.is_symlink():
                        return {
                            "ok": False,
                            "error": f"Missing backup blob for {entry.path}",
                        }
                    backup_bytes = backup_path.read_bytes()
                    atomic_write_bytes(target, backup_bytes, preserve_mode=True)
                    restored_files.append(entry.path)
                else:
                    if target.is_file() or target.is_symlink():
                        target.unlink(missing_ok=True)
                    removed_files.append(entry.path)

            updated = CheckpointRecord(
                turn_id=rec.turn_id,
                session_id=rec.session_id,
                created_at=rec.created_at,
                restored_at=utc_now_iso(),
                files=rec.files,
            )
            self._write_manifest_unlocked(updated)
            return {
                "ok": True,
                "turn_id": updated.turn_id,
                "session_id": updated.session_id,
                "restored_at": updated.restored_at,
                "restored_files": restored_files,
                "removed_files": removed_files,
            }
