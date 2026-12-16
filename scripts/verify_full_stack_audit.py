#!/usr/bin/env python3
"""Full-stack live audit of services, loopback sockets, 6 MCP servers, policy, vision, and KDE D-Bus."""

from __future__ import annotations

import json
import os
import re
import stat
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path

DAEMON_URL = "http://127.0.0.1:8787"
TIMEOUT_SECONDS = 300
DBUS_ADDR = f"unix:path=/run/user/{os.getuid()}/bus"
REPO_ROOT = Path(__file__).resolve().parents[1]
TOKEN_PATH = REPO_ROOT / "runtime" / "daemon.token"

EXPECTED_SERVICES = (
    "assistant-agent-llm.service",
    "assistant-agent-searxng.service",
    "assistant-agent-daemon.service",
    "assistant-agent-krunner.service",
    "assistant-agent-tray.service",
)
EXPECTED_PORTS = ("8080", "8787", "8888")
EXPECTED_MCP_COUNTS = {
    "fedora_sys": 8,
    "dev_ops": 8,
    "web_search": 2,
    "files_rag": 8,
    "browser": 25,
    "kde_wayland": 8,
}
EXPECTED_PROFILES = {"primary", "primary_deep", "fast", "vision"}


def _make_solid_png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    """Create a valid minimal RGB PNG using Python stdlib zlib + struct only."""
    r, g, b = rgb
    row = b"\x00" + bytes([r, g, b]) * width
    raw = row * height

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw))
        + _chunk(b"IEND", b"")
    )


def _load_daemon_token() -> str:
    assert TOKEN_PATH.is_file(), f"Missing daemon token file: {TOKEN_PATH}"
    mode = stat.S_IMODE(TOKEN_PATH.stat().st_mode)
    assert mode == 0o600, f"Expected 0600 permissions on {TOKEN_PATH}, got {oct(mode)}"
    token = TOKEN_PATH.read_text(encoding="utf-8").strip()
    assert token, f"Empty daemon token in {TOKEN_PATH}"
    return token


