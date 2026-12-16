"""Tests for SQLite WAL storage layer."""

import sqlite3
from pathlib import Path

import pytest

from assistant_agent.storage import ApprovalStatus, Database


def test_wal_mode_foreign_keys_and_auto_parent_dir(tmp_path: Path) -> None:
    db_file = tmp_path / "nested" / "dir" / "agent.db"
    with Database(db_file) as db:
        assert db_file.exists()
        journal_mode = db.connection.execute("PRAGMA journal_mode;").fetchone()[0]
        foreign_keys = db.connection.execute("PRAGMA foreign_keys;").fetchone()[0]
        busy_timeout = db.connection.execute("PRAGMA busy_timeout;").fetchone()[0]

        assert str(journal_mode).lower() == "wal"
        assert foreign_keys == 1
        assert busy_timeout == 5000

    # Idempotent re-open on existing DB
    with Database(db_file) as db2:
        tables = {
            row[0]
            for row in db2.connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert {"sessions", "messages", "audit_log", "approvals"}.issubset(tables)


def test_foreign_key_enforcement_on_messages(tmp_path: Path) -> None:
    with Database(tmp_path / "fk.db") as db, pytest.raises(sqlite3.IntegrityError):
        db.add_message("missing-session", "user", "hello")


def test_session_and_message_crud(tmp_path: Path) -> None:
    with Database(tmp_path / "sessions.db") as db:
        s1 = db.create_session("First session", model_profile="fast")
        s2 = db.create_session("Second session", model_profile="primary")

        m1 = db.add_message(s1.id, "user", "Check firewalld status")
        m2 = db.add_message(
            s1.id,
            "assistant",
            "Checking now.",
            reasoning_content="User asked for firewalld status.",
            tool_calls=[{"name": "fedora_sys.systemd_status", "arguments": {"unit": "firewalld"}}],
        )

        messages = db.get_messages(s1.id)
        assert [m.id for m in messages] == [m1.id, m2.id]
        assert messages[1].reasoning_content == "User asked for firewalld status."
        assert "fedora_sys.systemd_status" in (messages[1].tool_calls_json or "")

        sessions = db.list_sessions()
        assert {s.id for s in sessions} == {s1.id, s2.id}
        assert sessions[0].id == s1.id


def test_audit_log_record_and_update(tmp_path: Path) -> None:
    with Database(tmp_path / "audit.db") as db:
        session = db.create_session("Audit test")
        audit = db.record_audit_event(
            session_id=session.id,
            tool_name="fedora_sys.systemd_status",
            arguments={"unit": "firewalld.service"},
            policy_tier="tier_0_read_only",
            decision="auto_allow",
        )
        assert audit.result_summary is None

        updated = db.update_audit_result(
            audit.id,
            result_summary="active (running)",
            duration_ms=42,
        )
        assert updated.result_summary == "active (running)"
        assert updated.duration_ms == 42

        events = db.list_audit_events(session_id=session.id)
        assert len(events) == 1
        assert events[0].id == audit.id

        with pytest.raises(KeyError):
            db.update_audit_result("nonexistent", result_summary="fail")


def test_approval_pending_to_approved_and_denied_transitions(tmp_path: Path) -> None:
    with Database(tmp_path / "approvals.db") as db:
        session = db.create_session("Approval test")
        audit_1 = db.record_audit_event(
            session_id=session.id,
            tool_name="dev_ops.git_commit",
            arguments={"message": "feat: add config"},
            policy_tier="tier_1_local_write",
            decision="require_approval",
            dry_run_preview="1 file changed",
        )
        audit_2 = db.record_audit_event(
            session_id=session.id,
            tool_name="fedora_sys.dnf_install_upgrade",
            arguments={"packages": ["htop"]},
            policy_tier="tier_2_privileged",
            decision="require_approval_and_pkexec",
            dry_run_preview="Install htop",
        )

        ap1 = db.create_approval(
            audit_id=audit_1.id,
            session_id=session.id,
            tool_name="dev_ops.git_commit",
            arguments={"message": "feat: add config"},
            policy_tier="tier_1_local_write",
            dry_run_preview="1 file changed",
        )
        ap2 = db.create_approval(
            audit_id=audit_2.id,
            session_id=session.id,
            tool_name="fedora_sys.dnf_install_upgrade",
            arguments={"packages": ["htop"]},
            policy_tier="tier_2_privileged",
            dry_run_preview="Install htop",
        )

        pending = db.list_pending_approvals(session_id=session.id)
        assert [p.id for p in pending] == [ap1.id, ap2.id]

        approved = db.resolve_approval(ap1.id, ApprovalStatus.APPROVED, resolved_by="web-ui")
        assert approved.status == ApprovalStatus.APPROVED
        assert approved.resolved_at is not None

        denied = db.resolve_approval(ap2.id, ApprovalStatus.DENIED, resolved_by="kde-notification")
        assert denied.status == ApprovalStatus.DENIED
        assert denied.resolved_at is not None

        assert db.list_pending_approvals() == []

        audits = {a.id: a for a in db.list_audit_events(session_id=session.id)}
        assert audits[audit_1.id].approval_status == "approved"
        assert audits[audit_1.id].approved_by == "web-ui"
        assert audits[audit_2.id].approval_status == "denied"
        assert audits[audit_2.id].approved_by == "kde-notification"

        # Double-resolution and invalid status must fail
        with pytest.raises(ValueError):
            db.resolve_approval(ap1.id, ApprovalStatus.DENIED)
        with pytest.raises(ValueError):
            db.resolve_approval(ap1.id, ApprovalStatus.PENDING)
        with pytest.raises(KeyError):
            db.resolve_approval("missing-id", ApprovalStatus.APPROVED)
