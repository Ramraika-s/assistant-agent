"""Copy-on-Write workspace staging and rollback manager for mcp_files_rag."""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .sensitivity import (
    AccessLevel,
    can_modify,
    classify_path,
    default_home_dir,
    default_repo_root,
    resolve_path,
)

MAX_DIFF_CHARS = 8000
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_directory(directory: Path) -> str:
    """Compute deterministic structural + content hash for a directory tree."""
    digest = hashlib.sha256()
    entries: list[Path] = []
    for root, dirs, files in os.walk(directory, followlinks=False):
        dirs.sort()
        files.sort()
        root_path = Path(root)
        for d in dirs:
            entries.append(root_path / d)
        for f in files:
            entries.append(root_path / f)

    for entry in entries:
        rel = entry.relative_to(directory).as_posix()
        if entry.is_symlink():
            digest.update(f"L:{rel}->{os.readlink(entry)}\n".encode())
        elif entry.is_dir():
            digest.update(f"D:{rel}\n".encode())
        else:
            digest.update(f"F:{rel}:{_sha256_file(entry)}\n".encode())
    return digest.hexdigest()


def _truncate_text(text: str, limit: int = MAX_DIFF_CHARS) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    marker = "\n... [truncated]"
    return text[: max(0, limit - len(marker))].rstrip() + marker, True


