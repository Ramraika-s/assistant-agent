#!/usr/bin/env python3
"""Unified stack verification runner for assistant-agent.

Stdlib-only CLI supporting:
  --hermetic (default): boundary checks, creds perms, shell syntax, daemon ruff+pytest,
                        agent-ui, web, and vscode-extension checks/builds.
  --live:               live daemon /health (9 MCPs), /coding/doctor, and UDS SO_PEERCRED smoke.
  --live-models:        (with --live) sequential real local 4B + free cloud SSE check.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent


class _UnixHTTPConnection(http.client.HTTPConnection):
    """Minimal stdlib HTTP-over-Unix-Domain-Socket connection."""

    def __init__(self, socket_path: Path, timeout: float = 10.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = str(socket_path)

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


def _run_cmd(
    name: str, cmd: list[str], *, cwd: Path | None = None
) -> tuple[str, bool, str]:
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd or REPO_ROOT),
            text=True,
            capture_output=True,
        )
    except FileNotFoundError as exc:
        return (name, False, f"command not found: {exc}")
    elapsed = time.monotonic() - t0
    if proc.returncode == 0:
        return (name, True, f"ok ({elapsed:.1f}s)")
    tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-8:]
    summary = " | ".join(tail) if tail else f"exit {proc.returncode}"
    return (name, False, f"exit {proc.returncode} ({elapsed:.1f}s): {summary}")


def _check_boundaries() -> tuple[str, bool, str]:
    issues: list[str] = []

    # 1. Zero @web/* or ../../web/src imports inside clients/vscode-extension/
    ide_root = REPO_ROOT / "clients" / "vscode-extension"
    web_import_re = re.compile(r"(@web/|\.\./\.\./web/src)")
    for sub in ("src", "webview"):
        base = ide_root / sub
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.suffix not in {".ts", ".tsx", ".js", ".jsx", ".mjs", ".css"}:
                continue
            for idx, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), 1
            ):
                if web_import_re.search(line):
                    issues.append(f"web import in {path.relative_to(REPO_ROOT)}:{idx}")

    # 2. Zero active_workspace outside _LEGACY_IGNORED_POLICY_KEYS in policy_store.py
    search_roots = [
        REPO_ROOT / "clients" / "vscode-extension" / "src",
        REPO_ROOT / "clients" / "vscode-extension" / "webview",
        REPO_ROOT / "web" / "src",
        REPO_ROOT / "packages" / "agent-ui" / "src",
        REPO_ROOT / "daemon" / "src",
    ]
    for root in search_roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if "__pycache__" in path.parts or path.suffix not in {".py", ".ts", ".tsx"}:
                continue
            for idx, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), 1
            ):
                if "active_workspace" not in line:
                    continue
                if (
                    path.name == "policy_store.py"
                    and "_LEGACY_IGNORED_POLICY_KEYS" in line
                ):
                    continue
                issues.append(
                    f"active_workspace in {path.relative_to(REPO_ROOT)}:{idx}"
                )

    # 3. runtime/credentials/ permissions (0700 dir / 0600 files)
    creds_dir = REPO_ROOT / "runtime" / "credentials"
    if creds_dir.exists():
        dir_mode = stat.S_IMODE(creds_dir.stat().st_mode)
        if dir_mode != 0o700:
            issues.append(f"runtime/credentials mode {oct(dir_mode)} != 0o700")
        for entry in sorted(creds_dir.iterdir()):
            if entry.is_file():
                fmode = stat.S_IMODE(entry.stat().st_mode)
                if fmode != 0o600:
                    issues.append(
                        f"{entry.relative_to(REPO_ROOT)} mode {oct(fmode)} != 0o600"
                    )

    if issues:
        return ("boundaries & creds perms", False, "; ".join(issues[:8]))
    return (
        "boundaries & creds perms",
        True,
        "0 @web/ imports, 0 stale active_workspace, creds 0700/0600",
    )


def _http_get_json(
    url_path: str, *, headers: dict[str, str] | None = None
) -> tuple[int, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", 8787, timeout=10.0)
    try:
        conn.request("GET", url_path, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        return resp.status, json.loads(raw) if raw.strip() else None
    finally:
        conn.close()


def _check_live_daemon() -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []
    token_path = REPO_ROOT / "runtime" / "daemon.token"
    if not token_path.exists():
        return [("live daemon token", False, f"missing {token_path}")]
    token = token_path.read_text(encoding="utf-8").strip()
    headers = {"Authorization": f"Bearer {token}"}

    # 1. GET /health
    try:
        code, health = _http_get_json("/health")
        mcps = (health or {}).get("mcp_servers") or {}
        ok = (
            code == 200
            and (health or {}).get("status") == "ok"
            and (health or {}).get("llm_reachable") is True
            and len(mcps) >= 9
        )
        results.append(
            (
                "live /health (loopback)",
                ok,
                f"HTTP {code}, llm_reachable={(health or {}).get('llm_reachable')}, mcps={len(mcps)}",
            )
        )
    except Exception as exc:
        results.append(("live /health (loopback)", False, str(exc)))

    # 2. GET /coding/doctor
    try:
        code, doc = _http_get_json("/coding/doctor", headers=headers)
        ok = (
            code == 200
            and bool((doc or {}).get("ok"))
            and bool((doc or {}).get("ide_ok"))
        )
        results.append(
            (
                "live /coding/doctor",
                ok,
                f"HTTP {code}, ok={(doc or {}).get('ok')}, ide_ok={(doc or {}).get('ide_ok')}",
            )
        )
    except Exception as exc:
        results.append(("live /coding/doctor", False, str(exc)))

    # 3. UDS SO_PEERCRED smoke check
    sock_path = REPO_ROOT / "runtime" / "ipc" / "assistant-agent.sock"
    try:
        if not sock_path.exists():
            results.append(
                ("live UDS SO_PEERCRED", False, f"socket missing: {sock_path}")
            )
        else:
            smode = stat.S_IMODE(sock_path.lstat().st_mode)
            conn = _UnixHTTPConnection(sock_path, timeout=5.0)
            conn.request("GET", "/health")
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            conn.close()
            data = json.loads(raw) if raw.strip() else {}
            ok = smode == 0o600 and resp.status == 200 and data.get("status") == "ok"
            results.append(
                (
                    "live UDS SO_PEERCRED",
                    ok,
                    f"mode={oct(smode)}, HTTP {resp.status}, status={data.get('status')}",
                )
            )
    except Exception as exc:
        results.append(("live UDS SO_PEERCRED", False, str(exc)))

    return results


def _check_live_models() -> list[tuple[str, bool, str]]:
    """Run sequential real local 4B + free cloud SSE streaming check via daemon venv."""
    venv_py = REPO_ROOT / "daemon" / ".venv" / "bin" / "python"
    if not venv_py.exists():
        return [("live models SSE", False, f"missing {venv_py}")]

    inline = r"""
