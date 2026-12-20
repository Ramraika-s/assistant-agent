"""Hermetic Phase 14D tests: dual-listener UDS, SO_PEERCRED auth, Zed sync, and CodingDoctor."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import stat
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI

from assistant_agent.api import create_app
from assistant_agent.api.uds_auth import (
    PeerCredentials,
    is_trusted_uds_scope,
    read_so_peercred,
    run_dual_servers,
    verify_uds_peer_cred,
)
from assistant_agent.coding.doctor import CodingDoctor
from assistant_agent.coding.zed_config import ZedConfigSync
from assistant_agent.config import DaemonConfig
from assistant_agent.llm import LocalLLMClient
from assistant_agent.mcp import MCPHub
from assistant_agent.policy import PolicyEngine


def _find_free_tcp_socket() -> tuple[socket.socket, int]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(16)
    port = int(sock.getsockname()[1])
    return sock, port


def test_dual_listener_lifespan_runs_once_and_socket_permissions(tmp_path: Path) -> None:
    starts = 0
    stops = 0

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        nonlocal starts, stops
        starts += 1
        try:
            yield
        finally:
            stops += 1

    app = FastAPI(lifespan=lifespan)

    @app.get("/ping")
    async def ping() -> dict[str, Any]:
        return {"ok": True}

    uds_path = tmp_path / "acp" / "assistant-acp.sock"
    tcp_sock, port = _find_free_tcp_socket()

    async def _exercise() -> None:
        observed: dict[str, Any] = {}

        def _on_ready(tcp_srv: Any, uds_srv: Any) -> None:
            observed["dir_mode"] = stat.S_IMODE(uds_path.parent.stat().st_mode)
            observed["sock_stat"] = uds_path.lstat()

            async def _probe_and_stop() -> None:
                async with httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(uds=str(uds_path)),
                    base_url="http://localhost",
                ) as uds_client:
                    r_uds = await uds_client.get("/ping")
                    observed["uds_status"] = r_uds.status_code
                async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as tcp_client:
                    r_tcp = await tcp_client.get("/ping")
                    observed["tcp_status"] = r_tcp.status_code
                tcp_srv.should_exit = True
                uds_srv.should_exit = True

            asyncio.create_task(_probe_and_stop())

        await run_dual_servers(
            app,
            tcp_host="127.0.0.1",
            tcp_port=port,
            uds_path=uds_path,
            log_level="warning",
            install_signals=False,
            tcp_socket=tcp_sock,
            on_ready=_on_ready,
        )
        assert observed["dir_mode"] == 0o700
        assert stat.S_ISSOCK(observed["sock_stat"].st_mode)
        assert stat.S_IMODE(observed["sock_stat"].st_mode) == 0o600
        assert observed["uds_status"] == 200
        assert observed["tcp_status"] == 200

    try:
        asyncio.run(_exercise())
    finally:
        tcp_sock.close()

    assert starts == 1
    assert stops == 1
    assert not uds_path.exists()


def test_so_peercred_same_uid_allows_and_wrong_uid_rejects(tmp_path: Path) -> None:
    s1, s2 = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        creds = read_so_peercred(s1)
        assert creds is not None
        assert creds.uid == os.getuid()
        assert verify_uds_peer_cred(s1, expected_uid=os.getuid()) is not None
        assert verify_uds_peer_cred(s1, expected_uid=os.getuid() + 1) is None
    finally:
        s1.close()
        s2.close()

    assert is_trusted_uds_scope({"uds_peer_uid": os.getuid()}) is True
    assert is_trusted_uds_scope({"uds_peer_uid": os.getuid() + 1}) is False
    assert is_trusted_uds_scope({"uds_peer_uid": True}) is False
    assert (
        is_trusted_uds_scope({"headers": [(b"x-uds-peer-uid", str(os.getuid()).encode())]}) is False
    )

    # End-to-end rejection when UDS protocol sees a mismatched SO_PEERCRED UID.
    fake_root = tmp_path / "repo"
    fake_root.mkdir()
    runtime_dir = fake_root / "runtime"
    runtime_dir.mkdir()
    tcp_sock, port = _find_free_tcp_socket()
    cfg = DaemonConfig(
        daemon_host="127.0.0.1",
        daemon_port=port,
        db_path=runtime_dir / "test.db",
        token_path=runtime_dir / "daemon.token",
        uploads_dir=runtime_dir / "uploads",
        google_credentials_dir=runtime_dir / "creds",
        github_credentials_dir=runtime_dir / "creds",
        custom_mcps_path=runtime_dir / "custom_mcps.json",
        skills_dir=fake_root / "skills",
        data_dir=fake_root / "data",
    )
    (fake_root / "skills").mkdir()
    (fake_root / "data").mkdir()
    (runtime_dir / "creds").mkdir(mode=0o700)

    class _StubLLM(LocalLLMClient):
        async def health_check(self) -> bool:
            return True

    hub = MCPHub([])
    policy = PolicyEngine(repo_root=fake_root, home_dir=tmp_path)
    app = create_app(
        config=cfg,
        repo_root=fake_root,
        llm_client=_StubLLM("http://127.0.0.1:8080/v1"),
        mcp_hub=hub,
        policy=policy,
        enable_cloud_auto_sync=False,
        api_token="test-secret-token",
    )
    uds_path = runtime_dir / "acp" / "assistant-acp.sock"

    def _wrong_uid_reader(_sock: Any) -> PeerCredentials:
        return PeerCredentials(pid=99999, uid=os.getuid() + 42, gid=os.getgid())

    async def _run_wrong_uid() -> None:
        outcome: dict[str, Any] = {}

        def _on_ready(tcp_srv: Any, uds_srv: Any) -> None:
            async def _probe() -> None:
                try:
                    async with httpx.AsyncClient(
                        transport=httpx.AsyncHTTPTransport(uds=str(uds_path)),
                        base_url="http://localhost",
                    ) as client:
                        await client.get("/sessions")
                    outcome["rejected"] = False
                except httpx.HTTPError:
                    outcome["rejected"] = True

                async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as tcp_client:
                    r_no_auth = await tcp_client.get("/sessions")
                    outcome["tcp_no_auth"] = r_no_auth.status_code
                    r_authed = await tcp_client.get(
                        "/sessions",
                        headers={"Authorization": "Bearer test-secret-token"},
                    )
                    outcome["tcp_authed"] = r_authed.status_code

                tcp_srv.should_exit = True
                uds_srv.should_exit = True

            asyncio.create_task(_probe())

        await run_dual_servers(
            app,
            tcp_host="127.0.0.1",
            tcp_port=port,
            uds_path=uds_path,
            log_level="warning",
            install_signals=False,
            tcp_socket=tcp_sock,
            peercred_reader=_wrong_uid_reader,
            on_ready=_on_ready,
        )
        assert outcome["rejected"] is True
        assert outcome["tcp_no_auth"] == 401
        assert outcome["tcp_authed"] == 200

    try:
        asyncio.run(_run_wrong_uid())
    finally:
        tcp_sock.close()


def test_uds_same_uid_session_source_and_ws_broadcast(tmp_path: Path) -> None:
    fake_root = tmp_path / "repo"
    fake_root.mkdir()
    runtime_dir = fake_root / "runtime"
    runtime_dir.mkdir()
    (fake_root / "skills").mkdir()
    (fake_root / "data").mkdir()
    (runtime_dir / "creds").mkdir(mode=0o700)

    class _StubLLM(LocalLLMClient):
        async def health_check(self) -> bool:
            return True

    tcp_sock, port = _find_free_tcp_socket()
    cfg = DaemonConfig(
        daemon_host="127.0.0.1",
        daemon_port=port,
        db_path=runtime_dir / "test.db",
        token_path=runtime_dir / "daemon.token",
        uploads_dir=runtime_dir / "uploads",
        google_credentials_dir=runtime_dir / "creds",
        github_credentials_dir=runtime_dir / "creds",
        custom_mcps_path=runtime_dir / "custom_mcps.json",
        skills_dir=fake_root / "skills",
        data_dir=fake_root / "data",
    )
    app = create_app(
        config=cfg,
        repo_root=fake_root,
        llm_client=_StubLLM("http://127.0.0.1:8080/v1"),
        mcp_hub=MCPHub([]),
        policy=PolicyEngine(repo_root=fake_root, home_dir=tmp_path),
        enable_cloud_auto_sync=False,
        api_token="tcp-token-xyz",
    )
    uds_path = runtime_dir / "acp" / "assistant-acp.sock"

    async def _exercise() -> None:
        import websockets

        captured: dict[str, Any] = {}

        def _on_ready(tcp_srv: Any, uds_srv: Any) -> None:
            async def _run() -> None:
                # 1. Same-UID UDS request succeeds WITHOUT bearer token.
                async with httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(uds=str(uds_path)),
                    base_url="http://localhost",
                ) as uds_client:
                    r_web = await uds_client.post(
                        "/sessions",
                        json={"title": "Web Seed", "client_source": "web"},
                    )
                    assert r_web.status_code == 201
                    web_id = r_web.json()["id"]

                    # Connect WebSocket as Web UI on TCP with bearer token to listen for broadcasts.
                    ws_url = f"ws://127.0.0.1:{port}/ws/sessions/{web_id}?token=tcp-token-xyz"
                    async with websockets.connect(ws_url) as ws:
                        r_zed = await uds_client.post(
                            "/sessions",
                            json={
                                "title": "Zed: my-proj",
                                "client_source": "zed",
                                "coding_mode": "code",
                                "execution_mode": "orchestrator",
                            },
                        )
                        assert r_zed.status_code == 201
                        zed_data = r_zed.json()
                        assert zed_data["client_source"] == "zed"
                        assert zed_data["coding_mode"] == "code"
                        assert zed_data["mode"] == "orchestrator"

                        ev_created = json.loads(await asyncio.wait_for(ws.recv(), timeout=2.0))
                        captured["ev_created"] = ev_created

                        r_patch = await uds_client.patch(
                            f"/sessions/{zed_data['id']}",
                            json={"coding_mode": "plan", "execution_mode": "individual"},
                        )
                        assert r_patch.status_code == 200
                        assert r_patch.json()["coding_mode"] == "plan"
                        assert r_patch.json()["mode"] == "solo"

                        ev_updated = json.loads(await asyncio.wait_for(ws.recv(), timeout=2.0))
                        captured["ev_updated"] = ev_updated

                    r_list = await uds_client.get("/sessions")
                    captured["listed"] = r_list.json()

                tcp_srv.should_exit = True
                uds_srv.should_exit = True

            asyncio.create_task(_run())

        await run_dual_servers(
            app,
            tcp_host="127.0.0.1",
            tcp_port=port,
            uds_path=uds_path,
            log_level="warning",
            install_signals=False,
            tcp_socket=tcp_sock,
            on_ready=_on_ready,
        )
        assert captured["ev_created"]["type"] == "session_created"
        assert captured["ev_created"]["session"]["client_source"] == "zed"
        assert captured["ev_updated"]["type"] == "session_updated"
        assert captured["ev_updated"]["session"]["coding_mode"] == "plan"
        sources = {s["title"]: s["client_source"] for s in captured["listed"]}
        assert sources["Web Seed"] == "web"
        assert sources["Zed: my-proj"] == "zed"

    try:
        asyncio.run(_exercise())
    finally:
        tcp_sock.close()


def test_coding_doctor_checks_assistant_acp_and_socket(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "bin").mkdir(parents=True)
    runtime = repo / "runtime"
    acp_dir = runtime / "acp"
    acp_dir.mkdir(parents=True)
    os.chmod(acp_dir, 0o700)
    (runtime / "sandbox-cache").mkdir(parents=True)
    (runtime / "zed-data" / "config").mkdir(parents=True)

    template = repo / "config" / "zed" / "settings.json"
    template.parent.mkdir(parents=True)
    template.write_text('{"auto_update": false}\n', encoding="utf-8")
    ZedConfigSync(
        template_path=template,
        target_path=runtime / "zed-data" / "config" / "settings.json",
    ).sync()

    for name in ("assistant-code", "assistant-acp", "zed"):
        p = repo / "bin" / name
        p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        os.chmod(p, 0o755)

    inotify = tmp_path / "max_user_watches"
    inotify.write_text("524288\n", encoding="utf-8")

    sock_path = acp_dir / "assistant-acp.sock"
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    os.chmod(sock_path, 0o600)
    srv.listen(4)
    try:
        doc = CodingDoctor(
            repo_root=repo,
            runtime_dir=runtime,
            template_path=template,
            acp_socket_path=sock_path,
            inotify_path=inotify,
            version_runner=lambda _argv: (True, "mock 1.0", None),
        ).check()
        assert doc["assistant_acp"]["ok"] is True
        assert doc["acp_socket"]["ok"] is True
        assert doc["acp_socket"]["mode"] == "0o600"
        assert doc["acp_socket"]["connectable"] is True
        assert doc["ok"] is True

        # Wrong mode (0644) must fail acp_socket and overall ok.
        os.chmod(sock_path, 0o644)
        doc_bad = CodingDoctor(
            repo_root=repo,
            runtime_dir=runtime,
            template_path=template,
            acp_socket_path=sock_path,
            inotify_path=inotify,
            version_runner=lambda _argv: (True, "mock 1.0", None),
        ).check()
        assert doc_bad["acp_socket"]["ok"] is False
        assert doc_bad["ok"] is False
    finally:
        srv.close()
        sock_path.unlink(missing_ok=True)


def test_zed_config_sync_fills_missing_ui_defaults_and_preserves_user_edits(
    tmp_path: Path,
) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    template = repo_root / "config" / "zed" / "settings.json"
    target = tmp_path / "runtime" / "zed-data" / "config" / "settings.json"
    target.parent.mkdir(parents=True, exist_ok=True)

    # Start from a legacy target that has no UI/theme/dock keys at all.
    target.write_text(
        json.dumps(
            {
                "auto_update": True,
                "telemetry": {"diagnostics": True, "metrics": True, "anthropic_retention": True},
            }
        ),
        encoding="utf-8",
    )

    syncer = ZedConfigSync(template_path=template, target_path=target)
    merged = syncer.sync()
    assert merged["auto_update"] is False
    assert merged["telemetry"]["diagnostics"] is False
    assert merged["theme"] == {"mode": "dark", "light": "One Light", "dark": "One Dark"}
    assert merged["project_panel"]["dock"] == "left"
    assert merged["project_panel"]["file_icons"] is True
    assert merged["agent"]["dock"] == "right"
    assert merged["tabs"]["file_icons"] is True
    assert merged["icon_theme"] == "Zed (Default)"
    assert syncer.status()["synced"] is True

    # User customizes theme & docks, and sync() MUST preserve those choices (and stay synced).
    merged["theme"] = {"mode": "light", "light": "Ayu Light", "dark": "Ayu Dark"}
    merged["project_panel"]["dock"] = "right"
    merged["agent"]["dock"] = "bottom"
    merged["buffer_font_size"] = 16
    target.write_text(json.dumps(merged), encoding="utf-8")

    assert syncer.status()["synced"] is True
    re_merged = syncer.sync()
    assert re_merged["theme"] == {"mode": "light", "light": "Ayu Light", "dark": "Ayu Dark"}
    assert re_merged["project_panel"]["dock"] == "right"
    assert re_merged["agent"]["dock"] == "bottom"
    assert re_merged["buffer_font_size"] == 16
    assert re_merged["project_panel"]["file_icons"] is True


def test_coding_approval_resolution_updates_original_tool_message_in_place(
    tmp_path: Path,
) -> None:
    from assistant_agent.agent.orchestrator import AgentOrchestrator
    from assistant_agent.coding.history import CodingCommandHistoryStore
    from assistant_agent.coding.orchestrator_policy import OrchestratorPolicyStore
    from assistant_agent.coding.policy_store import CodingPolicyStore
    from assistant_agent.coding.staging import CodingStagingManager
    from assistant_agent.llm import LLMResponse, LLMToolCall
    from assistant_agent.storage import Database

    ws = tmp_path / "ws"
    ws.mkdir()
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    creds = runtime / "creds"
    creds.mkdir(mode=0o700)
    (tmp_path / "skills").mkdir()
    (tmp_path / "data").mkdir()

    class _FakeCodingLLM(LocalLLMClient):
        def __init__(self) -> None:
            super().__init__("http://127.0.0.1:8080/v1")
            self.calls = 0

        async def health_check(self) -> bool:
            return True

        async def chat_completion(self, *_args: Any, **_kwargs: Any) -> LLMResponse:
            self.calls += 1
            cmd = "npx demo-fail-pkg --check" if self.calls == 1 else "npx demo-deny-pkg --check"
            return LLMResponse(
                content="",
                reasoning_content=None,
                model="primary",
                usage={},
                tool_calls=(
                    LLMToolCall(
                        id=f"call_cmd_{self.calls}",
                        name="coding__code_run",
                        arguments_raw=json.dumps({"command": cmd, "cwd": str(ws)}),
                    ),
                ),
            )

    class _FakeCodingHub(MCPHub):
        def __init__(self) -> None:
            super().__init__([])

        def list_connected_servers(self) -> dict[str, int]:
            return {"coding": 1}

        def list_openai_tools(
            self, allowed_canonical_names: set[str] | None = None
        ) -> list[dict[str, Any]]:
            schema = {
                "type": "function",
                "function": {
                    "name": "coding__code_run",
                    "description": "Run command",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "command": {"type": "string"},
                            "cwd": {"type": "string"},
                        },
                        "required": ["command"],
                    },
                },
            }
            if allowed_canonical_names is None or "coding.code_run" in allowed_canonical_names:
                return [schema]
            return []

        async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
            return json.dumps(
                {
                    "ok": False,
                    "exit_code": 2,
                    "cwd": arguments.get("cwd", str(ws)),
                    "stdout": "",
                    "stderr": "intentional failure",
                    "sandboxed": True,
                }
            )

    async def _run() -> None:
        db = Database(runtime / "test.db")
        try:
            policy = PolicyEngine(repo_root=tmp_path, home_dir=tmp_path)
            cfg = DaemonConfig(
                daemon_host="127.0.0.1",
                daemon_port=8765,
                db_path=runtime / "test.db",
                token_path=runtime / "daemon.token",
                uploads_dir=runtime / "uploads",
                google_credentials_dir=creds,
                github_credentials_dir=creds,
                custom_mcps_path=runtime / "custom_mcps.json",
                skills_dir=tmp_path / "skills",
                data_dir=tmp_path / "data",
            )
            coding_store = CodingPolicyStore(
                repo_root=tmp_path, runtime_dir=runtime, home_dir=tmp_path
            )
            coding_store.update(
                active_workspace=str(ws),
                allowed_directories=[str(ws)],
                default_coding_mode="code",
            )
            events: list[tuple[str, dict[str, Any]]] = []

            def _record(ev_type: str, payload: dict[str, Any]) -> None:
                events.append((ev_type, payload))

            orch = AgentOrchestrator(
                config=cfg,
                db=db,
                policy=policy,
                llm_client=_FakeCodingLLM(),
                mcp_hub=_FakeCodingHub(),
                coding_policy_store=coding_store,
                coding_staging=CodingStagingManager(coding_store.staging_dir, db=db),
                coding_history_store=CodingCommandHistoryStore(db),
                orchestrator_policy_store=OrchestratorPolicyStore(runtime_dir=runtime),
                enable_auto_summarize=False,
            )

            sess = db.create_session("cmd-approval", coding_mode="code")

            # Case 1: allow_once where command exits non-zero (ok=False, exit_code=2).
            turn1 = await orch.run_turn(
                sess.id, "run fail", connectors=["coding"], on_event=_record
            )
            assert turn1.status == "awaiting_approval"
            ap1 = turn1.pending_approvals[0]
            ap1_ev = next(e[1] for e in events if e[0] == "approval_required")
            assert ap1_ev["call_id"] == "call_cmd_1"
            assert ap1_ev["arguments"]["command"] == "npx demo-fail-pkg --check"

            events.clear()
            await orch.resolve_approval(ap1.id, "allow_once", approved_by="zed", on_event=_record)
            tcf1 = next(e[1] for e in events if e[0] == "tool_call_finished")
            assert tcf1["call_id"] == "call_cmd_1"
            assert tcf1["arguments"]["command"] == "npx demo-fail-pkg --check"
            assert tcf1["status"] == "failed"

            tool_msgs_1 = [m for m in db.get_messages(sess.id) if m.role == "tool"]
            assert len(tool_msgs_1) == 1
            assert (
                json.loads(tool_msgs_1[0].tool_calls_json or "{}")["tool_call_id"] == "call_cmd_1"
            )
            assert json.loads(tool_msgs_1[0].content)["exit_code"] == 2

            # Case 2: deny_once updates in-place with status="failed" and zero duplicate tool row.
            events.clear()
            turn2 = await orch.run_turn(
                sess.id, "run deny", connectors=["coding"], on_event=_record
            )
            assert turn2.status == "awaiting_approval"
            ap2 = turn2.pending_approvals[0]
            events.clear()
            await orch.resolve_approval(ap2.id, "deny_once", approved_by="zed", on_event=_record)
            tcf2 = next(e[1] for e in events if e[0] == "tool_call_finished")
            assert tcf2["call_id"] == "call_cmd_2"
            assert tcf2["arguments"]["command"] == "npx demo-deny-pkg --check"
            assert tcf2["status"] == "failed"

            tool_msgs_2 = [m for m in db.get_messages(sess.id) if m.role == "tool"]
            assert len(tool_msgs_2) == 2
            call_ids = [json.loads(m.tool_calls_json or "{}")["tool_call_id"] for m in tool_msgs_2]
            assert call_ids == ["call_cmd_1", "call_cmd_2"]
        finally:
            db.close()

    asyncio.run(_run())
