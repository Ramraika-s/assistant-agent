"""Safe KDE Plasma 6 Wayland, PipeWire, and power control tools."""

from __future__ import annotations

import os
import re
import secrets
import shlex
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from .validators import (
    strip_ansi,
    truncate_output,
    validate_audio_action,
    validate_audio_target,
    validate_clipboard_text,
    validate_muted_flag,
    validate_notify_body,
    validate_notify_timeout_ms,
    validate_notify_title,
    validate_notify_urgency,
    validate_power_profile,
    validate_screenshot_delay_seconds,
    validate_screenshot_mode,
    validate_screenshot_output_path,
    validate_volume_percent,
)

DEFAULT_TIMEOUT_SECONDS = 10
SCREENSHOT_TIMEOUT_SECONDS = 25
WL_COPY_TIMEOUT_SECONDS = 5

DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_SCREENSHOTS_DIR = DEFAULT_REPO_ROOT / "runtime" / "screenshots"

_ALLOWED_BINARIES = frozenset(
    {
        "wl-paste",
        "wl-copy",
        "wpctl",
        "spectacle",
        "powerprofilesctl",
        "kscreen-doctor",
        "notify-send",
    }
)

_WPCTL_VOLUME_RE = re.compile(r"Volume:\s*([0-9]+(?:\.[0-9]+)?)(?:\s+\[(MUTED)\])?")
_AUDIO_TARGET_IDS: dict[Literal["sink", "source"], str] = {
    "sink": "@DEFAULT_AUDIO_SINK@",
    "source": "@DEFAULT_AUDIO_SOURCE@",
}


@dataclass(frozen=True, slots=True)
class CommandResult:
    """Normalized subprocess execution outcome with truncated output."""

    argv: list[str]
    returncode: int | None
    stdout: str
    stderr: str
    truncated: bool
    raw_stdout_bytes: int
    raw_stdout_chars: int
    error: str | None = None


def _run_command(argv: list[str], *, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> CommandResult:
    """Run an allowlisted Wayland/KDE CLI command with shell=False and bounded output."""
    if not argv:
        raise ValueError("argv must be non-empty")
    binary_name = Path(argv[0]).name
    if binary_name not in _ALLOWED_BINARIES:
        raise ValueError(f"Executable {binary_name!r} is not in kde_wayland allowlist")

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
            raw_stdout_bytes=0,
            raw_stdout_chars=0,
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
            raw_stdout_bytes=len(out_raw.encode("utf-8")),
            raw_stdout_chars=len(out_raw),
            error=f"Command timed out after {timeout}s",
        )

    raw_out = proc.stdout or ""
    raw_err = proc.stderr or ""
    out, out_trunc = truncate_output(raw_out)
    err, err_trunc = truncate_output(raw_err)
    return CommandResult(
        argv=argv,
        returncode=proc.returncode,
        stdout=out,
        stderr=err,
        truncated=out_trunc or err_trunc,
        raw_stdout_bytes=len(raw_out.encode("utf-8")),
        raw_stdout_chars=len(raw_out),
    )


def _run_wl_copy(text: str, *, timeout: int = WL_COPY_TIMEOUT_SECONDS) -> CommandResult:
    """Write text to Wayland clipboard via wl-copy without open stdout/stderr pipes.

    wl-copy forks into the background to serve Wayland selection offers; using
    capture_output=True keeps pipes open and hangs until timeout.
    """
    argv = ["wl-copy"]
    try:
        proc = subprocess.run(
            argv,
            input=text,
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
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
            raw_stdout_bytes=0,
            raw_stdout_chars=0,
            error="Executable not found: wl-copy",
        )
    except subprocess.TimeoutExpired:
        return CommandResult(
            argv=argv,
            returncode=None,
            stdout="",
            stderr="",
            truncated=False,
            raw_stdout_bytes=0,
            raw_stdout_chars=0,
            error=f"Command timed out after {timeout}s",
        )

    return CommandResult(
        argv=argv,
        returncode=proc.returncode,
        stdout="",
        stderr="",
        truncated=False,
        raw_stdout_bytes=0,
        raw_stdout_chars=0,
    )


def _parse_wpctl_volume(stdout: str) -> tuple[float, int, bool] | None:
    match = _WPCTL_VOLUME_RE.search(stdout)
    if match is None:
        return None
    volume_float = float(match.group(1))
    volume_percent = round(volume_float * 100)
    muted = match.group(2) is not None
    return volume_float, volume_percent, muted