class WorkspaceManager:
    """Manages Copy-on-Write staged edits, directory moves, apply, and rollback."""

    def __init__(
        self,
        *,
        workspace_root: Path | None = None,
        home_dir: Path | None = None,
        repo_root: Path | None = None,
    ) -> None:
        self.repo_root = (repo_root or default_repo_root()).resolve(strict=False)
        self.home_dir = (home_dir or default_home_dir()).resolve(strict=False)
        self.workspace_root = (
            workspace_root or (self.repo_root / "runtime" / "workspace")
        ).resolve(strict=False)

    def _validate_job_id(self, job_id: str) -> Path:
        if not isinstance(job_id, str) or not _JOB_ID_RE.fullmatch(job_id):
            raise ValueError(f"Invalid workspace job_id: {job_id!r}")
        job_dir = (self.workspace_root / job_id).resolve(strict=False)
        if job_dir.parent != self.workspace_root or not job_dir.is_dir():
            raise FileNotFoundError(f"Workspace job not found: {job_id!r}")
        return job_dir

    def _read_manifest(self, job_dir: Path) -> dict[str, Any]:
        manifest_path = job_dir / "manifest.json"
        if not manifest_path.is_file():
            raise FileNotFoundError(f"Missing manifest.json in {job_dir}")
        return json.loads(manifest_path.read_text(encoding="utf-8"))

    def _write_manifest(self, job_dir: Path, manifest: dict[str, Any]) -> None:
        manifest_path = job_dir / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    def _require_modifiable(self, path: str | Path) -> Path:
        classification = classify_path(path, home_dir=self.home_dir, repo_root=self.repo_root)
        if not can_modify(
            classification.resolved_path, home_dir=self.home_dir, repo_root=self.repo_root
        ):
            raise PermissionError(
                f"Modification refused for {classification.resolved_path}: {classification.reason}"
            )
        return classification.resolved_path

    def stage_file_edit(self, target_path: str | Path, new_content: str) -> dict[str, Any]:
        """Stage a file write/edit inside runtime/workspace/<job_id>/ without touching target."""
        if not isinstance(new_content, str):
            raise ValueError("new_content must be a string.")
        resolved = self._require_modifiable(target_path)
        if resolved.is_dir():
            raise IsADirectoryError(f"Target path is a directory, not a file: {resolved}")

        job_id = uuid.uuid4().hex[:16]
        job_dir = self.workspace_root / job_id
        original_dir = job_dir / "original"
        staged_dir = job_dir / "staged"
        original_dir.mkdir(parents=True, exist_ok=True)
        staged_dir.mkdir(parents=True, exist_ok=True)

        existed_before = resolved.exists()
        if existed_before:
            old_bytes = resolved.read_bytes()
            old_text = old_bytes.decode("utf-8", errors="replace")
            sha_before = _sha256_bytes(old_bytes)
            shutil.copy2(resolved, original_dir / "file")
        else:
            old_text = ""
            sha_before = None

        staged_file = staged_dir / "file"
        staged_file.write_text(new_content, encoding="utf-8")
        sha_after = _sha256_file(staged_file)

        diff_lines = list(
            difflib.unified_diff(
                old_text.splitlines(keepends=True),
                new_content.splitlines(keepends=True),
                fromfile=f"a/{resolved.name}" if existed_before else "/dev/null",
                tofile=f"b/{resolved.name}",
            )
        )
        diff_text, diff_truncated = _truncate_text("".join(diff_lines))
        plan_summary = (
            f"{'Update' if existed_before else 'Create'} {resolved} ({len(new_content)} chars)"
        )

        manifest = {
            "job_id": job_id,
            "operation": "file_edit",
            "target_path": str(resolved),
            "status": "staged",
            "created_at": datetime.now(UTC).isoformat(),
            "existed_before": existed_before,
            "sha256_before": sha_before,
            "sha256_after": sha_after,
            "plan_summary": plan_summary,
        }
        self._write_manifest(job_dir, manifest)

        return {
            "ok": True,
            "dry_run": True,
            "job_id": job_id,
            "status": "staged",
            "target_path": str(resolved),
            "existed_before": existed_before,
            "diff": diff_text,
            "diff_truncated": diff_truncated,
            "plan_summary": plan_summary,
        }

    def stage_directory_organize(
        self,
        target_dir: str | Path,
        moves: list[dict[str, str]],
    ) -> dict[str, Any]:
        """Stage relative file/dir moves inside runtime/workspace/<job_id>/."""
        resolved_dir = self._require_modifiable(target_dir)
        if not resolved_dir.is_dir():
            raise NotADirectoryError(f"Target directory does not exist: {resolved_dir}")
        if not moves:
            raise ValueError("moves must be a non-empty list of {'src', 'dst'} mappings.")

        validated_moves: list[dict[str, str]] = []
        for item in moves:
            if not isinstance(item, dict) or "src" not in item or "dst" not in item:
                raise ValueError("Each move must be a dict with 'src' and 'dst' keys.")
            src_rel = str(item["src"]).strip()
            dst_rel = str(item["dst"]).strip()
            if not src_rel or not dst_rel:
                raise ValueError("Move 'src' and 'dst' must be non-empty relative paths.")
            if Path(src_rel).is_absolute() or Path(dst_rel).is_absolute():
                raise ValueError("Move 'src' and 'dst' must be relative to directory.")
            if src_rel == dst_rel:
                raise ValueError(f"Move source and destination are identical: {src_rel!r}")

            src_resolved = resolve_path(resolved_dir / src_rel, home_dir=self.home_dir)
            dst_resolved = resolve_path(resolved_dir / dst_rel, home_dir=self.home_dir)
            if not src_resolved.is_relative_to(resolved_dir) or src_resolved == resolved_dir:
                raise ValueError(f"Move source escapes target directory: {src_rel!r}")
            if not dst_resolved.is_relative_to(resolved_dir) or dst_resolved == resolved_dir:
                raise ValueError(f"Move destination escapes target directory: {dst_rel!r}")

            src_cls = classify_path(src_resolved, home_dir=self.home_dir, repo_root=self.repo_root)
            dst_cls = classify_path(dst_resolved, home_dir=self.home_dir, repo_root=self.repo_root)
            if src_cls.access_level is not AccessLevel.TIER_0_COMMON:
                raise PermissionError(f"Refusing to move sensitive/non-Tier-0 path: {src_rel}")
            if dst_cls.access_level is not AccessLevel.TIER_0_COMMON:
                raise PermissionError(
                    f"Refusing to move to sensitive/non-Tier-0 destination: {dst_rel}"
                )

            validated_moves.append(
                {
                    "src": src_resolved.relative_to(resolved_dir).as_posix(),
                    "dst": dst_resolved.relative_to(resolved_dir).as_posix(),
                }
            )

        job_id = uuid.uuid4().hex[:16]
        job_dir = self.workspace_root / job_id
        original_tree = job_dir / "original" / "tree"
        staged_tree = job_dir / "staged" / "tree"
        job_dir.mkdir(parents=True, exist_ok=True)

        try:
            shutil.copytree(resolved_dir, original_tree, symlinks=True)
            shutil.copytree(resolved_dir, staged_tree, symlinks=True)

            for move in validated_moves:
                staged_src = staged_tree / move["src"]
                staged_dst = staged_tree / move["dst"]
                if not staged_src.exists():
                    raise FileNotFoundError(f"Move source does not exist: {move['src']}")
                if staged_dst.exists():
                    raise FileExistsError(
                        f"Move destination already exists (collision): {move['dst']}"
                    )
                staged_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(staged_src), str(staged_dst))
        except Exception:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise

        sha_before = _sha256_directory(resolved_dir)
        plan_summary = f"Organize {resolved_dir} with {len(validated_moves)} move(s)"
        manifest = {
            "job_id": job_id,
            "operation": "directory_organize",
            "target_path": str(resolved_dir),
            "status": "staged",
            "created_at": datetime.now(UTC).isoformat(),
            "existed_before": True,
            "sha256_before": sha_before,
            "moves": validated_moves,
            "plan_summary": plan_summary,
        }
        self._write_manifest(job_dir, manifest)

        return {
            "ok": True,
            "dry_run": True,
            "job_id": job_id,
            "status": "staged",
            "target_path": str(resolved_dir),
            "moves": validated_moves,
            "plan_summary": plan_summary,
        }

    def apply_job(self, job_id: str) -> dict[str, Any]:
        """Apply a staged workspace job after verifying target has not drifted."""
        job_dir = self._validate_job_id(job_id)
        manifest = self._read_manifest(job_dir)
        if manifest.get("status") != "staged":
            status = manifest.get("status")
            raise RuntimeError(
                f"Workspace job {job_id!r} cannot be applied from status {status!r}."
            )

        target = self._require_modifiable(manifest["target_path"])
        operation = manifest["operation"]
        existed_before = bool(manifest["existed_before"])
        sha_before = manifest.get("sha256_before")

        if operation == "file_edit":
            if existed_before:
                if not target.is_file():
                    raise RuntimeError(
                        f"Drift detected: {target} existed at staging time but is now missing."
                    )
                current_sha = _sha256_file(target)
                if current_sha != sha_before:
                    raise RuntimeError(
                        f"Drift detected: {target} was modified externally after staging."
                    )
            elif target.exists():
                raise RuntimeError(
                    f"Drift detected: {target} did not exist at staging time but now exists."
                )

            staged_file = job_dir / "staged" / "file"
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_target = target.with_name(f".{target.name}.{job_id}.tmp")
            shutil.copy2(staged_file, tmp_target)
            os.replace(tmp_target, target)

        elif operation == "directory_organize":
            if not target.is_dir():
                raise RuntimeError(f"Drift detected: target directory {target} no longer exists.")
            current_sha = _sha256_directory(target)
            if current_sha != sha_before:
                raise RuntimeError(
                    f"Drift detected: directory {target} was modified externally after staging."
                )
            for move in manifest["moves"]:
                live_src = target / move["src"]
                live_dst = target / move["dst"]
                if not live_src.exists():
                    raise RuntimeError(f"Move source missing at apply time: {move['src']}")
                if live_dst.exists():
                    raise RuntimeError(f"Move destination collision at apply time: {move['dst']}")
                live_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(live_src), str(live_dst))
        else:
            raise ValueError(f"Unsupported workspace operation: {operation!r}")

        manifest["status"] = "applied"
        manifest["applied_at"] = datetime.now(UTC).isoformat()
        self._write_manifest(job_dir, manifest)

        return {
            "ok": True,
            "dry_run": False,
            "job_id": job_id,
            "operation": operation,
            "status": "applied",
            "target_path": str(target),
            "plan_summary": manifest["plan_summary"],
        }

    def discard_or_restore(self, job_id: str, *, dry_run: bool = False) -> dict[str, Any]:
        """Discard an unapplied staged job or restore original/ back to target_path."""
        job_dir = self._validate_job_id(job_id)
        manifest = self._read_manifest(job_dir)
        status = manifest.get("status")
        operation = manifest.get("operation")
        target = self._require_modifiable(manifest["target_path"])

        if status == "staged":
            if dry_run:
                return {
                    "ok": True,
                    "dry_run": True,
                    "job_id": job_id,
                    "action": "discard",
                    "status": "staged",
                    "target_path": str(target),
                    "summary": f"Will discard unapplied staged workspace for {target}.",
                }
            shutil.rmtree(job_dir / "staged", ignore_errors=True)
            manifest["status"] = "discarded"
            manifest["discarded_at"] = datetime.now(UTC).isoformat()
            self._write_manifest(job_dir, manifest)
            return {
                "ok": True,
                "dry_run": False,
                "job_id": job_id,
                "action": "discard",
                "status": "discarded",
                "target_path": str(target),
            }

        if status == "applied":
            existed_before = bool(manifest["existed_before"])
            if dry_run:
                action_desc = (
                    f"Restore original snapshot to {target}"
                    if existed_before
                    else f"Remove newly created file {target}"
                )
                return {
                    "ok": True,
                    "dry_run": True,
                    "job_id": job_id,
                    "action": "restore",
                    "status": "applied",
                    "target_path": str(target),
                    "summary": action_desc,
                }

            if operation == "file_edit":
                if existed_before:
                    original_file = job_dir / "original" / "file"
                    if not original_file.is_file():
                        raise FileNotFoundError(f"Original backup missing for job {job_id!r}")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    tmp_target = target.with_name(f".{target.name}.{job_id}.restore.tmp")
                    shutil.copy2(original_file, tmp_target)
                    os.replace(tmp_target, target)
                    restored_sha = _sha256_file(target)
                    if restored_sha != manifest.get("sha256_before"):
                        raise RuntimeError("Restored file checksum mismatch.")
                else:
                    if target.exists():
                        target.unlink()
            elif operation == "directory_organize":
                original_tree = job_dir / "original" / "tree"
                if not original_tree.is_dir():
                    raise FileNotFoundError(f"Original tree backup missing for job {job_id!r}")
                if target.exists():
                    shutil.rmtree(target)
                shutil.copytree(original_tree, target, symlinks=True)
                restored_sha = _sha256_directory(target)
                if restored_sha != manifest.get("sha256_before"):
                    raise RuntimeError("Restored directory checksum mismatch.")
            else:
                raise ValueError(f"Unsupported workspace operation: {operation!r}")

            manifest["status"] = "restored"
            manifest["restored_at"] = datetime.now(UTC).isoformat()
            self._write_manifest(job_dir, manifest)
            return {
                "ok": True,
                "dry_run": False,
                "job_id": job_id,
                "action": "restore",
                "status": "restored",
                "target_path": str(target),
            }

        raise RuntimeError(
            f"Workspace job {job_id!r} cannot be discarded or restored from status {status!r}."
        )
