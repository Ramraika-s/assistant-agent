"""Hermetic unit tests for scripts/doctor.py."""

from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

_DOCTOR_PATH = Path(__file__).resolve().parents[2] / "scripts" / "doctor.py"


def _load_doctor() -> Any:
    spec = importlib.util.spec_from_file_location("doctor", _DOCTOR_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_parse_loopback_sockets_strict() -> None:
    doc = _load_doctor()

    good_ss = "\n".join(
        [
            "LISTEN 0 128 127.0.0.1:8080 0.0.0.0:*",
            "LISTEN 0 128 127.0.0.1:8787 0.0.0.0:*",
            "LISTEN 0 128 [::1]:8888 [::]:*",
        ]
    )
    res_ok = doc.parse_loopback_sockets(good_ss)
    assert res_ok["status"] == "pass"

    bad_wildcard = "\n".join(
        [
            "LISTEN 0 128 127.0.0.1:8080 0.0.0.0:*",
            "LISTEN 0 128 0.0.0.0:8787 0.0.0.0:*",
            "LISTEN 0 128 127.0.0.1:8888 0.0.0.0:*",
        ]
    )
    res_bad = doc.parse_loopback_sockets(bad_wildcard)
    assert res_bad["status"] == "fail"
    assert "0.0.0.0:8787" in res_bad["summary"]

    missing_8080 = "\n".join(
        [
            "LISTEN 0 128 127.0.0.1:8787 0.0.0.0:*",
            "LISTEN 0 128 127.0.0.1:8888 0.0.0.0:*",
        ]
    )
    res_missing = doc.parse_loopback_sockets(missing_8080)
    assert res_missing["status"] == "fail"
    assert "8080" in res_missing["summary"]


def test_token_permissions_and_daemon_auth_check(tmp_path: Path) -> None:
    doc = _load_doctor()
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()

    # Missing token fails
    ok, _, _ = doc.check_token_file(runtime_dir / "daemon.token")
    assert ok is False

    # Loose 0644 permissions fail
    token_file = runtime_dir / "daemon.token"
    token_file.write_text("secret-token\n", encoding="utf-8")
    os.chmod(token_file, 0o644)
    ok_loose, _, msg_loose = doc.check_token_file(token_file)
    assert ok_loose is False
    assert "0644" in msg_loose

    # Strict 0600 passes
    os.chmod(token_file, 0o600)
    ok_strict, tok, _ = doc.check_token_file(token_file)
    assert ok_strict is True
    assert tok == "secret-token"

    health_payload = json.dumps(
        {
            "status": "ok",
            "llm_reachable": True,
            "mcp_servers": {
                "fedora_sys": 8,
                "dev_ops": 8,
                "web_search": 2,
                "files_rag": 8,
                "browser": 25,
                "kde_wayland": 8,
            },
        }
    ).encode("utf-8")

    def _mock_http_ok(
        url: str, headers: dict[str, str] | None, _timeout: float
    ) -> tuple[int, bytes]:
        if url.endswith("/health"):
            return 200, health_payload
        if "/audit" in url:
            if headers and headers.get("Authorization") == "Bearer secret-token":
                return 200, b"[]"
            return 401, b'{"detail":"Unauthorized"}'
        return 404, b""

    res_ok = doc.check_daemon_health_and_auth(runtime_dir, http_get=_mock_http_ok)
    assert res_ok["status"] == "pass"

    def _mock_http_unauth_leak(
        url: str, headers: dict[str, str] | None, _timeout: float
    ) -> tuple[int, bytes]:
        if url.endswith("/health"):
            return 200, health_payload
        return 200, b"[]"

    res_leak = doc.check_daemon_health_and_auth(runtime_dir, http_get=_mock_http_unauth_leak)
    assert res_leak["status"] == "fail"
    assert "401" in res_leak["summary"]


def test_sqlite_quick_check_and_backup_freshness(tmp_path: Path) -> None:
    doc = _load_doctor()
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()

    db_path = runtime_dir / "assistant_agent.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT);")
    conn.execute("INSERT INTO items VALUES (1, 'a');")
    conn.commit()
    conn.close()

    # 0 backups -> warn
    res_no_backup = doc.check_sqlite_and_backups(runtime_dir)
    assert res_no_backup["status"] == "warn"
    assert "0 backups" in res_no_backup["summary"]

    # Recent backup + 0700 browser-artifacts -> pass
    bdir = runtime_dir / "backups" / "backup_20261216_070000Z"
    bdir.mkdir(parents=True)
    (bdir / "manifest.json").write_text(
        json.dumps({"created_at_utc": "2026-12-16T07:00:00+00:00"}),
        encoding="utf-8",
    )
    artifacts = runtime_dir / "browser-artifacts"
    artifacts.mkdir(mode=0o700)
    os.chmod(artifacts, 0o700)

    # Set manifest mtime & check with generous age or current UTC
    from datetime import UTC, datetime

    (bdir / "manifest.json").write_text(
        json.dumps({"created_at_utc": datetime.now(UTC).isoformat()}),
        encoding="utf-8",
    )
    res_pass = doc.check_sqlite_and_backups(runtime_dir)
    assert res_pass["status"] == "pass"

    # Stale backup (>14 days) -> warn
    stale_dt = datetime.fromtimestamp(time.time() - (20 * 86400), tz=UTC)
    (bdir / "manifest.json").write_text(
        json.dumps({"created_at_utc": stale_dt.isoformat()}),
        encoding="utf-8",
    )
    res_stale = doc.check_sqlite_and_backups(runtime_dir)
    assert res_stale["status"] == "warn"

    # Corrupt DB -> fail
    db_path.write_bytes(b"corrupt-sqlite-bytes" * 30)
    res_corrupt = doc.check_sqlite_and_backups(runtime_dir)
    assert res_corrupt["status"] == "fail"