import asyncio, json, time
from pathlib import Path
import httpx, websockets

TOKEN = Path("runtime/daemon.token").read_text(encoding="utf-8").strip()
BASE = "http://127.0.0.1:8787"
WS_BASE = "ws://127.0.0.1:8787"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}

async def probe(label, model, prompt, effort=None):
    async with httpx.AsyncClient(base_url=BASE, headers=HEADERS, timeout=20.0) as client:
        r = await client.post("/sessions", json={"title": f"VerifyStack {label}", "model_profile": model})
        assert r.status_code == 201, f"create_session {r.status_code}: {r.text}"
        sid = r.json()["id"]
    try:
        payload = {"type": "chat", "content": prompt, "model_profile": model}
        if effort is not None:
            payload["reasoning_effort"] = effort
        t0 = time.monotonic()
        c_chunks = 0
        r_chunks = 0
        got_msg = False
        async with websockets.connect(f"{WS_BASE}/ws/sessions/{sid}?token={TOKEN}", open_timeout=10.0) as ws:
            await ws.send(json.dumps(payload))
            while time.monotonic() - t0 < 120.0:
                ev = json.loads(await asyncio.wait_for(ws.recv(), timeout=120.0))
                t = ev.get("type")
                if t == "content_chunk":
                    c_chunks += 1
                elif t == "reasoning_chunk":
                    r_chunks += 1
                elif t == "error":
                    raise RuntimeError(str(ev))
                elif t == "assistant_message":
                    got_msg = True
                    break
        assert got_msg and c_chunks > 1, f"{label}: got_msg={got_msg}, content_chunks={c_chunks}, reasoning_chunks={r_chunks}"
        print(f"OK {label}: content_chunks={c_chunks} reasoning_chunks={r_chunks} elapsed={time.monotonic()-t0:.1f}s")
    finally:
        async with httpx.AsyncClient(base_url=BASE, headers=HEADERS, timeout=15.0) as client:
            await client.delete(f"/sessions/{sid}")

