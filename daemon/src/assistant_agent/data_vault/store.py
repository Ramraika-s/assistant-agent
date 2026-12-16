"""Hot-synced root data/ personal knowledge vault with FTS5 + local embed hybrid search."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from assistant_agent.documents import chunk_text, parse_document
from assistant_agent.llm import LocalLLMUnavailableError
from assistant_agent.storage.db import Database

logger = logging.getLogger(__name__)

DEFAULT_VAULT_SUBDIRS: tuple[str, ...] = ("files", "docs", "pdfs", "images")
PROTECTED_ROOT_NAMES: frozenset[str] = frozenset({".gitkeep", "README.md"})
MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MiB
_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._ -]+$")


class DataVaultValidationError(ValueError):
    """Raised when a vault path, filename, folder, or upload size is invalid."""


class DataVaultNotFoundError(KeyError):
    """Raised when a requested vault file does not exist."""


@dataclass(frozen=True, slots=True)
class DataFileRecord:
    """Indexed file metadata row from data_files."""

    rel_path: str
    category: str
    file_type: str
    is_image: bool
    size_bytes: int
    mtime_ns: int
    sha256: str
    chunk_count: int
    char_count: int
    metadata: dict[str, Any]
    parse_error: str | None
    indexed_at: str


@dataclass(frozen=True, slots=True)
class DataSearchHit:
    """Ranked hybrid search hit from data_chunks."""

    rel_path: str
    category: str
    file_type: str
    is_image: bool
    chunk_index: int
    snippet: str
    score: float
    retrieval_mode: str


@dataclass(frozen=True, slots=True)
class DataSyncSummary:
    """Summary of an incremental or forced vault sync run."""

    indexed: int
    skipped: int
    removed: int
    errors: int
    total_files: int


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _sanitize_fts_query(query: str) -> str:
    tokens = _FTS_TOKEN_RE.findall(query)
    if not tokens:
        return ""
    deduped: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        low = tok.lower()
        if low in seen:
            continue
        seen.add(low)
        deduped.append(f'"{tok}"')
        if len(deduped) >= 16:
            break
    return " OR ".join(deduped)


def _cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    if not vec_a or len(vec_a) != len(vec_b):
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for a, b in zip(vec_a, vec_b, strict=True):
        dot += a * b
        norm_a += a * a
        norm_b += b * b
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return dot / (math.sqrt(norm_a) * math.sqrt(norm_b))


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def _infer_category(rel_path: str) -> str:
    parts = Path(rel_path).parts
    if len(parts) <= 1:
        return "root"
    return parts[0].lower()


def _row_to_file_record(row: sqlite3.Row) -> DataFileRecord:
    try:
        meta = json.loads(row["metadata_json"])
        if not isinstance(meta, dict):
            meta = {}
    except ValueError:
        meta = {}
    return DataFileRecord(
        rel_path=str(row["rel_path"]),
        category=str(row["category"]),
        file_type=str(row["file_type"]),
        is_image=bool(row["is_image"]),
        size_bytes=int(row["size_bytes"]),
        mtime_ns=int(row["mtime_ns"]),
        sha256=str(row["sha256"]),
        chunk_count=int(row["chunk_count"]),
        char_count=int(row["char_count"]),
        metadata=meta,
        parse_error=row["parse_error"],
        indexed_at=str(row["indexed_at"]),
    )


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".vault_", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


class DataVault:
    """Hot-synced local personal knowledge vault backed by SQLite FTS5 + local embeddings."""

    def __init__(
        self,
        db: Database,
        llm_client: Any = None,
        data_dir: Path | str = Path("data"),
        *,
        repo_root: Path | None = None,
    ) -> None:
        raw_dir = Path(data_dir)
        if not raw_dir.is_absolute() and repo_root is not None:
            raw_dir = repo_root / raw_dir
        self.db = db
        self.llm_client = llm_client
        self.data_dir = raw_dir.resolve(strict=False)
        self.repo_root = repo_root.resolve(strict=False) if repo_root is not None else None
        self.data_dir.mkdir(parents=True, exist_ok=True)
        for sub in DEFAULT_VAULT_SUBDIRS:
            (self.data_dir / sub).mkdir(parents=True, exist_ok=True)

    def display_data_dir(self) -> str:
        if self.repo_root is not None:
            try:
                return self.data_dir.relative_to(self.repo_root).as_posix()
            except ValueError:
                pass
        return str(self.data_dir)

    def _resolve_safe_rel_path(
        self, rel_path: str, *, allow_protected: bool = False
    ) -> tuple[str, Path]:
        if not isinstance(rel_path, str) or not rel_path.strip():
            raise DataVaultValidationError("rel_path must be a non-empty relative path")
        if "\x00" in rel_path:
            raise DataVaultValidationError("rel_path must not contain null bytes")
        cleaned = rel_path.strip().replace("\\", "/")
        if cleaned.startswith("/") or ".." in Path(cleaned).parts:
            raise DataVaultValidationError(f"Path traversal is forbidden: {rel_path!r}")
        while cleaned.startswith("./"):
            cleaned = cleaned[2:]
        if not cleaned:
            raise DataVaultValidationError(f"Invalid relative path: {rel_path!r}")
        parts = Path(cleaned).parts
        if not parts:
            raise DataVaultValidationError("rel_path must not be empty")
        if any(p.startswith(".") for p in parts):
            raise DataVaultValidationError("Hidden dotfiles and dot-directories are not permitted")
        if not allow_protected and len(parts) == 1 and parts[0] in PROTECTED_ROOT_NAMES:
            raise DataVaultValidationError(f"Protected vault file cannot be modified: {parts[0]!r}")

        candidate = (self.data_dir / cleaned).resolve(strict=False)
        if not candidate.is_relative_to(self.data_dir) or candidate == self.data_dir:
            raise DataVaultValidationError(f"Path escapes data_dir: {rel_path!r}")
        norm_rel = candidate.relative_to(self.data_dir).as_posix()
        return norm_rel, candidate

    def _scan_disk_files(self) -> dict[str, tuple[Path, os.stat_result]]:
        found: dict[str, tuple[Path, os.stat_result]] = {}
        if not self.data_dir.is_dir():
            return found
        for root, dirs, files in os.walk(self.data_dir, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for fname in sorted(files):
                if fname.startswith("."):
                    continue
                fpath = Path(root) / fname
                try:
                    rel_raw = fpath.relative_to(self.data_dir).as_posix()
                except ValueError:
                    continue
                if rel_raw in PROTECTED_ROOT_NAMES:
                    continue
                resolved = fpath.resolve(strict=False)
                if not resolved.is_relative_to(self.data_dir) or not resolved.is_file():
                    continue
                try:
                    st = resolved.stat()
                except OSError:
                    continue
                found[rel_raw] = (resolved, st)
        return found

    async def _try_embed_batch(self, texts: list[str]) -> list[list[float]] | None:
        if not texts:
            return []
        embed_fn = getattr(self.llm_client, "embed_texts", None)
        if not callable(embed_fn):
            return None
        try:
            vectors = await embed_fn(texts, model="embed")
        except LocalLLMUnavailableError as exc:
            logger.warning("Local embeddings unavailable for data_vault; using FTS5 only: %s", exc)
            return None
        except Exception as exc:  # pragma: no cover - defensive fallback
            logger.warning("Unexpected embedding failure in data_vault; using FTS5 only: %s", exc)
            return None
        if isinstance(vectors, list) and len(vectors) == len(texts):
            return [[float(x) for x in vec] for vec in vectors]
        return None

    def _delete_index_rows(self, conn: sqlite3.Connection, rel_path: str) -> None:
        chunk_rows = conn.execute(
            "SELECT id FROM data_chunks WHERE rel_path = ?",
            (rel_path,),
        ).fetchall()
        for cr in chunk_rows:
            conn.execute("DELETE FROM data_chunks_fts WHERE chunk_id = ?", (cr["id"],))
        conn.execute("DELETE FROM data_chunks WHERE rel_path = ?", (rel_path,))
        conn.execute("DELETE FROM data_files WHERE rel_path = ?", (rel_path,))

    async def sync(self, *, force: bool = False) -> DataSyncSummary:
        """Incrementally sync data_dir with SQLite FTS5 + vector index (zero restart)."""
        disk_files = self._scan_disk_files()
        existing_rows = self.db.connection.execute(
            "SELECT rel_path, mtime_ns, size_bytes FROM data_files"
        ).fetchall()
        existing_map: dict[str, tuple[int, int]] = {
            str(r["rel_path"]): (int(r["mtime_ns"]), int(r["size_bytes"])) for r in existing_rows
        }

        removed = 0
        stale_paths = set(existing_map.keys()) - set(disk_files.keys())
        if stale_paths:
            with self.db.connection:
                for rel in stale_paths:
                    self._delete_index_rows(self.db.connection, rel)
                    removed += 1

        indexed = 0
        skipped = 0
        errors = 0
        for rel_path, (abs_path, st) in disk_files.items():
            prev = existing_map.get(rel_path)
            if not force and prev == (st.st_mtime_ns, st.st_size):
                skipped += 1
                continue

            parsed = parse_document(abs_path)
            sha = _sha256_file(abs_path)
            chunks = chunk_text(parsed.text) if parsed.text else []
            vectors = await self._try_embed_batch(chunks) if chunks else []
            if parsed.parse_error is not None:
                errors += 1

            now = _utc_now_iso()
            category = _infer_category(rel_path)
            meta_json = json.dumps(parsed.metadata, sort_keys=True, separators=(",", ":"))

            with self.db.connection:
                self._delete_index_rows(self.db.connection, rel_path)
                self.db.connection.execute(
                    """
                    INSERT INTO data_files (
                        rel_path, category, file_type, is_image, size_bytes, mtime_ns,
                        sha256, chunk_count, char_count, metadata_json, parse_error, indexed_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rel_path,
                        category,
                        parsed.file_type,
                        1 if parsed.is_image else 0,
                        st.st_size,
                        st.st_mtime_ns,
                        sha,
                        len(chunks),
                        parsed.char_count,
                        meta_json,
                        parsed.parse_error,
                        now,
                    ),
                )
                for idx, chunk in enumerate(chunks):
                    cid = f"{rel_path}#{idx}"
                    emb_json = (
                        json.dumps(vectors[idx])
                        if vectors is not None and idx < len(vectors)
                        else None
                    )
                    self.db.connection.execute(
                        """
                        INSERT INTO data_chunks (id, rel_path, chunk_index, content, embedding_json)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (cid, rel_path, idx, chunk, emb_json),
                    )
                    self.db.connection.execute(
                        "INSERT INTO data_chunks_fts (chunk_id, rel_path, content) "
                        "VALUES (?, ?, ?)",
                        (cid, rel_path, chunk),
                    )
            indexed += 1

        return DataSyncSummary(
            indexed=indexed,
            skipped=skipped,
            removed=removed,
            errors=errors,
            total_files=len(disk_files),
        )

    async def list_files(
        self,
        *,
        category: str | None = None,
        query: str | None = None,
        limit: int = 200,
    ) -> tuple[list[DataFileRecord], dict[str, int], int, int]:
        """Hot-sync and return indexed files with counts_by_category, total, and total_bytes."""
        await self.sync(force=False)
        all_rows = self.db.connection.execute(
            "SELECT * FROM data_files ORDER BY rel_path ASC"
        ).fetchall()
        all_records = [_row_to_file_record(r) for r in all_rows]

        counts_by_category: dict[str, int] = {}
        total_bytes = 0
        for rec in all_records:
            counts_by_category[rec.category] = counts_by_category.get(rec.category, 0) + 1
            total_bytes += rec.size_bytes

        filtered = all_records
        if category and category.strip() and category.strip().lower() != "all":
            cat_low = category.strip().lower()
            filtered = [r for r in filtered if r.category == cat_low]
        if query and query.strip():
            q_low = query.strip().lower()
            filtered = [
                r
                for r in filtered
                if q_low in r.rel_path.lower()
                or q_low in r.file_type.lower()
                or q_low in r.category.lower()
            ]
        bounded = max(1, min(500, limit))
        return filtered[:bounded], counts_by_category, len(all_records), total_bytes

    async def search(
        self,
        query: str,
        *,
        category: str | None = None,
        limit: int = 6,
    ) -> tuple[list[DataSearchHit], str]:
        """Hot-sync and run hybrid FTS5 + local vector cosine search over indexed data/ chunks."""
        await self.sync(force=False)
        cleaned = query.strip()
        if not cleaned:
            return [], "fts_only"
        bounded = max(1, min(30, limit))
        cat_filter = (
            category.strip().lower()
            if isinstance(category, str) and category.strip() and category.strip().lower() != "all"
            else None
        )

        fts_scores: dict[str, float] = {}
        fts_query = _sanitize_fts_query(cleaned)
        if fts_query:
            sql = """
                SELECT f.chunk_id, bm25(data_chunks_fts) AS rank
                FROM data_chunks_fts f
                JOIN data_chunks c ON c.id = f.chunk_id
                JOIN data_files df ON df.rel_path = c.rel_path
                WHERE data_chunks_fts MATCH ?
            """
            params: list[Any] = [fts_query]
            if cat_filter is not None:
                sql += " AND df.category = ?"
                params.append(cat_filter)
            sql += " ORDER BY rank ASC LIMIT ?"
            params.append(max(24, bounded * 4))
            for r in self.db.connection.execute(sql, params).fetchall():
                mag = max(0.0, -float(r["rank"]))
                fts_scores[str(r["chunk_id"])] = 0.5 + 0.5 * (mag / (1.0 + mag))

        query_vecs = await self._try_embed_batch([cleaned])
        query_vec = query_vecs[0] if query_vecs else None
        vec_scores: dict[str, float] = {}

        if cat_filter is not None:
            chunk_rows = self.db.connection.execute(
                """
                SELECT c.id, c.rel_path, c.chunk_index, c.content, c.embedding_json,
                       df.category, df.file_type, df.is_image
                FROM data_chunks c
                JOIN data_files df ON df.rel_path = c.rel_path
                WHERE df.category = ?
                """,
                (cat_filter,),
            ).fetchall()
        else:
            chunk_rows = self.db.connection.execute(
                """
                SELECT c.id, c.rel_path, c.chunk_index, c.content, c.embedding_json,
                       df.category, df.file_type, df.is_image
                FROM data_chunks c
                JOIN data_files df ON df.rel_path = c.rel_path
                """
            ).fetchall()

        rows_by_id: dict[str, sqlite3.Row] = {}
        any_vec_used = False
        for row in chunk_rows:
            cid = str(row["id"])
            rows_by_id[cid] = row
            if query_vec is not None and row["embedding_json"]:
                try:
                    emb = json.loads(row["embedding_json"])
                except ValueError:
                    emb = None
                if isinstance(emb, list) and emb:
                    sim = _cosine_similarity(query_vec, [float(x) for x in emb])
                    if sim > 0.0:
                        vec_scores[cid] = sim
                        any_vec_used = True

        candidate_ids = (set(fts_scores.keys()) | set(vec_scores.keys())) & set(rows_by_id.keys())
        scored: list[tuple[float, str, str]] = []
        for cid in candidate_ids:
            has_fts = cid in fts_scores
            has_vec = cid in vec_scores
            f_score = fts_scores.get(cid, 0.0)
            v_score = vec_scores.get(cid, 0.0)
            if has_fts and has_vec:
                mode = "hybrid"
                total = 0.65 * v_score + 0.35 * f_score
            elif has_vec:
                mode = "vector_only"
                total = 0.65 * v_score
            else:
                mode = "fts_only"
                total = 0.65 * f_score
            scored.append((round(total, 4), cid, mode))

        scored.sort(key=lambda item: item[0], reverse=True)
        hits: list[DataSearchHit] = []
        for score, cid, mode in scored[:bounded]:
            row = rows_by_id[cid]
            content = str(row["content"])
            snippet = content if len(content) <= 500 else content[:500] + "..."
            hits.append(
                DataSearchHit(
                    rel_path=str(row["rel_path"]),
                    category=str(row["category"]),
                    file_type=str(row["file_type"]),
                    is_image=bool(row["is_image"]),
                    chunk_index=int(row["chunk_index"]),
                    snippet=snippet,
                    score=score,
                    retrieval_mode=mode,
                )
            )
        overall_mode = "hybrid" if any_vec_used else "fts_only"
        return hits, overall_mode

    async def read_file(
        self,
        rel_path: str,
        *,
        offset: int = 0,
        max_chars: int = 12000,
    ) -> dict[str, Any]:
        """Hot-sync and return bounded extracted Markdown or image inspection guidance."""
        await self.sync(force=False)
        norm_rel, abs_path = self._resolve_safe_rel_path(rel_path)
        if not abs_path.exists() or not abs_path.is_file():
            raise DataVaultNotFoundError(f"Vault file not found: {rel_path!r}")

        parsed = parse_document(abs_path)
        if parsed.parse_error is not None:
            return {
                "ok": False,
                "rel_path": norm_rel,
                "file_type": parsed.file_type,
                "error": parsed.parse_error,
            }
        if parsed.is_image:
            return {
                "ok": True,
                "rel_path": norm_rel,
                "path": f"{self.display_data_dir()}/{norm_rel}",
                "absolute_path": str(abs_path),
                "file_type": parsed.file_type,
                "is_image": True,
                "metadata": parsed.metadata,
                "content": (
                    f"{parsed.text}. Attach this image in a multimodal chat or use "
                    f"vision__inspect_image on {str(abs_path)!r} to inspect it visually."
                ),
            }

        start = max(0, int(offset))
        limit = max(100, min(50000, int(max_chars)))
        total_chars = len(parsed.text)
        sliced = parsed.text[start : start + limit]
        return {
            "ok": True,
            "rel_path": norm_rel,
            "file_type": parsed.file_type,
            "is_image": False,
            "offset": start,
            "total_chars": total_chars,
            "truncated": (start + limit) < total_chars,
            "metadata": parsed.metadata,
            "content": sliced,
        }

    async def save_upload(
        self,
        filename: str,
        content_bytes: bytes,
        *,
        folder: str = "files",
    ) -> DataFileRecord:
        """Validate, atomically write, and immediately index an uploaded file in data/."""
        if len(content_bytes) == 0:
            raise DataVaultValidationError("Uploaded file cannot be empty")
        if len(content_bytes) > MAX_UPLOAD_BYTES:
            raise DataVaultValidationError(
                f"Uploaded file exceeds 25 MiB limit ({len(content_bytes)} > {MAX_UPLOAD_BYTES})"
            )

        clean_name = Path(filename).name.strip()
        if (
            not clean_name
            or clean_name.startswith(".")
            or clean_name in PROTECTED_ROOT_NAMES
            or not _SAFE_SEGMENT_RE.fullmatch(clean_name)
        ):
            raise DataVaultValidationError(f"Invalid upload filename: {filename!r}")

        clean_folder = folder.strip().strip("/").replace("\\", "/")
        if clean_folder:
            for seg in Path(clean_folder).parts:
                if seg in {".", ".."} or seg.startswith(".") or not _SAFE_SEGMENT_RE.fullmatch(seg):
                    raise DataVaultValidationError(f"Invalid target folder: {folder!r}")
            rel_candidate = f"{clean_folder}/{clean_name}"
        else:
            rel_candidate = clean_name

        norm_rel, target = self._resolve_safe_rel_path(rel_candidate)
        _atomic_write_bytes(target, content_bytes)
        await self.sync(force=False)
        row = self.db.connection.execute(
            "SELECT * FROM data_files WHERE rel_path = ?",
            (norm_rel,),
        ).fetchone()
        if row is None:
            raise DataVaultValidationError(f"Failed to index uploaded file {norm_rel!r}")
        return _row_to_file_record(row)

    async def delete_file(self, rel_path: str) -> bool:
        """Delete a file from data/ and purge its index & FTS rows."""
        norm_rel, target = self._resolve_safe_rel_path(rel_path)
        if not target.exists() or not target.is_file():
            raise DataVaultNotFoundError(f"Vault file not found: {rel_path!r}")
        target.unlink()
        with self.db.connection:
            self._delete_index_rows(self.db.connection, norm_rel)
        return True