def test_parse_host_resources_with_and_without_vram(tmp_path: Path) -> None:
    doc = _load_doctor()
    meminfo = (
        "MemTotal:       32100148 kB\nMemFree:         6807028 kB\nMemAvailable:   21766080 kB\n"
    )

    # Without DRM sysfs -> degrades gracefully
    res_no_vram = doc.parse_host_resources(meminfo, tmp_path / "missing_drm")
    assert res_no_vram["status"] == "pass"
    assert res_no_vram["details"]["vram_available"] is False
    assert "VRAM unavailable" in res_no_vram["summary"]

    # With DRM VRAM + GTT sysfs
    dev = tmp_path / "drm" / "card1" / "device"
    dev.mkdir(parents=True)
    (dev / "mem_info_vram_used").write_text(str(256 * 1024 * 1024), encoding="utf-8")
    (dev / "mem_info_vram_total").write_text(str(512 * 1024 * 1024), encoding="utf-8")
    (dev / "mem_info_gtt_used").write_text(str(1024 * 1024 * 1024), encoding="utf-8")
    (dev / "mem_info_gtt_total").write_text(str(24576 * 1024 * 1024), encoding="utf-8")

    res_vram = doc.parse_host_resources(meminfo, tmp_path / "drm")
    assert res_vram["status"] == "pass"
    assert res_vram["details"]["vram_available"] is True
    assert res_vram["details"]["vram_used_mib"] == 256.0
    assert res_vram["details"]["vram_total_mib"] == 512.0


def test_doctor_exit_codes_and_json_output(capsys: pytest.CaptureFixture[str]) -> None:
    doc = _load_doctor()

    rc_pass = doc.main(
        ["--json"],
        checks_override=[
            {"name": "a", "status": "pass", "summary": "ok", "details": {}},
        ],
    )
    assert rc_pass == 0
    out_pass = json.loads(capsys.readouterr().out)
    assert out_pass["overall_status"] == "pass"

    rc_warn = doc.main(
        ["--json"],
        checks_override=[
            {"name": "a", "status": "pass", "summary": "ok", "details": {}},
            {"name": "b", "status": "warn", "summary": "old backup", "details": {}},
        ],
    )
    assert rc_warn == 0
    out_warn = json.loads(capsys.readouterr().out)
    assert out_warn["overall_status"] == "warn"

    rc_fail = doc.main(
        ["--json"],
        checks_override=[
            {"name": "a", "status": "pass", "summary": "ok", "details": {}},
            {"name": "b", "status": "fail", "summary": "down", "details": {}},
        ],
    )
    assert rc_fail == 1
    out_fail = json.loads(capsys.readouterr().out)
    assert out_fail["overall_status"] == "fail"