def _probe_audio_endpoint(target: Literal["sink", "source"]) -> dict[str, Any]:
    target_id = _AUDIO_TARGET_IDS[target]
    res = _run_command(["wpctl", "get-volume", target_id], timeout=5)
    if res.error is not None or res.returncode != 0:
        return {
            "available": False,
            "target": target_id,
            "volume_float": None,
            "volume_percent": None,
            "muted": None,
            "error": res.error or res.stderr.strip() or f"wpctl exited {res.returncode}",
        }
    parsed = _parse_wpctl_volume(res.stdout)
    if parsed is None:
        return {
            "available": False,
            "target": target_id,
            "volume_float": None,
            "volume_percent": None,
            "muted": None,
            "error": f"Unexpected wpctl output: {res.stdout.strip()!r}",
        }
    volume_float, volume_percent, muted = parsed
    return {
        "available": True,
        "target": target_id,
        "volume_float": volume_float,
        "volume_percent": volume_percent,
        "muted": muted,
    }


def audio_status() -> dict[str, Any]:
    """Query PipeWire default sink and source volume and mute status via wpctl."""
    sink = _probe_audio_endpoint("sink")
    source = _probe_audio_endpoint("source")
    return {
        "ok": bool(sink["available"] or source["available"]),
        "sink": sink,
        "source": source,
    }


def _probe_power_supply(base_dir: Path | None = None) -> dict[str, Any]:
    base = base_dir or Path("/sys/class/power_supply")
    if not base.is_dir():
        return {"available": False, "ac_online": None, "batteries": []}

    batteries: list[dict[str, Any]] = []
    ac_online: bool | None = None
    for entry in sorted(base.iterdir()):
        try:
            ptype = (entry / "type").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if ptype == "Mains":
            try:
                online = (entry / "online").read_text(encoding="utf-8").strip()
                ac_online = online == "1"
            except OSError:
                pass
        elif ptype == "Battery":
            bat: dict[str, Any] = {"name": entry.name}
            for field in ("status", "capacity"):
                try:
                    val = (entry / field).read_text(encoding="utf-8").strip()
                    bat[field] = int(val) if field == "capacity" and val.isdigit() else val
                except OSError:
                    pass
            batteries.append(bat)

    if not batteries and ac_online is None:
        return {"available": False, "ac_online": None, "batteries": []}
    return {"available": True, "ac_online": ac_online, "batteries": batteries}


def _probe_power_profile() -> dict[str, Any]:
    res = _run_command(["powerprofilesctl", "get"], timeout=5)
    if res.error is None and res.returncode == 0:
        profile = res.stdout.strip()
        if profile:
            return {"available": True, "active_profile": profile}
    return {
        "available": False,
        "active_profile": None,
        "error": res.error or res.stderr.strip() or f"powerprofilesctl exited {res.returncode}",
    }


def _probe_displays() -> dict[str, Any]:
    res = _run_command(["kscreen-doctor", "-o"], timeout=5)
    if res.error is not None or res.returncode != 0:
        return {
            "available": False,
            "outputs": [],
            "raw_output": "",
            "truncated": False,
            "error": res.error or res.stderr.strip() or f"kscreen-doctor exited {res.returncode}",
        }
    cleaned = strip_ansi(res.stdout)
    truncated_text, truncated = truncate_output(cleaned)
    outputs = [line.strip() for line in cleaned.splitlines() if line.strip().startswith("Output:")]
    return {
        "available": True,
        "outputs": outputs,
        "raw_output": truncated_text,
        "truncated": res.truncated or truncated,
    }


def display_and_session_info(*, power_supply_dir: Path | None = None) -> dict[str, Any]:
    """Return a structured Wayland/KDE session, power, battery, and display snapshot."""
    session = {
        "wayland_display": os.environ.get("WAYLAND_DISPLAY"),
        "xdg_session_type": os.environ.get("XDG_SESSION_TYPE"),
        "xdg_current_desktop": os.environ.get("XDG_CURRENT_DESKTOP"),
    }
    return {
        "ok": True,
        "session": session,
        "power_profile": _probe_power_profile(),
        "power_supply": _probe_power_supply(power_supply_dir),
        "displays": _probe_displays(),
    }


