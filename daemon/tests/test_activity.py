"""Hermetic unit and API tests for the unified Activity ledger (Phase 8 / Task 8.6A)."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from assistant_agent.agent.activity import classify_activity, extract_target_resource
from assistant_agent.agent.orchestrator import AgentOrchestrator
from assistant_agent.api import create_app
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse, LLMToolCall
from assistant_agent.mcp import canonical_to_wire_name
from assistant_agent.memory.dlp import REDACTED_PLACEHOLDER
from assistant_agent.policy import PolicyEngine
from assistant_agent.storage import Database

TEST_API_TOKEN = "activity-test-daemon-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}


class _ScriptedLLM:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)

    async def health_check(self) -> bool:
        return True

    async def chat_completion(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 2048,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        if not self._responses:
            raise AssertionError("ScriptedLLM ran out of responses")
        return self._responses.pop(0)

    async def vision_completion(
        self,
        *,
        prompt: str,
        image_data_uri: str,
        profile: ModelProfile | None = None,
        max_tokens: int = 512,
    ) -> dict[str, Any]:
        return {"content": "ok", "model": "vision", "usage": {}}


class _StubHub:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {"fedora_sys": 6, "dev_ops": 5}

    def list_openai_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("fedora_sys.disk_usage"),
                    "description": "Inspect disk usage.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("dev_ops.git_commit"),
                    "description": "Commit local git changes.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        ]

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        if canonical_name == "fedora_sys.disk_usage":
            return '{"ok": true, "free_gib": 42.0}'
        if canonical_name == "dev_ops.git_commit":
            if arguments.get("dry_run"):
                return '{"ok": true, "dry_run": true}'
            return '{"ok": true, "committed": true}'
        return '{"ok": true}'


def test_classify_activity_scopes_and_action_types() -> None:
    # System ops entries
    assert classify_activity("system", "skills.create", 1) == ("system_ops", "system")
    assert classify_activity("tool_call", "data.upload", "tier_1_local_write") == (
        "system_ops",
        "system",
    )
    assert classify_activity("tool_call", "workspace.repo_clone", 1, session_id="s1") == (
        "system_ops",
        "system",
    )
    assert classify_activity("tool_call", "session.manual_compact", 0, session_id="s1") == (
        "system_ops",
        "system",
    )
    assert classify_activity("tool_call", "ops.backup_create", 1) == ("system_ops", "system")
    assert classify_activity("system_op", "custom.anything", 0) == ("system_ops", "system")
    assert classify_activity("tool_call", None, None) == ("system_ops", "system")

    # Agent chat: read
    assert classify_activity("tool_call", "fedora_sys.disk_usage", 0, session_id="s1") == (
        "agent_chat",
        "read",
    )
    assert classify_activity("tool_call", "fedora_sys.dnf_check_update", "tier_0_read_only") == (
        "agent_chat",
        "read",
    )
    assert classify_activity("tool_call", "fedora_sys.systemd_status", 0) == (
        "agent_chat",
        "read",
    )
    assert classify_activity("tool_call", "data.search", 0, session_id=None) == (
        "agent_chat",
        "read",
    )
    assert classify_activity("tool_call", "skills.load", 0, session_id="s1") == (
        "agent_chat",
        "read",
    )
    assert classify_activity("tool_call", "web_search.web_search", 0) == ("agent_chat", "read")
    assert classify_activity("tool_call", "kde_wayland.screenshot_region", 0) == (
        "agent_chat",
        "read",
    )

    # Agent chat: local_write
    assert classify_activity("tool_call", "dev_ops.git_commit", 1, session_id="s1") == (
        "agent_chat",
        "local_write",
    )
    assert classify_activity("tool_call", "files_rag.write_or_edit_file", 1) == (
        "agent_chat",
        "local_write",
    )
    assert classify_activity("tool_call", "memory.save", "tier_0_read_only", session_id="s1") == (
        "agent_chat",
        "local_write",
    )
    assert classify_activity("tool_call", "browser.browser_click", 1) == (
        "agent_chat",
        "local_write",
    )
    assert classify_activity("tool_call", "kde_wayland.clipboard_write", 1) == (
        "agent_chat",
        "local_write",
    )

    # Agent chat: external_send
    assert classify_activity("tool_call", "mail.send_email", 1, session_id="s1") == (
        "agent_chat",
        "external_send",
    )
    assert classify_activity("tool_call", "google.calendar_create_event", None) == (
        "agent_chat",
        "external_send",
    )
    assert classify_activity("tool_call", "github.create_issue", 1) == (
        "agent_chat",
        "external_send",
    )
    assert classify_activity("tool_call", "browser.browser_submit_form", 1) == (
        "agent_chat",
        "external_send",
    )
    assert classify_activity("tool_call", "custom.webhook", 3) == ("agent_chat", "external_send")

    # Agent chat: privileged
    assert classify_activity(
        "tool_call", "fedora_sys.dnf_install_upgrade", "tier_2_privileged", session_id="s1"
    ) == ("agent_chat", "privileged")
    assert classify_activity("tool_call", "fedora_sys.systemd_system_action", 2) == (
        "agent_chat",
        "privileged",
    )
    assert classify_activity("tool_call", "fedora_sys.dnf_remove", None) == (
        "agent_chat",
        "privileged",
    )
    assert classify_activity("tool_call", "dev_ops.run_command", 2) == ("agent_chat", "privileged")


def test_extract_target_resource_priority_cap_and_dlp() -> None:
    # Priority: path wins over url and query
    res = extract_target_resource(
        "files_rag.read_file",
        {"query": "ignore", "url": "https://example.com", "path": "/home/user/Documents/notes.md"},
    )
    assert res == "/home/user/Documents/notes.md"

    # Recipients list formatting
    recip = extract_target_resource(
        "mail.send_email",
        {"recipients": ["alice@example.com", "bob@example.com"], "query": "fallback"},
    )
    assert recip == "alice@example.com, bob@example.com"

    # DLP redaction of embedded secrets
    scrubbed = extract_target_resource(
        "dev_ops.run_command",
        {
            "command": (
                "curl -H 'Authorization: Bearer secret-jwt-token-123456' "
                "https://api.example.com?token=ghp_1234567890abcdef1234"
            )
        },
    )
    assert "secret-jwt-token-123456" not in scrubbed
    assert "ghp_1234567890abcdef1234" not in scrubbed
    assert REDACTED_PLACEHOLDER in scrubbed

    # Extra secrets redaction + 240-char cap
    long_target = "https://example.com/" + ("a" * 300) + " my-daemon-secret-xyz"
    capped = extract_target_resource(
        "web_search.fetch_page",
        {"url": long_target},
        extra_secrets=("my-daemon-secret-xyz",),
    )
    assert len(capped) <= 240
    assert capped.endswith("...")
    assert "my-daemon-secret-xyz" not in capped


def test_legacy_audit_log_migration_backfills_scope_action_and_target(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            model_profile TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE audit_log (
            id TEXT PRIMARY KEY,
            session_id TEXT REFERENCES sessions(id) ON DELETE SET NULL,
            tool_name TEXT NOT NULL,
            arguments_json TEXT NOT NULL,
            policy_tier TEXT NOT NULL,
            decision TEXT NOT NULL,
            dry_run_preview TEXT,
            approval_status TEXT,
            approved_by TEXT,
            result_summary TEXT,
            error_text TEXT,
            duration_ms INTEGER,
            created_at TEXT NOT NULL
        );
        INSERT INTO sessions (id, title, model_profile, created_at, updated_at)
        VALUES (
            's_old', 'Old Chat', 'fast',
            '2026-10-01T10:00:00+00:00', '2026-10-01T10:00:00+00:00'
        );
        INSERT INTO audit_log (
            id, session_id, tool_name, arguments_json, policy_tier, decision,
            approval_status, duration_ms, created_at
        ) VALUES (
            'a_chat', 's_old', 'fedora_sys.disk_usage', '{"path":"/home"}',
            'tier_0_read_only', 'auto_allow', 'auto_allowed', 12, '2026-10-01T10:01:00+00:00'
        );
        INSERT INTO audit_log (
            id, session_id, tool_name, arguments_json, policy_tier, decision,
            approval_status, duration_ms, created_at
        ) VALUES (
            'a_ops', NULL, 'ops.backup_create', '{"keep":7}',
            'tier_1_local_write', 'auto_allow', 'approved', 55, '2026-10-01T10:02:00+00:00'
        );
        """
    )
    conn.commit()
    conn.close()

    with Database(db_path) as db:
        cols = {
            r["name"] for r in db.connection.execute("PRAGMA table_info(audit_log);").fetchall()
        }
        assert {"event_scope", "action_type", "target_resource", "model_profile"}.issubset(cols)

        chat_res = db.query_activity(scope="agent_chat")
        assert chat_res.total == 1
        assert chat_res.items[0].id == "a_chat"
        assert chat_res.items[0].action_type == "read"
        assert chat_res.items[0].target_resource == "/home"
        assert chat_res.items[0].session_title == "Old Chat"

        ops_res = db.query_activity(scope="system_ops")
        assert ops_res.total == 1
        assert ops_res.items[0].id == "a_ops"
        assert ops_res.items[0].action_type == "system"


