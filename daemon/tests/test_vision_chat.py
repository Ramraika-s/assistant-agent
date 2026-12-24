"""Hermetic tests for image uploads, direct multimodal vision chat, and WS user_message."""

from __future__ import annotations

import base64
import json
import stat
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from assistant_agent.api import create_app
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse
from assistant_agent.policy import PolicyEngine

TEST_API_TOKEN = "vision-chat-test-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


class RecordingVisionChatLLM:
    def __init__(self, responses: list[LLMResponse] | None = None) -> None:
        self._responses = list(responses or [])
        self.calls: list[dict[str, Any]] = []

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
        self.calls.append(
            {
                "profile": profile.model,
                "messages": messages,
                "tools": tools,
                "reasoning_effort": reasoning_effort,
            }
        )
        if self._responses:
            return self._responses.pop(0)
        return LLMResponse(
            content="I see a blue test rectangle.",
            reasoning_content="Checked multimodal image parts.",
            tool_calls=(),
            model="vision",
            usage={},
        )


class EmptyHub:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {}

    def list_openai_tools(self) -> list[dict[str, Any]]:
        return []

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        return "{}"


def test_upload_image_validation_permissions_and_fetch(tmp_path: Path) -> None:
    uploads_dir = tmp_path / "runtime" / "uploads"
    cfg = DaemonConfig(
        db_path=tmp_path / "up.db",
        token_path=tmp_path / "daemon.token",
        uploads_dir=uploads_dir,
    )
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        llm_client=RecordingVisionChatLLM(),  # type: ignore[arg-type]
        mcp_hub=EmptyHub(),  # type: ignore[arg-type]
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        # Invalid base64 -> 422
        assert (
            client.post(
                "/uploads/image",
                json={"filename": "a.png", "mime_type": "image/png", "data_base64": "!!!"},
            ).status_code
            == 422
        )

        # Magic bytes mismatch -> 422
        assert (
            client.post(
                "/uploads/image",
                json={
                    "filename": "fake.png",
                    "mime_type": "image/png",
                    "data_base64": base64.b64encode(b"not-a-png").decode("ascii"),
                },
            ).status_code
            == 422
        )

        # Oversized (> 10 MiB) -> 413
        oversized = b"\x89PNG\r\n\x1a\n" + b"0" * (10 * 1024 * 1024 + 1)
        assert (
            client.post(
                "/uploads/image",
                json={
                    "filename": "big.png",
                    "mime_type": "image/png",
                    "data_base64": base64.b64encode(oversized).decode("ascii"),
                },
            ).status_code
            == 413
        )

        # Valid PNG upload -> 201, 0700 dir, 0600 file
        up = client.post(
            "/uploads/image",
            json={
                "filename": "shot.png",
                "mime_type": "image/png",
                "data_base64": base64.b64encode(PNG_BYTES).decode("ascii"),
            },
        )
        assert up.status_code == 201
        udata = up.json()
        assert udata["mime_type"] == "image/png"
        assert udata["size_bytes"] == len(PNG_BYTES)
        assert udata["url"].startswith("/uploads/image/")
        assert stat.S_IMODE(uploads_dir.stat().st_mode) == 0o700
        stored_file = uploads_dir / udata["filename"]
        assert stat.S_IMODE(stored_file.stat().st_mode) == 0o600

        # Valid GET /uploads/image/{filename}
        fetched = client.get(udata["url"])
        assert fetched.status_code == 200
        assert fetched.headers["content-type"] == "image/png"
        assert fetched.content == PNG_BYTES

        # Traversal / invalid filename -> 400 or 404
        assert client.get("/uploads/image/not-a-uuid.png").status_code == 400
        assert (
            client.get("/uploads/image/00000000-0000-0000-0000-000000000000.png").status_code == 404
        )


