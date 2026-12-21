"""Hermetic Task 16B.2 tests for CodingDoctor IDE health checks."""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path

from assistant_agent.coding.doctor import IDE_EXTENSION_ID, CodingDoctor


def _setup_core_fixtures(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    repo = tmp_path / "repo"
    runtime = repo / "runtime"
    ipc_dir = runtime / "ipc"
    ipc_dir.mkdir(parents=True, mode=0o700)
    os.chmod(ipc_dir, 0o700)
    (runtime / "sandbox-cache").mkdir(parents=True, mode=0o700)
    (repo / "bin").mkdir(parents=True)
    assistant_code = repo / "bin" / "assistant-code"
    assistant_code.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(assistant_code, 0o755)

    inotify = tmp_path / "max_user_watches"
    inotify.write_text("524288\n", encoding="utf-8")

    sock_path = ipc_dir / "assistant-agent.sock"
    return repo, runtime, sock_path, inotify


def _setup_ide_fixtures(repo: Path, runtime: Path) -> None:
    codium = repo / "vscode" / "bin" / "codium"
    codium.parent.mkdir(parents=True, exist_ok=True)
    codium.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(codium, 0o755)

    launcher = repo / "bin" / "assistant-ide"
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(launcher, 0o755)

    argv = runtime / "vscode-data" / "argv.json"
    argv.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    argv.write_text(
        json.dumps(
            {
                "enable-crash-reporter": False,
                "enable-proposed-api": [IDE_EXTENSION_ID],
            }
        ),
        encoding="utf-8",
    )

    ext_dir = runtime / "vscode-extensions" / f"{IDE_EXTENSION_ID}-0.1.0"
    ext_dir.mkdir(parents=True, mode=0o700, exist_ok=True)


def test_coding_doctor_reports_all_ide_checks_ok(tmp_path: Path) -> None:
    repo, runtime, sock_path, inotify = _setup_core_fixtures(tmp_path)
    _setup_ide_fixtures(repo, runtime)

    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    os.chmod(sock_path, 0o600)
    srv.listen(2)
    try:
        report = CodingDoctor(
            repo_root=repo,
            runtime_dir=runtime,
            ipc_socket_path=sock_path,
            inotify_path=inotify,
            version_runner=lambda _argv: (True, "mock 1.0", None),
        ).check()
        assert report["ok"] is True
        assert report["ide_ok"] is True
        assert report["vscodium_binary"]["ok"] is True
        assert report["vscodium_binary"]["portable_data_trap"] is False
        assert report["ide_launcher"]["ok"] is True
        assert report["ide_proposed_api"]["ok"] is True
        assert report["ide_proposed_api"]["enabled"] is True
        assert report["ide_extension"]["ok"] is True
        assert report["ide_extension"]["installed"] is True
        assert report["ide_extension"]["matches"] == [f"{IDE_EXTENSION_ID}-0.1.0"]
    finally:
        srv.close()
        sock_path.unlink(missing_ok=True)


def test_coding_doctor_warns_when_ide_missing_without_breaking_core_ok(tmp_path: Path) -> None:
    repo, runtime, sock_path, inotify = _setup_core_fixtures(tmp_path)

    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    os.chmod(sock_path, 0o600)
    srv.listen(2)
    try:
        report = CodingDoctor(
            repo_root=repo,
            runtime_dir=runtime,
            ipc_socket_path=sock_path,
            inotify_path=inotify,
            version_runner=lambda _argv: (True, "mock 1.0", None),
        ).check()
        # Missing IDE is non-blocking for core coding readiness.
        assert report["ok"] is True
        assert report["ide_ok"] is False
        assert report["vscodium_binary"]["ok"] is False
        assert report["vscodium_binary"]["status"] == "not installed"
        assert report["ide_launcher"]["ok"] is False
        assert report["ide_proposed_api"]["ok"] is False
        assert report["ide_extension"]["ok"] is False
    finally:
        srv.close()
        sock_path.unlink(missing_ok=True)


def test_coding_doctor_flags_portable_mode_trap_and_missing_proposed_api(tmp_path: Path) -> None:
    repo, runtime, sock_path, inotify = _setup_core_fixtures(tmp_path)
    _setup_ide_fixtures(repo, runtime)

    # Introduce the portable-mode trap directory ./vscode/data/
    (repo / "vscode" / "data").mkdir(parents=True)

    # Remove extension ID from argv.json
    argv = runtime / "vscode-data" / "argv.json"
    argv.write_text(json.dumps({"enable-proposed-api": ["other.ext"]}), encoding="utf-8")

    report = CodingDoctor(
        repo_root=repo,
        runtime_dir=runtime,
        ipc_socket_path=sock_path,
        inotify_path=inotify,
        version_runner=lambda _argv: (True, "mock 1.0", None),
    ).check()
    assert report["vscodium_binary"]["ok"] is False
    assert report["vscodium_binary"]["portable_data_trap"] is True
    assert "portable mode trap" in report["vscodium_binary"]["status"]
    assert report["ide_proposed_api"]["ok"] is False
    assert report["ide_proposed_api"]["enabled"] is False
    assert report["ide_ok"] is False
