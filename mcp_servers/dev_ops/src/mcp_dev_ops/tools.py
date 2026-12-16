"""Safe git and rootless Podman tools for assistant-agent."""

from __future__ import annotations

import json
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .validators import (
    truncate_output,
    validate_commit_message,
    validate_commit_paths,
    validate_container_name,
    validate_git_log_limit,
    validate_image_ref,
    validate_podman_action,
    validate_podman_tail,
    validate_relative_git_path,
    validate_repo_path,
    validate_sandbox_command,
    validate_workdir_mount,
)

DEFAULT_TIMEOUT_SECONDS = 15
SANDBOX_TIMEOUT_SECONDS = 60

_FORBIDDEN_ARGV_TOKENS = frozenset(
    {
        "--privileged",
        "--network=host",
        "--pid=host",
        "--ipc=host",
    }
)


@dataclass(frozen=True, slots=True)
class CommandResult:
    """Normalized subprocess execution outcome with truncated output."""

    argv: list[str]
    returncode: int | None
    stdout: str
    stderr: str
    truncated: bool
    error: str | None = None


def _run_command(argv: list[str], *, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> CommandResult:
    """Execute argv with shell=False, blocking sudo, host namespaces, and 0.0.0.0."""
    if not argv:
        raise ValueError("argv must be non-empty")
    if Path(argv[0]).name == "sudo":
        raise ValueError("sudo is forbidden in dev_ops")
    for token in argv:
        lowered = token.lower()
        if lowered in _FORBIDDEN_ARGV_TOKENS or "0.0.0.0" in token:
            raise ValueError(f"Forbidden argument in command: {token!r}")

    try:
        proc = subprocess.run(
            argv,
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return CommandResult(
            argv=argv,
            returncode=None,
            stdout="",
            stderr="",
            truncated=False,
            error=f"Executable not found: {argv[0]}",
        )
    except subprocess.TimeoutExpired as exc:
        out_raw = (
            exc.stdout.decode("utf-8", errors="replace")
            if isinstance(exc.stdout, bytes)
            else (exc.stdout or "")
        )
        err_raw = (
            exc.stderr.decode("utf-8", errors="replace")
            if isinstance(exc.stderr, bytes)
            else (exc.stderr or "")
        )
        out, out_trunc = truncate_output(out_raw)
        err, err_trunc = truncate_output(err_raw)
        return CommandResult(
            argv=argv,
            returncode=None,
            stdout=out,
            stderr=err,
            truncated=out_trunc or err_trunc,
            error=f"Command timed out after {timeout}s",
        )

    out, out_trunc = truncate_output(proc.stdout or "")
    err, err_trunc = truncate_output(proc.stderr or "")
    return CommandResult(
        argv=argv,
        returncode=proc.returncode,
        stdout=out,
        stderr=err,
        truncated=out_trunc or err_trunc,
    )


def git_status(repo_path: str) -> dict[str, Any]:
    """Inspect git working tree status for a repository."""
    repo = validate_repo_path(repo_path)
    res = _run_command(["git", "-C", str(repo), "status", "--short", "--branch"])
    return {
        "ok": res.error is None and res.returncode == 0,
        "repo_path": str(repo),
        "exit_code": res.returncode,
        "stdout": res.stdout,
        "stderr": res.stderr,
        "truncated": res.truncated,
        "error": res.error,
    }


def git_diff(
    repo_path: str,
    staged: bool = False,
    pathspec: str | None = None,
) -> dict[str, Any]:
    """Inspect git diff (working tree or staged) with optional relative pathspec."""
    repo = validate_repo_path(repo_path)
    clean_pathspec = validate_relative_git_path(pathspec) if pathspec is not None else None

    argv = ["git", "-C", str(repo), "diff"]
    if staged:
        argv.append("--staged")
    if clean_pathspec is not None:
        argv.extend(["--", clean_pathspec])

    res = _run_command(argv)
    return {
        "ok": res.error is None and res.returncode == 0,
        "repo_path": str(repo),
        "staged": staged,
        "pathspec": clean_pathspec,
        "exit_code": res.returncode,
        "stdout": res.stdout,
        "stderr": res.stderr,
        "truncated": res.truncated,
        "error": res.error,
    }


def git_log(repo_path: str, limit: int = 10) -> dict[str, Any]:
    """Inspect bounded git commit history."""
    repo = validate_repo_path(repo_path)
    clean_limit = validate_git_log_limit(limit)

    res = _run_command(
        ["git", "-C", str(repo), "log", "-n", str(clean_limit), "--oneline", "--decorate"]
    )
    return {
        "ok": res.error is None and res.returncode == 0,
        "repo_path": str(repo),
        "limit": clean_limit,
        "exit_code": res.returncode,
        "stdout": res.stdout,
        "stderr": res.stderr,
        "truncated": res.truncated,
        "error": res.error,
    }


def podman_ps(all: bool = False) -> dict[str, Any]:
    """List rootless Podman containers and parse JSON summaries."""
    argv = ["podman", "ps"]
    if all:
        argv.append("--all")
    argv.extend(["--format", "json"])

    res = _run_command(argv)
    if res.error is not None or res.returncode != 0:
        return {
            "ok": False,
            "all": all,
            "count": 0,
            "containers": [],
            "exit_code": res.returncode,
            "stderr": res.stderr,
            "truncated": res.truncated,
            "error": res.error,
        }

    raw = res.stdout.strip()
    if not raw or raw == "null":
        parsed: list[dict[str, Any]] = []
    else:
        try:
            loaded = json.loads(raw)
        except json.JSONDecodeError as exc:
            return {
                "ok": False,
                "all": all,
                "count": 0,
                "containers": [],
                "exit_code": res.returncode,
                "stderr": res.stderr,
                "truncated": res.truncated,
                "error": f"Failed to parse podman ps JSON: {exc}",
            }
        parsed = loaded if isinstance(loaded, list) else []

    containers: list[dict[str, Any]] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        containers.append(
            {
                "id": str(item.get("Id", ""))[:12],
                "names": item.get("Names") or [],
                "image": item.get("Image", ""),
                "state": item.get("State", ""),
                "status": item.get("Status", ""),
                "created": item.get("CreatedAt") or item.get("Created", ""),
            }
        )

    return {
        "ok": True,
        "all": all,
        "count": len(containers),
        "containers": containers,
        "exit_code": res.returncode,
        "stderr": res.stderr,
        "truncated": res.truncated,
    }


def podman_logs(container: str, tail: int = 100) -> dict[str, Any]:
    """Read bounded logs from a rootless Podman container."""
    clean_container = validate_container_name(container)
    clean_tail = validate_podman_tail(tail)

    res = _run_command(["podman", "logs", "--tail", str(clean_tail), clean_container])
    return {
        "ok": res.error is None and res.returncode == 0,
        "container": clean_container,
        "tail": clean_tail,
        "exit_code": res.returncode,
        "stdout": res.stdout,
        "stderr": res.stderr,
        "truncated": res.truncated,
        "error": res.error,
    }


def git_commit(
    repo_path: str,
    message: str,
    paths: list[str] | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Stage optional relative paths and create a local git commit (dry_run=True default)."""
    repo = validate_repo_path(repo_path)
    clean_message = validate_commit_message(message)
    clean_paths = validate_commit_paths(paths)

    planned_commands: list[list[str]] = []
    stage_argv: list[str] | None = None
    if clean_paths:
        stage_argv = ["git", "-C", str(repo), "add", "--", *clean_paths]
        planned_commands.append(stage_argv)
    commit_argv = ["git", "-C", str(repo), "commit", "-m", clean_message]
    planned_commands.append(commit_argv)

    if dry_run:
        status_res = _run_command(["git", "-C", str(repo), "status", "--short"])
        staged_res = _run_command(["git", "-C", str(repo), "diff", "--cached", "--name-only"])
        staged_files = [line.strip() for line in staged_res.stdout.splitlines() if line.strip()]
        return {
            "ok": True,
            "dry_run": True,
            "repo_path": str(repo),
            "message": clean_message,
            "paths": clean_paths,
            "planned_commands": planned_commands,
            "command_preview": " && ".join(shlex.join(cmd) for cmd in planned_commands),
            "working_tree_status": status_res.stdout,
            "currently_staged_files": staged_files,
        }

    if stage_argv is not None:
        stage_res = _run_command(stage_argv)
        if stage_res.error is not None or stage_res.returncode != 0:
            return {
                "ok": False,
                "dry_run": False,
                "repo_path": str(repo),
                "paths": clean_paths,
                "stage_failed": True,
                "exit_code": stage_res.returncode,
                "stdout": stage_res.stdout,
                "stderr": stage_res.stderr,
                "truncated": stage_res.truncated,
                "error": stage_res.error,
            }

    commit_res = _run_command(commit_argv)
    return {
        "ok": commit_res.error is None and commit_res.returncode == 0,
        "dry_run": False,
        "repo_path": str(repo),
        "message": clean_message,
        "paths": clean_paths,
        "planned_commands": planned_commands,
        "exit_code": commit_res.returncode,
        "stdout": commit_res.stdout,
        "stderr": commit_res.stderr,
        "truncated": commit_res.truncated,
        "error": commit_res.error,
    }


def podman_container_action(
    container: str,
    action: Literal["start", "stop", "restart"],
    dry_run: bool = True,
) -> dict[str, Any]:
    """Start, stop, or restart a rootless Podman container (dry_run=True default)."""
    clean_container = validate_container_name(container)
    clean_action = validate_podman_action(action)
    argv = ["podman", clean_action, clean_container]
    command_preview = shlex.join(argv)

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "container": clean_container,
            "action": clean_action,
            "argv": argv,
            "command_preview": command_preview,
        }

    res = _run_command(argv)
    return {
        "ok": res.error is None and res.returncode == 0,
        "dry_run": False,
        "container": clean_container,
        "action": clean_action,
        "argv": argv,
        "command_preview": command_preview,
        "exit_code": res.returncode,
        "stdout": res.stdout,
        "stderr": res.stderr,
        "truncated": res.truncated,
        "error": res.error,
    }


def podman_sandbox_run(
    image: str,
    command: list[str],
    workdir_mount: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Run a command inside a hardened, network-isolated rootless Podman container."""
    clean_image = validate_image_ref(image)
    clean_command = validate_sandbox_command(command)
    resolved_mount = validate_workdir_mount(workdir_mount)

    argv = [
        "podman",
        "run",
        "--rm",
        "--network=none",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=64m",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--memory=512m",
        "--cpus=2",
    ]
    if resolved_mount is not None:
        argv.extend(["-v", f"{resolved_mount}:/workspace:ro,Z", "-w", "/workspace"])
    argv.append(clean_image)
    argv.extend(clean_command)

    command_preview = shlex.join(argv)
    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "image": clean_image,
            "workdir_mount": str(resolved_mount) if resolved_mount is not None else None,
            "argv": argv,
            "command_preview": command_preview,
        }

    res = _run_command(argv, timeout=SANDBOX_TIMEOUT_SECONDS)
    return {
        "ok": res.error is None and res.returncode == 0,
        "dry_run": False,
        "image": clean_image,
        "workdir_mount": str(resolved_mount) if resolved_mount is not None else None,
        "argv": argv,
        "command_preview": command_preview,
        "exit_code": res.returncode,
        "stdout": res.stdout,
        "stderr": res.stderr,
        "truncated": res.truncated,
        "error": res.error,
    }