@pytest.mark.anyio
async def test_orchestrator_records_activity_metadata_and_duration(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "orch.db")
    llm = _ScriptedLLM(
        [
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="c1",
                        name="fedora_sys__disk_usage",
                        arguments_raw='{"path": "/"}',
                    ),
                ),
                model="fast",
                usage={},
            ),
            LLMResponse(
                content="42 GiB free.",
                reasoning_content=None,
                tool_calls=(),
                model="fast",
                usage={},
            ),
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="c2",
                        name="dev_ops__git_commit",
                        arguments_raw='{"repo_path": "/tmp/repo", "message": "init"}',
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Committed.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )
    with Database(cfg.db_path) as db:
        orchestrator = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=_StubHub(),  # type: ignore[arg-type]
            enable_auto_summarize=False,
        )
        sess = db.create_session("Orch Activity", model_profile="fast")

        turn1 = await orchestrator.run_turn(sess.id, "Check disk")
        assert turn1.status == "completed"

        turn2 = await orchestrator.run_turn(sess.id, "Commit", model_profile="primary")
        assert turn2.status == "awaiting_approval"
        await orchestrator.resolve_approval(
            turn2.pending_approvals[0].id, "approved", approved_by="operator"
        )

        act = db.query_activity(scope="agent_chat", sort_by="created_at", sort_dir="asc")
        assert act.total == 2
        disk_row, commit_row = act.items
        assert disk_row.event_scope == "agent_chat"
        assert disk_row.action_type == "read"
        assert disk_row.target_resource == "/"
        assert disk_row.model_profile == "fast"
        assert disk_row.duration_ms is not None and disk_row.duration_ms >= 0
        assert disk_row.status == "completed"

        assert commit_row.event_scope == "agent_chat"
        assert commit_row.action_type == "local_write"
        assert commit_row.target_resource == "/tmp/repo"
        assert commit_row.model_profile == "primary"
        assert commit_row.duration_ms is not None and commit_row.duration_ms >= 0
        assert commit_row.status == "completed"


