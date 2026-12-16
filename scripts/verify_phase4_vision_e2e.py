#!/usr/bin/env python3
"""End-to-end live verification of Phase 4.2 daemon (6 MCP servers + local vision pipeline)."""

from __future__ import annotations

import json
import struct
import sys
import urllib.error
import urllib.request
import zlib
from pathlib import Path

DAEMON_URL = "http://127.0.0.1:8787"
TIMEOUT_SECONDS = 180
EXPECTED_SERVERS = (
    "fedora_sys",
    "dev_ops",
    "web_search",
    "files_rag",
    "browser",
    "kde_wayland",
)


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


def request_json(method: str, path: str, payload: dict | None = None) -> tuple[int, object]:
    url = f"{DAEMON_URL}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} from {method} {url}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Failed to reach {url}: {exc.reason}") from exc


def main() -> int:
    # (a) Verify /health reports LLM reachable and all 6 MCP servers connected
    status, health = request_json("GET", "/health")
    assert status == 200 and isinstance(health, dict), f"Unexpected /health: {health}"
    assert health.get("llm_reachable") is True, f"Local LLM not reachable: {health}"
    servers = health.get("mcp_servers") or {}
    for name in EXPECTED_SERVERS:
        assert name in servers and servers[name] > 0, (
            f"MCP server {name!r} not connected with tools > 0: {servers}"
        )
    print(f"Health OK (6 MCP servers): {json.dumps(servers)}")

    # (b) & (c) Generate synthetic 64x64 red PNG inside runtime/screenshots/ and inspect via /vision/inspect
    repo_root = Path(__file__).resolve().parents[1]
    screenshots_dir = repo_root / "runtime" / "screenshots"
    screenshots_dir.mkdir(parents=True, exist_ok=True)
    red_png = screenshots_dir / "_verify_red_test.png"
    red_png.write_bytes(_make_solid_png(64, 64, (220, 20, 20)))

    try:
        status, vision_resp = request_json(
            "POST",
            "/vision/inspect",
            {
                "path": "runtime/screenshots/_verify_red_test.png",
                "prompt": "What single dominant color fills this image? Reply in one short sentence.",
            },
        )
        assert status == 200 and isinstance(vision_resp, dict), f"Unexpected vision: {vision_resp}"
        assert vision_resp.get("status") == "completed", f"Unexpected vision status: {vision_resp}"
        assert vision_resp.get("model_profile") == "vision", f"Wrong profile: {vision_resp}"
        analysis = str(vision_resp.get("analysis") or "")
        assert "red" in analysis.lower(), f"Expected 'red' in vision analysis, got: {analysis!r}"
        print(f"Vision inspect OK (model_profile=vision): {analysis}")
    finally:
        red_png.unlink(missing_ok=True)

    # (d) Fast session: Tier 0 kde_wayland.audio_status + Tier 1 kde_wayland.clipboard_read approval
    status, sess = request_json(
        "POST",
        "/sessions",
        {"title": "Phase 4.2 E2E KDE + Vision", "model_profile": "fast"},
    )
    assert status == 201 and isinstance(sess, dict)
    sid = sess["id"]
    print(f"KDE session: {sid} (profile=fast)")

    status, audio_chat = request_json(
        "POST",
        f"/sessions/{sid}/chat",
        {"content": "Check my current PipeWire audio volume and mute state."},
    )
    assert status == 200 and isinstance(audio_chat, dict)
    assert audio_chat.get("status") == "completed", f"Expected completed audio turn: {audio_chat}"
    audio_tools = [ev.get("tool_name") for ev in (audio_chat.get("tool_events") or [])]
    assert "kde_wayland.audio_status" in audio_tools, (
        f"Expected kde_wayland.audio_status in tool_events, got: {audio_tools}"
    )

    status, audits = request_json("GET", f"/audit?session_id={sid}&limit=20")
    assert status == 200 and isinstance(audits, list)
    assert "kde_wayland.audio_status" in [a.get("tool_name") for a in audits]
    print(f"KDE audio_status executed and audited: {audio_tools}")

    status, clip_chat = request_json(
        "POST",
        f"/sessions/{sid}/chat",
        {"content": "Read my current Wayland clipboard."},
    )
    assert status == 200 and isinstance(clip_chat, dict)
    assert clip_chat.get("status") == "awaiting_approval", (
        f"Expected awaiting_approval for clipboard_read, got: {clip_chat}"
    )
    pending = clip_chat.get("pending_approvals") or []
    assert len(pending) == 1 and pending[0].get("tool_name") == "kde_wayland.clipboard_read"
    preview_raw = pending[0].get("dry_run_preview") or ""
    preview = json.loads(preview_raw)
    assert preview.get("dry_run") is True
    assert "text" not in preview, f"Clipboard contents leaked in preview: {preview}"
    print(f"Clipboard metadata-only preview verified: {preview_raw}")

    status, resolved = request_json(
        "POST",
        f"/approvals/{pending[0]['id']}/resolve",
        {"decision": "denied", "approved_by": "verify_phase4_vision_e2e"},
    )
    assert status == 200 and isinstance(resolved, dict)
    assert (resolved.get("approval") or {}).get("status") == "denied"
    print("Pending clipboard approval cleanly denied.")
    print("Phase 4.2 E2E verification PASSED.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        sys.exit(1)
