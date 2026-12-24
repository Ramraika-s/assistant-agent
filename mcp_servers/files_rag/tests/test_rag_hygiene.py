"""Hermetic tests for files_rag SQLite INCREMENTAL auto_vacuum and orphan pruning."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from mcp_files_rag.rag_store import RagStore


def test_rag_store_migrates_auto_vacuum_and_prunes_missing_files(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    docs_dir = tmp_path / "Documents"
    repo_root.mkdir()
    docs_dir.mkdir()
    db_path = tmp_path / "files_rag.db"

    # Simulate legacy DB created with auto_vacuum = 0
    raw = sqlite3.connect(db_path)
    raw.execute("CREATE TABLE legacy_marker (id INTEGER PRIMARY KEY)")
    raw.commit()
    assert raw.execute("PRAGMA auto_vacuum;").fetchone()[0] == 0
    raw.close()

    doc_keep = docs_dir / "keep.md"
    doc_del = docs_dir / "remove_me.md"
    doc_keep.write_text("Alpha document content for keeping.", encoding="utf-8")
    doc_del.write_text("Beta document content to remove.", encoding="utf-8")

    store = RagStore(
        db_path=db_path,
        home_dir=tmp_path,
        repo_root=repo_root,
        embedding_dim=4,
        embedder=lambda texts: [[1.0, 0.0, 0.0, 0.0] for _ in texts],
    )
    res = store.index_directory(docs_dir)
    assert res["indexed_files"] == 2

    # Remove one file from disk and run prune_missing_files
    doc_del.unlink()
    stats = store.prune_missing_files(vacuum_pages=200)
    assert stats["auto_vacuum"] == 2
    assert stats["removed_files"] == 1

    conn = sqlite3.connect(db_path)
    try:
        paths = [r[0] for r in conn.execute("SELECT path FROM indexed_files").fetchall()]
        assert paths == [str(doc_keep.resolve())]
        assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0] == 1
    finally:
        conn.close()
