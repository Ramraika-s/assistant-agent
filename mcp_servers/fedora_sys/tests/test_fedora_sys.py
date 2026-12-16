"""Unit and safe live smoke tests for mcp_fedora_sys."""

from __future__ import annotations

import subprocess
from typing import Any
from unittest.mock import patch

import pytest

from mcp_fedora_sys import tools
from mcp_fedora_sys.validators import MAX_OUTPUT_CHARS, TRUNCATION_MARKER


@pytest.mark.parametrize(
    "bad_unit",
    [
        "",
        "-foo.service",
        "--help",
        "foo; rm -rf /",
        "foo | cat /etc/passwd",
        "foo && whoami",
        "$(whoami).service",
        "`id`.service",
        "../etc/passwd",
        "foo/bar.service",
        "foo bar.service",
    ],
)
def test_systemd_unit_validation_rejects_injection(bad_unit: str) -> None:
    with pytest.raises(ValueError):
        tools.systemd_status(bad_unit)
    with pytest.raises(ValueError):
        tools.systemd_user_action(bad_unit, "restart", dry_run=True)
    with pytest.raises(ValueError):
        tools.systemd_system_action(bad_unit, "restart", dry_run=True)


@pytest.mark.parametrize(
    "bad_pkg",
    [
        "",
        "-y",
        "--enablerepo=evil",
        "htop; rm -rf /",
        "htop*",
        "../etc/passwd",
        "/usr/bin/bash",
        "$(id)",
        "`id`",
    ],
)
def test_dnf_package_validation_rejects_injection(bad_pkg: str) -> None:
    with pytest.raises(ValueError):
        tools.dnf_install_upgrade(action="install", packages=[bad_pkg], dry_run=True)


def test_dnf_install_requires_non_empty_packages() -> None:
    with pytest.raises(ValueError):
        tools.dnf_install_upgrade(action="install", packages=None, dry_run=True)
    with pytest.raises(ValueError):
        tools.dnf_install_upgrade(action="install", packages=[], dry_run=True)


def test_journalctl_validation() -> None:
    with pytest.raises(ValueError):
        tools.journalctl_query(lines=0)
    with pytest.raises(ValueError):
        tools.journalctl_query(lines=201)
    with pytest.raises(ValueError):
        tools.journalctl_query(lines=True)
    with pytest.raises(ValueError):
        tools.journalctl_query(priority="fatal")
    with pytest.raises(ValueError):
        tools.journalctl_query(since="--help")
    with pytest.raises(ValueError):
        tools.journalctl_query(since="today; rm -rf /")
    with pytest.raises(ValueError):
        tools.disk_usage("../etc")
    with pytest.raises(ValueError):
        tools.disk_usage("-h")


def test_dry_run_never_invokes_subprocess() -> None:
    with patch("mcp_fedora_sys.tools.subprocess.run") as mock_run:
        r1 = tools.systemd_user_action("assistant-agent-llm.service", "restart", dry_run=True)
        r2 = tools.systemd_system_action("firewalld.service", "restart", dry_run=True)
        r3 = tools.dnf_install_upgrade(action="install", packages=["ripgrep"], dry_run=True)

        mock_run.assert_not_called()

    assert r1["dry_run"] is True
    assert r1["requires_pkexec"] is False
    assert r1["argv"] == ["systemctl", "--user", "restart", "assistant-agent-llm.service"]

    assert r2["dry_run"] is True
    assert r2["requires_pkexec"] is True
    assert r2["argv"] == ["pkexec", "systemctl", "restart", "firewalld.service"]

    assert r3["dry_run"] is True
    assert r3["requires_pkexec"] is True
    assert r3["argv"] == ["pkexec", "dnf5", "install", "-y", "ripgrep"]


def test_tier_2_execution_uses_pkexec_never_sudo() -> None:
    fake_proc = subprocess.CompletedProcess(
        args=["pkexec"],
        returncode=0,
        stdout="Done\n",
        stderr="",
    )
    with patch("mcp_fedora_sys.tools.subprocess.run", return_value=fake_proc) as mock_run:
        r_sys = tools.systemd_system_action("firewalld.service", "restart", dry_run=False)
        r_dnf = tools.dnf_install_upgrade(action="upgrade", packages=None, dry_run=False)

    assert mock_run.call_count == 2
    for call in mock_run.call_args_list:
        argv = call.args[0]
        assert argv[0] == "pkexec"
        assert "sudo" not in argv
        assert call.kwargs["shell"] is False

    assert r_sys["ok"] is True
    assert r_sys["requires_pkexec"] is True
    assert r_dnf["ok"] is True
    assert r_dnf["requires_pkexec"] is True


