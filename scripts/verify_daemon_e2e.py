#!/usr/bin/env python3
"""End-to-end live verification of the assistant-agent daemon on 127.0.0.1:8787."""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

DAEMON_URL = "http://127.0.0.1:8787"
TIMEOUT_SECONDS = 120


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
    status, health = request_json("GET", "/health")
    assert status == 200 and isinstance(health, dict), f"Unexpected /health: {health}"
    assert health.get("llm_reachable") is True, f"Local LLM not reachable: {health}"
    servers = health.get("mcp_servers") or {}
    assert "fedora_sys" in servers and servers["fedora_sys"] > 0, (
        f"fedora_sys MCP server not connected: {servers}"
    )
    assert "dev_ops" in servers and servers["dev_ops"] > 0, (
        f"dev_ops MCP server not connected: {servers}"
    )
    print(f"Health OK: {json.dumps(health)}")

    status, session = request_json(
        "POST",
        "/sessions",
        {"title": "E2E Disk Check", "model_profile": "fast"},
    )
    assert status == 201 and isinstance(session, dict), f"Unexpected /sessions: {session}"
    session_id = session["id"]
    print(f"Session created: {session_id} (profile={session['model_profile']})")

    status, chat = request_json(
        "POST",
        f"/sessions/{session_id}/chat",
        {"content": "Check disk usage on / and tell me how much space is free."},
    )
    assert status == 200 and isinstance(chat, dict), f"Unexpected /chat: {chat}"
    assert chat.get("status") == "completed", f"Expected completed turn: {chat}"

    tool_events = chat.get("tool_events") or []
    executed_tools = [ev.get("tool_name") for ev in tool_events]
    assert "fedora_sys.disk_usage" in executed_tools, (
        f"Expected fedora_sys.disk_usage in tool_events, got: {tool_events}"
    )

    status, audits = request_json("GET", f"/audit?session_id={session_id}&limit=20")
    assert status == 200 and isinstance(audits, list), f"Unexpected /audit: {audits}"
    audit_tools = [a.get("tool_name") for a in audits]
    assert "fedora_sys.disk_usage" in audit_tools, (
        f"Expected fedora_sys.disk_usage in audit log, got: {audits}"
    )

    assistant_content = (chat.get("assistant_message") or {}).get("content", "")
    print(f"Executed tools : {executed_tools}")
    print(f"Audit entries  : {len(audits)}")
    print(f"Assistant reply: {assistant_content}")
    print("E2E verification PASSED.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        sys.exit(1)
