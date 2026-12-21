"""Hermetic tests for Phase 14C: coding policy null-clear."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from assistant_agent.api.app import create_app
from assistant_agent.config import DaemonConfig
from assistant_agent.llm.client import LocalLLMClient
from assistant_agent.policy import PolicyEngine


class _FakeLLM(LocalLLMClient):
    def __init__(self) -> None:
        super().__init__("http://127.0.0.1:8080")

    async def health_check(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


class _FakeHub:
    def __init__(self) -> None:
        self._servers = {"coding": 10}

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return dict(self._servers)

    def get_server_runtime_status(self, name: str) -> Any:
        return None

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        return json.dumps({"ok": True})


def test_patch_coding_policy_rejects_retired_active_workspace(tmp_path: Path) -> None:
    cfg = DaemonConfig(
        db_path=tmp_path / "runtime" / "assistant.db",
        token_path=tmp_path / "runtime" / "daemon.token",
        data_dir=tmp_path / "runtime" / "data",
    )
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        static_dir=tmp_path / "no-static",
        llm_client=_FakeLLM(),
        mcp_hub=_FakeHub(),  # type: ignore[arg-type]
        policy=PolicyEngine(repo_root=tmp_path, home_dir=tmp_path / "home"),
        enable_cloud_auto_sync=False,
        api_token="test-token-14c",
    )
    headers = {"Authorization": "Bearer test-token-14c"}
    ws_dir = tmp_path / "home" / "Desktop" / "proj"
    ws_dir.mkdir(parents=True)

    with TestClient(app) as client:
        r_set = client.patch(
            "/coding/policy",
            headers=headers,
            json={"active_workspace": str(ws_dir)},
        )
        assert r_set.status_code == 422

        r_clear = client.patch(
            "/coding/policy",
            headers=headers,
            json={"active_workspace": None},
        )
        assert r_clear.status_code == 422

        r_valid = client.patch(
            "/coding/policy",
            headers=headers,
            json={"default_coding_mode": "ask"},
        )
        assert r_valid.status_code == 200
        assert "active_workspace" not in r_valid.json()

        on_disk = json.loads((tmp_path / "runtime" / "coding_policy.json").read_text("utf-8"))
        assert "active_workspace" not in on_disk