async def main():
    await probe("local_4b_fast", "fast", "Write two short sentences explaining what Linux is.", effort="off")
    await probe("cloud_nemotron", "cloud:nvidia_nim:nemotron-3-nano-omni-30b-a3b-reasoning", "Write two short sentences explaining what Git is.", effort="on")

asyncio.run(main())
"""
    name, ok, detail = _run_cmd(
        "live models SSE (local + cloud)", [str(venv_py), "-c", inline]
    )
    return [(name, ok, detail)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify assistant-agent stack layers.")
    parser.add_argument(
        "--hermetic", action="store_true", help="Run hermetic checks (default)."
    )
    parser.add_argument(
        "--live", action="store_true", help="Run live daemon/doctor/UDS checks."
    )
    parser.add_argument(
        "--live-models",
        action="store_true",
        help="With --live, also run sequential real local 4B + free cloud SSE checks.",
    )
    args = parser.parse_args(argv)

    run_hermetic = args.hermetic or (not args.live and not args.live_models)
    run_live = args.live or args.live_models

    results: list[tuple[str, bool, str]] = []
    if run_hermetic:
        results.append(_check_boundaries())
        results.append(
            _run_cmd("bash -n bin/assistant-ide", ["bash", "-n", "bin/assistant-ide"])
        )
        venv_bin = REPO_ROOT / "daemon" / ".venv" / "bin"
        results.append(
            _run_cmd("daemon ruff check", [str(venv_bin / "ruff"), "check", "daemon/"])
        )
        results.append(
            _run_cmd("daemon pytest", [str(venv_bin / "pytest"), "-q", "daemon/tests/"])
        )
        pnpm = ["pnpm", "--config.verify-deps-before-run=false"]
        results.append(
            _run_cmd(
                "agent-ui typecheck", [*pnpm, "--dir", "packages/agent-ui", "typecheck"]
            )
        )
        results.append(
            _run_cmd("agent-ui test", [*pnpm, "--dir", "packages/agent-ui", "test"])
        )
        results.append(_run_cmd("web typecheck", [*pnpm, "--dir", "web", "typecheck"]))
        results.append(
            _run_cmd(
                "web vitest",
                [*pnpm, "--dir", "web", "exec", "vitest", "run", "--maxWorkers=4"],
            )
        )
        results.append(_run_cmd("web build", [*pnpm, "--dir", "web", "build"]))
        results.append(
            _run_cmd(
                "vscode-ext typecheck",
                [*pnpm, "--dir", "clients/vscode-extension", "typecheck"],
            )
        )
        results.append(
            _run_cmd(
                "vscode-ext test", [*pnpm, "--dir", "clients/vscode-extension", "test"]
            )
        )
        results.append(
            _run_cmd(
                "vscode-ext build",
                [*pnpm, "--dir", "clients/vscode-extension", "build"],
            )
        )

    if run_live:
        results.extend(_check_live_daemon())
        if args.live_models:
            results.extend(_check_live_models())

    failed = 0
    print("\n=== verify_stack.py summary ===")
    for name, ok, detail in results:
        tag = "PASS" if ok else "FAIL"
        if not ok:
            failed += 1
        print(f"  [{tag}] {name}: {detail}")

    if failed:
        print(f"\nFAILED: {failed}/{len(results)} checks failed.", file=sys.stderr)
        return 1
    print(f"\nPASSED: {len(results)}/{len(results)} checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
