"""Hermetic tests for GET /connectors, @ connector resolvers, and PATCH /sessions/{id}/skills."""

from __future__ import annotations

import json
import struct
import subprocess
import zlib
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from assistant_agent.api import create_app
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse
from assistant_agent.policy import PolicyEngine

TEST_API_TOKEN = "connectors-test-token-123456"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}


def _make_png(width: int = 16, height: int = 16) -> bytes:
    raw = bytearray()
    row = b"\x00" + (b"\x10\x40\xd0" * width)
    for _ in range(height):
        raw.extend(row)

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw)))
        + chunk(b"IEND", b"")
    )


class _CapturingLLM:
    def __init__(self) -> None:
        self.chat_calls: list[dict[str, Any]] = []
        self.vision_calls: list[dict[str, Any]] = []

    async def health_check(self) -> bool:
        return True

    async def chat_completion(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        self.chat_calls.append(
            {
                "profile": profile.model,
                "messages": messages,
                "tools": tools,
                "reasoning_effort": reasoning_effort,
            }
        )
        return LLMResponse(
            content="Connector turn complete.",
            reasoning_content=None,
            tool_calls=(),
            model=profile.model,
            usage={"prompt_tokens": 90, "completion_tokens": 10, "total_tokens": 100},
        )

    async def vision_completion(
        self,
        *,
        prompt: str,
        image_data_uri: str,
        profile: ModelProfile | None = None,
        max_tokens: int = 512,
    ) -> dict[str, Any]:
        self.vision_calls.append(
            {
                "prompt": prompt,
                "image_data_uri": image_data_uri[:40],
                "profile": profile.model if profile else None,
            }
        )
        return {
            "content": "Desktop shows terminal and Assistant Console.",
            "model": "vision",
            "usage": {},
        }


class _FakeMCPHub:
    def __init__(self, screenshot_path: Path) -> None:
        self.screenshot_path = screenshot_path

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {
            "fedora_sys": 9,
            "dev_ops": 8,
            "kde_wayland": 8,
            "custom_blender": 4,
        }

    def list_openai_tools(
        self, allowed_canonical_names: set[str] | None = None
    ) -> list[dict[str, Any]]:
        return []

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        if canonical_name == "kde_wayland.screenshot_capture":
            self.screenshot_path.parent.mkdir(parents=True, exist_ok=True)
            self.screenshot_path.write_bytes(_make_png())
            return json.dumps({"ok": True, "path": str(self.screenshot_path), "size_bytes": 128})
        return "{}"


def _build_test_app(tmp_path: Path) -> tuple[Any, _CapturingLLM, Path]:
    runtime_dir = tmp_path / "runtime"
    skills_dir = tmp_path / "skills"
    (skills_dir / "fedora-ops").mkdir(parents=True)
    (skills_dir / "fedora-ops" / "SKILL.md").write_text(
        "---\nname: fedora-ops\ndescription: Fedora diagnostics skill\nenabled: true\n---\n"
        "Use PINNED-SKILL-TOKEN-85A when active.\n",
        encoding="utf-8",
    )
    (tmp_path / "data" / "docs").mkdir(parents=True)
    (tmp_path / "README.md").write_text(
        "# Project\napi_key=sk-secret1234567890\nSafe line.\n",
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text("SECRET_ENV=top_secret_val\n", encoding="utf-8")
    (runtime_dir).mkdir(parents=True, exist_ok=True)
    (runtime_dir / "daemon.token").write_text(TEST_API_TOKEN + "\n", encoding="utf-8")

    shot_path = runtime_dir / "screenshots" / "shot_test.png"
    llm = _CapturingLLM()
    hub = _FakeMCPHub(shot_path)
    cfg = DaemonConfig(
        db_path=runtime_dir / "assistant_agent.db",
        token_path=runtime_dir / "daemon.token",
        uploads_dir=runtime_dir / "uploads",
        skills_dir=skills_dir,
        data_dir=tmp_path / "data",
    )
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=hub,  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )
    return app, llm, shot_path


def test_get_connectors_discovers_mcp_servers_builtins_and_commands(tmp_path: Path) -> None:
    app, _, _ = _build_test_app(tmp_path)
    with TestClient(app) as client:
        res = client.get("/connectors", headers=AUTH_HEADERS)
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["mcp_count"] == 4
        assert body["builtin_count"] == 7
        assert body["total"] == 11
        ids = {c["id"] for c in body["connectors"]}
        assert {
            "browser",
            "custom_blender",
            "dev_ops",
            "fedora_sys",
            "kde_wayland",
            "data",
            "memory",
            "web",
            "file",
            "git",
            "screen",
        }.issubset(ids)
        assert any(c["command"] == "/compact" for c in body["commands"])
        assert any(c["command"] == "/browser" for c in body["commands"])


def test_connectors_file_dlp_blocks_git_directives_and_screen_multimodal_vs_text(
    tmp_path: Path,
) -> None:
    app, llm, shot_path = _build_test_app(tmp_path)

    git_calls: list[list[str]] = []

    def fake_git(cmd: list[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
        git_calls.append(list(cmd))
        if "status" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="## main...origin/main\n", stderr="")
        if "diff" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=" README.md | 2 +\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="abc1234 Initial commit\n", stderr="")

    with TestClient(app) as client:
        app.state.daemon.connector_registry._git_runner = fake_git

        sess = client.post(
            "/sessions",
            headers=AUTH_HEADERS,
            json={"title": "Connector Test", "model_profile": "fast"},
        )
        sid = sess.json()["id"]

        # 1. Vision model (Qwen 3.5 4B): @file + blocked @file + @git + @screen + @dev_ops + @data
        r_vis = client.post(
            f"/sessions/{sid}/chat",
            headers=AUTH_HEADERS,
            json={
                "content": "Check connectors.",
                "model_profile": "fast",
                "reasoning_effort": "off",
                "connectors": [
                    "file:README.md",
                    "file:runtime/daemon.token",
                    "file:.env",
                    "file:../../etc/passwd",
                    "git",
                    "screen",
                    "dev_ops",
                    "data",
                ],
            },
        )
        assert r_vis.status_code == 200, r_vis.text
        vis_json = r_vis.json()
        assert vis_json["status"] == "completed"
        assert len(vis_json["connector_warnings"]) == 3
        assert any("daemon.token" in w for w in vis_json["connector_warnings"])
        assert any(".env" in w for w in vis_json["connector_warnings"])
        assert any("etc/passwd" in w for w in vis_json["connector_warnings"])

        sent_vis = llm.chat_calls[-1]["messages"]
        assert sent_vis[0]["role"] == "system"
        assert "[Connector @file:README.md]" not in sent_vis[0]["content"]
        user_msg = next(m for m in reversed(sent_vis) if m["role"] == "user")
        assert isinstance(user_msg["content"], list)
        text_part = user_msg["content"][0]["text"]
        assert "[REDACTED_SECRET]" in text_part
        assert "sk-secret1234567890" not in text_part
        assert "Safe line." in text_part
        assert "[Connector @git Snapshot (workspace)]" in text_part
        assert "## main...origin/main" in text_part
        assert "[Connector @dev_ops]" not in text_part
        assert (
            "Priority connector for this turn: @dev_ops (schemas pre-loaded)."
            in sent_vis[0]["content"]
        )
        assert "[Connector @data]" in text_part
        assert any(part.get("type") == "image_url" for part in user_msg["content"])
        assert len(git_calls) == 3

        # 2. Text-only model (GPT-OSS 20B): @screen triggers vision_completion summary
        r_txt = client.post(
            f"/sessions/{sid}/chat",
            headers=AUTH_HEADERS,
            json={
                "content": "What is on screen?",
                "model_profile": "primary",
                "connectors": ["screen", "memory", "web"],
            },
        )
        assert r_txt.status_code == 200, r_txt.text
        assert len(llm.vision_calls) == 1
        primary_call = next(
            c
            for c in reversed(llm.chat_calls)
            if c["profile"] == "primary"
            and any(
                m["role"] == "user" and "What is on screen?" in str(m["content"])
                for m in c["messages"]
            )
        )
        sent_txt = primary_call["messages"]
        txt_user = next(m for m in reversed(sent_txt) if m["role"] == "user")
        assert isinstance(txt_user["content"], str)
        assert "[Connector @screen Visual Summary]" in txt_user["content"]
        assert "Desktop shows terminal and Assistant Console." in txt_user["content"]
        assert str(shot_path) in txt_user["content"]
        assert "[Connector @memory]" in txt_user["content"]
        assert "[Connector @web]" in txt_user["content"]


def test_patch_session_pinned_skills_persists_and_auto_injects(tmp_path: Path) -> None:
    app, llm, _ = _build_test_app(tmp_path)
    with TestClient(app) as client:
        sess = client.post(
            "/sessions",
            headers=AUTH_HEADERS,
            json={"title": "Pinned Skills", "model_profile": "fast"},
        )
        sid = sess.json()["id"]

        # Reject invalid or unknown skill slug
        assert (
            client.patch(
                f"/sessions/{sid}/skills",
                headers=AUTH_HEADERS,
                json={"pinned_skills": ["../bad"]},
            ).status_code
            == 400
        )
        assert (
            client.patch(
                f"/sessions/{sid}/skills",
                headers=AUTH_HEADERS,
                json={"pinned_skills": ["nonexistent-skill"]},
            ).status_code
            == 400
        )

        # Pin valid skill
        r_pin = client.patch(
            f"/sessions/{sid}/skills",
            headers=AUTH_HEADERS,
            json={"pinned_skills": ["fedora-ops", "fedora-ops"]},
        )
        assert r_pin.status_code == 200, r_pin.text
        assert r_pin.json() == {"session_id": sid, "pinned_skills": ["fedora-ops"]}

        # Persists on GET /sessions/{id} and GET /sessions
        assert client.get(f"/sessions/{sid}", headers=AUTH_HEADERS).json()["pinned_skills"] == [
            "fedora-ops"
        ]
        assert client.get("/sessions", headers=AUTH_HEADERS).json()[0]["pinned_skills"] == [
            "fedora-ops"
        ]

        # Auto-injected on subsequent Orchestrator turns (hot-reloaded)
        r_chat = client.post(
            f"/sessions/{sid}/chat",
            headers=AUTH_HEADERS,
            json={"content": "Run check.", "model_profile": "fast", "reasoning_effort": "off"},
        )
        assert r_chat.status_code == 200
        sent = llm.chat_calls[-1]["messages"]
        user_msg = next(m for m in reversed(sent) if m["role"] == "user")
        assert "PINNED-SKILL-TOKEN-85A" in str(user_msg["content"])
