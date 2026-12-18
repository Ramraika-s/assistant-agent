"""Diagnostic health checks for local agent-browser + system Google Chrome."""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from assistant_agent.browser.client import AgentBrowserClient

_DOCTOR_HTML = (
    "<!doctype html>"
    "<html lang='en'>"
    "<head><meta charset='utf-8'><title>Browser Doctor</title></head>"
    "<body>"
    "<h1>Browser Doctor Probe</h1>"
    "<input id='doctor-input' aria-label='Doctor Input' placeholder='Type here'>"
    "<button id='doctor-btn' type='button'>Check</button>"
    "</body>"
    "</html>"
)


async def _run_version_probe(executable: Path) -> tuple[bool, str, str]:
    if not executable.is_file() or not os.access(executable, os.X_OK):
        return (False, "", f"Executable missing or not executable: {executable}")
    proc = await asyncio.create_subprocess_exec(
        str(executable),
        "--version",
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=10.0)
    stdout_s = stdout_b.decode("utf-8", errors="replace").strip()
    stderr_s = stderr_b.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        return (False, stdout_s, stderr_s or f"exited with code {proc.returncode}")
    return (True, stdout_s, "")


def _find_stray_pids(needle: str) -> list[int]:
    """Scan /proc for active processes whose cmdline contains needle."""
    if not needle:
        return []
    stray: list[int] = []
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return stray
    my_pid = os.getpid()
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == my_pid:
            continue
        try:
            cmdline_raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        cmdline = cmdline_raw.replace(b"\x00", b" ").decode("utf-8", errors="replace")
        if needle in cmdline:
            stray.append(pid)
    return stray


@contextlib.asynccontextmanager
async def _ephemeral_html_server(html: str = _DOCTOR_HTML):
    body = html.encode("utf-8")

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
        response = (
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: text/html; charset=utf-8\r\n"
            + f"Content-Length: {len(body)}\r\n".encode("ascii")
            + b"Connection: close\r\n\r\n"
            + body
        )
        writer.write(response)
        await writer.drain()
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()

    server = await asyncio.start_server(_handle, host="127.0.0.1", port=0)
    sock = server.sockets[0]
    port = int(sock.getsockname()[1])
    try:
        yield f"http://127.0.0.1:{port}/"
    finally:
        server.close()
        await server.wait_closed()


async def run_browser_doctor(
    client: AgentBrowserClient,
    *,
    run_live_check: bool = True,
    test_url: str | None = None,
    stray_process_checker: Callable[[str], list[int] | Awaitable[list[int]]] | None = None,
) -> dict[str, Any]:
    """Run local binary, system Chrome, and optional live loopback snapshot diagnostics."""
    bin_ok, bin_ver, bin_err = await _run_version_probe(client.binary_path)
    binary_check: dict[str, Any] = {
        "ok": bin_ok,
        "path": str(client.binary_path),
        "version": bin_ver,
        "error": bin_err or None,
    }

    chrome_ok, chrome_ver, chrome_err = await _run_version_probe(client.chrome_executable)
    chrome_check: dict[str, Any] = {
        "ok": chrome_ok,
        "path": str(client.chrome_executable),
        "version": chrome_ver,
        "error": chrome_err or None,
    }

    if not run_live_check:
        live_snapshot_check: dict[str, Any] = {
            "ok": True,
            "skipped": True,
            "reason": "run_live_check=False",
        }
    elif not (bin_ok and chrome_ok):
        live_snapshot_check = {
            "ok": False,
            "skipped": True,
            "reason": "prerequisite binary_check or chrome_check failed",
        }
    else:
        live_snapshot_check = await _run_live_snapshot_check(
            client,
            test_url=test_url,
            stray_process_checker=stray_process_checker,
        )

    overall_ok = bool(binary_check["ok"] and chrome_check["ok"] and live_snapshot_check["ok"])
    return {
        "ok": overall_ok,
        "binary_check": binary_check,
        "chrome_check": chrome_check,
        "live_snapshot_check": live_snapshot_check,
    }


async def _run_live_snapshot_check(
    client: AgentBrowserClient,
    *,
    test_url: str | None = None,
    stray_process_checker: Callable[[str], list[int] | Awaitable[list[int]]] | None = None,
) -> dict[str, Any]:
    refs_count = 0
    closed = False
    error_msg: str | None = None
    target_url = test_url

    try:
        if target_url is not None:
            await client.open(target_url, run_allowed_domains=["127.0.0.1", "localhost"])
            snap = await client.snapshot(interactive=True, compact=True)
        else:
            async with _ephemeral_html_server() as local_url:
                target_url = local_url
                await client.open(local_url, run_allowed_domains=["127.0.0.1", "localhost"])
                snap = await client.snapshot(interactive=True, compact=True)

        refs = snap.get("refs") or snap.get("resolvedRefs") or {}
        refs_count = len(refs) if isinstance(refs, dict) else 0
    except Exception as exc:
        error_msg = str(exc)
    finally:
        with contextlib.suppress(Exception):
            closed = await client.close()

    # Give Chrome child processes a tiny moment to reap if close just returned.
    checker = stray_process_checker
    needle = str(client.profile_dir) if client.effective_profile_mode == "isolated" else ""
    stray_pids: list[int] = []
    if needle:
        for attempt in range(5):
            if checker is not None:
                res = checker(needle)
                stray_pids = await res if asyncio.iscoroutine(res) else list(res)  # type: ignore[arg-type]
            else:
                stray_pids = _find_stray_pids(needle)
            if not stray_pids or attempt == 4:
                break
            await asyncio.sleep(0.15)

    ok = error_msg is None and refs_count > 0 and closed and len(stray_pids) == 0
    return {
        "ok": ok,
        "skipped": False,
        "url": target_url,
        "refs_count": refs_count,
        "closed": closed,
        "stray_pids": stray_pids,
        "error": error_msg,
    }
