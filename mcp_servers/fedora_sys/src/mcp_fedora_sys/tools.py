"""Safe Fedora system inspection and pkexec action tools."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from .validators import (
    truncate_output,
    validate_disk_path,
    validate_dnf_action,
    validate_dnf_packages,
    validate_journal_lines,
    validate_journal_priority,
    validate_journal_since,
    validate_systemd_action,
    validate_systemd_scope,
    validate_systemd_unit,
)

DEFAULT_TIMEOUT_SECONDS = 15
DNF_TIMEOUT_SECONDS = 30
PKEXEC_TIMEOUT_SECONDS = 120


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
    """Run a command with shell=False, forbidding sudo and truncating outputs."""
    if not argv:
        raise ValueError("argv must be non-empty")
    if Path(argv[0]).name == "sudo":
        raise ValueError("sudo is forbidden; privileged actions must use pkexec")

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


def get_current_time() -> dict[str, Any]:
    """Return the current local system date, time, weekday, and timezone."""
    now_local = datetime.now().astimezone()
    now_utc = now_local.astimezone(UTC)
    raw_offset = now_local.strftime("%z")
    utc_offset = f"{raw_offset[:3]}:{raw_offset[3:]}" if len(raw_offset) == 5 else raw_offset
    return {
        "ok": True,
        "local_iso": now_local.isoformat(timespec="seconds"),
        "local_human": now_local.strftime("%A, %B %d, %Y %H:%M:%S %Z"),
        "date": now_local.strftime("%Y-%m-%d"),
        "weekday": now_local.strftime("%A"),
        "time": now_local.strftime("%H:%M:%S"),
        "timezone": now_local.tzname() or utc_offset,
        "utc_offset": utc_offset,
        "utc_iso": now_utc.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "unix_epoch": int(now_local.timestamp()),
    }


def _extract_active_line(output: str) -> str | None:
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("Active:"):
            return stripped.removeprefix("Active:").strip()
    return None


def systemd_status(
    unit: str,
    scope: Literal["system", "user"] = "system",
) -> dict[str, Any]:
    """Inspect status of a systemd unit (system or user scope)."""
    clean_unit = validate_systemd_unit(unit)
    clean_scope = validate_systemd_scope(scope)

    argv = ["systemctl"]
    if clean_scope == "user":
        argv.append("--user")
    argv.extend(["status", clean_unit, "--no-pager", "--lines=20"])

    res = _run_command(argv)
    if res.error is not None:
        return {
            "ok": False,
            "unit": clean_unit,
            "scope": clean_scope,
            "state": "error",
            "exit_code": res.returncode,
            "active_summary": None,
            "stdout": res.stdout,
            "stderr": res.stderr,
            "truncated": res.truncated,
            "error": res.error,
        }

    if res.returncode == 0:
        state = "active"
        ok = True
    elif res.returncode == 3:
        state = "inactive"
        ok = True
    elif res.returncode == 4:
        state = "not_found"
        ok = False
    else:
        state = "error"
        ok = False

    return {
        "ok": ok,
        "unit": clean_unit,
        "scope": clean_scope,
        "state": state,
        "exit_code": res.returncode,
        "active_summary": _extract_active_line(res.stdout),
        "stdout": res.stdout,
        "stderr": res.stderr,
        "truncated": res.truncated,
    }


def journalctl_query(
    unit: str | None = None,
    scope: Literal["system", "user"] = "system",
    lines: int = 50,
    since: str | None = None,
    priority: str | None = None,
) -> dict[str, Any]:
    """Query bounded systemd journal logs."""
    clean_scope = validate_systemd_scope(scope)
    clean_lines = validate_journal_lines(lines)
    clean_unit = validate_systemd_unit(unit) if unit is not None else None
    clean_since = validate_journal_since(since)
    clean_priority = validate_journal_priority(priority)

    argv = ["journalctl", "--no-pager", "-n", str(clean_lines)]
    if clean_scope == "user":
        argv.append("--user")
    if clean_unit is not None:
        argv.extend(["-u", clean_unit])
    if clean_since is not None:
        argv.append(f"--since={clean_since}")
    if clean_priority is not None:
        argv.extend(["-p", clean_priority])

    res = _run_command(argv)
    ok = res.error is None and res.returncode == 0
    return {
        "ok": ok,
        "scope": clean_scope,
        "unit": clean_unit,
        "lines": clean_lines,
        "since": clean_since,
        "priority": clean_priority,
        "exit_code": res.returncode,
        "stdout": res.stdout,
        "stderr": res.stderr,
        "truncated": res.truncated,
        "error": res.error,
    }


def dnf_check_update() -> dict[str, Any]:
    """Check available dnf5 package updates using local cache only."""
    argv = ["dnf5", "check-update", "--cacheonly", "-q"]
    res = _run_command(argv, timeout=DNF_TIMEOUT_SECONDS)

    if res.error is not None:
        return {
            "ok": False,
            "status": "error",
            "updates_available": None,
            "update_count": 0,
            "updates": [],
            "exit_code": res.returncode,
            "stdout": res.stdout,
            "stderr": res.stderr,
            "truncated": res.truncated,
            "error": res.error,
        }

    if res.returncode == 0:
        return {
            "ok": True,
            "status": "up_to_date",
            "updates_available": False,
            "update_count": 0,
            "updates": [],
            "exit_code": 0,
            "stdout": res.stdout,
            "stderr": res.stderr,
            "truncated": res.truncated,
        }

    if res.returncode == 100:
        updates = [line.strip() for line in res.stdout.splitlines() if line.strip()]
        return {
            "ok": True,
            "status": "updates_available",
            "updates_available": True,
            "update_count": len(updates),
            "updates": updates,
            "exit_code": 100,
            "stdout": res.stdout,
            "stderr": res.stderr,
            "truncated": res.truncated,
        }

    stderr_lower = res.stderr.lower()
    status = (
        "cache_unavailable"
        if ("cache" in stderr_lower or "makecache" in stderr_lower or "metadata" in stderr_lower)
        else "error"
    )
    return {
        "ok": False,
        "status": status,
        "updates_available": None,
        "update_count": 0,
        "updates": [],
        "exit_code": res.returncode,
        "stdout": res.stdout,
        "stderr": res.stderr,
        "truncated": res.truncated,
    }


def disk_usage(path: str = "/") -> dict[str, Any]:
    """Inspect filesystem disk usage for a path."""
    clean_path = validate_disk_path(path)
    usage = shutil.disk_usage(clean_path)
    gib = 1024**3
    total_gib = round(usage.total / gib, 2)
    used_gib = round(usage.used / gib, 2)
    free_gib = round(usage.free / gib, 2)
    percent_used = round((usage.used / usage.total) * 100.0, 2) if usage.total > 0 else 0.0

    df_res = _run_command(["df", "-hT", "--", clean_path])
    return {
        "ok": True,
        "path": clean_path,
        "total_bytes": usage.total,
        "used_bytes": usage.used,
        "free_bytes": usage.free,
        "total_gib": total_gib,
        "used_gib": used_gib,
        "free_gib": free_gib,
        "percent_used": percent_used,
        "df_summary": df_res.stdout.strip() if df_res.returncode == 0 else None,
        "truncated": df_res.truncated,
    }


def _probe_meminfo() -> dict[str, Any] | None:
    try:
        raw = Path("/proc/meminfo").read_text(encoding="utf-8")
    except OSError:
        return None
    values_kib: dict[str, int] = {}
    for line in raw.splitlines():
        if ":" not in line:
            continue
        key, rest = line.split(":", 1)
        parts = rest.strip().split()
        if parts and parts[0].isdigit():
            values_kib[key] = int(parts[0])

    mem_total = values_kib.get("MemTotal")
    mem_avail = values_kib.get("MemAvailable")
    swap_total = values_kib.get("SwapTotal")
    swap_free = values_kib.get("SwapFree")
    if mem_total is None or mem_avail is None:
        return None

    kib_to_gib = 1024 * 1024
    mem_used = max(0, mem_total - mem_avail)
    result: dict[str, Any] = {
        "total_gib": round(mem_total / kib_to_gib, 2),
        "available_gib": round(mem_avail / kib_to_gib, 2),
        "used_gib": round(mem_used / kib_to_gib, 2),
    }
    if swap_total is not None and swap_free is not None:
        result["swap_total_gib"] = round(swap_total / kib_to_gib, 2)
        result["swap_used_gib"] = round(max(0, swap_total - swap_free) / kib_to_gib, 2)
    return result


def _probe_load_and_uptime() -> tuple[dict[str, float] | None, float | None]:
    load_avg: dict[str, float] | None = None
    try:
        l1, l5, l15 = os.getloadavg()
        load_avg = {"1m": round(l1, 2), "5m": round(l5, 2), "15m": round(l15, 2)}
    except OSError:
        pass

    uptime_seconds: float | None = None
    try:
        uptime_raw = Path("/proc/uptime").read_text(encoding="utf-8").split()[0]
        uptime_seconds = round(float(uptime_raw), 1)
    except (OSError, ValueError, IndexError):
        pass

    return load_avg, uptime_seconds


def _probe_power_supply() -> dict[str, Any] | None:
    base = Path("/sys/class/power_supply")
    if not base.is_dir():
        return None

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
        return None
    return {"ac_online": ac_online, "batteries": batteries}


def _probe_power_profile() -> str | None:
    res = _run_command(["powerprofilesctl", "get"], timeout=5)
    if res.error is None and res.returncode == 0:
        val = res.stdout.strip()
        return val or None
    return None


def _probe_network_devices() -> list[dict[str, str]] | None:
    res = _run_command(
        ["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"],
        timeout=5,
    )
    if res.error is not None or res.returncode != 0:
        return None
    devices: list[dict[str, str]] = []
    for line in res.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split(":", 3)
        if len(parts) == 4:
            devices.append(
                {
                    "device": parts[0],
                    "type": parts[1],
                    "state": parts[2],
                    "connection": parts[3],
                }
            )
    return devices


def system_health() -> dict[str, Any]:
    """Return a structured local host health snapshot (RAM, load, power, network)."""
    load_average, uptime_seconds = _probe_load_and_uptime()
    snapshot: dict[str, Any] = {"ok": True}

    memory = _probe_meminfo()
    if memory is not None:
        snapshot["memory"] = memory
    if load_average is not None:
        snapshot["load_average"] = load_average
    if uptime_seconds is not None:
        snapshot["uptime_seconds"] = uptime_seconds

    power = _probe_power_supply()
    if power is not None:
        snapshot["power"] = power

    power_profile = _probe_power_profile()
    if power_profile is not None:
        snapshot["power_profile"] = power_profile

    network_devices = _probe_network_devices()
    if network_devices is not None:
        snapshot["network_devices"] = network_devices

    return snapshot


def systemd_user_action(
    unit: str,
    action: Literal["start", "stop", "restart"],
    dry_run: bool = True,
) -> dict[str, Any]:
    """Start, stop, or restart a systemd --user unit (Tier 1, dry_run=True default)."""
    clean_unit = validate_systemd_unit(unit)
    clean_action = validate_systemd_action(action)
    argv = ["systemctl", "--user", clean_action, clean_unit]
    command_preview = shlex.join(argv)

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "requires_pkexec": False,
            "unit": clean_unit,
            "action": clean_action,
            "argv": argv,
            "command_preview": command_preview,
        }

    res = _run_command(argv)
    return {
        "ok": res.error is None and res.returncode == 0,
        "dry_run": False,
        "requires_pkexec": False,
        "unit": clean_unit,
        "action": clean_action,
        "argv": argv,
        "command_preview": command_preview,
        "exit_code": res.returncode,
        "stdout": res.stdout,
        "stderr": res.stderr,
        "truncated": res.truncated,
        "error": res.error,
    }


def systemd_system_action(
    unit: str,
    action: Literal["start", "stop", "restart"],
    dry_run: bool = True,
) -> dict[str, Any]:
    """Start, stop, or restart a system systemd unit via pkexec (Tier 2, dry_run=True default)."""
    clean_unit = validate_systemd_unit(unit)
    clean_action = validate_systemd_action(action)
    argv = ["pkexec", "systemctl", clean_action, clean_unit]
    command_preview = shlex.join(argv)

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "requires_pkexec": True,
            "unit": clean_unit,
            "action": clean_action,
            "argv": argv,
            "command_preview": command_preview,
        }

    res = _run_command(argv, timeout=PKEXEC_TIMEOUT_SECONDS)
    return {
        "ok": res.error is None and res.returncode == 0,
        "dry_run": False,
        "requires_pkexec": True,
        "unit": clean_unit,
        "action": clean_action,
        "argv": argv,
        "command_preview": command_preview,
        "exit_code": res.returncode,
        "stdout": res.stdout,
        "stderr": res.stderr,
        "truncated": res.truncated,
        "error": res.error,
    }


def dnf_install_upgrade(
    action: Literal["install", "upgrade"] = "upgrade",
    packages: list[str] | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Install or upgrade packages via pkexec dnf5 (Tier 2, dry_run=True default)."""
    clean_action = validate_dnf_action(action)
    clean_packages = validate_dnf_packages(packages, required=(clean_action == "install"))
    argv = ["pkexec", "dnf5", clean_action, "-y", *clean_packages]
    command_preview = shlex.join(argv)

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "requires_pkexec": True,
            "action": clean_action,
            "packages": clean_packages,
            "argv": argv,
            "command_preview": command_preview,
        }

    res = _run_command(argv, timeout=PKEXEC_TIMEOUT_SECONDS)
    return {
        "ok": res.error is None and res.returncode == 0,
        "dry_run": False,
        "requires_pkexec": True,
        "action": clean_action,
        "packages": clean_packages,
        "argv": argv,
        "command_preview": command_preview,
        "exit_code": res.returncode,
        "stdout": res.stdout,
        "stderr": res.stderr,
        "truncated": res.truncated,
        "error": res.error,
    }
