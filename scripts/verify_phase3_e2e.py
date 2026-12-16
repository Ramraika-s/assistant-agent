#!/usr/bin/env python3
"""End-to-end live verification of Phase 3 daemon capabilities on 127.0.0.1:8787."""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

DAEMON_URL = "http://127.0.0.1:8787"
TIMEOUT_SECONDS = 180
EXPECTED_SERVERS = ("fedora_sys", "dev_ops", "web_search", "files_rag", "browser")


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
    # (a) Verify /health reports LLM reachable and all 5 MCP servers connected
    status, health = request_json("GET", "/health")
    assert status == 200 and isinstance(health, dict), f"Unexpected /health: {health}"
    assert health.get("llm_reachable") is True, f"Local LLM not reachable: {health}"
    servers = health.get("mcp_servers") or {}
    for name in EXPECTED_SERVERS:
        assert name in servers and servers[name] > 0, (
            f"MCP server {name!r} not connected with tools > 0: {servers}"
        )
    print(f"Health OK (5 MCP servers): {json.dumps(servers)}")

    # (b) Tier 0 live web_search via fast profile + audit log check
    status, search_session = request_json(
        "POST",
        "/sessions",
        {"title": "Phase 3 E2E Web Search", "model_profile": "fast"},
    )
    assert status == 201 and isinstance(search_session, dict)
    search_sid = search_session["id"]
    print(f"Search session: {search_sid} (profile=fast)")

    status, search_chat = request_json(
        "POST",
        f"/sessions/{search_sid}/chat",
        {
            "content": (
                "Use web_search to look up Fedora dnf5 documentation and "
                "summarize the top result in 2 sentences."
            )
        },
    )
    assert status == 200 and isinstance(search_chat, dict)
    assert search_chat.get("status") == "completed", f"Expected completed turn: {search_chat}"
    search_tools = [ev.get("tool_name") for ev in (search_chat.get("tool_events") or [])]
    assert "web_search.web_search" in search_tools, (
        f"Expected web_search.web_search in tool_events, got: {search_tools}"
    )

    status, audits = request_json("GET", f"/audit?session_id={search_sid}&limit=20")
    assert status == 200 and isinstance(audits, list)
    audit_tools = [a.get("tool_name") for a in audits]
    assert "web_search.web_search" in audit_tools, (
        f"Expected web_search.web_search in /audit, got: {audit_tools}"
    )
    print(f"Web search tools executed: {search_tools}")
    print(f"Web search reply: {(search_chat.get('assistant_message') or {}).get('content', '')}")

    # (c) Elevated files_rag.read_file on /etc/hosts -> awaiting_approval + metadata-only preview -> deny
    status, read_session = request_json(
        "POST",
        "/sessions",
        {"title": "Phase 3 E2E Elevated Read", "model_profile": "primary"},
    )
    assert status == 201 and isinstance(read_session, dict)
    read_sid = read_session["id"]
    print(f"Elevated read session: {read_sid} (profile=primary)")

    status, read_chat = request_json(
        "POST",
        f"/sessions/{read_sid}/chat",
        {"content": "Use files_rag read_file to read /etc/hosts."},
    )
    assert status == 200 and isinstance(read_chat, dict)
    assert read_chat.get("status") == "awaiting_approval", (
        f"Expected awaiting_approval for /etc/hosts, got: {read_chat}"
    )
    pending = read_chat.get("pending_approvals") or []
    assert len(pending) == 1, f"Expected 1 pending approval, got: {pending}"
    ap = pending[0]
    assert ap.get("tool_name") == "files_rag.read_file", f"Unexpected tool: {ap}"

    preview_raw = ap.get("dry_run_preview") or ""
    preview = json.loads(preview_raw)
    assert preview.get("dry_run") is True, f"Expected dry_run=True preview: {preview}"
    assert "content" not in preview, f"File contents leaked in dry_run_preview: {preview}"
    assert "127.0.0.1" not in preview_raw and "localhost" not in preview_raw, (
        f"/etc/hosts contents leaked in dry_run_preview: {preview_raw}"
    )
    print(f"Metadata-only preview verified: {preview_raw}")

    status, resolved = request_json(
        "POST",
        f"/approvals/{ap['id']}/resolve",
        {"decision": "denied", "approved_by": "verify_phase3_e2e"},
    )
    assert status == 200 and isinstance(resolved, dict)
    assert (resolved.get("approval") or {}).get("status") == "denied", (
        f"Expected denied approval, got: {resolved}"
    )
    print("Pending approval cleanly denied.")
    print("Phase 3 E2E verification PASSED.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        sys.exit(1)
