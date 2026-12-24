"""Hermetic tests for Task 20B: Two-tier SQLite diff tray, earliest baseline, and 30-day TTL."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from assistant_agent.api.app import create_app
from assistant_agent.coding.diff_stats import (
    compute_rel_path,
    compute_unified_diff_stats,
    count_unified_diff_stats,
)
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.policy import PolicyEngine
from assistant_agent.storage import Database

TEST_TOKEN = "phase20b-test-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_TOKEN}"}


class _NoopLLM:
    async def health_check(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


class _NoopHub:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {}

    def list_openai_tools(self) -> list[dict[str, Any]]:
        return []


def _make_app(tmp_path: Path) -> tuple[Any, Path, Path]:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir(parents=True, exist_ok=True)
    dist_dir = tmp_path / "dist"
    (dist_dir / "assets").mkdir(parents=True)
    (dist_dir / "index.html").write_text(
        "<!doctype html><html><head></head><body><div id='root'></div></body></html>",
        encoding="utf-8",
    )
    db_path = tmp_path / "phase20b.db"
    cfg = DaemonConfig(
        db_path=db_path,
        token_path=tmp_path / "phase20b.token",
        default_profile="primary",
        model_profiles={
            "primary": ModelProfile(model="local-primary", display_name="Primary Local"),
        },
        google_credentials_dir=tmp_path / "creds",
        github_credentials_dir=tmp_path / "creds",
    )
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        static_dir=dist_dir,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_NoopLLM(),  # type: ignore[arg-type]
        mcp_hub=_NoopHub(),  # type: ignore[arg-type]
        api_token=TEST_TOKEN,
    )
    return app, db_path, ws_dir


def test_unified_diff_stats_ignores_headers_and_computes_exact_counts() -> None:
    before = "line1\nline2\nline3\n"
    after = "line1\nline2_mod\nline3\nline4\n"
    diff, adds, dels = compute_unified_diff_stats(before, after, "src/app.py")
    assert adds == 2
    assert dels == 1
    assert count_unified_diff_stats(diff) == (2, 1)
    assert "--- a/src/app.py" in diff
    assert "+++ b/src/app.py" in diff

    # New file
    diff_new, adds_new, dels_new = compute_unified_diff_stats(None, "a\nb\nc\n", "new.py")
    assert adds_new == 3
    assert dels_new == 0
    assert "--- /dev/null" in diff_new
    assert count_unified_diff_stats(diff_new) == (3, 0)

    assert compute_rel_path("/tmp/ws/src/a.py", "/tmp/ws") == "src/a.py"


def test_earliest_baseline_dedup_undo_keep_ttl_and_cascade(tmp_path: Path) -> None:
    db = Database(tmp_path / "tray.db")
    try:
        ws = tmp_path / "ws"
        ws.mkdir()
        sess = db.create_session("Phase 20B Tray", "primary", workspace_path=str(ws))

        # Turn 1 creates a.py (+10 -0)
        a_path = str((ws / "a.py").resolve())
        a_v1 = "\n".join(f"line_{i}" for i in range(10)) + "\n"
        rec_a1 = db.upsert_unreviewed_file_change(
            session_id=sess.id,
            canonical_path=a_path,
            rel_path="a.py",
            existed_before=False,
            content_before=None,
            sha256_before=None,
            after_text=a_v1,
            turn_id="turn-1",
        )
        assert rec_a1 is not None
        assert rec_a1.status == "created"
        assert rec_a1.additions == 10
        assert rec_a1.deletions == 0

        # Turn 2 edits a.py (+4 -2 vs v1 -> net +12 -0 vs original non-existent baseline!)
        a_v2 = "\n".join(f"line_{i}" for i in range(8)) + "\n" + "x1\nx2\nx3\nx4\n"
        rec_a2 = db.upsert_unreviewed_file_change(
            session_id=sess.id,
            canonical_path=a_path,
            rel_path="a.py",
            existed_before=True,  # must be ignored in favor of original existed_before=False
            content_before=a_v1,
            sha256_before="sha-v1",
            after_text=a_v2,
            turn_id="turn-2",
        )
        assert rec_a2 is not None
        assert rec_a2.existed_before is False
        assert rec_a2.content_before is None
        assert rec_a2.first_turn_id == "turn-1"
        assert rec_a2.last_turn_id == "turn-2"
        assert rec_a2.additions == 12
        assert rec_a2.deletions == 0

        # Turn 2 also modifies pre-existing b.py
        b_path = str((ws / "b.py").resolve())
        rec_b = db.upsert_unreviewed_file_change(
            session_id=sess.id,
            canonical_path=b_path,
            rel_path="b.py",
            existed_before=True,
            content_before="alpha\nbeta\n",
            sha256_before="sha-b0",
            after_text="alpha\ngamma\ndelta\n",
            turn_id="turn-2",
        )
        assert rec_b is not None
        assert rec_b.status == "modified"
        assert rec_b.additions == 2
        assert rec_b.deletions == 1

        tray = db.list_unreviewed_file_changes(sess.id)
        assert len(tray) == 2

        # Reverting b.py back to original baseline removes its row cleanly.
        assert (
            db.upsert_unreviewed_file_change(
                session_id=sess.id,
                canonical_path=b_path,
                rel_path="b.py",
                existed_before=True,
                content_before="alpha\ngamma\ndelta\n",
                sha256_before="sha-b1",
                after_text="alpha\nbeta\n",
                turn_id="turn-3",
            )
            is None
        )
        assert len(db.list_unreviewed_file_changes(sess.id)) == 1

        # Save a lightweight 30-day TTL inline summary
        summary = db.save_turn_diff_summary(
            session_id=sess.id,
            turn_id="turn-2",
            message_id="msg-2",
            files=[
                {
                    "path": a_path,
                    "rel_path": "a.py",
                    "status": "created",
                    "additions": 12,
                    "deletions": 0,
                    "diff_preview": "@@ -0,0 +1,12 @@\n+line_0\n",
                }
            ],
            ttl_days=30,
        )
        assert summary.expires_at > summary.created_at + 29 * 86400

        # Deleting unreviewed tray rows immediately clears Tier 1 while keeping Tier 2 summary
        deleted = db.delete_unreviewed_file_changes(sess.id)
        assert len(deleted) == 1
        assert db.list_unreviewed_file_changes(sess.id) == []
        assert len(db.list_turn_diff_summaries(sess.id)) == 1

        # Hygiene sweep must NOT prune unexpired REAL epoch TTL row
        hyg_fresh = db.run_sqlite_hygiene(ttl_days=30, force=True)
        assert hyg_fresh["ttl_rows_pruned"] == 0
        assert len(db.list_turn_diff_summaries(sess.id)) == 1

        # Backdate expires_at past now -> hygiene sweep prunes it cleanly
        db._conn.execute(
            "UPDATE turn_diff_summaries SET expires_at = ? WHERE id = ?",
            (time.time() - 60.0, summary.id),
        )
        db._conn.commit()
        assert db.list_turn_diff_summaries(sess.id) == []
        hyg_exp = db.run_sqlite_hygiene(ttl_days=30, force=True)
        assert hyg_exp["ttl_rows_pruned"] == 1
        assert db.list_turn_diff_summaries(sess.id, include_expired=True) == []

        # Cascade integrity on delete_session
        db.upsert_unreviewed_file_change(
            session_id=sess.id,
            canonical_path=a_path,
            rel_path="a.py",
            existed_before=False,
            content_before=None,
            sha256_before=None,
            after_text="hello\n",
            turn_id="turn-4",
        )
        db.save_turn_diff_summary(
            session_id=sess.id,
            turn_id="turn-4",
            message_id="msg-4",
            files=[
                {
                    "path": a_path,
                    "rel_path": "a.py",
                    "status": "created",
                    "additions": 1,
                    "deletions": 0,
                    "diff_preview": "+hello",
                }
            ],
        )
        assert db.delete_session(sess.id) is True
        assert (
            db._conn.execute(
                "SELECT COUNT(*) FROM unreviewed_file_changes WHERE session_id = ?",
                (sess.id,),
            ).fetchone()[0]
            == 0
        )
        assert (
            db._conn.execute(
                "SELECT COUNT(*) FROM turn_diff_summaries WHERE session_id = ?",
                (sess.id,),
            ).fetchone()[0]
            == 0
        )
    finally:
        db.close()


def test_session_changes_endpoints_keep_undo_and_summary_fallback(tmp_path: Path) -> None:
    app, db_path, ws_dir = _make_app(tmp_path)
    with TestClient(app) as client:
        r_sess = client.post(
            "/sessions",
            headers=AUTH_HEADERS,
            json={
                "title": "REST 20B",
                "model_profile": "primary",
                "coding_mode": "code",
                "permission_mode": "turbo",
                "workspace_path": str(ws_dir),
            },
        )
        assert r_sess.status_code == 201
        sid = r_sess.json()["id"]

        file_a = ws_dir / "a.py"
        file_b = ws_dir / "b.py"
        file_a.write_text("new file line 1\nnew file line 2\n", encoding="utf-8")
        file_b.write_text("orig 1\nchanged 2\nadded 3\n", encoding="utf-8")

        db_seed = Database(db_path)
        try:
            db_seed.upsert_unreviewed_file_change(
                session_id=sid,
                canonical_path=str(file_a.resolve()),
                rel_path="a.py",
                existed_before=False,
                content_before=None,
                sha256_before=None,
                after_text=file_a.read_text(encoding="utf-8"),
                turn_id="t1",
            )
            db_seed.upsert_unreviewed_file_change(
                session_id=sid,
                canonical_path=str(file_b.resolve()),
                rel_path="b.py",
                existed_before=True,
                content_before="orig 1\norig 2\n",
                sha256_before="sha0",
                after_text=file_b.read_text(encoding="utf-8"),
                turn_id="t2",
            )
            msg = db_seed.add_message(sid, "assistant", "Done.", duration_ms=1420)
            db_seed.save_turn_diff_summary(
                session_id=sid,
                turn_id="t2",
                message_id=msg.id,
                files=[
                    {
                        "path": str(file_a.resolve()),
                        "rel_path": "a.py",
                        "status": "created",
                        "additions": 2,
                        "deletions": 0,
                        "diff_preview": "@@ -0,0 +1,2 @@\n+new file line 1\n+new file line 2",
                    }
                ],
            )
        finally:
            db_seed.close()

        # GET /sessions/{id}/messages includes duration_ms + turn_diff_summary
        msgs_resp = client.get(f"/sessions/{sid}/messages", headers=AUTH_HEADERS)
        assert msgs_resp.status_code == 200
        m0 = msgs_resp.json()[0]
        assert m0["duration_ms"] == 1420
        assert m0["turn_diff_summary"]["total_files"] == 1
        assert m0["turn_diff_summary"]["total_additions"] == 2

        # GET /sessions/{id}/changes returns both unreviewed files
        ch_resp = client.get(f"/sessions/{sid}/changes", headers=AUTH_HEADERS)
        assert ch_resp.status_code == 200
        data = ch_resp.json()
        assert len(data["unreviewed_files"]) == 2
        assert len(data["turn_summaries"]) == 1

        # GET /sessions/{id}/changes/diff computes baseline -> disk live
        diff_resp = client.get(
            f"/sessions/{sid}/changes/diff",
            params={"path": str(file_b.resolve())},
            headers=AUTH_HEADERS,
        )
        assert diff_resp.status_code == 200
        diff_data = diff_resp.json()
        assert diff_data["source"] == "unreviewed"
        assert diff_data["additions"] == 2
        assert diff_data["deletions"] == 1

        # Per-file Undo on a.py deletes file from disk and removes only a.py row
        undo_a = client.post(
            f"/sessions/{sid}/changes/undo",
            headers=AUTH_HEADERS,
            json={"paths": [str(file_a.resolve())]},
        )
        assert undo_a.status_code == 200
        assert not file_a.exists()
        assert undo_a.json()["remaining_count"] == 1

        # Undo all restores b.py to original content and empties unreviewed_file_changes
        undo_all = client.post(f"/sessions/{sid}/changes/undo", headers=AUTH_HEADERS, json={})
        assert undo_all.status_code == 200
        assert file_b.read_text(encoding="utf-8") == "orig 1\norig 2\n"
        assert undo_all.json()["remaining_count"] == 0

        # Post-undo diff request for a.py falls back to Tier 2 30-day TTL summary
        summary_diff = client.get(
            f"/sessions/{sid}/changes/diff",
            params={"path": str(file_a.resolve())},
            headers=AUTH_HEADERS,
        )
        assert summary_diff.status_code == 200
        assert summary_diff.json()["source"] == "summary"

        # Protected path undo check fails closed with 403
        ssh_target = tmp_path / ".ssh" / "id_rsa"
        db_prot = Database(db_path)
        try:
            db_prot.upsert_unreviewed_file_change(
                session_id=sid,
                canonical_path=str(ssh_target.resolve()),
                rel_path="id_rsa",
                existed_before=True,
                content_before="secret",
                sha256_before="x",
                after_text="changed",
                turn_id="t3",
            )
        finally:
            db_prot.close()
        r_prot = client.post(
            f"/sessions/{sid}/changes/undo",
            headers=AUTH_HEADERS,
            json={"paths": [str(ssh_target.resolve())]},
        )
        assert r_prot.status_code == 403
