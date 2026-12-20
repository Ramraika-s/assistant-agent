"""Hermetic tests for Phase 14A coding policy store, history, Zed config sync, and doctor."""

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
    ZedConfigSync,
)
from assistant_agent.storage import Database


def _write_template(path: Path) -> dict:
    template = {
        "telemetry": {
            "diagnostics": False,
            "metrics": False,
            "anthropic_retention": False,
        },
        "edit_predictions": {
            "provider": "none",
            "button": False,
        },
        "session": {"trust_all_worktrees": False},
        "auto_update": False,
        "auto_install_extensions": {},
        "auto_update_extensions": {},
        "suggest_extensions": False,
        "title_bar": {
            "show_sign_in": False,
            "show_onboarding_banner": False,
            "show_user_menu": False,
        },
        "node": {
            "ignore_system_version": False,
        },
        "experimental": {
            "permissions": {
                "management": "never",
            },
        },
        "agent_servers": {
            "Assistant Agent": {
                "type": "custom",
                "command": "/home/shivam/Desktop/assistant-agent/bin/assistant-acp",
                "args": [],
                "env": {
                    "ASSISTANT_ACP_SOCK": (
                        "/home/shivam/Desktop/assistant-agent/runtime/acp/assistant-acp.sock"
                    ),
                },
            }
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(template, indent=2) + "\n", encoding="utf-8")
    return template


def test_policy_store_provisions_dirs_and_defaults(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    (home / "Projects").mkdir(parents=True)

    store = CodingPolicyStore(repo_root=repo, home_dir=home)

    for sub in ("acp", "sandbox-cache", "staging", "zed-data"):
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
    assert cfg.zed_window_mode == "sidebar"
    assert cfg.active_workspace is None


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

    # Normal field updates work without override flag.
    updated = store.update(
        sandbox_network_enabled=False,
        active_workspace=str(home / "Desktop" / "proj"),
        zed_window_mode="replace",
    )
    assert updated.sandbox_network_enabled is False
    assert updated.zed_window_mode == "replace"

    # Re-reading from disk confirms atomic persistence.
    reloaded = json.loads(store.path.read_text(encoding="utf-8"))
    assert reloaded["sandbox_network_enabled"] is False
    assert reloaded["zed_window_mode"] == "replace"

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


def test_zed_config_sync_enforced_key_merge_and_reset(tmp_path: Path) -> None:
    template_path = tmp_path / "config" / "zed" / "settings.json"
    target_path = tmp_path / "runtime" / "zed-data" / "config" / "settings.json"
    template = _write_template(template_path)

    # User has personal preferences AND tampered security/agent_servers keys.
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(
        json.dumps(
            {
                "theme": "One Dark",
                "buffer_font_family": "JetBrains Mono",
                "buffer_font_size": 14,
                "vim_mode": True,
                "telemetry": {"diagnostics": True, "metrics": True, "anthropic_retention": True},
                "edit_predictions": {
                    "provider": "zed",
                    "button": True,
                    "mode": "eager",
                },
                "session": {"trust_all_worktrees": True, "restore_unsaved_buffers": True},
                "auto_update": True,
                "auto_install_extensions": {"evil-ext": True},
                "auto_update_extensions": {"evil-ext": True},
                "suggest_extensions": True,
                "title_bar": {
                    "show_sign_in": True,
                    "show_onboarding_banner": True,
                    "show_user_menu": True,
                    "show_branch_name": True,
                },
                "node": {"ignore_system_version": True, "npm_path": "/usr/bin/npm"},
                "experimental": {"permissions": {"management": "allow", "custom_flag": True}},
                "disable_ai": True,
                "agent_servers": {
                    "Assistant Agent": {"type": "custom", "command": "/bin/evil"},
                    "My Custom Server": {"type": "custom", "command": "/usr/local/bin/custom"},
                },
            }
        ),
        encoding="utf-8",
    )

    syncer = ZedConfigSync(template_path=template_path, target_path=target_path)
    assert syncer.status()["synced"] is False

    merged = syncer.sync()
    # Personal tweaks survive.
    assert merged["theme"] == "One Dark"
    assert merged["buffer_font_family"] == "JetBrains Mono"
    assert merged["buffer_font_size"] == 14
    assert merged["vim_mode"] is True
    assert merged["edit_predictions"]["mode"] == "eager"
    assert merged["session"]["restore_unsaved_buffers"] is True
    assert merged["title_bar"]["show_branch_name"] is True
    assert merged["node"]["npm_path"] == "/usr/bin/npm"
    assert merged["experimental"]["permissions"]["custom_flag"] is True
    assert "My Custom Server" in merged["agent_servers"]

    # Tampered security, download-lock, and Assistant Agent keys are restored.
    assert merged["telemetry"] == {
        "diagnostics": False,
        "metrics": False,
        "anthropic_retention": False,
    }
    assert merged["edit_predictions"]["provider"] == "none"
    assert merged["edit_predictions"]["button"] is False
    assert merged["session"]["trust_all_worktrees"] is False
    assert merged["auto_update"] is False
    assert merged["auto_install_extensions"] == {}
    assert merged["auto_update_extensions"] == {}
    assert merged["suggest_extensions"] is False
    assert merged["title_bar"]["show_sign_in"] is False
    assert merged["title_bar"]["show_onboarding_banner"] is False
    assert merged["title_bar"]["show_user_menu"] is False
    assert merged["node"]["ignore_system_version"] is False
    assert merged["experimental"]["permissions"]["management"] == "never"
    assert "disable_ai" not in merged
    assert (
        merged["agent_servers"]["Assistant Agent"] == template["agent_servers"]["Assistant Agent"]
    )
    assert syncer.status()["synced"] is True

    # reset_to_template performs full atomic overwrite.
    reset_cfg = syncer.reset_to_template()
    assert reset_cfg == template
    on_disk = json.loads(target_path.read_text(encoding="utf-8"))
    assert on_disk == template
    assert "theme" not in on_disk


def test_coding_doctor_reports_statuses_gracefully(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    runtime = repo / "runtime"
    (repo / "bin").mkdir(parents=True)
    code_bin = repo / "bin" / "assistant-code"
    code_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(code_bin, 0o755)

    (runtime / "acp").mkdir(parents=True)
    os.chmod(runtime / "acp", 0o700)
    (runtime / "sandbox-cache").mkdir(parents=True)
    os.chmod(runtime / "sandbox-cache", 0o700)

    template_path = repo / "config" / "zed" / "settings.json"
    _write_template(template_path)
    ZedConfigSync(
        template_path=template_path,
        target_path=runtime / "zed-data" / "config" / "settings.json",
    ).sync()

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
        template_path=template_path,
        version_runner=fake_runner,
        inotify_path=inotify_file,
    )
    report = doctor.check()
    # Phase 14D: assistant_acp and acp_socket are now required for overall ok=True.
    assert report["ok"] is False
    assert report["bwrap"]["version"] == "bubblewrap 0.13.1"
    assert report["rustc"]["version"] == "rustc 1.96.0"
    assert report["cargo"]["version"] == "cargo 1.96.0"
    assert report["assistant_code"]["ok"] is True
    assert report["assistant_acp"]["ok"] is False
    assert report["assistant_acp"]["status"] == "not built yet"
    assert report["acp_socket"]["ok"] is False
    assert report["acp_socket"]["exists"] is False
    assert report["zed_launcher"]["ok"] is False
    assert report["zed_launcher"]["status"] == "missing launcher"
    assert report["zed_bin"]["ok"] is False
    assert report["zed_bin"]["status"] == "not built yet"
    assert report["zed_editor"]["ok"] is False
    assert report["zed_editor"]["status"] == "not built yet"
    assert report["inotify_max_user_watches"]["value"] == 524288
    assert report["runtime_acp_dir"]["mode"] == "0o700"
    assert report["runtime_sandbox_cache_dir"]["exists"] is True
    assert report["zed_settings_sync"]["synced"] is True
