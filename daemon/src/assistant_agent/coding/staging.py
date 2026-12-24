"""Conflict-safe ephemeral pending diffs staged under runtime/staging/<run_id>/."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from assistant_agent.coding.policy_store import _ensure_dir_0700
from assistant_agent.utils import (
    atomic_write_bytes,
    atomic_write_json,
)
from assistant_agent.utils import utc_now_iso as _utc_now_iso

if TYPE_CHECKING:
    from assistant_agent.storage.db import Database

StagingOperation = Literal["create", "edit", "write"]


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    atomic_write_bytes(target, data, preserve_mode=True)


@dataclass(frozen=True, slots=True)
class StagedChangeRecord:
    """Metadata for a single ephemeral staged coding diff."""

    change_id: str
    run_id: str
    session_id: str | None
    path: str
    operation: StagingOperation
    existed_before: bool
    backup_path: str | None
    sha256_before: str | None
    sha256_after: str
    unified_diff: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "change_id": self.change_id,
            "run_id": self.run_id,
            "session_id": self.session_id,
            "path": self.path,
            "operation": self.operation,
            "existed_before": self.existed_before,
            "backup_path": self.backup_path,
            "sha256_before": self.sha256_before,
            "sha256_after": self.sha256_after,
            "unified_diff": self.unified_diff,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> StagedChangeRecord:
        op_raw = str(raw.get("operation") or "edit")
        op: StagingOperation = (
            op_raw if op_raw in {"create", "edit", "write"} else "edit"  # type: ignore[assignment]
        )
        return cls(
            change_id=str(raw["change_id"]),
            run_id=str(raw["run_id"]),
            session_id=str(raw["session_id"]) if raw.get("session_id") is not None else None,
            path=str(raw["path"]),
            operation=op,
            existed_before=bool(raw["existed_before"]),
            backup_path=str(raw["backup_path"]) if raw.get("backup_path") else None,
            sha256_before=str(raw["sha256_before"]) if raw.get("sha256_before") else None,
            sha256_after=str(raw["sha256_after"]),
            unified_diff=str(raw.get("unified_diff") or ""),
            created_at=str(raw["created_at"]),
        )


class CodingStagingManager:
    """Manages ephemeral pre-edit backups under runtime/staging/<run_id>/ with conflict checks.

    Full file diffs are stored ONLY on disk inside runtime/staging/<run_id>/ and deleted
    immediately upon accept or revert. SQLite receives only a compact 1-row audit entry.
    """

    def __init__(
        self,
        staging_dir: Path | str,
        *,
        db: Database | None = None,
    ) -> None:
        self.staging_dir = Path(staging_dir).resolve(strict=False)
        self._db = db
        self._lock = threading.RLock()
        _ensure_dir_0700(self.staging_dir)

    def _run_dir(self, run_id: str) -> Path:
        safe_run = "".join(ch for ch in run_id if ch.isalnum() or ch in {"-", "_"}) or "default"
        return self.staging_dir / safe_run

    def _manifest_path(self, run_id: str, change_id: str) -> Path:
        return self._run_dir(run_id) / f"{change_id}.json"

    def _record_audit(
        self,
        rec: StagedChangeRecord,
        decision: Literal["accepted", "reverted"],
    ) -> None:
        if self._db is None:
            return
        self._db.record_audit_event(
            session_id=rec.session_id,
            tool_name=f"coding.diff_{decision}",
            arguments={
                "path": rec.path,
                "operation": rec.operation,
                "decision": decision,
                "change_id": rec.change_id,
            },
            policy_tier="tier_1_local_write",
            decision=decision,
            approval_status="approved" if decision == "accepted" else "denied",
            result_summary=f"{decision}: {rec.path} ({rec.operation})",
            event_scope="coding_diff",
            action_type="local_write",
            target_resource=rec.path,
        )

    def capture_pre_edit(self, path: Path | str) -> tuple[bool, bytes | None, str | None]:
        """Snapshot an existing file's bytes and SHA-256 before an edit/write executes."""
        target = Path(path).resolve(strict=False)
        if target.is_file():
            data = target.read_bytes()
            return True, data, _sha256_bytes(data)
        return False, None, None

    def stage_change(
        self,
        *,
        run_id: str,
        session_id: str | None,
        path: Path | str,
        operation: StagingOperation,
        existed_before: bool,
        pre_edit_bytes: bytes | None,
        sha256_before: str | None,
        sha256_after: str,
        unified_diff: str,
    ) -> StagedChangeRecord:
        """Persist a temporary backup file and metadata under runtime/staging/<run_id>/."""
        resolved_path = str(Path(path).resolve(strict=False))
        change_id = uuid.uuid4().hex[:16]
        rdir = self._run_dir(run_id)
        with self._lock:
            _ensure_dir_0700(rdir)
            backup_path_str: str | None = None
            if existed_before and pre_edit_bytes is not None:
                backup_file = rdir / f"{change_id}.bak"
                _atomic_write_bytes(backup_file, pre_edit_bytes)
                os.chmod(backup_file, 0o600)
                backup_path_str = str(backup_file)
            record = StagedChangeRecord(
                change_id=change_id,
                run_id=rdir.name,
                session_id=session_id,
                path=resolved_path,
                operation=operation,
                existed_before=existed_before,
                backup_path=backup_path_str,
                sha256_before=sha256_before,
                sha256_after=sha256_after,
                unified_diff=unified_diff,
                created_at=_utc_now_iso(),
            )
            atomic_write_json(
                self._manifest_path(rdir.name, change_id),
                record.to_dict(),
                file_mode=0o600,
                indent=2,
                sort_keys=True,
            )
            return record

    def _iter_records_unlocked(self, *, session_id: str | None = None) -> list[StagedChangeRecord]:
        if not self.staging_dir.exists():
            return []
        records: list[StagedChangeRecord] = []
        for run_dir in sorted(self.staging_dir.iterdir()):
            if not run_dir.is_dir():
                continue
            for entry in sorted(run_dir.glob("*.json")):
                try:
                    raw = json.loads(entry.read_text(encoding="utf-8"))
                    if not isinstance(raw, dict):
                        continue
                    rec = StagedChangeRecord.from_dict(raw)
                except (OSError, ValueError, KeyError):
                    continue
                if session_id is not None and rec.session_id != session_id:
                    continue
                records.append(rec)
        records.sort(key=lambda r: (r.created_at, r.change_id))
        return records

    def list_changes(self, *, session_id: str | None = None) -> list[StagedChangeRecord]:
        """List all pending staged changes, optionally filtered by session_id."""
        with self._lock:
            return self._iter_records_unlocked(session_id=session_id)

    def get_change(self, change_id: str) -> StagedChangeRecord | None:
        """Find a single pending staged change by change_id."""
        with self._lock:
            for rec in self._iter_records_unlocked():
                if rec.change_id == change_id:
                    return rec
        return None

    def _cleanup_entry_unlocked(self, rec: StagedChangeRecord) -> None:
        if rec.backup_path:
            Path(rec.backup_path).unlink(missing_ok=True)
        manifest = self._manifest_path(rec.run_id, rec.change_id)
        manifest.unlink(missing_ok=True)
        rdir = self._run_dir(rec.run_id)
        if rdir.is_dir() and not any(rdir.iterdir()):
            shutil.rmtree(rdir, ignore_errors=True)

    def discard_session(self, session_id: str) -> int:
        """Delete all ephemeral staged backups and manifests belonging to session_id."""
        with self._lock:
            targets = self._iter_records_unlocked(session_id=session_id)
            for rec in targets:
                self._cleanup_entry_unlocked(rec)
            return len(targets)

    def accept(self, change_id: str) -> dict[str, Any]:
        """Accept a staged change: delete its backup and record compact SQLite audit metadata."""
        with self._lock:
            target = next(
                (r for r in self._iter_records_unlocked() if r.change_id == change_id),
                None,
            )
            if target is None:
                return {"ok": False, "error": f"Staged change not found: {change_id}"}
            self._cleanup_entry_unlocked(target)
        self._record_audit(target, "accepted")
        return {
            "ok": True,
            "change_id": target.change_id,
            "path": target.path,
            "operation": target.operation,
            "decision": "accepted",
        }

    def accept_all(self, *, session_id: str | None = None) -> dict[str, Any]:
        """Accept all pending staged changes (optionally scoped to session_id)."""
        with self._lock:
            targets = self._iter_records_unlocked(session_id=session_id)
            for rec in targets:
                self._cleanup_entry_unlocked(rec)
        for rec in targets:
            self._record_audit(rec, "accepted")
        return {
            "ok": True,
            "accepted": len(targets),
            "change_ids": [r.change_id for r in targets],
        }

    def _revert_one_unlocked(self, rec: StagedChangeRecord, *, force: bool) -> dict[str, Any]:
        target_path = Path(rec.path)
        if not force:
            if not target_path.is_file():
                return {
                    "ok": False,
                    "conflict": True,
                    "change_id": rec.change_id,
                    "path": rec.path,
                    "reason": "File was modified externally since agent edit",
                }
            current_sha = _sha256_file(target_path)
            if current_sha != rec.sha256_after:
                return {
                    "ok": False,
                    "conflict": True,
                    "change_id": rec.change_id,
                    "path": rec.path,
                    "reason": "File was modified externally since agent edit",
                }

        if rec.existed_before:
            if not rec.backup_path or not Path(rec.backup_path).is_file():
                return {
                    "ok": False,
                    "conflict": False,
                    "change_id": rec.change_id,
                    "path": rec.path,
                    "reason": f"Backup file missing for {rec.path}",
                }
            backup_bytes = Path(rec.backup_path).read_bytes()
            _atomic_write_bytes(target_path, backup_bytes)
        else:
            target_path.unlink(missing_ok=True)

        self._cleanup_entry_unlocked(rec)
        return {
            "ok": True,
            "conflict": False,
            "change_id": rec.change_id,
            "path": rec.path,
            "operation": rec.operation,
            "decision": "reverted",
        }

    def revert(self, change_id: str, *, force: bool = False) -> dict[str, Any]:
        """Revert a staged change after verifying file SHA-256 unless force=True."""
        with self._lock:
            target = next(
                (r for r in self._iter_records_unlocked() if r.change_id == change_id),
                None,
            )
            if target is None:
                return {"ok": False, "conflict": False, "error": f"Change not found: {change_id}"}
            result = self._revert_one_unlocked(target, force=force)
        if result.get("ok"):
            self._record_audit(target, "reverted")
        return result

    def revert_all(
        self,
        *,
        session_id: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Revert pending staged changes newest-first, surfacing any external-edit conflicts."""
        reverted_records: list[StagedChangeRecord] = []
        conflicts: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        with self._lock:
            targets = list(reversed(self._iter_records_unlocked(session_id=session_id)))
            for rec in targets:
                res = self._revert_one_unlocked(rec, force=force)
                if res.get("ok"):
                    reverted_records.append(rec)
                elif res.get("conflict"):
                    conflicts.append(res)
                else:
                    errors.append(res)
        for rec in reverted_records:
            self._record_audit(rec, "reverted")
        return {
            "ok": len(conflicts) == 0 and len(errors) == 0,
            "reverted": len(reverted_records),
            "reverted_ids": [r.change_id for r in reverted_records],
            "conflicts": conflicts,
            "errors": errors,
        }
