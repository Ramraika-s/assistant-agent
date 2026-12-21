"""Structured diagnostics for Phase 14 coding sandbox, Rust binaries, and IPC socket."""

from __future__ import annotations

import json
import os
import shutil
import socket
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

VersionRunner = Callable[[list[str]], tuple[bool, str | None, str | None]]
IDE_EXTENSION_ID = "assistant-local.assistant-ide-agent"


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
        ipc_socket_path: Path | str | None = None,
        version_runner: VersionRunner | None = None,
        inotify_path: Path | str = Path("/proc/sys/fs/inotify/max_user_watches"),
        coding_mcp_status: dict[str, Any] | None = None,
    ) -> None:
        self.repo_root = Path(repo_root)
        self.runtime_dir = (
            Path(runtime_dir) if runtime_dir is not None else (self.repo_root / "runtime")
        )
        self.ipc_socket_path = (
            Path(ipc_socket_path)
            if ipc_socket_path is not None
            else (self.runtime_dir / "ipc" / "assistant-agent.sock")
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

    def _check_vscodium_binary(self) -> dict[str, Any]:
        codium_path = self.repo_root / "vscode" / "bin" / "codium"
        portable_data = self.repo_root / "vscode" / "data"
        has_portable_trap = portable_data.exists() or portable_data.is_symlink()
        base = _check_binary(codium_path, not_built_message="not installed")
        if has_portable_trap:
            return {
                **base,
                "ok": False,
                "status": "portable mode trap detected (./vscode/data/ must not exist)",
                "portable_data_trap": True,
                "portable_data_path": str(portable_data),
            }
        return {
            **base,
            "portable_data_trap": False,
            "portable_data_path": str(portable_data),
        }

    def _check_ide_proposed_api(self) -> dict[str, Any]:
        argv_path = self.runtime_dir / "vscode-data" / "argv.json"
        if not argv_path.exists():
            return {
                "ok": False,
                "path": str(argv_path),
                "status": "missing",
                "extension_id": IDE_EXTENSION_ID,
                "enabled": False,
            }
        try:
            raw = argv_path.read_text(encoding="utf-8")
            # Strip simple JSONC line comments while keeping valid JSON intact.
            cleaned = "\n".join(
                line for line in raw.splitlines() if not line.lstrip().startswith("//")
            )
            parsed = json.loads(cleaned)
        except (OSError, ValueError) as exc:
            return {
                "ok": False,
                "path": str(argv_path),
                "status": f"invalid JSON: {exc}",
                "extension_id": IDE_EXTENSION_ID,
                "enabled": False,
            }
        crash_disabled = isinstance(parsed, dict) and parsed.get("enable-crash-reporter") is False
        return {
            "ok": crash_disabled,
            "path": str(argv_path),
            "status": (
                "valid argv.json (crash reporting disabled)"
                if crash_disabled
                else "crash reporting not disabled in argv.json"
            ),
            "extension_id": IDE_EXTENSION_ID,
            "enabled": crash_disabled,
        }

    def _check_ide_extension(self) -> dict[str, Any]:
        ext_dir = self.runtime_dir / "vscode-extensions"
        if not ext_dir.is_dir():
            return {
                "ok": False,
                "path": str(ext_dir),
                "status": "extensions directory missing",
                "extension_id": IDE_EXTENSION_ID,
                "installed": False,
                "matches": [],
            }
        matches = sorted(
            entry.name
            for entry in ext_dir.iterdir()
            if entry.is_dir() and entry.name.startswith(f"{IDE_EXTENSION_ID}-")
        )
        installed = len(matches) > 0
        return {
            "ok": installed,
            "path": str(ext_dir),
            "status": "installed" if installed else "not installed",
            "extension_id": IDE_EXTENSION_ID,
            "installed": installed,
            "matches": matches,
        }

    def check(self) -> dict[str, Any]:
        """Collect structured diagnostics across toolchain, sandbox, binaries, and IPC socket."""
        bwrap = self._probe_tool("bwrap", "/usr/bin/bwrap")
        rustc = self._probe_tool("rustc")
        cargo = self._probe_tool("cargo")

        assistant_code = _check_binary(self.repo_root / "bin" / "assistant-code")

        inotify = self._read_inotify_watches()
        ipc_dir = _check_dir_mode(self.runtime_dir / "ipc", expected_mode=0o700)
        ipc_socket = _check_unix_socket(self.ipc_socket_path, expected_mode=0o600)
        sandbox_cache = _check_dir_mode(self.runtime_dir / "sandbox-cache")

        vscodium_binary = self._check_vscodium_binary()
        ide_launcher = _check_binary(
            self.repo_root / "bin" / "assistant-ide",
            not_built_message="not installed",
        )
        ide_proposed_api = self._check_ide_proposed_api()
        ide_extension = self._check_ide_extension()

        core_ok = bool(
            bwrap["ok"]
            and rustc["ok"]
            and cargo["ok"]
            and assistant_code["ok"]
            and inotify["ok"]
            and ipc_dir["ok"]
            and ipc_socket["ok"]
            and sandbox_cache["ok"]
        )
        ide_ok = bool(
            vscodium_binary["ok"]
            and ide_launcher["ok"]
            and ide_proposed_api["ok"]
            and ide_extension["ok"]
        )

        return {
            "ok": core_ok,
            "ide_ok": ide_ok,
            "bwrap": bwrap,
            "rustc": rustc,
            "cargo": cargo,
            "assistant_code": assistant_code,
            "ipc_socket": ipc_socket,
            "inotify_max_user_watches": inotify,
            "runtime_ipc_dir": ipc_dir,
            "runtime_sandbox_cache_dir": sandbox_cache,
            "coding_mcp": self._coding_mcp_status,
            "vscodium_binary": vscodium_binary,
            "ide_launcher": ide_launcher,
            "ide_proposed_api": ide_proposed_api,
            "ide_extension": ide_extension,
        }
