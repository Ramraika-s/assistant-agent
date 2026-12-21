"""Hermetic tests for Phase 14A coding policy store, history, and doctor."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from assistant_agent.coding import (
    DEFAULT_ALLOWED_COMMANDS,
    CodingCommandHistoryStore,
    CodingDoctor,
    CodingPolicyStore,
)
from assistant_agent.storage import Database


def test_policy_store_provisions_dirs_and_defaults(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    (home / "Projects").mkdir(parents=True)

    store = CodingPolicyStore(repo_root=repo, home_dir=home)

    for sub in ("ipc", "sandbox-cache", "staging"):
        d = repo / "runtime" / sub
        assert d.is_dir()
        assert stat.S_IMODE(d.stat().st_mode) == 0o700

    assert store.path.is_file()
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600

    cfg = store.get()
    assert str(home / "Desktop") in cfg.allowed_directories
    assert str(home / "Projects") in cfg.allowed_directories
    expected_creds = str((repo / "runtime" / "credentials").resolve(strict=False))
    assert expected_creds in cfg.protected_directories
    assert str(home / ".ssh") in cfg.protected_directories
    assert str(home / ".gnupg") in cfg.protected_directories
    assert str(home / ".aws") in cfg.protected_directories
    assert str(home / ".config") in cfg.protected_directories
    assert cfg.block_git_hooks_write is True
    assert cfg.allowed_commands == list(DEFAULT_ALLOWED_COMMANDS)
    assert cfg.blocked_commands == []
    assert cfg.sandbox_enabled is True
    assert cfg.sandbox_network_enabled is True
    assert not hasattr(cfg, "active_workspace")


def test_policy_store_omits_projects_when_absent(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)

    store = CodingPolicyStore(repo_root=repo, home_dir=home)
    cfg = store.get()
    assert cfg.allowed_directories == [str(home / "Desktop")]


def test_policy_store_atomic_update_and_protected_override_guard(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    store = CodingPolicyStore(repo_root=repo, home_dir=home)

    # Normal field updates work without override flag; legacy active_workspace is ignored.
    updated = store.update(
        sandbox_network_enabled=False,
        active_workspace=str(home / "Desktop" / "proj"),
    )
    assert updated.sandbox_network_enabled is False

    # Re-reading from disk confirms atomic persistence and legacy key omission.
    reloaded = json.loads(store.path.read_text(encoding="utf-8"))
    assert reloaded["sandbox_network_enabled"] is False
    assert "active_workspace" not in reloaded

    # Protected directory modification rejected without explicit confirmation.
    with pytest.raises(ValueError, match="confirm_protected_override"):
        store.update(protected_directories=[])

    # Disabling git hooks write protection rejected without explicit confirmation.
    with pytest.raises(ValueError, match="confirm_protected_override"):
        store.update(block_git_hooks_write=False)

    # Allowed with explicit confirmation.
    overridden = store.update(
        confirm_protected_override=True,
        protected_directories=[str(home / ".ssh")],
        block_git_hooks_write=False,
    )
    assert overridden.protected_directories == [str(home / ".ssh")]
    assert overridden.block_git_hooks_write is False

    # No stray temp files left behind.
    assert [p.name for p in store.path.parent.iterdir() if p.name.endswith(".tmp")] == []


def test_policy_store_clear_sandbox_cache_only_wipes_contents(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    store = CodingPolicyStore(repo_root=repo, home_dir=home)

    outside = tmp_path / "outside.txt"
    outside.write_text("keep me", encoding="utf-8")

    (store.sandbox_cache_dir / "npm").mkdir()
    (store.sandbox_cache_dir / "npm" / "cache.bin").write_text("x", encoding="utf-8")
    (store.sandbox_cache_dir / "top.tmp").write_text("y", encoding="utf-8")
    (store.sandbox_cache_dir / "link_out").symlink_to(outside)

    removed = store.clear_sandbox_cache()
    assert removed == 3
    assert store.sandbox_cache_dir.is_dir()
    assert list(store.sandbox_cache_dir.iterdir()) == []
    assert outside.read_text(encoding="utf-8") == "keep me"


def test_coding_command_history_crud(tmp_path: Path) -> None:
    db = Database(tmp_path / "assistant.db")
    history = CodingCommandHistoryStore(db)

    assert history.list_recent() == []

    first = history.record(
        command="ls -la",
        cwd="/tmp/ws",
        exit_code=0,
        duration_ms=12,
        decision="allow",
        sandboxed=True,
    )
    second = history.record(
        command="pytest -q",
        cwd="/tmp/ws",
        exit_code=1,
        duration_ms=420,
        decision="require_approval",
        sandboxed=False,
    )

    items = history.list_recent(limit=10)
    assert [r.id for r in items] == [second.id, first.id]
    assert items[0].command == "pytest -q"
    assert items[0].exit_code == 1
    assert items[0].duration_ms == 420
    assert items[0].decision == "require_approval"
    assert items[0].sandboxed is False
    assert items[1].sandboxed is True

    limited = history.list_recent(limit=1)
    assert len(limited) == 1
    assert limited[0].id == second.id

    deleted = history.clear()
    assert deleted == 2
    assert history.list_recent() == []


def test_policy_store_ignores_legacy_zed_window_mode_and_drops_on_save(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    policy_path = repo / "runtime" / "coding_policy.json"
    policy_path.parent.mkdir(parents=True, exist_ok=True)
    policy_path.write_text(
        json.dumps(
            {
                "allowed_directories": [str(home / "Desktop")],
                "sandbox_enabled": True,
                "sandbox_network_enabled": True,
                "default_coding_mode": "ask",
                "zed_window_mode": "replace",
            }
        ),
        encoding="utf-8",
    )

    store = CodingPolicyStore(repo_root=repo, home_dir=home)
    assert store.get().default_coding_mode == "ask"
    store.update(sandbox_network_enabled=False)
    on_disk = json.loads(policy_path.read_text(encoding="utf-8"))
    assert "zed_window_mode" not in on_disk
    assert on_disk["sandbox_network_enabled"] is False


def test_coding_doctor_reports_statuses_gracefully(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    runtime = repo / "runtime"
    (repo / "bin").mkdir(parents=True)
    code_bin = repo / "bin" / "assistant-code"
    code_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(code_bin, 0o755)

    (runtime / "ipc").mkdir(parents=True)
    os.chmod(runtime / "ipc", 0o700)
    (runtime / "sandbox-cache").mkdir(parents=True)
    os.chmod(runtime / "sandbox-cache", 0o700)

    inotify_file = tmp_path / "max_user_watches"
    inotify_file.write_text("524288\n", encoding="utf-8")

    def fake_runner(argv: list[str]) -> tuple[bool, str | None, str | None]:
        name = Path(argv[0]).name
        versions = {
            "bwrap": "bubblewrap 0.13.1",
            "rustc": "rustc 1.96.0",
            "cargo": "cargo 1.96.0",
        }
        return (True, versions.get(name, "1.0.0"), None)

    doctor = CodingDoctor(
        repo_root=repo,
        runtime_dir=runtime,
        version_runner=fake_runner,
        inotify_path=inotify_file,
    )
    report = doctor.check()
    # ipc_socket missing keeps overall ok=False until daemon listens.
    assert report["ok"] is False
    assert report["bwrap"]["version"] == "bubblewrap 0.13.1"
    assert report["rustc"]["version"] == "rustc 1.96.0"
    assert report["cargo"]["version"] == "cargo 1.96.0"
    assert report["assistant_code"]["ok"] is True
    assert report["ipc_socket"]["ok"] is False
    assert report["ipc_socket"]["exists"] is False
    assert report["inotify_max_user_watches"]["value"] == 524288
    assert report["runtime_ipc_dir"]["mode"] == "0o700"
    assert report["runtime_sandbox_cache_dir"]["exists"] is True