def desktop_notify(
    title: str,
    body: str,
    urgency: Literal["low", "normal", "critical"] = "normal",
    timeout_ms: int = 5000,
) -> dict[str, Any]:
    """Send a local KDE desktop notification via notify-send."""
    clean_title = validate_notify_title(title)
    clean_body = validate_notify_body(body)
    clean_urgency = validate_notify_urgency(urgency)
    clean_timeout_ms = validate_notify_timeout_ms(timeout_ms)

    argv = [
        "notify-send",
        "--app-name=assistant-agent",
        f"--urgency={clean_urgency}",
        f"--expire-time={clean_timeout_ms}",
        "--",
        clean_title,
        clean_body,
    ]
    res = _run_command(argv, timeout=5)
    return {
        "ok": res.error is None and res.returncode == 0,
        "urgency": clean_urgency,
        "timeout_ms": clean_timeout_ms,
        "argv": argv,
        "command_preview": shlex.join(argv),
        "exit_code": res.returncode,
        "stderr": res.stderr,
        "error": res.error,
    }


def clipboard_read(dry_run: bool = True) -> dict[str, Any]:
    """Read the current Wayland clipboard via wl-paste (metadata-only preview on dry_run)."""
    argv = ["wl-paste", "--no-newline"]
    command_preview = shlex.join(argv)
    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "requires_approval": True,
            "argv": argv,
            "command_preview": command_preview,
            "preview": (
                "Approval required to read the current Wayland clipboard via wl-paste "
                "(clipboard contents are not accessed during dry_run)."
            ),
        }

    res = _run_command(argv, timeout=5)
    stderr_lower = res.stderr.lower()
    if (
        res.error is None
        and res.returncode != 0
        and ("nothing is copied" in stderr_lower or "no selection" in stderr_lower)
    ):
        return {
            "ok": True,
            "dry_run": False,
            "empty": True,
            "text": "",
            "byte_length": 0,
            "char_length": 0,
            "truncated": False,
            "argv": argv,
            "exit_code": res.returncode,
        }

    ok = res.error is None and res.returncode == 0
    return {
        "ok": ok,
        "dry_run": False,
        "empty": ok and res.raw_stdout_bytes == 0,
        "text": res.stdout,
        "byte_length": res.raw_stdout_bytes,
        "char_length": res.raw_stdout_chars,
        "truncated": res.truncated,
        "argv": argv,
        "exit_code": res.returncode,
        "stderr": res.stderr,
        "error": res.error,
    }


def _redacted_clipboard_preview(text: str) -> str:
    if len(text) <= 24:
        return f"{text!r}"
    return f"{text[:24]!r}... [redacted, {len(text)} chars]"


def clipboard_write(text: str, dry_run: bool = True) -> dict[str, Any]:
    """Write text to the Wayland clipboard via wl-copy (preview by default)."""
    clean_text = validate_clipboard_text(text)
    char_length = len(clean_text)
    byte_length = len(clean_text.encode("utf-8"))
    argv = ["wl-copy"]
    command_preview = "wl-copy"

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "requires_approval": True,
            "argv": argv,
            "command_preview": command_preview,
            "char_length": char_length,
            "byte_length": byte_length,
            "preview": _redacted_clipboard_preview(clean_text),
        }

    res = _run_wl_copy(clean_text)
    return {
        "ok": res.error is None and res.returncode == 0,
        "dry_run": False,
        "argv": argv,
        "command_preview": command_preview,
        "char_length": char_length,
        "byte_length": byte_length,
        "exit_code": res.returncode,
        "error": res.error,
    }