def test_direct_vision_chat_and_hard_deny_attachment_rejection(tmp_path: Path) -> None:
    uploads_dir = tmp_path / "runtime" / "uploads"
    cfg = DaemonConfig(
        db_path=tmp_path / "vc.db",
        token_path=tmp_path / "daemon.token",
        uploads_dir=uploads_dir,
    )
    llm = RecordingVisionChatLLM()
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=EmptyHub(),  # type: ignore[arg-type]
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        up = client.post(
            "/uploads/image",
            json={
                "filename": "rect.png",
                "mime_type": "image/png",
                "data_base64": base64.b64encode(PNG_BYTES).decode("ascii"),
            },
        )
        rel_path = up.json()["path"]

        sid = client.post(
            "/sessions", json={"title": "Vision Chat", "model_profile": "vision"}
        ).json()["id"]
        chat = client.post(
            f"/sessions/{sid}/chat",
            json={
                "content": "Describe this uploaded image.",
                "model_profile": "vision",
                "attachments": [rel_path],
            },
        )
        assert chat.status_code == 200
        cdata = chat.json()
        assert cdata["status"] == "completed"
        assert cdata["assistant_message"]["content"] == "I see a blue test rectangle."
        assert cdata["assistant_message"]["reasoning_content"] == "Checked multimodal image parts."

        # Verify multimodal payload AND tools are both passed (Qwen 3.5 9B supports tools + vision)
        assert len(llm.calls) == 1
        assert llm.calls[0]["profile"] == "vision"
        assert llm.calls[0]["tools"] is not None
        assert len(llm.calls[0]["tools"]) > 0
        last_user = llm.calls[0]["messages"][-1]
        assert isinstance(last_user["content"], list)
        assert last_user["content"][0]["type"] == "text"
        assert last_user["content"][1]["type"] == "image_url"
        assert last_user["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")

        # Hard-denied path /etc/shadow must be rejected without calling LLM
        bad_chat = client.post(
            f"/sessions/{sid}/chat",
            json={
                "content": "Read /etc/shadow",
                "model_profile": "vision",
                "attachments": ["/etc/shadow"],
            },
        )
        assert bad_chat.status_code == 200
        assert "rejected" in bad_chat.json()["assistant_message"]["content"].lower()
        assert len(llm.calls) == 1

        # Persisted messages preserve attachments
        msgs = client.get(f"/sessions/{sid}/messages").json()
        assert msgs[0]["attachments"] == [rel_path]

        # WebSocket user_message forwards reasoning_effort and attachments
        with client.websocket_connect(f"/ws/sessions/{sid}?token={TEST_API_TOKEN}") as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "content": "Inspect again",
                    "model_profile": "vision",
                    "attachments": [rel_path],
                }
            )
            events: list[dict[str, Any]] = []
            while True:
                ev = ws.receive_json()
                events.append(ev)
                if ev["type"] == "assistant_message":
                    break
            turn_events = [e for e in events if e["type"] not in {"run_started", "run_finished"}]
            assert turn_events[0]["type"] == "turn_started"
            assert any(e["type"] == "reasoning_chunk" for e in turn_events)
            vision_calls = [c for c in llm.calls if c["profile"] == "vision"]
            assert len(vision_calls) == 2
            assert (
                json.loads(json.dumps(vision_calls[1]["messages"][-1]["content"]))[1]["type"]
                == "image_url"
            )
            # Prior assistant turn's reasoning_content must NEVER be re-sent in subsequent history
            for hist_msg in vision_calls[1]["messages"]:
                assert "reasoning_content" not in hist_msg
                assert "Checked multimodal image parts." not in json.dumps(hist_msg)

        # Qwen 3.5 (4B) ("fast") also supports multimodal image_url + tools + thinking toggle
        fast_chat = client.post(
            f"/sessions/{sid}/chat",
            json={
                "content": "Check this screenshot with 4B and tools",
                "model_profile": "fast",
                "reasoning_effort": "on",
                "attachments": [rel_path],
            },
        )
        assert fast_chat.status_code == 200
        fast_tool_calls = [
            c for c in llm.calls if c["profile"] == "fast" and c["tools"] is not None
        ]
        assert len(fast_tool_calls) == 1
        fast_call = fast_tool_calls[0]
        assert fast_call["reasoning_effort"] == "on"
        assert len(fast_call["tools"]) > 0
        assert isinstance(fast_call["messages"][-1]["content"], list)
        assert fast_call["messages"][-1]["content"][1]["type"] == "image_url"