def test_activity_http_filter_sort_export_and_safe_deletions(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "api_activity.db", token_path=tmp_path / "daemon.token")
    now = datetime.now(UTC)
    old_ts = (now - timedelta(days=45)).isoformat()
    mid_ts = (now - timedelta(days=5)).isoformat()
    new_ts = now.isoformat()

    with Database(cfg.db_path) as seed_db:
        s1 = seed_db.create_session("Alpha Workspace", model_profile="fast")
        s2 = seed_db.create_session("Beta Deploy", model_profile="primary")

        r1 = seed_db.record_audit_event(
            session_id=s1.id,
            tool_name="files_rag.read_file",
            arguments={"path": "/home/user/Documents/report.md"},
            policy_tier="tier_0_read_only",
            decision="auto_allow",
            approval_status="auto_allowed",
            result_summary="Read 20 lines",
            duration_ms=15,
            model_profile="fast",
        )
        r2 = seed_db.record_audit_event(
            session_id=s1.id,
            tool_name="dev_ops.git_commit",
            arguments={"repo_path": "/tmp/demo", "message": "api_key=sk-1234567890abcdef"},
            policy_tier="tier_1_local_write",
            decision="require_approval",
            approval_status="approved",
            approved_by="operator",
            result_summary="Committed",
            duration_ms=120,
            model_profile="primary",
        )
        r3 = seed_db.record_audit_event(
            session_id=s2.id,
            tool_name="fedora_sys.dnf_install_upgrade",
            arguments={"package": '=HYPERLINK("http://evil","bad")'},
            policy_tier="tier_2_privileged",
            decision="require_approval_and_pkexec",
            approval_status="denied",
            approved_by="operator",
            error_text="User denied pkexec",
            duration_ms=None,
            model_profile="primary",
        )
        r4 = seed_db.record_audit_event(
            session_id=None,
            tool_name="ops.backup_create",
            arguments={"keep": 7},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary="Backup created",
            duration_ms=250,
        )

        with seed_db.connection:
            seed_db.connection.execute(
                "UPDATE audit_log SET created_at = ? WHERE id = ?", (old_ts, r1.id)
            )
            seed_db.connection.execute(
                "UPDATE audit_log SET created_at = ? WHERE id = ?", (mid_ts, r4.id)
            )
            seed_db.connection.execute(
                "UPDATE audit_log SET created_at = ? WHERE id IN (?, ?)", (new_ts, r2.id, r3.id)
            )

    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_ScriptedLLM([]),  # type: ignore[arg-type]
        mcp_hub=_StubHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        # Backward compatibility: GET /audit still returns raw list
        audit_resp = client.get("/audit")
        assert audit_resp.status_code == 200
        assert len(audit_resp.json()) == 4

        # Default scope is agent_chat (3 entries, excludes r4 system_ops)
        chat_resp = client.get("/activity")
        assert chat_resp.status_code == 200
        chat_data = chat_resp.json()
        assert chat_data["total"] == 3
        assert chat_data["counts_by_scope"] == {"agent_chat": 3, "system_ops": 1}
        assert chat_data["counts_by_action"]["read"] == 1
        assert chat_data["counts_by_action"]["local_write"] == 1
        assert chat_data["counts_by_action"]["privileged"] == 1
        assert len(chat_data["sessions"]) == 2

        # Scope=system_ops returns r4
        sys_resp = client.get("/activity?scope=system_ops")
        assert sys_resp.status_code == 200
        assert [i["id"] for i in sys_resp.json()["items"]] == [r4.id]

        # Action filter & session filter & search
        priv_resp = client.get("/activity?scope=agent_chat&action_type=privileged")
        assert priv_resp.status_code == 200
        assert [i["id"] for i in priv_resp.json()["items"]] == [r3.id]
        assert priv_resp.json()["items"][0]["status"] == "denied"

        q_resp = client.get("/activity?scope=all&q=Alpha")
        assert q_resp.status_code == 200
        assert {i["id"] for i in q_resp.json()["items"]} == {r1.id, r2.id}

        # Sorting checks
        dur_desc = client.get("/activity?scope=all&sort_by=duration_ms&sort_dir=desc").json()
        assert [i["id"] for i in dur_desc["items"]] == [r4.id, r2.id, r1.id, r3.id]

        tool_asc = client.get("/activity?scope=agent_chat&sort_by=tool_name&sort_dir=asc").json()
        assert [i["tool_name"] for i in tool_asc["items"]] == [
            "dev_ops.git_commit",
            "fedora_sys.dnf_install_upgrade",
            "files_rag.read_file",
        ]

        # Date validation errors & YYYY-MM-DD boundary normalization
        assert client.get("/activity?from_date=not-a-date").status_code == 400
        assert client.get("/activity?from_date=2026-12-20&to_date=2026-12-01").status_code == 400
        today_str = now.strftime("%Y-%m-%d")
        today_only = client.get(
            f"/activity?scope=all&from_date={today_str}&to_date={today_str}"
        ).json()
        assert {i["id"] for i in today_only["items"]} == {r2.id, r3.id}

        # JSON export (DLP scrubbed!)
        json_exp = client.get("/activity/export?format=json&scope=all")
        assert json_exp.status_code == 200
        assert (
            json_exp.headers["content-disposition"]
            == 'attachment; filename="assistant-activity.json"'
        )
        assert "sk-1234567890abcdef" not in json_exp.text
        exported = json.loads(json_exp.text)
        assert exported["count"] == 4

        # CSV export (formula injection neutralization + DLP scrubbing!)
        csv_exp = client.get("/activity/export?format=csv&scope=all")
        assert csv_exp.status_code == 200
        assert (
            csv_exp.headers["content-disposition"]
            == 'attachment; filename="assistant-activity.csv"'
        )
        assert "sk-1234567890abcdef" not in csv_exp.text
        parsed_rows = list(csv.DictReader(io.StringIO(csv_exp.text)))
        assert len(parsed_rows) == 4
        r3_csv = next(row for row in parsed_rows if row["id"] == r3.id)
        assert r3_csv["target_resource"].startswith("'=HYPERLINK")

        # Fail-closed DELETE /activity guardrails
        assert client.delete("/activity").status_code == 400
        assert client.delete("/activity?older_than_days=0").status_code == 400
        assert (
            client.delete(f"/activity?from_date={today_str}&older_than_days=30").status_code == 400
        )
        assert client.delete("/activity?from_date=2026-12-20&to_date=2026-12-01").status_code == 400

        # Retention delete: older_than_days=30 deletes only r1 (45 days old)
        ret_del = client.delete("/activity?older_than_days=30&scope=all")
        assert ret_del.status_code == 200
        ret_data = ret_del.json()
        assert ret_data["deleted_count"] == 1
        assert ret_data["mode"] == "older_than_days"
        assert ret_data["cutoff_iso"] is not None

        # Single-entry delete: 200 then 404
        single_del = client.delete(f"/activity/{r3.id}")
        assert single_del.status_code == 200
        assert single_del.json() == {"deleted": True, "id": r3.id}
        assert client.delete(f"/activity/{r3.id}").status_code == 404

        # Date-range delete scoped to system_ops deletes r4, preserves r2 (agent_chat)
        mid_str = (now - timedelta(days=5)).strftime("%Y-%m-%d")
        range_del = client.delete(
            f"/activity?from_date={mid_str}&to_date={mid_str}&scope=system_ops"
        )
        assert range_del.status_code == 200
        assert range_del.json()["deleted_count"] == 1
        assert range_del.json()["mode"] == "range"

        remaining = client.get("/activity?scope=all").json()
        assert [i["id"] for i in remaining["items"]] == [r2.id]
