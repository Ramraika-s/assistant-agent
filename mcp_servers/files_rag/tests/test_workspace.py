"""Hermetic unit tests for Copy-on-Write workspace staging and rollback."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from mcp_files_rag.workspace import WorkspaceManager


def _make_env(tmp_path: Path) -> tuple[Path, Path, WorkspaceManager]:
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    docs = home / "Documents"
    docs.mkdir(parents=True)
    ws_root = repo / "runtime" / "workspace"
    mgr = WorkspaceManager(workspace_root=ws_root, home_dir=home, repo_root=repo)
    return home, docs, mgr


def test_stage_file_edit_and_discard_leaves_original_untouched(tmp_path: Path) -> None:
    _, docs, mgr = _make_env(tmp_path)
    target = docs / "plan.md"
    target.write_text("line 1\nline 2\n", encoding="utf-8")

    staged = mgr.stage_file_edit(target, "line 1\nline 2 updated\n")
    assert staged["ok"] is True
    assert staged["status"] == "staged"
    assert "+line 2 updated" in staged["diff"]
    assert target.read_text(encoding="utf-8") == "line 1\nline 2\n"

    preview = mgr.discard_or_restore(staged["job_id"], dry_run=True)
    assert preview["dry_run"] is True
    assert preview["action"] == "discard"

    discarded = mgr.discard_or_restore(staged["job_id"], dry_run=False)
    assert discarded["status"] == "discarded"
    assert target.read_text(encoding="utf-8") == "line 1\nline 2\n"


def test_stage_apply_and_restore_preserves_exact_checksum(tmp_path: Path) -> None:
    _, docs, mgr = _make_env(tmp_path)
    target = docs / "notes.txt"
    original_content = "alpha\nbeta\ngamma\n"
    target.write_text(original_content, encoding="utf-8")
    original_sha = hashlib.sha256(original_content.encode("utf-8")).hexdigest()

    staged = mgr.stage_file_edit(target, "alpha\nREPLACED\n")
    applied = mgr.apply_job(staged["job_id"])
    assert applied["status"] == "applied"
    assert target.read_text(encoding="utf-8") == "alpha\nREPLACED\n"

    restored = mgr.discard_or_restore(staged["job_id"], dry_run=False)
    assert restored["status"] == "restored"
    assert target.read_text(encoding="utf-8") == original_content
    assert hashlib.sha256(target.read_bytes()).hexdigest() == original_sha


def test_new_file_apply_and_restore_removes_created_file(tmp_path: Path) -> None:
    _, docs, mgr = _make_env(tmp_path)
    target = docs / "brand_new.txt"
    assert not target.exists()

    staged = mgr.stage_file_edit(target, "created content\n")
    assert staged["existed_before"] is False
    assert not target.exists()

    mgr.apply_job(staged["job_id"])
    assert target.read_text(encoding="utf-8") == "created content\n"

    mgr.discard_or_restore(staged["job_id"], dry_run=False)
    assert not target.exists()


def test_apply_detects_external_drift(tmp_path: Path) -> None:
    _, docs, mgr = _make_env(tmp_path)
    target = docs / "drift.txt"
    target.write_text("v1\n", encoding="utf-8")

    staged = mgr.stage_file_edit(target, "v2\n")
    target.write_text("externally modified\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="Drift detected"):
        mgr.apply_job(staged["job_id"])


def test_stage_directory_organize_apply_and_restore(tmp_path: Path) -> None:
    _, docs, mgr = _make_env(tmp_path)
    inbox = docs / "inbox"
    inbox.mkdir()
    (inbox / "a.txt").write_text("file a", encoding="utf-8")
    (inbox / "b.md").write_text("file b", encoding="utf-8")

    staged = mgr.stage_directory_organize(
        inbox,
        [
            {"src": "a.txt", "dst": "archive/a.txt"},
            {"src": "b.md", "dst": "notes/b.md"},
        ],
    )
    assert staged["status"] == "staged"
    assert (inbox / "a.txt").exists()
    assert not (inbox / "archive" / "a.txt").exists()

    mgr.apply_job(staged["job_id"])
    assert not (inbox / "a.txt").exists()
    assert (inbox / "archive" / "a.txt").read_text(encoding="utf-8") == "file a"
    assert (inbox / "notes" / "b.md").read_text(encoding="utf-8") == "file b"

    mgr.discard_or_restore(staged["job_id"], dry_run=False)
    assert (inbox / "a.txt").read_text(encoding="utf-8") == "file a"
    assert (inbox / "b.md").read_text(encoding="utf-8") == "file b"
    assert not (inbox / "archive").exists()


def test_stage_directory_organize_rejects_traversal_collision_and_sensitive(tmp_path: Path) -> None:
    _, docs, mgr = _make_env(tmp_path)
    inbox = docs / "inbox"
    inbox.mkdir()
    (inbox / "a.txt").write_text("a", encoding="utf-8")
    (inbox / "b.txt").write_text("b", encoding="utf-8")
    (inbox / ".env").write_text("SECRET=1", encoding="utf-8")

    with pytest.raises(ValueError, match="escapes"):
        mgr.stage_directory_organize(inbox, [{"src": "a.txt", "dst": "../outside.txt"}])

    with pytest.raises(FileExistsError, match="collision"):
        mgr.stage_directory_organize(inbox, [{"src": "a.txt", "dst": "b.txt"}])

    with pytest.raises(PermissionError, match="sensitive"):
        mgr.stage_directory_organize(inbox, [{"src": ".env", "dst": "env.txt"}])
