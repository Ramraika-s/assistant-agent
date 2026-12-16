"""Hermetic tests for local embeddings, memory DLP, hybrid FTS5+vector store, and CRUD API."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from assistant_agent.api import create_app
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse, LocalLLMClient, LocalLLMUnavailableError
from assistant_agent.memory import (
    MemoryManager,
    MemorySecretRejectedError,
    contains_secret,
    redact_secrets,
)
from assistant_agent.policy import PolicyEngine
from assistant_agent.storage import Database

TEST_API_TOKEN = "memory-api-test-token-123456"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}


class FakeEmbedLLM:
    """Deterministic stub supporting both chat_completion (summarize) and embed_texts."""

    def __init__(self, *, embed_fail: bool = False, chat_fail: bool = False) -> None:
        self.embed_fail = embed_fail
        self.chat_fail = chat_fail
        self.embed_calls: list[list[str]] = []

    async def health_check(self) -> bool:
        return True

    async def embed_texts(self, texts: list[str], model: str = "embed") -> list[list[float]]:
        self.embed_calls.append(list(texts))
        if self.embed_fail:
            raise LocalLLMUnavailableError("embed server offline")
        vectors: list[list[float]] = []
        for text in texts:
            low = text.lower()
            # Simple semantic basis: [fedora/linux, python/uv, container/podman]
            vectors.append(
                [
                    1.0 if ("fedora" in low or "linux" in low or "dnf" in low) else 0.1,
                    1.0 if ("python" in low or "uv" in low or "pytest" in low) else 0.1,
                    1.0 if ("podman" in low or "container" in low) else 0.1,
                ]
            )
        return vectors

    async def chat_completion(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 2048,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        if self.chat_fail:
            raise LocalLLMUnavailableError("chat server offline")
        return LLMResponse(
            content="Configured rootless Podman and verified Fedora 45 updates.",
            reasoning_content=None,
            tool_calls=(),
            model=profile.model,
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


@pytest.mark.anyio
async def test_local_llm_client_embed_texts_orders_by_index_and_errors() -> None:
    def _ok_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        assert body["model"] == "embed"
        assert body["input"] == ["first", "second"]
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0.0, 1.0]},
                    {"index": 0, "embedding": [1.0, 0.0]},
                ]
            },
        )

    client = LocalLLMClient("http://127.0.0.1:8080/v1", transport=httpx.MockTransport(_ok_handler))
    try:
        vecs = await client.embed_texts(["first", "second"])
        assert vecs == [[1.0, 0.0], [0.0, 1.0]]
        assert await client.embed_texts([]) == []
    finally:
        await client.aclose()

    err_client = LocalLLMClient(
        "http://127.0.0.1:8080/v1",
        transport=httpx.MockTransport(lambda _r: httpx.Response(503, text="down")),
    )
    try:
        with pytest.raises(LocalLLMUnavailableError):
            await err_client.embed_texts(["hello"])
    finally:
        await err_client.aclose()


def test_memory_dlp_detects_and_redacts_secrets() -> None:
    samples = [
        "OpenAI key sk-proj-abc1234567890",
        "GitHub ghp_1234567890abcdef",
        "GitHub PAT github_pat_1234567890abcdef",
        "Google AIzaSyD-1234567890abcdefghij",
        "AWS AKIA1234567890ABCDEF",
        "Authorization: Bearer super_secret_token_999",
        "password=my_super_secret_pw",
        "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----",
    ]
    for sample in samples:
        assert contains_secret(sample) is not None
        redacted = redact_secrets(sample)
        assert "[REDACTED_SECRET]" in redacted
        assert contains_secret(redacted) is None

    daemon_tok = "tok-local-daemon-xyz-987654321"
    assert contains_secret(f"token is {daemon_tok}", extra_secrets=[daemon_tok]) is not None
    scrubbed = redact_secrets(f"token is {daemon_tok}", extra_secrets=[daemon_tok])
    assert daemon_tok not in scrubbed
    assert contains_secret(scrubbed, extra_secrets=[daemon_tok]) is None


@pytest.mark.anyio
async def test_hybrid_search_fts_fallback_dedup_and_vacuum_integrity(tmp_path: Path) -> None:
    db_path = tmp_path / "mem.db"
    with Database(db_path) as db:
        mgr = MemoryManager(db=db, llm_client=FakeEmbedLLM(embed_fail=False))
        m1 = await mgr.save_memory(
            memory_type="core",
            content="Always use uv for Python projects on Fedora 45.",
            tags=["Python", "UV"],
            importance=5,
        )
        assert m1.has_embedding is True
        assert m1.tags == ("python", "uv")

        # Duplicate content updates existing record rather than inserting a second row
        m1_dup = await mgr.save_memory(
            memory_type="core",
            content="always use uv for python projects on fedora 45.",
            tags=["fedora"],
            importance=4,
        )
        assert m1_dup.id == m1.id
        assert set(m1_dup.tags) == {"python", "uv", "fedora"}
        assert m1_dup.importance == 5

        await mgr.save_memory(
            memory_type="procedural",
            content="Run rootless podman containers with :Z SELinux labels.",
            tags=["podman", "selinux"],
            importance=4,
        )

        # DLP rejection on user/assistant_tool save
        with pytest.raises(MemorySecretRejectedError):
            await mgr.save_memory(
                memory_type="semantic",
                content="My AWS key is AKIA1234567890ABCDEF",
                source="user",
            )

        # Hybrid search + punctuation-safe FTS5 query
        hits = await mgr.search_memories("uv python! (fedora)?", limit=5)
        assert hits
        assert hits[0].id == m1.id
        assert hits[0].retrieval_mode == "hybrid"
        assert hits[0].last_accessed_at is not None

        # Graceful FTS5-only fallback when embed_texts fails
        offline_mgr = MemoryManager(db=db, llm_client=FakeEmbedLLM(embed_fail=True))
        m_fts = await offline_mgr.save_memory(
            memory_type="semantic",
            content="Wayland clipboard uses wl-copy and wl-paste.",
            tags=["wayland"],
        )
        assert m_fts.has_embedding is False
        fts_hits = await offline_mgr.search_memories("wl-copy wayland!", limit=5)
        assert fts_hits and fts_hits[0].id == m_fts.id
        assert fts_hits[0].retrieval_mode == "fts_only"

        # VACUUM INTO backup preserves memories + memories_fts integrity
        backup_path = tmp_path / "backup.db"
        db.connection.execute(f"VACUUM INTO '{backup_path}'")
        bconn = sqlite3.connect(backup_path)
        try:
            assert bconn.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"
            assert bconn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 3
        finally:
            bconn.close()


@pytest.mark.anyio
async def test_session_deletion_preserves_episodic_memory_and_dedups_summary(
    tmp_path: Path,
) -> None:
    with Database(tmp_path / "ep.db") as db:
        mgr = MemoryManager(db=db, llm_client=FakeEmbedLLM())
        sess = db.create_session("Podman Debug")
        db.add_message(sess.id, "user", "Check podman containers with token=secret12345")
        db.add_message(sess.id, "assistant", "Podman containers are healthy.")

        ep1 = await mgr.summarize_session(sess.id)
        assert ep1.memory_type == "episodic"
        assert ep1.session_id == sess.id
        assert ep1.tags == ("session",)

        # Re-summarizing same session upserts in place
        ep2 = await mgr.summarize_session(sess.id)
        assert ep2.id == ep1.id

        # Deleting session preserves episodic memory with session_id=NULL
        assert db.delete_session(sess.id) is True
        persisted = mgr.get_memory(ep1.id)
        assert persisted is not None
        assert persisted.session_id is None


def test_memories_crud_and_summarize_endpoints(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "mem_api.db", token_path=tmp_path / "daemon.token")
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        llm_client=FakeEmbedLLM(),  # type: ignore[arg-type]
        mcp_hub=EmptyHub(),  # type: ignore[arg-type]
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        # Profile toggle memory_enabled
        p0 = client.get("/profile").json()
        assert p0["memory_enabled"] is True
        p1 = client.put("/profile", json={"memory_enabled": False}).json()
        assert p1["memory_enabled"] is False
        client.put("/profile", json={"memory_enabled": True})

        # Create memory (201) + DLP 422
        bad = client.post("/memories", json={"content": "My token is ghp_1234567890abcdef"})
        assert bad.status_code == 422

        created = client.post(
            "/memories",
            json={
                "memory_type": "procedural",
                "content": "Always run ruff check before pytest in daemon.",
                "tags": ["Ruff", "Pytest"],
                "importance": 4,
            },
        )
        assert created.status_code == 201
        mid = created.json()["id"]

        # Browse & hybrid search via GET /memories
        listed = client.get("/memories").json()
        assert listed["total"] == 1
        assert listed["counts_by_type"]["procedural"] == 1

        searched = client.get("/memories?q=ruff%20pytest").json()
        assert len(searched["memories"]) == 1
        assert searched["memories"][0]["id"] == mid

        # Patch memory + DLP check
        assert (
            client.patch(f"/memories/{mid}", json={"content": "secret=12345678"}).status_code == 422
        )
        patched = client.patch(
            f"/memories/{mid}",
            json={"content": "Run ruff check and ruff format before pytest.", "importance": 5},
        )
        assert patched.status_code == 200
        assert patched.json()["importance"] == 5
        assert client.patch("/memories/missing-id", json={"importance": 2}).status_code == 404

        # Summarize session endpoint
        assert client.post("/sessions/missing/summarize").status_code == 404
        sid = client.post("/sessions", json={"title": "Empty"}).json()["id"]
        assert client.post(f"/sessions/{sid}/summarize").status_code == 400

        chat_resp = client.post(f"/sessions/{sid}/chat", json={"content": "Set up podman"})
        assert chat_resp.status_code == 200
        summ = client.post(f"/sessions/{sid}/summarize")
        assert summ.status_code == 200
        assert summ.json()["memory"]["memory_type"] == "episodic"

        # Delete memory
        assert client.delete(f"/memories/{mid}").status_code == 200
        assert client.delete(f"/memories/{mid}").status_code == 404