def test_output_truncation_at_8000_chars() -> None:
    noisy = "A" * (MAX_OUTPUT_CHARS + 500)
    fake_proc = subprocess.CompletedProcess(
        args=["journalctl"],
        returncode=0,
        stdout=noisy,
        stderr="",
    )
    with patch("mcp_fedora_sys.tools.subprocess.run", return_value=fake_proc):
        res = tools.journalctl_query(lines=50)

    assert res["truncated"] is True
    assert len(res["stdout"]) <= MAX_OUTPUT_CHARS
    assert res["stdout"].endswith(TRUNCATION_MARKER.lstrip("\n"))


def test_dnf_check_update_exit_codes() -> None:
    proc_100 = subprocess.CompletedProcess(
        args=["dnf5"],
        returncode=100,
        stdout="ripgrep.x86_64 14.1.1-1.fc45 updates\nfd-find.x86_64 10.2.0-1.fc45 updates\n",
        stderr="",
    )
    with patch("mcp_fedora_sys.tools.subprocess.run", return_value=proc_100):
        res_100 = tools.dnf_check_update()
    assert res_100["ok"] is True
    assert res_100["status"] == "updates_available"
    assert res_100["updates_available"] is True
    assert res_100["update_count"] == 2

    proc_0 = subprocess.CompletedProcess(args=["dnf5"], returncode=0, stdout="", stderr="")
    with patch("mcp_fedora_sys.tools.subprocess.run", return_value=proc_0):
        res_0 = tools.dnf_check_update()
    assert res_0["ok"] is True
    assert res_0["status"] == "up_to_date"
    assert res_0["updates_available"] is False

    proc_cache_err = subprocess.CompletedProcess(
        args=["dnf5"],
        returncode=1,
        stdout="",
        stderr="Cache-only enabled but no cache for repo fedora",
    )
    with patch("mcp_fedora_sys.tools.subprocess.run", return_value=proc_cache_err):
        res_err = tools.dnf_check_update()
    assert res_err["ok"] is False
    assert res_err["status"] == "cache_unavailable"


def test_systemd_status_exit_code_3_is_valid_inactive() -> None:
    proc_3 = subprocess.CompletedProcess(
        args=["systemctl"],
        returncode=3,
        stdout="○ demo.service - Demo\n   Active: inactive (dead)\n",
        stderr="",
    )
    with patch("mcp_fedora_sys.tools.subprocess.run", return_value=proc_3):
        res = tools.systemd_status("demo.service")
    assert res["ok"] is True
    assert res["state"] == "inactive"
    assert res["active_summary"] == "inactive (dead)"


def test_live_smoke_disk_usage_and_system_health() -> None:
    du = tools.disk_usage("/")
    assert du["ok"] is True
    assert du["total_gib"] > 0
    assert isinstance(du["df_summary"], str) and len(du["df_summary"]) > 0

    health: dict[str, Any] = tools.system_health()
    assert health["ok"] is True
    assert health["memory"]["total_gib"] > 0
    assert "1m" in health["load_average"]


def test_live_smoke_systemd_user_status() -> None:
    res = tools.systemd_status("assistant-agent-llm.service", scope="user")
    assert res["unit"] == "assistant-agent-llm.service"
    assert res["scope"] == "user"
    assert res["ok"] is True
    assert res["state"] in {"active", "inactive"}


def test_get_current_time_uses_stdlib_only_and_returns_expected_fields() -> None:
    with patch("mcp_fedora_sys.tools.subprocess.run") as mock_run:
        res = tools.get_current_time()
        mock_run.assert_not_called()

    expected_keys = {
        "ok",
        "local_iso",
        "local_human",
        "date",
        "weekday",
        "time",
        "timezone",
        "utc_offset",
        "utc_iso",
        "unix_epoch",
    }
    assert set(res.keys()) == expected_keys
    assert res["ok"] is True
    assert len(res["date"]) == 10 and res["date"][4] == "-" and res["date"][7] == "-"
    assert len(res["time"]) == 8 and res["time"][2] == ":" and res["time"][5] == ":"
    assert res["utc_iso"].endswith("Z")
    assert isinstance(res["unix_epoch"], int) and res["unix_epoch"] > 0
    assert isinstance(res["weekday"], str) and len(res["weekday"]) > 0
    assert isinstance(res["timezone"], str) and len(res["timezone"]) > 0