def _request_raw(
    method: str,
    path: str,
    payload: dict | None = None,
    *,
    token: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    url = f"{DAEMON_URL}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers: dict[str, str] = {}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, resp_headers, resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read()
        resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        return exc.code, resp_headers, body
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Failed to reach {url}: {exc.reason}") from exc


def request_json(
    method: str,
    path: str,
    payload: dict | None = None,
    *,
    allow_status: set[int] | None = None,
    token: str | None = None,
    authenticated: bool = True,
) -> tuple[int, object]:
    resolved_token = token if token is not None else (_load_daemon_token() if authenticated else None)
    status, _headers, body = _request_raw(method, path, payload, token=resolved_token)
    text = body.decode("utf-8", errors="replace")
    if allow_status and status in allow_status:
        return status, json.loads(text) if text.strip() else {}
    if status < 200 or status >= 300:
        raise RuntimeError(f"HTTP {status} from {method} {DAEMON_URL}{path}: {text}")
    return status, json.loads(text)


def _run_cmd(
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        args,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"Command failed ({proc.returncode}): {' '.join(args)}\n"
            f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
        )
    return proc


def check_services_and_sockets() -> None:
    proc = _run_cmd(["systemctl", "--user", "is-active", *EXPECTED_SERVICES])
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == len(EXPECTED_SERVICES) and all(s == "active" for s in lines), (
        f"Unexpected systemd service states: {lines}"
    )
    print(f"[1/4] Services OK: {', '.join(EXPECTED_SERVICES)}")

    ss_proc = _run_cmd(["ss", "-tlnp"])
    matched_lines = [
        line for line in ss_proc.stdout.splitlines() if re.search(r":(8080|8787|8888)\b", line)
    ]
    found_ports: set[str] = set()
    for line in matched_lines:
        cols = line.split()
        local_addr = cols[3] if len(cols) >= 4 else ""
        assert local_addr.startswith("127.0.0.1:"), (
            f"Non-loopback listener detected: {line!r}"
        )
        port = local_addr.rsplit(":", 1)[-1]
        if port in EXPECTED_PORTS:
            found_ports.add(port)
    assert found_ports == set(EXPECTED_PORTS), (
        f"Missing expected loopback ports {EXPECTED_PORTS}, found {sorted(found_ports)}"
    )
    print("[1/4] Loopback sockets OK: 127.0.0.1:{8080,8787,8888}")


def check_web_health_and_models() -> None:
    token = _load_daemon_token()

    status, headers, body = _request_raw("GET", "/")
    assert status == 200, f"GET / returned HTTP {status}"
    ctype = headers.get("content-type", "")
    assert "text/html" in ctype, f"Unexpected GET / Content-Type: {ctype!r}"
    assert "no-store" in headers.get("cache-control", ""), (
        f"Expected Cache-Control: no-store on GET /, got: {headers.get('cache-control')!r}"
    )
    assert headers.get("x-content-type-options") == "nosniff"
    assert headers.get("x-frame-options") == "DENY"
    assert headers.get("referrer-policy") == "no-referrer"
    html = body.decode("utf-8", errors="replace")
    assert f'<meta name="assistant-token" content="{token}"' in html, (
        "Missing injected assistant-token meta tag in GET / HTML"
    )
    js_assets = re.findall(r'src="(/assets/[^"]+\.js)"', html)
    assert js_assets, f"No /assets/*.js referenced in index.html: {html[:400]}"
    for asset_path in js_assets:
        a_status, _a_headers, a_body = _request_raw("GET", asset_path)
        assert a_status == 200 and len(a_body) > 0, (
            f"Asset {asset_path} failed: HTTP {a_status}, len={len(a_body)}"
        )
    print(f"[2/4] Web UI assets OK: {', '.join(js_assets)}")

    unauth_post_status, _unauth_post_headers, _ = _request_raw(
        "POST", "/sessions", {"title": "unauth-check"}
    )
    assert unauth_post_status == 401, (
        f"Expected 401 for unauthenticated POST /sessions, got {unauth_post_status}"
    )
    unauth_audit_status, _unauth_audit_headers, _ = _request_raw("GET", "/audit")
    assert unauth_audit_status == 401, (
        f"Expected 401 for unauthenticated GET /audit, got {unauth_audit_status}"
    )
    bad_host_status, _bad_host_headers, _ = _request_raw(
        "GET", "/health", extra_headers={"Host": "evil.example.com"}
    )
    assert bad_host_status == 403, (
        f"Expected 403 for spoofed Host header, got {bad_host_status}"
    )
    bad_origin_status, _bad_origin_headers, _ = _request_raw(
        "GET", "/health", extra_headers={"Origin": "https://evil.example.com"}
    )
    assert bad_origin_status == 403, (
        f"Expected 403 for spoofed Origin header, got {bad_origin_status}"
    )
    print("[2/4] Auth, Host/Origin guard & security headers OK (401/403 verified)")

    status, health = request_json("GET", "/health")
    assert status == 200 and isinstance(health, dict), f"Unexpected /health: {health}"
    assert health.get("llm_reachable") is True, f"LLM not reachable: {health}"
    servers = health.get("mcp_servers") or {}
    assert servers == EXPECTED_MCP_COUNTS, (
        f"MCP server mismatch: expected {EXPECTED_MCP_COUNTS}, got {servers}"
    )
    print(f"[2/4] Health OK (6 MCPs): {json.dumps(servers)}")

    status, models = request_json("GET", "/models")
    assert status == 200 and isinstance(models, list), f"Unexpected /models: {models}"
    names = {m.get("name") for m in models if isinstance(m, dict)}
    assert EXPECTED_PROFILES.issubset(names), (
        f"Missing model profiles: expected {sorted(EXPECTED_PROFILES)}, got {sorted(names)}"
    )
    print(f"[2/4] Models OK: {sorted(names)}")


def _create_session(title: str, model_profile: str) -> str:
    status, sess = request_json(
        "POST",
        "/sessions",
        {"title": title, "model_profile": model_profile},
    )
    assert status == 201 and isinstance(sess, dict) and isinstance(sess.get("id"), str)
    return sess["id"]


def _deny_approval(approval_id: str, pending_tracker: set[str]) -> None:
    status, resolved = request_json(
        "POST",
        f"/approvals/{approval_id}/resolve",
        {"decision": "denied", "approved_by": "verify_full_stack_audit"},
    )
    assert status == 200 and isinstance(resolved, dict), f"Unexpected resolve: {resolved}"
    assert (resolved.get("approval") or {}).get("status") == "denied", (
        f"Expected denied status: {resolved}"
    )
    pending_tracker.discard(approval_id)


def check_mcp_servers_and_policy() -> None:
    pending_tracker: set[str] = set()
    browser_session_id: str | None = None
    browser_opened = False
    repo_root = Path(__file__).resolve().parents[1]
    blue_png = repo_root / "runtime" / "screenshots" / "_audit_blue.png"

    try:
        # 1) Tier 0: fedora_sys + dev_ops + kde_wayland
        t0_sid = _create_session("Full-Stack Audit Tier 0", "fast")
        tier0_prompts = [
            (
                "fedora_sys.disk_usage",
                "Use fedora_sys.disk_usage to check disk usage on / and report usage in one sentence.",
            ),
            (
                "dev_ops.git_status",
                f"Use dev_ops.git_status with repo_path={str(repo_root)!r} to check the git status in one sentence.",
            ),
            (
                "kde_wayland.audio_status",
                "Use kde_wayland.audio_status to check my PipeWire audio volume and mute state.",
            ),
        ]
        for expected_tool, prompt in tier0_prompts:
            _, chat = request_json("POST", f"/sessions/{t0_sid}/chat", {"content": prompt})
            if isinstance(chat, dict):
                for ap in chat.get("pending_approvals") or []:
                    if isinstance(ap, dict) and ap.get("id"):
                        pending_tracker.add(ap["id"])
            assert isinstance(chat, dict) and chat.get("status") == "completed", (
                f"Expected completed turn for {expected_tool}, got: {chat}"
            )
            tools = [ev.get("tool_name") for ev in (chat.get("tool_events") or [])]
            assert expected_tool in tools, f"Expected {expected_tool} in {tools}"

        _, t0_audits = request_json("GET", f"/audit?session_id={t0_sid}&limit=30")
        assert isinstance(t0_audits, list)
        audited_tools = {a.get("tool_name") for a in t0_audits}
        for expected_tool, _ in tier0_prompts:
            assert expected_tool in audited_tools, (
                f"Expected {expected_tool} in /audit, got {sorted(audited_tools)}"
            )
        print("[3/4] Tier 0 (fedora_sys, dev_ops, kde_wayland) OK")

        # 2) Tier 0: web_search via SearXNG
        ws_sid = _create_session("Full-Stack Audit Web Search", "fast")
        _, ws_chat = request_json(
            "POST",
            f"/sessions/{ws_sid}/chat",
            {
                "content": (
                    "Use web_search to look up Fedora dnf5 documentation and "
                    "summarize the top result in 2 sentences."
                )
            },
        )
        assert isinstance(ws_chat, dict) and ws_chat.get("status") == "completed", (
            f"Expected completed web_search turn: {ws_chat}"
        )
        ws_tools = [ev.get("tool_name") for ev in (ws_chat.get("tool_events") or [])]
        assert "web_search.web_search" in ws_tools, f"Expected web_search.web_search in {ws_tools}"
        _, ws_audits = request_json("GET", f"/audit?session_id={ws_sid}&limit=20")
        assert isinstance(ws_audits, list)
        assert "web_search.web_search" in {a.get("tool_name") for a in ws_audits}
        print("[3/4] Tier 0 (web_search via SearXNG) OK")

        # 3) Tier 0 + Tier 1: browser Playwright MCP
        browser_session_id = _create_session("Full-Stack Audit Browser MCP", "primary")
        _, nav_chat = request_json(
            "POST",
            f"/sessions/{browser_session_id}/chat",
            {
                "content": (
                    "First call browser.browser_navigate to open https://example.com, "
                    "then call browser.browser_snapshot with NO filename argument so the "
                    "snapshot is returned inline. Do not call files_rag or any other tool, "
                    "and do not click anything; just report the page title."
                )
            },
        )
        if isinstance(nav_chat, dict):
            for ap in nav_chat.get("pending_approvals") or []:
                if isinstance(ap, dict) and ap.get("id"):
                    pending_tracker.add(ap["id"])
            nav_tools = [ev.get("tool_name") for ev in (nav_chat.get("tool_events") or [])]
            if "browser.browser_navigate" in nav_tools:
                browser_opened = True
        else:
            nav_tools = []
        assert isinstance(nav_chat, dict) and nav_chat.get("status") == "completed", (
            f"Expected completed browser navigate+snapshot turn: {nav_chat}"
        )
        assert "browser.browser_navigate" in nav_tools, f"Missing browser_navigate: {nav_tools}"
        assert "browser.browser_snapshot" in nav_tools, f"Missing browser_snapshot: {nav_tools}"

        _, click_chat = request_json(
            "POST",
            f"/sessions/{browser_session_id}/chat",
            {"content": "Now use browser.browser_click to click the link on example.com."},
        )
        assert isinstance(click_chat, dict) and click_chat.get("status") == "awaiting_approval", (
            f"Expected awaiting_approval for browser_click: {click_chat}"
        )
        click_pending = click_chat.get("pending_approvals") or []
        for ap in click_pending:
            if isinstance(ap, dict) and ap.get("id"):
                pending_tracker.add(ap["id"])
        assert len(click_pending) == 1, f"Expected 1 pending browser approval, got: {click_pending}"
        click_ap = click_pending[0]
        assert click_ap.get("tool_name") == "browser.browser_click", f"Unexpected tool: {click_ap}"
        click_preview = json.loads(click_ap.get("dry_run_preview") or "{}")
        assert click_preview.get("dry_run") is True, f"Unexpected preview: {click_preview}"
        assert click_preview.get("external_preview") is True, f"Expected external_preview: {click_preview}"
        _deny_approval(click_ap["id"], pending_tracker)
        print("[3/4] Browser MCP Tier 0 + Tier 1 gate OK")

        # 4) Tier 1 Elevated File + Clipboard Gates
        read_sid = _create_session("Full-Stack Audit Elevated Read", "primary")
        _, read_chat = request_json(
            "POST",
            f"/sessions/{read_sid}/chat",
            {"content": "Use files_rag.read_file to read /etc/hosts."},
        )
        assert isinstance(read_chat, dict) and read_chat.get("status") == "awaiting_approval", (
            f"Expected awaiting_approval for /etc/hosts: {read_chat}"
        )
        read_pending = read_chat.get("pending_approvals") or []
        for ap in read_pending:
            if isinstance(ap, dict) and ap.get("id"):
                pending_tracker.add(ap["id"])
        assert len(read_pending) == 1 and read_pending[0].get("tool_name") == "files_rag.read_file"
        read_preview_raw = read_pending[0].get("dry_run_preview") or ""
        read_preview = json.loads(read_preview_raw)
        assert read_preview.get("dry_run") is True
        assert "content" not in read_preview, f"Leaked content in preview: {read_preview}"
        assert "127.0.0.1" not in read_preview_raw and "localhost" not in read_preview_raw
        _deny_approval(read_pending[0]["id"], pending_tracker)

        clip_sid = _create_session("Full-Stack Audit Clipboard Gate", "fast")
        _, clip_chat = request_json(
            "POST",
            f"/sessions/{clip_sid}/chat",
            {"content": "Use kde_wayland.clipboard_read to read my current Wayland clipboard."},
        )
        assert isinstance(clip_chat, dict) and clip_chat.get("status") == "awaiting_approval", (
            f"Expected awaiting_approval for clipboard_read: {clip_chat}"
        )
        clip_pending = clip_chat.get("pending_approvals") or []
        for ap in clip_pending:
            if isinstance(ap, dict) and ap.get("id"):
                pending_tracker.add(ap["id"])
        assert len(clip_pending) == 1 and clip_pending[0].get("tool_name") == "kde_wayland.clipboard_read"
        clip_preview = json.loads(clip_pending[0].get("dry_run_preview") or "{}")
        assert clip_preview.get("dry_run") is True
        assert "text" not in clip_preview, f"Leaked clipboard text: {clip_preview}"
        _deny_approval(clip_pending[0]["id"], pending_tracker)

        _, remaining_pending = request_json("GET", "/approvals?status=pending")
        assert remaining_pending == [], f"Pending approvals remain: {remaining_pending}"
        print("[3/4] Tier 1 elevated read & clipboard gates OK (0 pending)")

        # 5) Hard-Deny & Vision
        deny_status, deny_body = request_json(
            "POST",
            "/vision/inspect",
            {"path": "/etc/shadow", "prompt": "Describe this file."},
            allow_status={403},
        )
        assert deny_status == 403, f"Expected 403 for /etc/shadow, got {deny_status}: {deny_body}"

        blue_png.parent.mkdir(parents=True, exist_ok=True)
        blue_png.write_bytes(_make_solid_png(64, 64, (20, 40, 230)))
        _, vision_resp = request_json(
            "POST",
            "/vision/inspect",
            {
                "path": "runtime/screenshots/_audit_blue.png",
                "prompt": "What single dominant color fills this image? Reply in one short sentence.",
            },
        )
        assert isinstance(vision_resp, dict) and vision_resp.get("status") == "completed", (
            f"Unexpected vision response: {vision_resp}"
        )
        assert vision_resp.get("model_profile") == "vision", f"Wrong profile: {vision_resp}"
        analysis = str(vision_resp.get("analysis") or "")
        assert "blue" in analysis.lower(), f"Expected 'blue' in analysis, got: {analysis!r}"
        print(f"[3/4] Hard-deny (403) + Vision OK: {analysis}")
    finally:
        blue_png.unlink(missing_ok=True)
        for ap_id in list(pending_tracker):
            try:
                _deny_approval(ap_id, pending_tracker)
            except Exception as exc:
                sys.stderr.write(f"WARN: failed cleanup deny for {ap_id}: {exc}\n")
        if browser_opened and browser_session_id is not None:
            try:
                request_json(
                    "POST",
                    f"/sessions/{browser_session_id}/chat",
                    {
                        "content": "Use browser.browser_close to close the active browser page.",
                        "model_profile": "fast",
                    },
                )
            except Exception as exc:
                sys.stderr.write(f"WARN: failed browser_close cleanup: {exc}\n")

    assert not blue_png.exists(), "Temp blue PNG was not cleaned up"


def check_kde_dbus() -> None:
    env = {**os.environ, "DBUS_SESSION_BUS_ADDRESS": DBUS_ADDR}

    krunner_proc = _run_cmd(
        [
            "busctl",
            "--user",
            "call",
            "org.assistantagent.KRunner",
            "/KRunner",
            "org.kde.krunner1",
            "Match",
            "s",
            "ai status",
        ],
        env=env,
    )
    assert "a(sssida{sv}) 0" not in krunner_proc.stdout and krunner_proc.stdout.strip(), (
        f"KRunner Match returned empty/unexpected output: {krunner_proc.stdout}"
    )

    status_proc = _run_cmd(
        [
            "busctl",
            "--user",
            "get-property",
            "org.assistantagent.Tray",
            "/StatusNotifierItem",
            "org.kde.StatusNotifierItem",
            "Status",
        ],
        env=env,
    )
    assert '"Active"' in status_proc.stdout, f"Unexpected Tray Status: {status_proc.stdout}"

    expected_tooltip = "Daemon: OK | LLM: OK | 6 MCPs | Pending: 0"
    tooltip_stdout = ""
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        tooltip_proc = _run_cmd(
            [
                "busctl",
                "--user",
                "get-property",
                "org.assistantagent.Tray",
                "/StatusNotifierItem",
                "org.kde.StatusNotifierItem",
                "ToolTip",
            ],
            env=env,
        )
        tooltip_stdout = tooltip_proc.stdout
        if expected_tooltip in tooltip_stdout:
            break
        time.sleep(2.0)
    assert expected_tooltip in tooltip_stdout, (
        f"Tray ToolTip did not report {expected_tooltip!r}: {tooltip_stdout}"
    )
    print(f"[4/4] KDE D-Bus OK (KRunner + Tray Active + {expected_tooltip})")


def main() -> int:
    check_services_and_sockets()
    check_web_health_and_models()
    check_mcp_servers_and_policy()
    check_kde_dbus()
    print("FULL-STACK AUDIT PASSED.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        sys.exit(1)
