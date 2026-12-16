"""Hermetic tests for prompt greeting discipline and /ops/* maintenance & diagnostic routes."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from assistant_agent.agent.prompts import DEFAULT_PROMPT_SECTIONS
from assistant_agent.api import create_app
from assistant_agent.config import DaemonConfig
from assistant_agent.ops import OpsService
from assistant_agent.policy import PolicyEngine
from assistant_agent.storage import Database

TEST_TOKEN = "ops-secret-token-1234567890"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_TOKEN}"}


class _DummyLLM:
    async def health_check(self) -> bool:
        return True

    async def chat_completion(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("chat_completion not expected in ops tests")

    async def vision_completion(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"content": "ok", "model": "vision", "usage": {}}


class _DummyHub:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {"fedora_sys": 9}

    def list_openai_tools(self) -> list[dict[str, Any]]:
        return []

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        return '{"ok": true}'


def _make_ops_app(
    tmp_path: Path,
    *,
    doctor_runner: Any = None,
    journalctl_runner: Any = None,
    audit_runner: Any = None,
) -> tuple[Any, Path]:
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    db_path = runtime_dir / "assistant_agent.db"
    token_path = runtime_dir / "daemon.token"
    token_path.write_text(f"{TEST_TOKEN}\n", encoding="utf-8")
    os.chmod(token_path, 0o600)

    cfg = DaemonConfig(db_path=db_path, token_path=token_path, uploads_dir=runtime_dir / "uploads")
    ops = OpsService(
        repo_root=tmp_path,
        runtime_dir=runtime_dir,
        db_path=db_path,
        token_path=token_path,
        api_token=TEST_TOKEN,
        doctor_runner=doctor_runner,
        journalctl_runner=journalctl_runner,
        audit_runner=audit_runner,
    )
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_DummyLLM(),  # type: ignore[arg-type]
        mcp_hub=_DummyHub(),  # type: ignore[arg-type]
        ops_service=ops,
        api_token=TEST_TOKEN,
    )
    return app, runtime_dir


def test_default_tool_guidance_forbids_reflexive_greeting_tools() -> None:
    guidance = DEFAULT_PROMPT_SECTIONS["tool_guidance"]
    assert "Only Call Tools When Needed" in guidance
    assert "WITHOUT calling any tools" in guidance
    assert "Always call fedora_sys.get_current_time" not in guidance
    assert "Call fedora_sys.get_current_time" in guidance


def test_ops_endpoints_require_bearer_auth(tmp_path: Path) -> None:
    app, _ = _make_ops_app(tmp_path)
    with TestClient(app) as client:
        endpoints = [
            ("GET", "/ops/status", None),
            ("POST", "/ops/doctor", None),
            ("GET", "/ops/backups", None),
            ("POST", "/ops/backups", {"keep": 7}),
            ("POST", "/ops/backups/backup_20261216_103548Z/verify", None),
            ("DELETE", "/ops/backups/backup_20261216_103548Z", None),
            ("GET", "/ops/cleanup/preview", None),
            ("POST", "/ops/cleanup/apply", {"days": 7}),
            ("POST", "/ops/sqlite/checkpoint", None),
            ("GET", "/ops/logs/daemon", None),
            ("POST", "/ops/audit/run", None),
            ("GET", "/ops/audit/status", None),
        ]
        for method, path, body in endpoints:
            resp = client.request(method, path, json=body)
            assert resp.status_code == 401, f"{method} {path} returned {resp.status_code}"


def test_ops_status_backups_verify_delete_and_audit(tmp_path: Path) -> None:
    app, runtime_dir = _make_ops_app(tmp_path)
    with TestClient(app, headers=AUTH_HEADERS) as client:
        status_resp = client.get("/ops/status")
        assert status_resp.status_code == 200
        sdata = status_resp.json()
        assert sdata["ok"] is True
        assert sdata["audit_running"] is False
        assert sdata["databases"]["assistant_agent.db"]["exists"] is True

        create_resp = client.post("/ops/backups", json={"keep": 5})
        assert create_resp.status_code == 200
        cdata = create_resp.json()
        assert cdata["ok"] is True
        backup_name = Path(cdata["backup_dir"]).name

        list_resp = client.get("/ops/backups")
        assert list_resp.status_code == 200
        ldata = list_resp.json()
        assert ldata["count"] == 1
        assert ldata["backups"][0]["name"] == backup_name
        assert ldata["backups"][0]["manifest_valid"] is True

        verify_ok = client.post(f"/ops/backups/{backup_name}/verify")
        assert verify_ok.status_code == 200
        assert verify_ok.json()["ok"] is True

        assert client.post("/ops/backups/bad_name/verify").status_code == 400
        assert client.post("/ops/backups/backup_20200101_000000Z/verify").status_code == 404

        # Traversal & invalid names rejected with 400/404; daemon.token untouched
        assert client.delete("/ops/backups/..%2Fdaemon.token").status_code in {400, 404}
        assert client.delete("/ops/backups/..daemon.token").status_code == 400
        assert client.delete("/ops/backups/not_a_backup").status_code == 400
        assert (runtime_dir / "daemon.token").is_file()
        assert client.delete("/ops/backups/backup_20200101_000000Z").status_code == 404

        del_ok = client.delete(f"/ops/backups/{backup_name}")
        assert del_ok.status_code == 200
        assert del_ok.json()["deleted"] is True
        assert del_ok.json()["remaining_backups"] == []

        audits = client.get("/audit?limit=10").json()
        tools = {a["tool_name"] for a in audits}
        assert "ops.backup_create" in tools
        assert "ops.backup_delete" in tools


def test_ops_cleanup_preview_vs_apply_and_sqlite_checkpoint(tmp_path: Path) -> None:
    app, runtime_dir = _make_ops_app(tmp_path)
    uploads_dir = runtime_dir / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    old_mtime = time.time() - (10 * 86400)

    with Database(runtime_dir / "assistant_agent.db") as db:
        sess = db.create_session("Ops Cleanup")
        db.add_message(sess.id, "user", "img", attachments=["runtime/uploads/kept.png"])

    kept = uploads_dir / "kept.png"
    kept.write_bytes(b"kept")
    os.utime(kept, (old_mtime, old_mtime))

    stale = uploads_dir / "stale.png"
    stale.write_bytes(b"stale-bytes")
    os.utime(stale, (old_mtime, old_mtime))

    with TestClient(app, headers=AUTH_HEADERS) as client:
        prev = client.get("/ops/cleanup/preview?days=7")
        assert prev.status_code == 200
        pdata = prev.json()
        assert pdata["dry_run"] is True
        assert pdata["skipped_referenced_uploads"] == 1
        assert pdata["count"] == 1
        assert kept.exists() and stale.exists()

        applied = client.post("/ops/cleanup/apply", json={"days": 7})
        assert applied.status_code == 200
        adata = applied.json()
        assert adata["dry_run"] is False
        assert adata["count"] == 1
        assert not stale.exists()
        assert kept.exists()

        ckpt = client.post("/ops/sqlite/checkpoint")
        assert ckpt.status_code == 200
        ckdata = ckpt.json()
        assert ckdata["ok"] is True
        assert ckdata["busy"] == 0

        audits = client.get("/audit?limit=10").json()
        tools = {a["tool_name"] for a in audits}
        assert "ops.cleanup_apply" in tools
        assert "ops.sqlite_checkpoint" in tools


def test_ops_logs_allowlist_clamping_and_dlp_redaction(tmp_path: Path) -> None:
    seen_argv: list[list[str]] = []

    def _fake_journalctl(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen_argv.append(argv)
        return subprocess.CompletedProcess(
            args=argv,
            returncode=0,
            stdout=(
                f"2026-12-16T16:00:00+0530 host daemon[1]: Bearer {TEST_TOKEN}\n"
                "2026-12-16T16:00:01+0530 host daemon[1]: key=sk-ant-1234567890abcdef\n"
            ),
            stderr="",
        )

    app, _ = _make_ops_app(tmp_path, journalctl_runner=_fake_journalctl)
    with TestClient(app, headers=AUTH_HEADERS) as client:
        assert client.get("/ops/logs/sshd").status_code == 400
        assert client.get("/ops/logs/..%2Ffoo").status_code in {400, 404}

        r_low = client.get("/ops/logs/daemon?lines=1")
        assert r_low.status_code == 200
        assert r_low.json()["lines"] == 10
        assert r_low.json()["unit"] == "assistant-agent-daemon.service"
        assert TEST_TOKEN not in r_low.json()["log_text"]
        assert "sk-ant-1234567890abcdef" not in r_low.json()["log_text"]
        assert "[REDACTED_SECRET]" in r_low.json()["log_text"]
        assert seen_argv[-1][seen_argv[-1].index("-n") + 1] == "10"

        r_high = client.get("/ops/logs/llm?lines=999")
        assert r_high.status_code == 200
        assert r_high.json()["lines"] == 200
        assert r_high.json()["unit"] == "assistant-agent-llm.service"


def test_ops_doctor_and_single_flight_audit(tmp_path: Path) -> None:
    def _fake_doctor(runtime_dir: Path) -> dict[str, Any]:
        return {
            "overall_status": "pass",
            "timestamp_utc": "2026-12-16T10:50:00+00:00",
            "runtime_dir": str(runtime_dir),
            "checks": [
                {
                    "name": f"check_{idx}",
                    "status": "pass",
                    "summary": "ok",
                    "details": {},
                }
                for idx in range(8)
            ],
        }

    gate = asyncio.Event()

    async def _fake_audit() -> tuple[int, list[str]]:
        await gate.wait()
        return 0, [
            f"[1/4] Token leaked? {TEST_TOKEN}",
            "FULL-STACK AUDIT PASSED.",
        ]

    app, _ = _make_ops_app(tmp_path, doctor_runner=_fake_doctor, audit_runner=_fake_audit)
    with TestClient(app, headers=AUTH_HEADERS) as client:
        doc = client.post("/ops/doctor")
        assert doc.status_code == 200
        assert doc.json()["overall_status"] == "pass"
        assert len(doc.json()["checks"]) == 8

        st0 = client.get("/ops/audit/status")
        assert st0.status_code == 200
        assert st0.json()["status"] == "idle"

        r1 = client.post("/ops/audit/run")
        assert r1.status_code == 202
        assert r1.json()["status"] == "running"

        r2 = client.post("/ops/audit/run")
        assert r2.status_code == 409

        gate.set()
        for _ in range(50):
            st_cur = client.get("/ops/audit/status").json()
            if st_cur["status"] != "running":
                break
            time.sleep(0.02)

        assert st_cur["status"] == "passed"
        assert st_cur["exit_code"] == 0
        joined = "\n".join(st_cur["output_lines"])
        assert TEST_TOKEN not in joined
        assert "[REDACTED_SECRET]" in joined
        assert "FULL-STACK AUDIT PASSED." in joined

        audits = client.get("/audit?limit=10").json()
        assert any(a["tool_name"] == "ops.audit_run" for a in audits)
        assert (
            json.loads(
                next(a for a in audits if a["tool_name"] == "ops.audit_run")["result_summary"]
            )["status"]
            == "passed"
        )
