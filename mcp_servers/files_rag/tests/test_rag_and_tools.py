"""Hermetic tests for tools, RagStore (mocked + live nomic-embed smoke test)."""

from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest

from mcp_files_rag import tools
from mcp_files_rag.rag_store import RagStore


def _keyword_embedder(texts: list[str]) -> list[list[float]]:
    """Deterministic 768-dim test embedder encoding simple topic axes."""
    vectors: list[list[float]] = []
    for text in texts:
        vec = [0.0] * 768
        low = text.lower()
        if "vulkan" in low or "radv" in low or "gpu" in low:
            vec[0] = 1.0
        if "selinux" in low or "podman" in low or "quadlet" in low:
            vec[1] = 1.0
        if "backup" in low or "rollback" in low:
            vec[2] = 1.0
        if vec[0] == 0.0 and vec[1] == 0.0 and vec[2] == 0.0:
            vec[3] = 1.0
        vectors.append(vec)
    return vectors


def test_dry_run_read_list_search_return_metadata_only(tmp_path: Path) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    docs = home / "Documents"
    docs.mkdir(parents=True)
    secret_file = docs / ".env"
    secret_file.write_text("TOP_SECRET_VALUE=12345", encoding="utf-8")

    read_preview = tools.read_file(str(secret_file), dry_run=True, home_dir=home, repo_root=repo)
    assert read_preview["dry_run"] is True
    assert read_preview["access_level"] == "tier_1_elevated"
    assert "content" not in read_preview
    assert "TOP_SECRET_VALUE" not in str(read_preview)

    list_preview = tools.list_directory(str(home), dry_run=True, home_dir=home, repo_root=repo)
    assert list_preview["dry_run"] is True
    assert "entries" not in list_preview

    search_preview = tools.search_files(
        str(home), "TOP_SECRET_VALUE", dry_run=True, home_dir=home, repo_root=repo
    )
    assert search_preview["dry_run"] is True
    assert "matches" not in search_preview


def test_rag_index_filters_incremental_and_hybrid_query(tmp_path: Path) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    docs = home / "Documents"
    ssh_dir = home / ".ssh"
    docs.mkdir(parents=True)
    ssh_dir.mkdir(parents=True)
    db_path = tmp_path / "rag.db"

    (docs / "gpu.md").write_text(
        "AMD Radeon 780M uses the RADV Vulkan driver on Fedora 45.", encoding="utf-8"
    )
    (docs / "containers.py").write_text(
        "# Podman Quadlet uses SELinux :Z labels for rootless volumes.\n", encoding="utf-8"
    )
    (docs / ".env").write_text("API_KEY=sk-secret123456789", encoding="utf-8")
    (docs / "big.txt").write_bytes(b"x" * (5 * 1024 * 1024 + 10))
    (ssh_dir / "id_rsa").write_text("PRIVATE", encoding="utf-8")
    (docs / "escaped.txt").symlink_to(ssh_dir / "id_rsa")

    idx1 = tools.rag_index_directory(
        str(docs),
        home_dir=home,
        repo_root=repo,
        db_path=db_path,
        embedder=_keyword_embedder,
    )
    assert idx1["ok"] is True
    assert idx1["vector_backend"] == "sqlite-vec"
    assert idx1["indexed_files"] == 2
    assert idx1["unchanged_files"] == 0

    # Incremental re-index skips unchanged files
    idx2 = tools.rag_index_directory(
        str(docs),
        home_dir=home,
        repo_root=repo,
        db_path=db_path,
        embedder=_keyword_embedder,
    )
    assert idx2["indexed_files"] == 0
    assert idx2["unchanged_files"] == 2

    # Hybrid query returns expected hit and never leaks .env
    res = tools.rag_query(
        "Vulkan RADV driver",
        top_k=3,
        home_dir=home,
        repo_root=repo,
        db_path=db_path,
        embedder=_keyword_embedder,
    )
    assert res["ok"] is True
    assert res["count"] >= 1
    assert res["results"][0]["path"].endswith("gpu.md")
    assert all(".env" not in item["path"] for item in res["results"])

    # Deleting a file cleans it up on next index
    (docs / "gpu.md").unlink()
    idx3 = tools.rag_index_directory(
        str(docs),
        home_dir=home,
        repo_root=repo,
        db_path=db_path,
        embedder=_keyword_embedder,
    )
    assert idx3["removed_files"] == 1


def test_rag_fails_loudly_when_embed_server_unreachable(tmp_path: Path) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    docs = home / "Documents"
    docs.mkdir(parents=True)
    (docs / "doc.md").write_text("Local inference test document.", encoding="utf-8")

    def failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    store = RagStore(
        db_path=tmp_path / "rag.db",
        home_dir=home,
        repo_root=repo,
        transport=httpx.MockTransport(failing_handler),
    )
    with pytest.raises(RuntimeError, match="unreachable"):
        store.index_directory(docs)


def test_rag_rejects_non_tier0_directory(tmp_path: Path) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    other = home / "Projects"
    other.mkdir(parents=True)
    with pytest.raises(PermissionError, match="refused"):
        tools.rag_index_directory(
            str(other),
            home_dir=home,
            repo_root=repo,
            db_path=tmp_path / "rag.db",
            embedder=_keyword_embedder,
        )


def test_live_nomic_embed_smoke(tmp_path: Path) -> None:
    """Live smoke test against local llama-swap embed profile on 127.0.0.1:8080."""
    if os.environ.get("SKIP_LIVE_EMBED_SMOKE") == "1":
        pytest.skip("SKIP_LIVE_EMBED_SMOKE=1")

    home = tmp_path / "home"
    repo = tmp_path / "repo"
    docs = home / "Documents"
    docs.mkdir(parents=True)
    (docs / "fedora_notes.md").write_text(
        "Fedora Linux uses dnf5 for package management and rootless Podman with SELinux.",
        encoding="utf-8",
    )
    (docs / "cooking.md").write_text(
        "Sourdough bread fermentation requires flour, water, salt, and starter.",
        encoding="utf-8",
    )
    db_path = tmp_path / "live_rag.db"

    idx = tools.rag_index_directory(str(docs), home_dir=home, repo_root=repo, db_path=db_path)
    assert idx["indexed_files"] == 2
    assert idx["vector_backend"] == "sqlite-vec"

    res = tools.rag_query(
        "package manager on Fedora",
        top_k=2,
        home_dir=home,
        repo_root=repo,
        db_path=db_path,
    )
    assert res["count"] >= 1
    assert res["results"][0]["path"].endswith("fedora_notes.md")
