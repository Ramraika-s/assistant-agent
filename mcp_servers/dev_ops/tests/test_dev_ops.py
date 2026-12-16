"""Unit, isolated git repo, and live Podman smoke tests for mcp_dev_ops."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from mcp_dev_ops import tools
from mcp_dev_ops.validators import MAX_OUTPUT_CHARS, TRUNCATION_MARKER


def _init_temp_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True, text=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "Test User"],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "test@example.com"],
        check=True,
        capture_output=True,
        text=True,
    )


def test_validation_rejects_flag_injection_and_traversal(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_temp_git_repo(repo)

    for bad_path in ("--amend", "-f", "../secret", "/etc/passwd", ":(top)foo", "~/secret"):
        with pytest.raises(ValueError):
            tools.git_diff(str(repo), pathspec=bad_path)
        with pytest.raises(ValueError):
            tools.git_commit(str(repo), "msg", paths=[bad_path], dry_run=True)

    for bad_msg in ("", "   \n\t ", "bad\x00msg"):
        with pytest.raises(ValueError):
            tools.git_commit(str(repo), bad_msg, dry_run=True)

    for bad_limit in (0, 51, True):
        with pytest.raises(ValueError):
            tools.git_log(str(repo), limit=bad_limit)

    for bad_tail in (0, 501, False):
        with pytest.raises(ValueError):
            tools.podman_logs("my_container", tail=bad_tail)

    for bad_container in ("", "-f", "--all", "foo;rm", "../etc", "bad name"):
        with pytest.raises(ValueError):
            tools.podman_logs(bad_container)
        with pytest.raises(ValueError):
            tools.podman_container_action(bad_container, "restart", dry_run=True)

    for bad_image in ("", "-rf", "alpine;id", "alpine:latest --privileged", "../evil"):
        with pytest.raises(ValueError):
            tools.podman_sandbox_run(bad_image, ["echo", "hi"], dry_run=True)

    for bad_cmd in (
        [],
        ["sudo", "id"],
        ["--privileged"],
        ["--network=host"],
        ["--pid=host"],
        ["--ipc=host"],
        ["0.0.0.0:8080"],
    ):
        with pytest.raises(ValueError):
            tools.podman_sandbox_run("docker.io/library/alpine:latest", bad_cmd, dry_run=True)


def test_dry_run_never_executes_mutating_podman_commands() -> None:
    with patch("mcp_dev_ops.tools.subprocess.run") as mock_run:
        r_act = tools.podman_container_action("searxng", "restart", dry_run=True)
        r_sbx = tools.podman_sandbox_run(
            "docker.io/library/alpine:latest",
            ["echo", "hello"],
            dry_run=True,
        )
        mock_run.assert_not_called()

    assert r_act["dry_run"] is True
    assert r_act["argv"] == ["podman", "restart", "searxng"]
    assert r_sbx["dry_run"] is True


def test_podman_sandbox_run_enforces_hardening_and_selinux_ro_z(tmp_path: Path) -> None:
    workdir = tmp_path / "work"
    workdir.mkdir()
    fake_proc = subprocess.CompletedProcess(args=["podman"], returncode=0, stdout="ok\n", stderr="")

    with patch("mcp_dev_ops.tools.subprocess.run", return_value=fake_proc) as mock_run:
        res = tools.podman_sandbox_run(
            "docker.io/library/alpine:latest",
            ["ls", "-la"],
            workdir_mount=str(workdir),
            dry_run=False,
        )

    assert res["ok"] is True
    argv = mock_run.call_args.args[0]
    assert mock_run.call_args.kwargs["shell"] is False
    assert "--network=none" in argv
    assert "--cap-drop=ALL" in argv
    assert "--security-opt=no-new-privileges" in argv
    assert "--read-only" in argv
    assert "/tmp:rw,noexec,nosuid,size=64m" in argv
    assert f"{workdir.resolve()}:/workspace:ro,Z" in argv


def test_git_commit_never_passes_force_or_all_flags(tmp_path: Path) -> None:
    repo = tmp_path / "mocked_repo"
    _init_temp_git_repo(repo)
    (repo / "a.txt").write_text("hello\n", encoding="utf-8")

    fake_proc = subprocess.CompletedProcess(args=["git"], returncode=0, stdout="ok\n", stderr="")
    with patch(
        "mcp_dev_ops.tools._run_command",
        return_value=tools.CommandResult(
            argv=["git"], returncode=0, stdout="ok\n", stderr="", truncated=False
        ),
    ) as mock_run:
        res = tools.git_commit(str(repo), "feat: test", paths=["a.txt"], dry_run=False)

    assert res["ok"] is True
    for call in mock_run.call_args_list:
        argv = call.args[0]
        assert "-f" not in argv
        assert "--force" not in argv
        assert "-A" not in argv
        assert "--all" not in argv
    assert fake_proc.returncode == 0


def test_output_truncation_at_8000_chars() -> None:
    noisy = "X" * (MAX_OUTPUT_CHARS + 300)
    fake_proc = subprocess.CompletedProcess(args=["podman"], returncode=0, stdout=noisy, stderr="")

    with patch("mcp_dev_ops.tools.subprocess.run", return_value=fake_proc):
        res = tools.podman_logs("demo_container", tail=50)

    assert res["truncated"] is True
    assert len(res["stdout"]) <= MAX_OUTPUT_CHARS
    assert res["stdout"].endswith(TRUNCATION_MARKER.lstrip("\n"))


def test_isolated_tmp_git_repo_workflow(tmp_path: Path) -> None:
    repo = tmp_path / "isolated_repo"
    _init_temp_git_repo(repo)

    f = repo / "hello.txt"
    f.write_text("v1\n", encoding="utf-8")

    st1 = tools.git_status(str(repo))
    assert st1["ok"] is True
    assert "hello.txt" in st1["stdout"]

    dry = tools.git_commit(str(repo), "chore: initial commit", paths=["hello.txt"], dry_run=True)
    assert dry["dry_run"] is True
    assert "git -C" in dry["command_preview"]

    # Confirm dry_run did not create any commit
    log_before = tools.git_log(str(repo), limit=5)
    assert log_before["ok"] is False

    committed = tools.git_commit(
        str(repo), "chore: initial commit", paths=["hello.txt"], dry_run=False
    )
    assert committed["ok"] is True

    f.write_text("v2\n", encoding="utf-8")
    diff = tools.git_diff(str(repo), staged=False, pathspec="hello.txt")
    assert diff["ok"] is True
    assert "+v2" in diff["stdout"]

    log_after = tools.git_log(str(repo), limit=5)
    assert log_after["ok"] is True
    assert "chore: initial commit" in log_after["stdout"]


def test_live_smoke_podman_ps() -> None:
    res = tools.podman_ps(all=True)
    assert res["ok"] is True
    assert isinstance(res["containers"], list)
    assert res["count"] == len(res["containers"])