def screenshot_capture(
    mode: Literal["active_window", "fullscreen"] = "active_window",
    delay_seconds: int = 0,
    dry_run: bool = True,
    *,
    screenshots_dir: Path | None = None,
) -> dict[str, Any]:
    """Capture a Wayland screenshot via KDE Spectacle into runtime/screenshots/."""
    clean_mode = validate_screenshot_mode(mode)
    clean_delay = validate_screenshot_delay_seconds(delay_seconds)
    delay_ms = clean_delay * 1000

    target_dir = (screenshots_dir or DEFAULT_SCREENSHOTS_DIR).resolve(strict=False)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    short_id = secrets.token_hex(4)
    planned_path = validate_screenshot_output_path(
        target_dir / f"shot_{timestamp}_{short_id}.png",
        target_dir,
    )

    mode_flag = "--activewindow" if clean_mode == "active_window" else "--fullscreen"
    argv = ["spectacle", "--background", "--nonotify", mode_flag]
    if delay_ms > 0:
        argv.extend(["--delay", str(delay_ms)])
    argv.extend(["--output", str(planned_path)])
    command_preview = shlex.join(argv)

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "requires_approval": True,
            "mode": clean_mode,
            "delay_seconds": clean_delay,
            "delay_ms": delay_ms,
            "path": str(planned_path),
            "argv": argv,
            "command_preview": command_preview,
        }

    target_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(target_dir, 0o700)
    verified_path = validate_screenshot_output_path(planned_path, target_dir)

    res = _run_command(argv, timeout=SCREENSHOT_TIMEOUT_SECONDS + clean_delay)
    if res.error is not None or res.returncode != 0:
        return {
            "ok": False,
            "dry_run": False,
            "path": str(verified_path),
            "size_bytes": 0,
            "mode": clean_mode,
            "delay_seconds": clean_delay,
            "argv": argv,
            "exit_code": res.returncode,
            "stderr": res.stderr,
            "error": res.error or f"spectacle exited with code {res.returncode}",
        }

    if verified_path.is_symlink() or not verified_path.is_file():
        return {
            "ok": False,
            "dry_run": False,
            "path": str(verified_path),
            "size_bytes": 0,
            "mode": clean_mode,
            "delay_seconds": clean_delay,
            "argv": argv,
            "error": "Screenshot output file was not created inside screenshots_dir",
        }

    size_bytes = verified_path.stat().st_size
    if size_bytes <= 0:
        return {
            "ok": False,
            "dry_run": False,
            "path": str(verified_path),
            "size_bytes": size_bytes,
            "mode": clean_mode,
            "delay_seconds": clean_delay,
            "argv": argv,
            "error": "Screenshot output file is empty",
        }

    return {
        "ok": True,
        "dry_run": False,
        "path": str(verified_path),
        "size_bytes": size_bytes,
        "mode": clean_mode,
        "delay_seconds": clean_delay,
        "argv": argv,
    }


def audio_set_control(
    action: Literal["set_volume", "toggle_mute", "set_mute"],
    target: Literal["sink", "source"] = "sink",
    volume_percent: int | None = None,
    muted: bool | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Adjust PipeWire volume or mute state via wpctl (preview by default)."""
    clean_action = validate_audio_action(action)
    clean_target = validate_audio_target(target)
    target_id = _AUDIO_TARGET_IDS[clean_target]

    if clean_action == "set_volume":
        clean_vol = validate_volume_percent(volume_percent)
        argv = ["wpctl", "set-volume", target_id, f"{clean_vol}%"]
    elif clean_action == "toggle_mute":
        argv = ["wpctl", "set-mute", target_id, "toggle"]
    else:
        clean_muted = validate_muted_flag(muted)
        argv = ["wpctl", "set-mute", target_id, "1" if clean_muted else "0"]

    command_preview = shlex.join(argv)
    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "requires_approval": True,
            "action": clean_action,
            "target": clean_target,
            "argv": argv,
            "command_preview": command_preview,
        }

    res = _run_command(argv, timeout=5)
    ok = res.error is None and res.returncode == 0
    return {
        "ok": ok,
        "dry_run": False,
        "action": clean_action,
        "target": clean_target,
        "argv": argv,
        "command_preview": command_preview,
        "exit_code": res.returncode,
        "stderr": res.stderr,
        "error": res.error,
        "audio_status": audio_status(),
    }


def power_profile_set(
    profile: Literal["power-saver", "balanced", "performance"],
    dry_run: bool = True,
) -> dict[str, Any]:
    """Set the active power-profiles-daemon profile via powerprofilesctl (preview by default)."""
    clean_profile = validate_power_profile(profile)
    argv = ["powerprofilesctl", "set", clean_profile]
    command_preview = shlex.join(argv)

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "requires_approval": True,
            "profile": clean_profile,
            "argv": argv,
            "command_preview": command_preview,
        }

    res = _run_command(argv, timeout=5)
    active = _probe_power_profile()
    return {
        "ok": res.error is None and res.returncode == 0,
        "dry_run": False,
        "requested_profile": clean_profile,
        "active_profile": active.get("active_profile"),
        "argv": argv,
        "command_preview": command_preview,
        "exit_code": res.returncode,
        "stderr": res.stderr,
        "error": res.error,
    }
