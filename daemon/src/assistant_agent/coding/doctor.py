"""Structured diagnostics for Phase 14 coding sandbox, Rust binaries, and Zed config."""

from __future__ import annotations

import os
import shutil
import socket
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from assistant_agent.coding.zed_config import ZedConfigSync

VersionRunner = Callable[[list[str]], tuple[bool, str | None, str | None]]


def _default_version_runner(argv: list[str]) -> tuple[bool, str | None, str | None]:
    try:
        proc = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return (False, None, str(exc))
    if proc.returncode != 0:
        return (False, None, proc.stderr.strip() or f"exit {proc.returncode}")
    return (True, proc.stdout.strip() or None, None)


def _check_binary(
    path: Path,
    *,
    not_built_message: str | None = None,
) -> dict[str, Any]:
    if not path.exists():
        return {
            "ok": False,
            "path": str(path),
            "status": not_built_message or "missing",
            "executable": False,
        }
    is_exec = path.is_file() and os.access(path, os.X_OK)
    return {
        "ok": is_exec,
        "path": str(path),
        "status": "ready" if is_exec else "not executable",
        "executable": is_exec,
    }


def _check_dir_mode(path: Path, *, expected_mode: int | None = None) -> dict[str, Any]:
    if not path.exists():
        return {
            "ok": False,
            "path": str(path),
            "exists": False,
            "mode": None,
            "expected_mode": oct(expected_mode) if expected_mode is not None else None,
        }
    mode = stat.S_IMODE(path.stat().st_mode)
    mode_ok = expected_mode is None or mode == expected_mode
    return {
        "ok": path.is_dir() and mode_ok,
        "path": str(path),
        "exists": path.is_dir(),
        "mode": oct(mode),
        "expected_mode": oct(expected_mode) if expected_mode is not None else None,
    }


def _check_unix_socket(path: Path, *, expected_mode: int = 0o600) -> dict[str, Any]:
    if not path.exists():
        return {
            "ok": False,
            "path": str(path),
            "exists": False,
            "is_socket": False,
            "mode": None,
            "expected_mode": oct(expected_mode),
            "connectable": False,
            "error": "socket missing",
        }
    st = path.lstat()
    is_sock = stat.S_ISSOCK(st.st_mode)
    mode = stat.S_IMODE(st.st_mode)
    mode_ok = mode == expected_mode
    connectable = False
    error: str | None = None
    if is_sock:
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        probe.settimeout(1.0)
        try:
            probe.connect(str(path))
            connectable = True
        except OSError as exc:
            error = str(exc)
        finally:
            probe.close()
    else:
        error = "path is not a Unix domain socket"
    return {
        "ok": is_sock and mode_ok and connectable,
        "path": str(path),
        "exists": True,
        "is_socket": is_sock,
        "mode": oct(mode),
        "expected_mode": oct(expected_mode),
        "connectable": connectable,
        "error": error,
    }


class CodingDoctor:
    """Runs non-destructive readiness checks for Phase 14 coding infrastructure."""

    def __init__(
        self,
        repo_root: Path | str = Path("."),
        *,
        runtime_dir: Path | str | None = None,
        template_path: Path | str | None = None,
        acp_socket_path: Path | str | None = None,
        version_runner: VersionRunner | None = None,
        inotify_path: Path | str = Path("/proc/sys/fs/inotify/max_user_watches"),
        coding_mcp_status: dict[str, Any] | None = None,
    ) -> None:
        self.repo_root = Path(repo_root)
        self.runtime_dir = (
            Path(runtime_dir) if runtime_dir is not None else (self.repo_root / "runtime")
        )
        self.template_path = (
            Path(template_path)
            if template_path is not None
            else (self.repo_root / "config" / "zed" / "settings.json")
        )
        self.acp_socket_path = (
            Path(acp_socket_path)
            if acp_socket_path is not None
            else (self.runtime_dir / "acp" / "assistant-acp.sock")
        )
        self._version_runner = version_runner or _default_version_runner
        self._inotify_path = Path(inotify_path)
        self._coding_mcp_status = coding_mcp_status

    def _probe_tool(self, tool_name: str, fallback_path: str | None = None) -> dict[str, Any]:
        resolved = shutil.which(tool_name)
        if resolved is None and fallback_path and Path(fallback_path).is_file():
            resolved = fallback_path
        if resolved is None:
            return {
                "ok": False,
                "path": fallback_path or tool_name,
                "version": None,
                "error": f"{tool_name} not found",
            }
        ok, version, err = self._version_runner([resolved, "--version"])
        return {
            "ok": ok,
            "path": resolved,
            "version": version,
            "error": err,
        }

    def _read_inotify_watches(self) -> dict[str, Any]:
        try:
            raw = self._inotify_path.read_text(encoding="utf-8").strip()
            value = int(raw)
        except (OSError, ValueError) as exc:
            return {"ok": False, "value": None, "error": str(exc)}
        return {"ok": value >= 65536, "value": value, "error": None}

    def check(self) -> dict[str, Any]:
        """Collect structured diagnostics across toolchain, sandbox, binaries, and Zed config."""
        bwrap = self._probe_tool("bwrap", "/usr/bin/bwrap")
        rustc = self._probe_tool("rustc")
        cargo = self._probe_tool("cargo")

        assistant_code = _check_binary(self.repo_root / "bin" / "assistant-code")
        assistant_acp = _check_binary(
            self.repo_root / "bin" / "assistant-acp",
            not_built_message="not built yet",
        )
        zed_launcher = _check_binary(
            self.repo_root / "bin" / "zed",
            not_built_message="missing launcher",
        )
        zed_bin = _check_binary(
            self.repo_root / "zed" / "bin" / "zed",
            not_built_message="not built yet",
        )
        zed_editor = _check_binary(
            self.repo_root / "zed" / "libexec" / "zed-editor",
            not_built_message="not built yet",
        )

        inotify = self._read_inotify_watches()
        acp_dir = _check_dir_mode(self.runtime_dir / "acp", expected_mode=0o700)
        acp_socket = _check_unix_socket(self.acp_socket_path, expected_mode=0o600)
        sandbox_cache = _check_dir_mode(self.runtime_dir / "sandbox-cache")

        zed_sync = ZedConfigSync(
            template_path=self.template_path,
            target_path=self.runtime_dir / "zed-data" / "config" / "settings.json",
        ).status()

        core_ok = bool(
            bwrap["ok"]
            and rustc["ok"]
            and cargo["ok"]
            and assistant_code["ok"]
            and assistant_acp["ok"]
            and inotify["ok"]
            and acp_dir["ok"]
            and acp_socket["ok"]
            and sandbox_cache["ok"]
            and zed_sync["ok"]
        )

        return {
            "ok": core_ok,
            "bwrap": bwrap,
            "rustc": rustc,
            "cargo": cargo,
            "assistant_code": assistant_code,
            "assistant_acp": assistant_acp,
            "acp_socket": acp_socket,
            "zed_launcher": zed_launcher,
            "zed_bin": zed_bin,
            "zed_editor": zed_editor,
            "inotify_max_user_watches": inotify,
            "runtime_acp_dir": acp_dir,
            "runtime_sandbox_cache_dir": sandbox_cache,
            "zed_settings_sync": zed_sync,
            "coding_mcp": self._coding_mcp_status,
        }
