#!/usr/bin/env python3
"""Read-only single-command diagnostic tool for the assistant-agent local stack."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import stat
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RUNTIME_DIR = REPO_ROOT / "runtime"
EXPECTED_SERVICES: tuple[str, ...] = (
    "assistant-agent-llm.service",
    "assistant-agent-searxng.service",
    "assistant-agent-daemon.service",
    "assistant-agent-krunner.service",
    "assistant-agent-tray.service",
)
EXPECTED_PORTS: tuple[str, ...] = ("8080", "8787", "8888")
EXPECTED_MCP_SERVERS: frozenset[str] = frozenset(
    {"fedora_sys", "dev_ops", "web_search", "files_rag", "browser", "kde_wayland"}
)
EXPECTED_LLAMA_SWAP_MODELS: frozenset[str] = frozenset(
    {"primary", "fast", "vision", "embed"}
)
LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "::1"})

RunCmdFn = Callable[
    [list[str], dict[str, str] | None], subprocess.CompletedProcess[str]
]
HttpGetFn = Callable[[str, dict[str, str] | None, float], tuple[int, bytes]]


def _make_result(
    name: str,
    status: str,
    summary: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "name": name,
        "status": status,
        "summary": summary,
        "details": details or {},
    }


def _default_run_cmd(
    args: list[str],
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        env=env,
        text=True,
        capture_output=True,
        timeout=15,
        check=False,
    )


def _default_http_get(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: float = 5.0,
) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def check_systemd_services(
    *,
    run_cmd: RunCmdFn = _default_run_cmd,
) -> dict[str, Any]:
    """Verify all 5 assistant-agent systemd --user units are active and report memory."""
    try:
        proc = run_cmd(
            [
                "systemctl",
                "--user",
                "show",
                *EXPECTED_SERVICES,
                "-p",
                "Id",
                "-p",
                "ActiveState",
                "-p",
                "MemoryCurrent",
            ],
            None,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return _make_result("systemd_services", "fail", f"systemctl failed: {exc}")

    if proc.returncode != 0:
        err = proc.stderr.strip() or f"exit {proc.returncode}"
        return _make_result(
            "systemd_services", "fail", f"systemctl --user show failed: {err}"
        )

    services: dict[str, dict[str, Any]] = {}
    for block in proc.stdout.strip().split("\n\n"):
        kv: dict[str, str] = {}
        for line in block.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                kv[k.strip()] = v.strip()
        unit_id = kv.get("Id")
        if not unit_id:
            continue
        mem_raw = kv.get("MemoryCurrent", "")
        mem_mib: float | None = None
        if mem_raw.isdigit():
            mem_bytes = int(mem_raw)
            if mem_bytes < (1 << 60):
                mem_mib = round(mem_bytes / (1024 * 1024), 1)
        services[unit_id] = {
            "active_state": kv.get("ActiveState", "unknown"),
            "memory_mib": mem_mib,
        }

    inactive = [
        name
        for name in EXPECTED_SERVICES
        if services.get(name, {}).get("active_state") != "active"
    ]
    total_mib = round(
        sum(
            float(info["memory_mib"])
            for info in services.values()
            if info.get("memory_mib") is not None
        ),
        1,
    )
    if inactive:
        return _make_result(
            "systemd_services",
            "fail",
            f"Inactive/missing services: {', '.join(inactive)}",
            {"services": services, "inactive": inactive},
        )
    return _make_result(
        "systemd_services",
        "pass",
        f"5/5 active (total {total_mib} MiB)",
        {"services": services, "total_memory_mib": total_mib},
    )


def _split_host_port(addr: str) -> tuple[str, str] | None:
    if ":" not in addr:
        return None
    host_raw, port = addr.rsplit(":", 1)
    host = host_raw.strip("[]")
    if "%" in host:
        host = host.split("%", 1)[0]
    return host, port


def parse_loopback_sockets(ss_output: str) -> dict[str, Any]:
    """Parse `ss -tlnH` output for ports 8080, 8787, 8888 and enforce loopback-only."""
    listeners: dict[str, list[str]] = {port: [] for port in EXPECTED_PORTS}
    non_loopback: list[str] = []

    for line in ss_output.splitlines():
        cols = line.split()
        if len(cols) < 4:
            continue
        local_addr = cols[3]
        parsed = _split_host_port(local_addr)
        if parsed is None:
            continue
        host, port = parsed
        if port not in listeners:
            continue
        listeners[port].append(local_addr)
        if host not in LOOPBACK_HOSTS:
            non_loopback.append(local_addr)

    missing = [port for port in EXPECTED_PORTS if not listeners[port]]
    if non_loopback:
        return _make_result(
            "loopback_sockets",
            "fail",
            f"Non-loopback listener detected: {', '.join(non_loopback)}",
            {"listeners": listeners, "non_loopback": non_loopback, "missing": missing},
        )
    if missing:
        return _make_result(
            "loopback_sockets",
            "fail",
            f"Missing required loopback listeners on ports: {', '.join(missing)}",
            {"listeners": listeners, "non_loopback": [], "missing": missing},
        )
    return _make_result(
        "loopback_sockets",
        "pass",
        "127.0.0.1:{8080,8787,8888} listening strictly on loopback",
        {"listeners": listeners},
    )


def check_loopback_sockets(
    *,
    run_cmd: RunCmdFn = _default_run_cmd,
) -> dict[str, Any]:
    """Run `ss -tlnH` and verify ports 8080, 8787, 8888 are loopback-only."""
    try:
        proc = run_cmd(["ss", "-tlnH"], None)
    except (OSError, subprocess.SubprocessError) as exc:
        return _make_result("loopback_sockets", "fail", f"ss failed: {exc}")
    if proc.returncode != 0:
        return _make_result(
            "loopback_sockets",
            "fail",
            f"ss -tlnH exited {proc.returncode}: {proc.stderr.strip()}",
        )
    return parse_loopback_sockets(proc.stdout)


def check_token_file(token_path: Path) -> tuple[bool, str | None, str]:
    """Validate runtime/daemon.token existence and strict 0600 permissions."""
    if not token_path.is_file():
        return False, None, f"Missing token file: {token_path}"
    mode = stat.S_IMODE(token_path.stat().st_mode)
    if mode != 0o600:
        return (
            False,
            None,
            f"Insecure token permissions {mode:04o} on {token_path} (expected 0600)",
        )
    token = token_path.read_text(encoding="utf-8").strip()
    if not token:
        return False, None, f"Empty token file: {token_path}"
    return True, token, "0600"


def check_daemon_health_and_auth(
    runtime_dir: Path,
    *,
    http_get: HttpGetFn = _default_http_get,
) -> dict[str, Any]:
    """Verify daemon /health (6 MCPs + LLM) and bearer auth enforcement (401/200)."""
    token_path = runtime_dir / "daemon.token"
    ok_tok, token, tok_msg = check_token_file(token_path)
    if not ok_tok or token is None:
        return _make_result(
            "daemon_health_and_auth", "fail", tok_msg, {"token_path": str(token_path)}
        )

    try:
        h_status, h_body = http_get("http://127.0.0.1:8787/health", None, 5.0)
        unauth_status, _ = http_get("http://127.0.0.1:8787/audit?limit=1", None, 5.0)
        auth_status, _ = http_get(
            "http://127.0.0.1:8787/audit?limit=1",
            {"Authorization": f"Bearer {token}"},
            5.0,
        )
    except (OSError, urllib.error.URLError) as exc:
        return _make_result(
            "daemon_health_and_auth", "fail", f"Daemon unreachable: {exc}"
        )

    if h_status != 200:
        return _make_result(
            "daemon_health_and_auth", "fail", f"/health returned HTTP {h_status}"
        )

    try:
        health = json.loads(h_body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        return _make_result(
            "daemon_health_and_auth", "fail", f"Invalid /health JSON: {exc}"
        )

    llm_ok = health.get("llm_reachable") is True
    mcp_servers = health.get("mcp_servers") or {}
    missing_mcps = sorted(EXPECTED_MCP_SERVERS - set(mcp_servers.keys()))
    empty_mcps = sorted(
        k for k, v in mcp_servers.items() if not isinstance(v, int) or v <= 0
    )

    failures: list[str] = []
    if not llm_ok:
        failures.append("llm_reachable is false")
    if missing_mcps:
        failures.append(f"missing MCPs: {', '.join(missing_mcps)}")
    if empty_mcps:
        failures.append(f"0-tool MCPs: {', '.join(empty_mcps)}")
    if unauth_status != 401:
        failures.append(
            f"unauthenticated /audit returned {unauth_status} (expected 401)"
        )
    if auth_status != 200:
        failures.append(f"authenticated /audit returned {auth_status} (expected 200)")

    details = {
        "token_mode": tok_msg,
        "llm_reachable": llm_ok,
        "mcp_servers": mcp_servers,
        "unauth_audit_status": unauth_status,
        "auth_audit_status": auth_status,
    }
    if failures:
        return _make_result(
            "daemon_health_and_auth", "fail", "; ".join(failures), details
        )

    total_tools = sum(int(v) for v in mcp_servers.values())
    return _make_result(
        "daemon_health_and_auth",
        "pass",
        f"6 MCPs ({total_tools} tools), token 0600, auth 401/200 OK",
        details,
    )


def check_llm_router(
    *,
    http_get: HttpGetFn = _default_http_get,
) -> dict[str, Any]:
    """Verify llama-swap on 127.0.0.1:8080 exposes all expected local models."""
    try:
        status, body = http_get("http://127.0.0.1:8080/v1/models", None, 5.0)
    except (OSError, urllib.error.URLError) as exc:
        return _make_result("llm_router", "fail", f"llama-swap unreachable: {exc}")

    if status != 200:
        return _make_result("llm_router", "fail", f"/v1/models returned HTTP {status}")

    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        return _make_result("llm_router", "fail", f"Invalid /v1/models JSON: {exc}")

    model_states: dict[str, str] = {}
    for item in payload.get("data") or []:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            st = (item.get("status") or {}).get("value", "unknown")
            model_states[item["id"]] = str(st)

    missing = sorted(EXPECTED_LLAMA_SWAP_MODELS - set(model_states.keys()))
    if missing:
        return _make_result(
            "llm_router",
            "fail",
            f"Missing llama-swap models: {', '.join(missing)}",
            {"models": model_states, "missing": missing},
        )
    loaded = [m for m, st in model_states.items() if st == "loaded"]
    loaded_note = f"loaded: {', '.join(loaded)}" if loaded else "all idle-unloaded"
    return _make_result(
        "llm_router",
        "pass",
        f"{len(model_states)} models registered ({loaded_note})",
        {"models": model_states},
    )


def check_searxng(
    *,
    http_get: HttpGetFn = _default_http_get,
) -> dict[str, Any]:
    """Verify local SearXNG container responds HTTP 200 on 127.0.0.1:8888."""
    try:
        status, _ = http_get("http://127.0.0.1:8888/", None, 5.0)
    except (OSError, urllib.error.URLError) as exc:
        return _make_result("searxng", "fail", f"SearXNG unreachable: {exc}")
    if status != 200:
        return _make_result("searxng", "fail", f"SearXNG / returned HTTP {status}")
    return _make_result("searxng", "pass", "HTTP 200 on 127.0.0.1:8888")


def _ro_sqlite_quick_check(db_path: Path) -> str:
    uri = f"{db_path.resolve(strict=False).as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        rows = conn.execute("PRAGMA quick_check;").fetchall()
    finally:
        conn.close()
    if len(rows) == 1 and rows[0][0] == "ok":
        return "ok"
    return "; ".join(str(r[0]) for r in rows) or "failed"


def check_sqlite_and_backups(
    runtime_dir: Path,
    *,
    max_backup_age_days: int = 14,
) -> dict[str, Any]:
    """Run read-only PRAGMA quick_check and check backup freshness & artifact perms."""
    db_details: dict[str, Any] = {}
    failures: list[str] = []
    warnings: list[str] = []

    main_db = runtime_dir / "assistant_agent.db"
    if not main_db.is_file():
        failures.append(f"Missing {main_db}")
    else:
        for db_name in ("assistant_agent.db", "files_rag.db"):
            db_path = runtime_dir / db_name
            if not db_path.is_file():
                continue
            wal_path = runtime_dir / f"{db_name}-wal"
            try:
                qc = _ro_sqlite_quick_check(db_path)
            except sqlite3.Error as exc:
                qc = f"error: {exc}"
            if qc != "ok":
                failures.append(f"{db_name} quick_check={qc}")
            db_details[db_name] = {
                "size_bytes": db_path.stat().st_size,
                "wal_bytes": wal_path.stat().st_size if wal_path.is_file() else 0,
                "quick_check": qc,
            }

    artifacts_dir = runtime_dir / "browser-artifacts"
    artifacts_info: dict[str, Any] = {"exists": artifacts_dir.is_dir(), "mode": None}
    if artifacts_dir.is_dir():
        mode = stat.S_IMODE(artifacts_dir.stat().st_mode)
        artifacts_info["mode"] = f"{mode:04o}"
        if mode != 0o700:
            warnings.append(f"browser-artifacts mode {mode:04o} != 0700")

    backups_root = runtime_dir / "backups"
    backup_dirs = (
        sorted(
            (
                p
                for p in backups_root.iterdir()
                if not p.is_symlink() and p.is_dir() and p.name.startswith("backup_")
            ),
            key=lambda p: p.name,
            reverse=True,
        )
        if backups_root.is_dir()
        else []
    )

    latest_name: str | None = None
    latest_utc: str | None = None
    age_days: float | None = None
    if not backup_dirs:
        warnings.append("0 backups found in runtime/backups/")
    else:
        latest_dir = backup_dirs[0]
        latest_name = latest_dir.name
        manifest_path = latest_dir / "manifest.json"
        if manifest_path.is_file():
            try:
                latest_utc = json.loads(manifest_path.read_text(encoding="utf-8")).get(
                    "created_at_utc"
                )
            except (OSError, ValueError):
                latest_utc = None
        if isinstance(latest_utc, str):
            try:
                dt = datetime.fromisoformat(latest_utc)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=UTC)
                age_days = round((datetime.now(UTC) - dt).total_seconds() / 86400.0, 2)
                if age_days > max_backup_age_days:
                    warnings.append(
                        f"latest backup is {age_days}d old (> {max_backup_age_days}d)"
                    )
            except ValueError:
                pass

    details = {
        "databases": db_details,
        "browser_artifacts": artifacts_info,
        "backups_count": len(backup_dirs),
        "latest_backup": latest_name,
        "latest_backup_utc": latest_utc,
        "latest_backup_age_days": age_days,
    }
    if failures:
        return _make_result("sqlite_and_backups", "fail", "; ".join(failures), details)
    if warnings:
        return _make_result("sqlite_and_backups", "warn", "; ".join(warnings), details)
    return _make_result(
        "sqlite_and_backups",
        "pass",
        f"quick_check ok; {len(backup_dirs)} backup(s), latest {latest_name}",
        details,
    )


def parse_host_resources(meminfo_text: str, drm_root: Path) -> dict[str, Any]:
    """Parse /proc/meminfo and AMD DRM VRAM/GTT sysfs counters."""
    mem_kb: dict[str, int] = {}
    for line in meminfo_text.splitlines():
        if ":" not in line:
            continue
        key, rest = line.split(":", 1)
        parts = rest.strip().split()
        if parts and parts[0].isdigit():
            mem_kb[key.strip()] = int(parts[0])

    total_gib = round(mem_kb.get("MemTotal", 0) / (1024 * 1024), 2)
    avail_gib = round(mem_kb.get("MemAvailable", 0) / (1024 * 1024), 2)

    vram_used_mib: float | None = None
    vram_total_mib: float | None = None
    gtt_used_mib: float | None = None
    gtt_total_mib: float | None = None
    vram_card: str | None = None

    if drm_root.is_dir():
        for card_dir in sorted(drm_root.glob("card*")):
            dev_dir = card_dir / "device"
            used_file = dev_dir / "mem_info_vram_used"
            total_file = dev_dir / "mem_info_vram_total"
            if used_file.is_file() and total_file.is_file():
                try:
                    vram_used_mib = round(
                        int(used_file.read_text(encoding="utf-8").strip())
                        / (1024 * 1024),
                        1,
                    )
                    vram_total_mib = round(
                        int(total_file.read_text(encoding="utf-8").strip())
                        / (1024 * 1024),
                        1,
                    )
                    vram_card = card_dir.name
                    gtt_used_file = dev_dir / "mem_info_gtt_used"
                    gtt_total_file = dev_dir / "mem_info_gtt_total"
                    if gtt_used_file.is_file() and gtt_total_file.is_file():
                        gtt_used_mib = round(
                            int(gtt_used_file.read_text(encoding="utf-8").strip())
                            / (1024 * 1024),
                            1,
                        )
                        gtt_total_mib = round(
                            int(gtt_total_file.read_text(encoding="utf-8").strip())
                            / (1024 * 1024),
                            1,
                        )
                    break
                except (OSError, ValueError):
                    continue

    vram_str = (
        f"VRAM {vram_used_mib}/{vram_total_mib} MiB ({vram_card})"
        if vram_used_mib is not None and vram_total_mib is not None
        else "VRAM unavailable"
    )
    gtt_str = (
        f", GTT {gtt_used_mib}/{gtt_total_mib} MiB"
        if gtt_used_mib is not None and gtt_total_mib is not None
        else ""
    )
    status = "warn" if total_gib > 0 and avail_gib < 2.0 else "pass"
    return _make_result(
        "host_resources",
        status,
        f"RAM {avail_gib}/{total_gib} GiB free; {vram_str}{gtt_str}",
        {
            "ram_total_gib": total_gib,
            "ram_available_gib": avail_gib,
            "vram_available": vram_used_mib is not None,
            "vram_card": vram_card,
            "vram_used_mib": vram_used_mib,
            "vram_total_mib": vram_total_mib,
            "gtt_used_mib": gtt_used_mib,
            "gtt_total_mib": gtt_total_mib,
        },
    )


def check_host_resources() -> dict[str, Any]:
    """Read /proc/meminfo and /sys/class/drm for host RAM and iGPU VRAM usage."""
    try:
        meminfo_text = Path("/proc/meminfo").read_text(encoding="utf-8")
    except OSError as exc:
        return _make_result(
            "host_resources", "warn", f"Failed to read /proc/meminfo: {exc}"
        )
    return parse_host_resources(meminfo_text, Path("/sys/class/drm"))


def check_kde_dbus(
    *,
    skip: bool = False,
    run_cmd: RunCmdFn = _default_run_cmd,
) -> dict[str, Any]:
    """Verify KRunner and Tray D-Bus interfaces on the user session bus."""
    if skip:
        return _make_result(
            "kde_dbus", "pass", "Skipped (--no-dbus)", {"skipped": True}
        )

    user_bus = Path(f"/run/user/{os.getuid()}/bus")
    dbus_addr = (
        f"unix:path={user_bus}"
        if user_bus.exists()
        else (os.environ.get("DBUS_SESSION_BUS_ADDRESS") or f"unix:path={user_bus}")
    )
    env = {**os.environ, "DBUS_SESSION_BUS_ADDRESS": dbus_addr}

    try:
        krunner_proc = run_cmd(
            [
                "busctl",
                "--user",
                "introspect",
                "org.assistantagent.KRunner",
                "/KRunner",
                "org.kde.krunner1",
            ],
            env,
        )
        tray_status_proc = run_cmd(
            [
                "busctl",
                "--user",
                "get-property",
                "org.assistantagent.Tray",
                "/StatusNotifierItem",
                "org.kde.StatusNotifierItem",
                "Status",
            ],
            env,
        )
        tray_tip_proc = run_cmd(
            [
                "busctl",
                "--user",
                "get-property",
                "org.assistantagent.Tray",
                "/StatusNotifierItem",
                "org.kde.StatusNotifierItem",
                "ToolTip",
            ],
            env,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return _make_result("kde_dbus", "fail", f"busctl failed: {exc}")

    if krunner_proc.returncode != 0:
        return _make_result(
            "kde_dbus",
            "fail",
            f"KRunner D-Bus unreachable: {krunner_proc.stderr.strip()}",
        )
    if tray_status_proc.returncode != 0 or tray_tip_proc.returncode != 0:
        return _make_result(
            "kde_dbus",
            "fail",
            f"Tray D-Bus unreachable: {tray_status_proc.stderr.strip()}",
        )

    tray_status = tray_status_proc.stdout.strip()
    tray_tip = tray_tip_proc.stdout.strip()
    details = {
        "dbus_address": dbus_addr,
        "krunner_introspect_ok": True,
        "tray_status": tray_status,
        "tray_tooltip": tray_tip,
    }
    if '"Active"' in tray_status:
        return _make_result("kde_dbus", "pass", "KRunner + Tray Active", details)
    if '"NeedsAttention"' in tray_status:
        return _make_result(
            "kde_dbus", "warn", f"KRunner OK; Tray {tray_status}", details
        )
    return _make_result(
        "kde_dbus", "fail", f"Unexpected Tray Status: {tray_status}", details
    )


def compute_overall_status(checks: list[dict[str, Any]]) -> str:
    """Return 'fail' if any check failed, 'warn' if any warned, else 'pass'."""
    statuses = {c.get("status") for c in checks}
    if "fail" in statuses:
        return "fail"
    if "warn" in statuses:
        return "warn"
    return "pass"


def run_all_checks(
    runtime_dir: Path,
    *,
    no_dbus: bool = False,
) -> list[dict[str, Any]]:
    """Run all 8 read-only stack checks in order."""
    return [
        check_systemd_services(),
        check_loopback_sockets(),
        check_daemon_health_and_auth(runtime_dir),
        check_llm_router(),
        check_searxng(),
        check_sqlite_and_backups(runtime_dir),
        check_host_resources(),
        check_kde_dbus(skip=no_dbus),
    ]


def _format_table(checks: list[dict[str, Any]], overall: str) -> str:
    labels = {"pass": "[PASS]", "warn": "[WARN]", "fail": "[FAIL]"}
    lines = [
        f"assistant-agent doctor — overall: {overall.upper()}",
        "-" * 78,
    ]
    for chk in checks:
        tag = labels.get(str(chk["status"]), "[????]")
        lines.append(f"{tag} {chk['name']:<24} {chk['summary']}")
    lines.append("-" * 78)
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only diagnostic check for the assistant-agent local stack."
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Print machine-readable JSON output.",
    )
    parser.add_argument(
        "--runtime-dir",
        type=Path,
        default=DEFAULT_RUNTIME_DIR,
        help=f"Runtime directory path (default: {DEFAULT_RUNTIME_DIR}).",
    )
    parser.add_argument(
        "--no-dbus",
        action="store_true",
        help="Skip KDE session D-Bus checks.",
    )
    return parser


def main(
    argv: list[str] | None = None,
    *,
    checks_override: list[dict[str, Any]] | None = None,
) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    runtime_dir = args.runtime_dir.resolve(strict=False)
    checks = (
        checks_override
        if checks_override is not None
        else run_all_checks(runtime_dir, no_dbus=args.no_dbus)
    )
    overall = compute_overall_status(checks)

    if args.json_output:
        payload = {
            "overall_status": overall,
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "runtime_dir": str(runtime_dir),
            "checks": checks,
        }
        sys.stdout.write(json.dumps(payload, indent=2) + "\n")
    else:
        sys.stdout.write(_format_table(checks, overall) + "\n")

    return 1 if overall == "fail" else 0


if __name__ == "__main__":
    sys.exit(main())
