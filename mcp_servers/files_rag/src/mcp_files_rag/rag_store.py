"""Local SQLite FTS5 + sqlite-vec hybrid RAG store for mcp_files_rag."""

from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import sqlite3
import struct
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import sqlite_vec
from pypdf import PdfReader

from .sensitivity import (
    AccessLevel,
    classify_path,
    default_home_dir,
    default_repo_root,
    resolve_path,
)

DEFAULT_EMBED_BASE_URL = "http://127.0.0.1:8080/v1"
DEFAULT_EMBED_MODEL = "embed"
DEFAULT_EMBEDDING_DIM = 768
MAX_INDEX_FILE_BYTES = 5 * 1024 * 1024
CHUNK_CHARS = 900
CHUNK_OVERLAP = 150
SUPPORTED_EXTENSIONS = frozenset(
    {
        ".txt",
        ".md",
        ".rst",
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".sh",
        ".cfg",
        ".ini",
        ".csv",
        ".pdf",
    }
)


def validate_loopback_embed_url(url: str) -> str:
    """Validate that the local embedding endpoint is strictly loopback-bound."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("Embedding base URL cannot be empty.")
    cleaned = url.strip().rstrip("/")
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError("Embedding base URL must use http or https.")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError("Embedding base URL must not contain embedded credentials.")
    hostname = (parsed.hostname or "").lower()
    if hostname == "localhost":
        return cleaned
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError as exc:
        raise ValueError(
            "Embedding base URL must target loopback (127.0.0.1 / ::1 / localhost), "
            f"got {hostname!r}."
        ) from exc
    if not ip.is_loopback:
        raise ValueError(
            f"Embedding base URL must target loopback (127.0.0.1 / ::1), got {hostname!r}."
        )
    return cleaned


def _chunk_text(
    text: str,
    *,
    chunk_chars: int = CHUNK_CHARS,
    overlap: int = CHUNK_OVERLAP,
) -> list[str]:
    normalized = text.strip()
    if not normalized:
        return []
    if len(normalized) <= chunk_chars:
        return [normalized]

    chunks: list[str] = []
    step = max(1, chunk_chars - overlap)
    start = 0
    while start < len(normalized):
        end = min(len(normalized), start + chunk_chars)
        piece = normalized[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(normalized):
            break
        start += step
    return chunks


def _extract_file_text(path: Path) -> str | None:
    ext = path.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        return None
    if ext == ".pdf":
        reader = PdfReader(str(path))
        pages = [page.extract_text() or "" for page in reader.pages]
        return "\n".join(p.strip() for p in pages if p.strip())
    raw = path.read_bytes()
    if b"\x00" in raw[:4096]:
        return None
    return raw.decode("utf-8", errors="replace")


def _serialize_vector(vec: list[float]) -> bytes:
    return sqlite_vec.serialize_float32(vec)


def _cosine_similarity(a: list[float], b_blob: bytes) -> float:
    count = len(b_blob) // 4
    if count != len(a) or count == 0:
        return 0.0
    b = struct.unpack(f"<{count}f", b_blob)
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


class RagStore:
    """SQLite WAL + FTS5 + sqlite-vec hybrid document index."""

    def __init__(
        self,
        *,
        db_path: Path | None = None,
        embed_base_url: str | None = None,
        home_dir: Path | None = None,
        repo_root: Path | None = None,
        embedding_dim: int = DEFAULT_EMBEDDING_DIM,
        embedder: Callable[[list[str]], list[list[float]]] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.repo_root = (repo_root or default_repo_root()).resolve(strict=False)
        self.home_dir = (home_dir or default_home_dir()).resolve(strict=False)
        self.db_path = (db_path or (self.repo_root / "runtime" / "files_rag.db")).resolve(
            strict=False
        )
        raw_url = embed_base_url or os.environ.get(
            "ASSISTANT_AGENT_LLM_BASE_URL", DEFAULT_EMBED_BASE_URL
        )
        self.embed_base_url = validate_loopback_embed_url(raw_url)
        self.embedding_dim = embedding_dim
        self._embedder = embedder
        self._transport = transport
        self.vector_backend = "sqlite-vec"
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        page_count = int(conn.execute("PRAGMA page_count;").fetchone()[0])
        auto_vac = int(conn.execute("PRAGMA auto_vacuum;").fetchone()[0])
        if page_count == 0 and auto_vac == 0:
            conn.execute("PRAGMA auto_vacuum=INCREMENTAL;")
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.enable_load_extension(True)
        try:
            sqlite_vec.load(conn)
        finally:
            conn.enable_load_extension(False)
        return conn

    def _init_db(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(
                f"""
                CREATE TABLE IF NOT EXISTS indexed_files (
                    file_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path TEXT NOT NULL UNIQUE,
                    mtime_ns INTEGER NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
                );

                CREATE TABLE IF NOT EXISTS chunks (
                    chunk_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_id INTEGER NOT NULL REFERENCES indexed_files(file_id) ON DELETE CASCADE,
                    chunk_index INTEGER NOT NULL,
                    content TEXT NOT NULL
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                    chunk_id UNINDEXED,
                    content
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS chunk_vectors USING vec0(
                    chunk_id INTEGER PRIMARY KEY,
                    embedding float[{self.embedding_dim}] distance_metric=cosine
                );
                """
            )
            conn.commit()
            auto_vac = int(conn.execute("PRAGMA auto_vacuum;").fetchone()[0])
            if auto_vac != 2:
                try:
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                except sqlite3.OperationalError:
                    pass
                conn.execute("PRAGMA auto_vacuum=INCREMENTAL;")
                conn.execute("VACUUM;")
        finally:
            conn.close()

    def _incremental_vacuum_safe(self, conn: sqlite3.Connection, pages: int = 200) -> None:
        if conn.in_transaction:
            return
        try:
            bounded = max(1, int(pages))
            conn.execute(f"PRAGMA incremental_vacuum({bounded});")
        except sqlite3.OperationalError:
            pass

    def prune_missing_files(self, *, vacuum_pages: int = 200) -> dict[str, int]:
        """Remove indexed rows for files missing on disk and clean orphaned chunk/vector rows."""
        removed_files = 0
        orphan_chunks = 0
        orphan_fts = 0
        orphan_vectors = 0
        conn = self._connect()
        try:
            with conn:
                rows = conn.execute("SELECT file_id, path FROM indexed_files").fetchall()
                for row in rows:
                    if not Path(str(row["path"])).is_file():
                        self._delete_file_rows(conn, int(row["file_id"]))
                        removed_files += 1

                c_cur = conn.execute(
                    "DELETE FROM chunks WHERE file_id NOT IN (SELECT file_id FROM indexed_files)"
                )
                orphan_chunks = max(0, int(c_cur.rowcount))

                f_cur = conn.execute(
                    "DELETE FROM chunks_fts WHERE chunk_id NOT IN (SELECT chunk_id FROM chunks)"
                )
                orphan_fts = max(0, int(f_cur.rowcount))

                v_cur = conn.execute(
                    "DELETE FROM chunk_vectors WHERE chunk_id NOT IN (SELECT chunk_id FROM chunks)"
                )
                orphan_vectors = max(0, int(v_cur.rowcount))

            if (removed_files + orphan_chunks + orphan_fts + orphan_vectors) > 0:
                self._incremental_vacuum_safe(conn, vacuum_pages)
            auto_vac = int(conn.execute("PRAGMA auto_vacuum;").fetchone()[0])
            freelist = int(conn.execute("PRAGMA freelist_count;").fetchone()[0])
        finally:
            conn.close()
        return {
            "removed_files": removed_files,
            "orphan_chunks": orphan_chunks,
            "orphan_fts": orphan_fts,
            "orphan_vectors": orphan_vectors,
            "auto_vacuum": auto_vac,
            "freelist_count": freelist,
        }

    def _embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if self._embedder is not None:
            vectors = self._embedder(texts)
        else:
            try:
                with httpx.Client(timeout=30.0, transport=self._transport) as client:
                    response = client.post(
                        f"{self.embed_base_url}/embeddings",
                        json={"model": DEFAULT_EMBED_MODEL, "input": texts},
                    )
            except httpx.HTTPError as exc:
                raise RuntimeError(
                    f"Local embedding server at {self.embed_base_url} is unreachable: {exc}"
                ) from exc

            if response.status_code != 200:
                raise RuntimeError(
                    f"Local embedding server at {self.embed_base_url} returned "
                    f"HTTP {response.status_code}."
                )
            payload = response.json()
            data = payload.get("data")
            if not isinstance(data, list):
                raise RuntimeError("Local embedding response missing 'data' list.")
            vectors = [item["embedding"] for item in sorted(data, key=lambda x: x.get("index", 0))]

        if len(vectors) != len(texts):
            raise RuntimeError(
                f"Embedding count mismatch: expected {len(texts)}, got {len(vectors)}."
            )
        for vec in vectors:
            if len(vec) != self.embedding_dim:
                raise ValueError(
                    f"Embedding dimension mismatch: expected {self.embedding_dim}, got {len(vec)}."
                )
        return vectors

    def _delete_file_rows(self, conn: sqlite3.Connection, file_id: int) -> None:
        chunk_rows = conn.execute(
            "SELECT chunk_id FROM chunks WHERE file_id = ?", (file_id,)
        ).fetchall()
        for row in chunk_rows:
            cid = int(row["chunk_id"])
            conn.execute("DELETE FROM chunks_fts WHERE chunk_id = ?", (cid,))
            conn.execute("DELETE FROM chunk_vectors WHERE chunk_id = ?", (cid,))
        conn.execute("DELETE FROM chunks WHERE file_id = ?", (file_id,))
        conn.execute("DELETE FROM indexed_files WHERE file_id = ?", (file_id,))

    def index_directory(self, directory: str | Path) -> dict[str, Any]:
        """Incrementally index supported Tier 0 files inside directory."""
        cls = classify_path(directory, home_dir=self.home_dir, repo_root=self.repo_root)
        if cls.access_level is not AccessLevel.TIER_0_COMMON:
            raise PermissionError(f"RAG indexing refused for {cls.resolved_path}: {cls.reason}")
        root_dir = cls.resolved_path
        if not root_dir.is_dir():
            raise NotADirectoryError(f"Directory does not exist: {root_dir}")

        discovered: dict[str, Path] = {}
        skipped_count = 0
        for walk_root, dirs, files in os.walk(root_dir, followlinks=False):
            # Prune hidden dotdirs and non-Tier-0 subdirs before descending.
            kept_dirs: list[str] = []
            for d in sorted(dirs):
                if d.startswith("."):
                    skipped_count += 1
                    continue
                sub = Path(walk_root) / d
                if sub.is_symlink():
                    skipped_count += 1
                    continue
                sub_cls = classify_path(sub, home_dir=self.home_dir, repo_root=self.repo_root)
                if sub_cls.access_level is AccessLevel.TIER_0_COMMON:
                    kept_dirs.append(d)
                else:
                    skipped_count += 1
            dirs[:] = kept_dirs

            for fname in sorted(files):
                if fname.startswith("."):
                    skipped_count += 1
                    continue
                fpath = Path(walk_root) / fname
                try:
                    resolved = resolve_path(fpath, home_dir=self.home_dir)
                except ValueError:
                    skipped_count += 1
                    continue
                file_cls = classify_path(resolved, home_dir=self.home_dir, repo_root=self.repo_root)
                if file_cls.access_level is not AccessLevel.TIER_0_COMMON:
                    skipped_count += 1
                    continue
                if not resolved.is_file():
                    skipped_count += 1
                    continue
                if resolved.suffix.lower() not in SUPPORTED_EXTENSIONS:
                    skipped_count += 1
                    continue
                if resolved.stat().st_size > MAX_INDEX_FILE_BYTES:
                    skipped_count += 1
                    continue
                discovered[str(resolved)] = resolved

        indexed_count = 0
        unchanged_count = 0
        removed_count = 0
        replaced_count = 0
        chunk_count = 0

        conn = self._connect()
        try:
            with conn:
                existing_rows = conn.execute(
                    "SELECT file_id, path, mtime_ns, size_bytes, sha256 FROM indexed_files"
                ).fetchall()
                existing_by_path = {row["path"]: row for row in existing_rows}

                # Remove files in this root_dir that no longer exist or are no longer eligible.
                for path_str, row in existing_by_path.items():
                    p = Path(path_str)
                    if (p == root_dir or p.is_relative_to(root_dir)) and path_str not in discovered:
                        self._delete_file_rows(conn, int(row["file_id"]))
                        removed_count += 1

                for path_str, fpath in discovered.items():
                    stat = fpath.stat()
                    prev = existing_by_path.get(path_str)
                    if (
                        prev is not None
                        and int(prev["mtime_ns"]) == stat.st_mtime_ns
                        and int(prev["size_bytes"]) == stat.st_size
                    ):
                        unchanged_count += 1
                        continue

                    sha = hashlib.sha256(fpath.read_bytes()).hexdigest()
                    if prev is not None and prev["sha256"] == sha:
                        conn.execute(
                            "UPDATE indexed_files SET mtime_ns = ?, size_bytes = ?, "
                            "updated_at = datetime('now') WHERE file_id = ?",
                            (stat.st_mtime_ns, stat.st_size, int(prev["file_id"])),
                        )
                        unchanged_count += 1
                        continue

                    text = _extract_file_text(fpath)
                    if text is None or not text.strip():
                        skipped_count += 1
                        continue
                    chunks = _chunk_text(text)
                    if not chunks:
                        skipped_count += 1
                        continue

                    vectors = self._embed_texts(chunks)

                    if prev is not None:
                        self._delete_file_rows(conn, int(prev["file_id"]))
                        replaced_count += 1

                    cur = conn.execute(
                        "INSERT INTO indexed_files (path, mtime_ns, size_bytes, sha256) "
                        "VALUES (?, ?, ?, ?)",
                        (path_str, stat.st_mtime_ns, stat.st_size, sha),
                    )
                    file_id = int(cur.lastrowid)
                    for idx, (chunk_text, vec) in enumerate(zip(chunks, vectors, strict=True)):
                        c_cur = conn.execute(
                            "INSERT INTO chunks (file_id, chunk_index, content) VALUES (?, ?, ?)",
                            (file_id, idx, chunk_text),
                        )
                        chunk_id = int(c_cur.lastrowid)
                        conn.execute(
                            "INSERT INTO chunks_fts (chunk_id, content) VALUES (?, ?)",
                            (chunk_id, chunk_text),
                        )
                        conn.execute(
                            "INSERT INTO chunk_vectors (chunk_id, embedding) VALUES (?, ?)",
                            (chunk_id, _serialize_vector(vec)),
                        )
                    indexed_count += 1
                    chunk_count += len(chunks)
            if removed_count > 0 or replaced_count > 0:
                self._incremental_vacuum_safe(conn, 200)
        finally:
            conn.close()

        return {
            "ok": True,
            "directory": str(root_dir),
            "db_path": str(self.db_path),
            "vector_backend": self.vector_backend,
            "indexed_files": indexed_count,
            "unchanged_files": unchanged_count,
            "removed_files": removed_count,
            "skipped_files": skipped_count,
            "indexed_chunks": chunk_count,
        }

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        use_embeddings: bool = True,
    ) -> dict[str, Any]:
        """Hybrid FTS5 BM25 + sqlite-vec cosine search combined with RRF."""
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string.")
        if isinstance(top_k, bool) or not isinstance(top_k, int):
            raise ValueError("top_k must be an integer.")
        clamped_k = max(1, min(20, top_k))
        candidate_limit = max(clamped_k * 4, 20)

        rrf_scores: dict[int, float] = {}
        chunk_meta: dict[int, dict[str, Any]] = {}

        with self._connect() as conn:
            # 1. FTS5 BM25 search
            tokens = re.findall(r"[A-Za-z0-9_]+", query)
            if tokens:
                fts_query = " OR ".join(f'"{tok}"' for tok in tokens)
                fts_rows = conn.execute(
                    """
                    SELECT c.chunk_id, f.path, c.chunk_index, c.content, bm25(chunks_fts) AS rank
                    FROM chunks_fts
                    JOIN chunks c ON c.chunk_id = chunks_fts.chunk_id
                    JOIN indexed_files f ON f.file_id = c.file_id
                    WHERE chunks_fts MATCH ?
                    ORDER BY rank
                    LIMIT ?
                    """,
                    (fts_query, candidate_limit),
                ).fetchall()
                for rank_idx, row in enumerate(fts_rows, start=1):
                    cid = int(row["chunk_id"])
                    rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (1.0 / (60.0 + rank_idx))
                    chunk_meta[cid] = {
                        "path": row["path"],
                        "chunk_index": int(row["chunk_index"]),
                        "content": row["content"],
                    }

            # 2. sqlite-vec cosine vector search
            if use_embeddings:
                query_vec = self._embed_texts([query.strip()])[0]
                vec_rows = conn.execute(
                    """
                    SELECT v.chunk_id, v.distance, f.path, c.chunk_index, c.content
                    FROM chunk_vectors v
                    JOIN chunks c ON c.chunk_id = v.chunk_id
                    JOIN indexed_files f ON f.file_id = c.file_id
                    WHERE v.embedding MATCH ? AND k = ?
                    ORDER BY v.distance
                    """,
                    (_serialize_vector(query_vec), candidate_limit),
                ).fetchall()
                for rank_idx, row in enumerate(vec_rows, start=1):
                    cid = int(row["chunk_id"])
                    rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (1.0 / (60.0 + rank_idx))
                    if cid not in chunk_meta:
                        chunk_meta[cid] = {
                            "path": row["path"],
                            "chunk_index": int(row["chunk_index"]),
                            "content": row["content"],
                        }

        ranked = sorted(rrf_scores.items(), key=lambda item: item[1], reverse=True)[:clamped_k]
        results = []
        for cid, score in ranked:
            meta = chunk_meta[cid]
            snippet = re.sub(r"\s+", " ", str(meta["content"])).strip()
            if len(snippet) > 400:
                snippet = snippet[:397].rstrip() + "..."
            results.append(
                {
                    "path": meta["path"],
                    "chunk_index": meta["chunk_index"],
                    "score": round(score, 6),
                    "snippet": snippet,
                }
            )

        return {
            "ok": True,
            "query": query.strip(),
            "vector_backend": self.vector_backend,
            "use_embeddings": use_embeddings,
            "count": len(results),
            "results": results,
        }
