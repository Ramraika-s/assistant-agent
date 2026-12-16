"""Hermetic tests for lossless 2-stage context compaction, auto-compaction, and /compact."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from assistant_agent.agent.compaction import prune_bulky_tool_outputs
from assistant_agent.api import create_app
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse
from assistant_agent.memory.dlp import REDACTED_PLACEHOLDER
from assistant_agent.policy import PolicyEngine
from assistant_agent.storage import Database

TEST_API_TOKEN = "compaction-test-token-12345"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}


class RecordingCompactionLLM:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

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
        self.calls.append(
            {
                "profile": profile.model,
                "messages": messages,
                "tools": tools,
                "max_tokens": max_tokens,
                "reasoning_effort": reasoning_effort,
            }
        )
        if not self._responses:
            raise AssertionError("RecordingCompactionLLM ran out of scripted responses")
        return self._responses.pop(0)


class EmptyHub:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {}

    def list_openai_tools(
        self, allowed_canonical_names: set[str] | None = None
    ) -> list[dict[str, Any]]:
        return []

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        return "{}"


def test_stage_a_prune_bulky_tool_outputs_preserves_tail_and_pairs() -> None:
    bulky = "X" * 1200
    history = [
        {"role": "user", "content": "Check disk"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c1", "function": {"name": "fedora_sys__disk_usage"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "name": "fedora_sys__disk_usage", "content": bulky},
        {"role": "assistant", "content": "Checked disk."},
        {"role": "user", "content": "Check logs"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c2", "function": {"name": "fedora_sys__journalctl_query"}}],
        },
        {
            "role": "tool",
            "tool_call_id": "c2",
            "name": "fedora_sys__journalctl_query",
            "content": bulky,
        },
        {"role": "assistant", "content": "Recent logs ok."},
    ]
    pruned, count = prune_bulky_tool_outputs(history, protected_tail_count=4, max_tool_chars=600)
    assert count == 1
    assert len(pruned) == len(history)
    assert (
        "Compacted tool output (fedora_sys__disk_usage): 1200 chars omitted" in pruned[2]["content"]
    )
    # Recent tail tool output stays intact
    assert pruned[6]["content"] == bulky


def test_manual_compact_is_lossless_dlp_scrubbed_zero_swap_and_slices_history(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "compact.db"
    cfg = DaemonConfig(db_path=db_path, skills_dir=tmp_path / "skills")
    summary_with_secret = (
        "## Goal & Decisions\nKeep Postgres on port 5432.\n"
        "## Exact Files, Commands & Values\nLeaked key sk-secret1234567890.\n"
        "## Verified Tool Findings\nDisk 120 GiB free.\n"
        "## Open Tasks & Next Steps\nRun migration."
    )
    llm = RecordingCompactionLLM(
        [
            # Manual compaction response (on Qwen 3.5 4B "fast")
            LLMResponse(
                content=summary_with_secret,
                reasoning_content=None,
                tool_calls=(),
                model="fast",
                usage={"prompt_tokens": 500, "completion_tokens": 80, "total_tokens": 580},
                prompt_tokens=500,
                completion_tokens=80,
                total_tokens=580,
            ),
            # Follow-up turn response after compaction
            LLMResponse(
                content="Postgres is on 5432 and ready for migration.",
                reasoning_content=None,
                tool_calls=(),
                model="fast",
                usage={"prompt_tokens": 350, "completion_tokens": 20, "total_tokens": 370},
                prompt_tokens=350,
                completion_tokens=20,
                total_tokens=370,
            ),
        ]
    )
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=EmptyHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        sid = client.post("/sessions", json={"title": "Long Chat", "model_profile": "fast"}).json()[
            "id"
        ]

        # Seed 6 user/assistant turns (12 messages) directly in SQLite
        with Database(db_path) as db:
            for i in range(1, 7):
                db.add_message(sid, "user", f"Turn {i} user question about Postgres port 5432.")
                db.add_message(sid, "assistant", f"Turn {i} assistant answer.")
            db.update_session_token_usage(sid, 12000, 300, 32768)

        # GET /sessions/{id} and /context return live meter before compaction
        detail = client.get(f"/sessions/{sid}").json()
        assert detail["context_usage"]["prompt_tokens"] == 12000
        assert detail["context_usage"]["context_window"] == 32768
        assert detail["compactions"] == []

        # Run manual compaction keeping 2 recent turns -> compacts older 4 turns (8 messages)
        comp = client.post(
            f"/sessions/{sid}/compact",
            json={"focus": "postgres", "keep_recent_turns": 2},
        )
        assert comp.status_code == 200
        cdata = comp.json()
        assert cdata["compacted"] is True
        assert cdata["messages_compacted"] == 8
        assert cdata["tokens_before"] == 12000
        assert cdata["tokens_after"] < 12000
        assert REDACTED_PLACEHOLDER in cdata["compaction"]["summary_text"]
        assert "sk-secret1234567890" not in cdata["compaction"]["summary_text"]

        # Compaction ran on active "fast" model with thinking forced "off" and tools=None
        assert llm.calls[0]["profile"] == "fast"
        assert llm.calls[0]["reasoning_effort"] == "off"
        assert llm.calls[0]["tools"] is None
        assert "postgres" in llm.calls[0]["messages"][1]["content"].lower()

        # Lossless invariant: ALL 12 raw messages remain intact in SQLite & GET /messages
        msgs = client.get(f"/sessions/{sid}/messages").json()
        assert len(msgs) == 12

        # Follow-up turn sends compaction summary + ONLY post-checkpoint messages (Turns 5, 6, 7)
        chat = client.post(f"/sessions/{sid}/chat", json={"content": "What port is Postgres on?"})
        assert chat.status_code == 200
        followup_msgs = llm.calls[1]["messages"]
        serialized = json.dumps(followup_msgs)
        assert "[Earlier Conversation Summary" in serialized
        assert "Turn 1 user question" not in serialized
        assert "Turn 4 user question" not in serialized
        assert "Turn 5 user question" in serialized
        assert "Turn 6 user question" in serialized

        # Exact server prompt_tokens (350) updated on session context
        ctx_after = client.get(f"/sessions/{sid}/context").json()
        assert ctx_after["context_usage"]["prompt_tokens"] == 350
        assert ctx_after["context_usage"]["compaction_count"] == 1


@pytest.mark.parametrize(
    ("profile_key", "effort", "seed_tokens", "expected_compact_effort"),
    [
        ("fast", "off", 26500, "off"),  # 26500/32768 = 80.9% >= 80%
        ("fast", "on", 25000, "off"),  # 25000/32768 = 76.3% >= 75% (thinking on)
        ("primary", "high", 25000, "low"),  # 25000/32768 = 76.3% >= 75% (GPT-OSS high -> low)
    ],
)
def test_auto_compaction_triggers_at_threshold_with_zero_swap(
    tmp_path: Path,
    profile_key: str,
    effort: str,
    seed_tokens: int,
    expected_compact_effort: str,
) -> None:
    db_path = tmp_path / f"auto_{profile_key}_{effort}.db"
    cfg = DaemonConfig(db_path=db_path, skills_dir=tmp_path / "skills")
    llm = RecordingCompactionLLM(
        [
            # Auto-compaction summary call
            LLMResponse(
                content="## Goal & Decisions\nAuto-compacted cleanly.",
                reasoning_content=None,
                tool_calls=(),
                model=profile_key,
                usage={"prompt_tokens": 400, "completion_tokens": 40, "total_tokens": 440},
                prompt_tokens=400,
                completion_tokens=40,
                total_tokens=440,
            ),
            # Actual user turn call
            LLMResponse(
                content="Continuing after auto-compaction.",
                reasoning_content=None,
                tool_calls=(),
                model=profile_key,
                usage={"prompt_tokens": 600, "completion_tokens": 25, "total_tokens": 625},
                prompt_tokens=600,
                completion_tokens=25,
                total_tokens=625,
            ),
        ]
    )
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=EmptyHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        sid = client.post(
            "/sessions", json={"title": "Auto Test", "model_profile": profile_key}
        ).json()["id"]
        with Database(db_path) as db:
            for i in range(1, 7):
                db.add_message(sid, "user", f"Old turn {i}")
                db.add_message(sid, "assistant", f"Old reply {i}")
            db.update_session_token_usage(sid, seed_tokens, 200, 32768)

        resp = client.post(
            f"/sessions/{sid}/chat",
            json={
                "content": "Next step?",
                "model_profile": profile_key,
                "reasoning_effort": effort,
            },
        )
        assert resp.status_code == 200
        assert resp.json()["assistant_message"]["content"] == "Continuing after auto-compaction."
        assert len(llm.calls) >= 2
        assert llm.calls[0]["profile"] == profile_key
        assert llm.calls[0]["reasoning_effort"] == expected_compact_effort
        assert llm.calls[1]["profile"] == profile_key

        ctx = client.get(f"/sessions/{sid}/context").json()
        assert ctx["context_usage"]["compaction_count"] == 1
        assert ctx["compactions"][0]["trigger"] == "auto"


def test_slash_compact_chat_command_intercepts_cleanly(tmp_path: Path) -> None:
    db_path = tmp_path / "slash_compact.db"
    cfg = DaemonConfig(db_path=db_path, skills_dir=tmp_path / "skills")
    llm = RecordingCompactionLLM(
        [
            LLMResponse(
                content="## Goal & Decisions\nFocused on postgres migrations.",
                reasoning_content=None,
                tool_calls=(),
                model="fast",
                usage={"prompt_tokens": 300, "completion_tokens": 30, "total_tokens": 330},
                prompt_tokens=300,
                completion_tokens=30,
                total_tokens=330,
            ),
        ]
    )
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=EmptyHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        sid = client.post(
            "/sessions", json={"title": "Slash Test", "model_profile": "fast"}
        ).json()["id"]
        with Database(db_path) as db:
            for i in range(1, 7):
                db.add_message(sid, "user", f"Msg {i}")
                db.add_message(sid, "assistant", f"Ans {i}")

        res = client.post(f"/sessions/{sid}/chat", json={"content": "/compact focus on postgres"})
        assert res.status_code == 200
        data = res.json()
        assert data["assistant_message"] is None
        assert data["compaction"]["compacted"] is True
        assert "focus on postgres" in llm.calls[0]["messages"][1]["content"].lower()
