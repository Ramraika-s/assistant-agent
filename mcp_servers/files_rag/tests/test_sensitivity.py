"""Hermetic unit tests for sensitivity.py path classification."""

from __future__ import annotations

from pathlib import Path

import pytest

from mcp_files_rag.sensitivity import AccessLevel, can_modify, classify_path


def test_common_folders_are_tier0_and_modifiable(tmp_path: Path) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    for folder in ("Documents", "Downloads", "Desktop"):
        target = home / folder / "notes.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("hello", encoding="utf-8")

        cls = classify_path(target, home_dir=home, repo_root=repo)
        assert cls.access_level is AccessLevel.TIER_0_COMMON
        assert can_modify(target, home_dir=home, repo_root=repo) is True


def test_elevated_and_sensitive_paths_are_tier1_and_not_modifiable(tmp_path: Path) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    docs = home / "Documents"
    ssh_dir = home / ".ssh"
    other = home / "other"
    docs.mkdir(parents=True)
    ssh_dir.mkdir(parents=True)
    other.mkdir(parents=True)

    cases = [
        other / "file.txt",
        Path("/var/log/syslog"),
        docs / ".env",
        docs / ".env.local",
        docs / "cert.pem",
        docs / "server.key",
        docs / "my_secret_notes.txt",
        docs / ".hidden_file",
        ssh_dir / "id_rsa",
        home / ".config" / "app.toml",
    ]
    for path in cases:
        cls = classify_path(path, home_dir=home, repo_root=repo)
        assert cls.access_level is AccessLevel.TIER_1_ELEVATED, f"Expected TIER_1 for {path}"
        assert can_modify(path, home_dir=home, repo_root=repo) is False


def test_hard_deny_paths(tmp_path: Path) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    docs = home / "Documents"
    docs.mkdir(parents=True)
    (repo / "runtime" / "searxng").mkdir(parents=True)

    denied = [
        Path("/etc/shadow"),
        Path("/etc/gshadow"),
        Path("/etc/sudoers"),
        Path("/etc/sudoers.d/wheel"),
        Path("/dev/sda"),
        Path("/proc/1/mem"),
        docs / "Login Data",
        home / "Downloads" / "cookies.sqlite",
        home / "Desktop" / "key4.db",
        repo / "runtime" / "searxng" / "settings.yml",
        repo / "runtime" / "assistant_agent.db",
    ]
    for path in denied:
        cls = classify_path(path, home_dir=home, repo_root=repo)
        assert cls.access_level is AccessLevel.HARD_DENY, f"Expected HARD_DENY for {path}"
        assert can_modify(path, home_dir=home, repo_root=repo) is False


def test_symlink_inside_documents_to_ssh_key_is_resolved_and_escalated(tmp_path: Path) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    docs = home / "Documents"
    ssh_dir = home / ".ssh"
    docs.mkdir(parents=True)
    ssh_dir.mkdir(parents=True)

    real_key = ssh_dir / "id_rsa"
    real_key.write_text("PRIVATE KEY", encoding="utf-8")

    sneaky_link = docs / "public_readme.txt"
    sneaky_link.symlink_to(real_key)

    cls = classify_path(sneaky_link, home_dir=home, repo_root=repo)
    assert cls.resolved_path == real_key.resolve()
    assert cls.access_level is AccessLevel.TIER_1_ELEVATED
    assert can_modify(sneaky_link, home_dir=home, repo_root=repo) is False


def test_null_byte_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Null byte"):
        classify_path(str(tmp_path / "bad\x00path"), home_dir=tmp_path, repo_root=tmp_path)
