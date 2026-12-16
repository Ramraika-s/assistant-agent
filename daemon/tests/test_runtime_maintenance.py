"""Hermetic tests for scripts/maintain_runtime.py against tmp_path."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sqlite3
import stat
import time
from pathlib import Path
from typing import Any

import pytest

_SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "maintain_runtime.py"


def _load_maintain_runtime() -> Any:
    spec = importlib.util.spec_from_file_location("maintain_runtime", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_cli(
    capsys: pytest.CaptureFixture[str],
    args: list[str],
) -> tuple[int, dict[str, Any], str]:
    mod = _load_maintain_runtime()
    rc = mod.main(args)
    captured = capsys.readouterr()
    data = json.loads(captured.out) if captured.out.strip() else {}
    return rc, data, captured.err


def _create_wal_db(db_path: Path, table: str, rows: list[tuple[int, str]]) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, val TEXT NOT NULL);")
    conn.executemany(f"INSERT INTO {table} (id, val) VALUES (?, ?);", rows)
    conn.commit()
    return conn


def test_online_wal_backup_verify_and_permissions(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir(parents=True)

    live_agent = _create_wal_db(
        runtime_dir / "assistant_agent.db",
        "items",
        [(1, "committed-a"), (2, "committed-b")],
    )
    live_rag = _create_wal_db(
        runtime_dir / "files_rag.db",
        "chunks",
        [(10, "doc-chunk-1")],
    )
    # Leave an uncommitted WAL write transaction open while backing up.
    live_agent.execute("BEGIN IMMEDIATE;")
    live_agent.execute("INSERT INTO items (id, val) VALUES (3, 'uncommitted-c');")

    try:
        rc, out, err = _run_cli(capsys, ["--runtime-dir", str(runtime_dir), "backup"])
        assert rc == 0, f"backup failed: {err}"
        assert out["ok"] is True

        backup_dir = Path(out["backup_dir"])
        assert backup_dir.is_dir()
        assert stat.S_IMODE(backup_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE((backup_dir / "manifest.json").stat().st_mode) == 0o600
        assert stat.S_IMODE((backup_dir / "assistant_agent.db").stat().st_mode) == 0o600
        assert stat.S_IMODE((backup_dir / "files_rag.db").stat().st_mode) == 0o600

        # Standalone backed-up DB contains only committed rows and passes integrity_check.
        b_conn = sqlite3.connect(str(backup_dir / "assistant_agent.db"))
        try:
            assert b_conn.execute("SELECT id, val FROM items ORDER BY id;").fetchall() == [
                (1, "committed-a"),
                (2, "committed-b"),
            ]
            assert b_conn.execute("PRAGMA integrity_check;").fetchall() == [("ok",)]
        finally:
            b_conn.close()

        v_rc, v_out, v_err = _run_cli(capsys, ["--runtime-dir", str(runtime_dir), "verify"])
        assert v_rc == 0, f"verify failed: {v_err}"
        assert v_out["ok"] is True
        assert {d["filename"] for d in v_out["verified_databases"]} == {
            "assistant_agent.db",
            "files_rag.db",
        }
    finally:
        live_agent.rollback()
        live_agent.close()
        live_rag.close()


def test_verify_detects_tampering_and_corruption(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir(parents=True)
    conn = _create_wal_db(runtime_dir / "assistant_agent.db", "items", [(1, "ok")])
    conn.close()

    rc, out, _ = _run_cli(capsys, ["--runtime-dir", str(runtime_dir), "backup"])
    assert rc == 0
    backup_dir = Path(out["backup_dir"])
    db_copy = backup_dir / "assistant_agent.db"

    # 1) Tamper bytes -> SHA-256 mismatch fails verify.
    raw = bytearray(db_copy.read_bytes())
    raw[-1] ^= 0xFF
    db_copy.write_bytes(bytes(raw))

    bad_rc, _, bad_err = _run_cli(
        capsys,
        ["verify", "--runtime-dir", str(runtime_dir), "--backup-dir", str(backup_dir)],
    )
    assert bad_rc != 0
    assert "checksum mismatch" in bad_err.lower()

    # 2) Even if manifest SHA-256 is updated to match garbage bytes, integrity_check fails.
    db_copy.write_bytes(b"not a valid sqlite database" * 20)
    manifest_path = backup_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["databases"][0]["size_bytes"] = db_copy.stat().st_size
    manifest["databases"][0]["sha256"] = hashlib.sha256(db_copy.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    corrupt_rc, _, corrupt_err = _run_cli(
        capsys,
        ["verify", "--runtime-dir", str(runtime_dir), "--backup-dir", str(backup_dir)],
    )
    assert corrupt_rc != 0
    assert corrupt_err.strip()


def test_backup_rotation_keeps_newest_n(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir(parents=True)
    conn = _create_wal_db(runtime_dir / "assistant_agent.db", "items", [(1, "row")])
    conn.close()

    created_names: list[str] = []
    for _ in range(4):
        rc, out, err = _run_cli(
            capsys,
            ["--runtime-dir", str(runtime_dir), "backup", "--keep", "2"],
        )
        assert rc == 0, err
        created_names.append(Path(out["backup_dir"]).name)

    remaining = sorted(p.name for p in (runtime_dir / "backups").iterdir() if p.is_dir())
    assert remaining == sorted(created_names[-2:])


def test_cleanup_dry_run_and_apply_preserves_protected_and_active_jobs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runtime_dir = tmp_path / "runtime"
    (runtime_dir / "screenshots").mkdir(parents=True)
    (runtime_dir / "browser-artifacts" / "old-dir").mkdir(parents=True)
    (runtime_dir / "workspace").mkdir(parents=True)
    (runtime_dir / "searxng").mkdir(parents=True)
    (runtime_dir / "browser-profile").mkdir(parents=True)
    (runtime_dir / "playwright-browsers").mkdir(parents=True)

    now = time.time()
    old_mtime = now - (10 * 86400)
    new_mtime = now - (1 * 86400)

    def _touch(path: Path, content: str, mtime: float) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        os.utime(path, (mtime, mtime))
        return path

    # Ephemeral screenshots & browser-artifacts (old vs recent)
    old_shot = _touch(runtime_dir / "screenshots" / "old.png", "png", old_mtime)
    new_shot = _touch(runtime_dir / "screenshots" / "new.png", "png", new_mtime)
    old_art = _touch(runtime_dir / "browser-artifacts" / "old-snap.yml", "yml", old_mtime)
    old_art_nested = _touch(
        runtime_dir / "browser-artifacts" / "old-dir" / "trace.zip", "zip", old_mtime
    )
    os.utime(runtime_dir / "browser-artifacts" / "old-dir", (old_mtime, old_mtime))
    new_art = _touch(runtime_dir / "browser-artifacts" / "new-snap.yml", "yml", new_mtime)

    # Workspace jobs
    def _make_job(name: str, status: str | None, mtime: float) -> Path:
        job_dir = runtime_dir / "workspace" / name
        job_dir.mkdir(parents=True)
        _touch(job_dir / "original" / "file", "orig", mtime)
        if status is not None:
            _touch(
                job_dir / "manifest.json",
                json.dumps({"job_id": name, "status": status}),
                mtime,
            )
        return job_dir

    old_discarded = _make_job("job_old_discarded", "discarded", old_mtime)
    old_restored = _make_job("job_old_restored", "restored", old_mtime)
    old_staged = _make_job("job_old_staged", "staged", old_mtime)
    old_applied = _make_job("job_old_applied", "applied", old_mtime)
    old_no_manifest = _make_job("job_no_manifest", None, old_mtime)
    new_discarded = _make_job("job_new_discarded", "discarded", new_mtime)

    # Protected files (even with old mtimes)
    token_file = _touch(runtime_dir / "daemon.token", "secret", old_mtime)
    searx_file = _touch(
        runtime_dir / "searxng" / "settings.yml", "use_default_settings: true", old_mtime
    )
    profile_file = _touch(runtime_dir / "browser-profile" / "Preferences", "{}", old_mtime)
    browsers_file = _touch(runtime_dir / "playwright-browsers" / "marker", "1", old_mtime)

    # 1) Default dry-run deletes nothing
    dry_rc, dry_out, dry_err = _run_cli(
        capsys,
        ["--runtime-dir", str(runtime_dir), "cleanup", "--days", "7"],
    )
    assert dry_rc == 0, dry_err
    assert dry_out["dry_run"] is True
    assert dry_out["count"] == 5
    for p in (
        old_shot,
        old_art,
        old_art_nested,
        old_discarded,
        old_restored,
        new_shot,
        new_art,
        old_staged,
        old_applied,
        old_no_manifest,
        new_discarded,
        token_file,
        searx_file,
        profile_file,
        browsers_file,
    ):
        assert p.exists()

    # 2) --apply deletes only old screenshots, old artifacts, and old discarded/restored jobs
    apply_rc, apply_out, apply_err = _run_cli(
        capsys,
        ["--runtime-dir", str(runtime_dir), "cleanup", "--days", "7", "--apply"],
    )
    assert apply_rc == 0, apply_err
    assert apply_out["dry_run"] is False
    assert apply_out["count"] == 5
    assert apply_out["reclaimed_bytes"] > 0

    assert not old_shot.exists()
    assert not old_art.exists()
    assert not old_art_nested.exists()
    assert not (runtime_dir / "browser-artifacts" / "old-dir").exists()
    assert not old_discarded.exists()
    assert not old_restored.exists()

    for preserved in (
        new_shot,
        new_art,
        old_staged,
        old_applied,
        old_no_manifest,
        new_discarded,
        token_file,
        searx_file,
        profile_file,
        browsers_file,
    ):
        assert preserved.exists(), f"Protected/active path was unexpectedly deleted: {preserved}"


def test_status_handles_empty_and_populated_runtime_dir(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty_runtime = tmp_path / "empty_runtime"
    empty_runtime.mkdir()

    rc, out, err = _run_cli(capsys, ["--runtime-dir", str(empty_runtime), "status"])
    assert rc == 0, err
    assert out["ok"] is True
    assert out["backups"]["count"] == 0
    assert out["daemon_token"]["exists"] is False
    assert out["databases"]["assistant_agent.db"]["exists"] is False

    token_path = empty_runtime / "daemon.token"
    token_path.write_text("tok\n", encoding="utf-8")
    os.chmod(token_path, 0o600)
    conn = _create_wal_db(empty_runtime / "assistant_agent.db", "items", [(1, "x")])
    conn.close()

    b_rc, _, b_err = _run_cli(capsys, ["--runtime-dir", str(empty_runtime), "backup"])
    assert b_rc == 0, b_err

    s_rc, s_out, s_err = _run_cli(capsys, ["--runtime-dir", str(empty_runtime), "status"])
    assert s_rc == 0, s_err
    assert s_out["daemon_token"] == {"exists": True, "mode": "0600"}
    assert s_out["databases"]["assistant_agent.db"]["exists"] is True
    assert s_out["backups"]["count"] == 1
    assert s_out["backups"]["latest_backup"].startswith("backup_")
    assert "uploads" in s_out["directories"]


def test_list_and_delete_backups_valid_and_traversal_rejected(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir(parents=True)
    token_path = runtime_dir / "daemon.token"
    token_path.write_text("keep-me-secret\n", encoding="utf-8")
    conn = _create_wal_db(runtime_dir / "assistant_agent.db", "items", [(1, "ok")])
    conn.close()

    b_rc, b_out, b_err = _run_cli(capsys, ["--runtime-dir", str(runtime_dir), "backup"])
    assert b_rc == 0, b_err
    backup_name = Path(b_out["backup_dir"]).name

    l_rc, l_out, l_err = _run_cli(capsys, ["--runtime-dir", str(runtime_dir), "list-backups"])
    assert l_rc == 0, l_err
    assert l_out["count"] == 1
    entry = l_out["backups"][0]
    assert entry["name"] == backup_name
    assert entry["manifest_valid"] is True
    assert entry["total_size_bytes"] > 0
    assert entry["databases"][0]["filename"] == "assistant_agent.db"

    mod = _load_maintain_runtime()
    for bad_name in ("../daemon.token", "backup_bad", f"{backup_name}_extra", "backups"):
        with pytest.raises(ValueError):
            mod.delete_backup(runtime_dir, bad_name)
        bad_rc, _, bad_err = _run_cli(
            capsys, ["--runtime-dir", str(runtime_dir), "delete-backup", bad_name]
        )
        assert bad_rc != 0
        assert bad_err.strip()
    assert token_path.exists()

    d_rc, d_out, d_err = _run_cli(
        capsys, ["--runtime-dir", str(runtime_dir), "delete-backup", backup_name]
    )
    assert d_rc == 0, d_err
    assert d_out["deleted"] is True
    assert d_out["name"] == backup_name
    assert d_out["reclaimed_bytes"] > 0
    assert d_out["remaining_backups"] == []
    assert not (runtime_dir / "backups" / backup_name).exists()


def test_cleanup_uploads_preserves_referenced_and_prunes_unreferenced(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from assistant_agent.storage import Database

    runtime_dir = tmp_path / "runtime"
    uploads_dir = runtime_dir / "uploads"
    uploads_dir.mkdir(parents=True)

    with Database(runtime_dir / "assistant_agent.db") as db:
        sess = db.create_session("Upload Test")
        db.add_message(
            sess.id,
            "user",
            "Check this image",
            attachments=["runtime/uploads/referenced.png"],
        )

    now = time.time()
    old_mtime = now - (10 * 86400)
    new_mtime = now - (1 * 86400)

    def _make_upload(name: str, mtime: float) -> Path:
        p = uploads_dir / name
        p.write_bytes(b"png-bytes-" + name.encode("utf-8"))
        os.utime(p, (mtime, mtime))
        return p

    referenced = _make_upload("referenced.png", old_mtime)
    orphan = _make_upload("orphan.png", old_mtime)
    recent = _make_upload("recent.png", new_mtime)

    dry_rc, dry_out, dry_err = _run_cli(
        capsys, ["--runtime-dir", str(runtime_dir), "cleanup", "--days", "7"]
    )
    assert dry_rc == 0, dry_err
    assert dry_out["dry_run"] is True
    assert dry_out["skipped_referenced_uploads"] == 1
    assert dry_out["count"] == 1
    assert dry_out["items"][0]["relative_path"] == "uploads/orphan.png"
    assert dry_out["items"][0]["category"] == "upload"
    assert dry_out["items"][0]["kind"] == "file"
    assert dry_out["items"][0]["age_days"] >= 9.9
    assert dry_out["summary_by_category"]["upload"]["count"] == 1
    assert "daemon.token" in dry_out["protected_paths"]
    assert referenced.exists() and orphan.exists() and recent.exists()

    apply_rc, apply_out, apply_err = _run_cli(
        capsys, ["--runtime-dir", str(runtime_dir), "cleanup", "--days", "7", "--apply"]
    )
    assert apply_rc == 0, apply_err
    assert apply_out["dry_run"] is False
    assert apply_out["skipped_referenced_uploads"] == 1
    assert apply_out["count"] == 1
    assert not orphan.exists()
    assert referenced.exists()
    assert recent.exists()


def test_cleanup_preserves_referenced_workspace_assets_and_prunes_orphans(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from assistant_agent.storage import Database

    runtime_dir = tmp_path / "runtime"
    att_dir = runtime_dir / "workspace" / "attachments" / "sess-1"
    repo_root = runtime_dir / "workspace" / "repos"
    att_dir.mkdir(parents=True)
    repo_root.mkdir(parents=True)

    now = time.time()
    old_mtime = now - (10 * 86400)

    kept_att = att_dir / "kept.md"
    orphan_att = att_dir / "orphan.md"
    kept_att.write_text("keep", encoding="utf-8")
    orphan_att.write_text("orphan", encoding="utf-8")
    os.utime(kept_att, (old_mtime, old_mtime))
    os.utime(orphan_att, (old_mtime, old_mtime))

    kept_repo = repo_root / "octocat__kept"
    orphan_repo = repo_root / "octocat__orphan"
    for rdir in (kept_repo, orphan_repo):
        rdir.mkdir(parents=True)
        f = rdir / "README.md"
        f.write_text("repo", encoding="utf-8")
        os.utime(f, (old_mtime, old_mtime))
        os.utime(rdir, (old_mtime, old_mtime))

    with Database(runtime_dir / "assistant_agent.db") as db:
        sess = db.create_session("WS Cleanup", session_id="sess-1")
        db.create_session_attachment(
            session_id=sess.id,
            filename="kept.md",
            rel_path="sess-1/kept.md",
            abs_path=str(kept_att.resolve()),
            file_type="md",
            is_image=False,
            size_bytes=4,
        )
        db.upsert_workspace_repo(
            owner="octocat",
            repo="kept",
            slug="octocat__kept",
            repo_url="https://github.com/octocat/kept.git",
            local_path=str(kept_repo.resolve()),
        )

    dry_rc, dry_out, dry_err = _run_cli(
        capsys, ["--runtime-dir", str(runtime_dir), "cleanup", "--days", "7"]
    )
    assert dry_rc == 0, dry_err
    assert dry_out["skipped_referenced_workspace_assets"] == 2
    assert dry_out["count"] == 2
    assert {item["category"] for item in dry_out["items"]} == {
        "workspace_orphan_attachment",
        "workspace_orphan_repo",
    }

    apply_rc, apply_out, apply_err = _run_cli(
        capsys, ["--runtime-dir", str(runtime_dir), "cleanup", "--days", "7", "--apply"]
    )
    assert apply_rc == 0, apply_err
    assert apply_out["skipped_referenced_workspace_assets"] == 2
    assert apply_out["count"] == 2
    assert kept_att.exists()
    assert kept_repo.exists()
    assert not orphan_att.exists()
    assert not orphan_repo.exists()
