"""Hybrid FTS5 + local vector memory store with DLP scrubbing and episodic summarization."""

from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from assistant_agent.agent.prompt_registry import PromptRegistry
from assistant_agent.agent.prompts import resolve_prompt_target, resolve_worker_system_prompt
from assistant_agent.config import DaemonConfig
from assistant_agent.llm import LocalLLMUnavailableError
from assistant_agent.storage.db import Database
from assistant_agent.utils import utc_now_iso as _utc_now_iso

from .dlp import contains_secret, redact_secrets

logger = logging.getLogger(__name__)

MemoryType = Literal["core", "semantic", "episodic", "procedural"]
MemorySource = Literal["user", "assistant_tool", "episodic_summary"]

MEMORY_TYPES: tuple[MemoryType, ...] = ("core", "semantic", "episodic", "procedural")
MEMORY_SOURCES: tuple[MemorySource, ...] = ("user", "assistant_tool", "episodic_summary")

MIN_MEMORY_CHARS = 3
MAX_MEMORY_CHARS = 600
MAX_MEMORY_TAGS = 10
_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")


class MemoryValidationError(ValueError):
    """Raised when memory input fails validation bounds."""


class MemorySecretRejectedError(ValueError):
    """Raised when memory DLP blocks storing a secret."""


@dataclass(frozen=True, slots=True)
class MemoryRecord:
    """Persisted or retrieved memory item."""

    id: str
    memory_type: str
    content: str
    tags: tuple[str, ...]
    source: str
    session_id: str | None
    importance: int
    has_embedding: bool
    created_at: str
    updated_at: str
    last_accessed_at: str | None = None
    score: float | None = None
    retrieval_mode: str | None = None


def _normalize_tags(tags: Iterable[str] | None) -> tuple[str, ...]:
    if tags is None:
        return ()
    seen: set[str] = set()
    cleaned: list[str] = []
    for raw in tags:
        if not isinstance(raw, str):
            continue
        tag = raw.strip().lower()[:40]
        if not tag or tag in seen:
            continue
        seen.add(tag)
        cleaned.append(tag)
        if len(cleaned) >= MAX_MEMORY_TAGS:
            break
    return tuple(cleaned)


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


def _row_to_memory(
    row: sqlite3.Row,
    *,
    score: float | None = None,
    retrieval_mode: str | None = None,
) -> MemoryRecord:
    try:
        raw_tags = json.loads(row["tags_json"])
        tags = tuple(str(t) for t in raw_tags) if isinstance(raw_tags, list) else ()
    except ValueError:
        tags = ()
    return MemoryRecord(
        id=row["id"],
        memory_type=row["memory_type"],
        content=row["content"],
        tags=tags,
        source=row["source"],
        session_id=row["session_id"],
        importance=int(row["importance"]),
        has_embedding=bool(row["embedding_json"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        last_accessed_at=row["last_accessed_at"],
        score=score,
        retrieval_mode=retrieval_mode,
    )


class MemoryManager:
    """Manages multi-layer local memories with FTS5 + local vector hybrid retrieval."""

    def __init__(
        self,
        db: Database,
        llm_client: Any = None,
        *,
        token_path: Path | str | None = None,
        api_token: str | None = None,
        config: DaemonConfig | None = None,
        prompt_registry: PromptRegistry | None = None,
    ) -> None:
        self.db = db
        self.llm_client = llm_client
        self.token_path = Path(token_path) if token_path is not None else None
        self.api_token = (
            api_token.strip() if isinstance(api_token, str) and api_token.strip() else None
        )
        self.config = config or DaemonConfig()
        self.prompt_registry = prompt_registry

    def _extra_secrets(self) -> list[str]:
        secrets: list[str] = []
        if self.api_token:
            secrets.append(self.api_token)
        if self.token_path is not None and self.token_path.is_file():
            try:
                tok = self.token_path.read_text(encoding="utf-8").strip()
                if tok:
                    secrets.append(tok)
            except OSError:
                pass
        return secrets

    def _apply_dlp(self, content: str, *, source: str) -> str:
        extras = self._extra_secrets()
        if source == "episodic_summary":
            return redact_secrets(content, extras)
        reason = contains_secret(content, extras)
        if reason is not None:
            raise MemorySecretRejectedError(f"Memory rejected by DLP guard: contains {reason}.")
        return content

    @staticmethod
    def _validate_type_and_source(memory_type: str, source: str) -> None:
        if memory_type not in MEMORY_TYPES:
            raise MemoryValidationError(
                f"Invalid memory_type {memory_type!r}; expected one of {list(MEMORY_TYPES)}"
            )
        if source not in MEMORY_SOURCES:
            raise MemoryValidationError(
                f"Invalid source {source!r}; expected one of {list(MEMORY_SOURCES)}"
            )

    @staticmethod
    def _validate_content(content: str) -> str:
        cleaned = content.strip()
        if len(cleaned) < MIN_MEMORY_CHARS or len(cleaned) > MAX_MEMORY_CHARS:
            raise MemoryValidationError(
                f"Memory content must be {MIN_MEMORY_CHARS}..{MAX_MEMORY_CHARS} characters "
                f"(got {len(cleaned)})"
            )
        return cleaned

    @staticmethod
    def _clamp_importance(importance: int) -> int:
        if isinstance(importance, bool) or not isinstance(importance, int):
            raise MemoryValidationError("importance must be an integer between 1 and 5")
        return max(1, min(5, importance))

    async def _try_embed(self, text: str) -> list[float] | None:
        embed_fn = getattr(self.llm_client, "embed_texts", None)
        if not callable(embed_fn):
            return None
        try:
            vectors = await embed_fn([text], model="embed")
        except LocalLLMUnavailableError as exc:
            logger.warning("Local embeddings unavailable; falling back to FTS5 only: %s", exc)
            return None
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected embedding failure; falling back to FTS5 only: %s", exc)
            return None
        if isinstance(vectors, list) and vectors and isinstance(vectors[0], list) and vectors[0]:
            return [float(x) for x in vectors[0]]
        return None

    def _upsert_fts(
        self, conn: sqlite3.Connection, memory_id: str, content: str, tags: tuple[str, ...]
    ) -> None:
        conn.execute("DELETE FROM memories_fts WHERE memory_id = ?", (memory_id,))
        conn.execute(
            "INSERT INTO memories_fts (memory_id, content, tags) VALUES (?, ?, ?)",
            (memory_id, content, " ".join(tags)),
        )

    async def save_memory(
        self,
        *,
        memory_type: str,
        content: str,
        tags: Iterable[str] | None = None,
        source: str = "user",
        session_id: str | None = None,
        importance: int = 3,
    ) -> MemoryRecord:
        """Validate, DLP-check, embed, and upsert a memory record."""
        self._validate_type_and_source(memory_type, source)
        clamped_importance = self._clamp_importance(importance)
        cleaned_content = self._validate_content(self._apply_dlp(content, source=source))
        norm_tags = _normalize_tags(tags)
        tags_json = json.dumps(list(norm_tags))

        # Check deduplication before computing embedding if possible
        existing_row: sqlite3.Row | None = None
        if memory_type == "episodic" and session_id is not None:
            existing_row = self.db.connection.execute(
                "SELECT * FROM memories WHERE memory_type = 'episodic' AND session_id = ? LIMIT 1",
                (session_id,),
            ).fetchone()
        if existing_row is None:
            candidates = self.db.connection.execute(
                "SELECT * FROM memories WHERE memory_type = ?",
                (memory_type,),
            ).fetchall()
            norm_target = cleaned_content.casefold()
            for row in candidates:
                if str(row["content"]).strip().casefold() == norm_target:
                    existing_row = row
                    break

        vector = await self._try_embed(cleaned_content)
        embedding_json = json.dumps(vector) if vector is not None else None
        now = _utc_now_iso()

        if existing_row is not None:
            memory_id = str(existing_row["id"])
            merged_tags = _normalize_tags([*json.loads(existing_row["tags_json"]), *norm_tags])
            merged_tags_json = json.dumps(list(merged_tags))
            final_importance = max(int(existing_row["importance"]), clamped_importance)
            with self.db.connection:
                self.db.connection.execute(
                    """
                    UPDATE memories
                    SET content = ?, tags_json = ?, source = ?, importance = ?,
                        embedding_json = COALESCE(?, embedding_json), updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        cleaned_content,
                        merged_tags_json,
                        source,
                        final_importance,
                        embedding_json,
                        now,
                        memory_id,
                    ),
                )
                self._upsert_fts(self.db.connection, memory_id, cleaned_content, merged_tags)
            row = self.db.connection.execute(
                "SELECT * FROM memories WHERE id = ?", (memory_id,)
            ).fetchone()
            assert row is not None
            return _row_to_memory(row)

        memory_id = str(uuid.uuid4())
        with self.db.connection:
            self.db.connection.execute(
                """
                INSERT INTO memories (
                    id, memory_type, content, tags_json, source, session_id,
                    importance, embedding_json, created_at, updated_at, last_accessed_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    memory_id,
                    memory_type,
                    cleaned_content,
                    tags_json,
                    source,
                    session_id,
                    clamped_importance,
                    embedding_json,
                    now,
                    now,
                ),
            )
            self._upsert_fts(self.db.connection, memory_id, cleaned_content, norm_tags)
        row = self.db.connection.execute(
            "SELECT * FROM memories WHERE id = ?", (memory_id,)
        ).fetchone()
        assert row is not None
        return _row_to_memory(row)

    def get_memory(self, memory_id: str) -> MemoryRecord | None:
        """Fetch a single memory by ID, or None if not found."""
        row = self.db.connection.execute(
            "SELECT * FROM memories WHERE id = ?",
            (memory_id,),
        ).fetchone()
        return _row_to_memory(row) if row is not None else None

    async def update_memory(
        self,
        memory_id: str,
        *,
        content: str | None = None,
        memory_type: str | None = None,
        tags: Iterable[str] | None = None,
        importance: int | None = None,
    ) -> MemoryRecord | None:
        """Update an existing memory, re-running DLP, FTS5 sync, and embeddings."""
        existing = self.db.connection.execute(
            "SELECT * FROM memories WHERE id = ?",
            (memory_id,),
        ).fetchone()
        if existing is None:
            return None

        new_type = memory_type if memory_type is not None else str(existing["memory_type"])
        self._validate_type_and_source(new_type, str(existing["source"]))

        if content is not None:
            new_content = self._validate_content(self._apply_dlp(content, source="user"))
            vector = await self._try_embed(new_content)
            new_embedding_json = json.dumps(vector) if vector is not None else None
        else:
            new_content = str(existing["content"])
            new_embedding_json = existing["embedding_json"]

        if tags is not None:
            new_tags = _normalize_tags(tags)
        else:
            new_tags = _normalize_tags(json.loads(existing["tags_json"]))
        new_importance = (
            self._clamp_importance(importance)
            if importance is not None
            else int(existing["importance"])
        )
        now = _utc_now_iso()

        with self.db.connection:
            self.db.connection.execute(
                """
                UPDATE memories
                SET memory_type = ?, content = ?, tags_json = ?, importance = ?,
                    embedding_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_type,
                    new_content,
                    json.dumps(list(new_tags)),
                    new_importance,
                    new_embedding_json,
                    now,
                    memory_id,
                ),
            )
            self._upsert_fts(self.db.connection, memory_id, new_content, new_tags)

        row = self.db.connection.execute(
            "SELECT * FROM memories WHERE id = ?",
            (memory_id,),
        ).fetchone()
        assert row is not None
        return _row_to_memory(row)

    def delete_memory(self, memory_id: str) -> bool:
        """Delete a memory from both memories and memories_fts."""
        with self.db.connection:
            cur = self.db.connection.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            self.db.connection.execute("DELETE FROM memories_fts WHERE memory_id = ?", (memory_id,))
            return cur.rowcount > 0

    def forget_by_query(
        self,
        query: str,
        *,
        memory_type: str | None = None,
        limit: int = 3,
    ) -> list[MemoryRecord]:
        """Delete up to `limit` memories matching query via sanitized FTS5 or substring match."""
        if memory_type is not None and memory_type not in MEMORY_TYPES:
            raise MemoryValidationError(f"Invalid memory_type: {memory_type!r}")
        bounded_limit = max(1, min(20, limit))
        fts_query = _sanitize_fts_query(query)
        matched_ids: list[str] = []

        if fts_query:
            sql = """
                SELECT f.memory_id
                FROM memories_fts f
                JOIN memories m ON m.id = f.memory_id
                WHERE memories_fts MATCH ?
            """
            params: list[Any] = [fts_query]
            if memory_type is not None:
                sql += " AND m.memory_type = ?"
                params.append(memory_type)
            sql += " ORDER BY bm25(memories_fts) ASC LIMIT ?"
            params.append(bounded_limit)
            rows = self.db.connection.execute(sql, params).fetchall()
            matched_ids = [str(r["memory_id"]) for r in rows]

        if not matched_ids and query.strip():
            like_pattern = f"%{query.strip()}%"
            sql = "SELECT id FROM memories WHERE (content LIKE ? OR tags_json LIKE ?)"
            params = [like_pattern, like_pattern]
            if memory_type is not None:
                sql += " AND memory_type = ?"
                params.append(memory_type)
            sql += " ORDER BY updated_at DESC LIMIT ?"
            params.append(bounded_limit)
            rows = self.db.connection.execute(sql, params).fetchall()
            matched_ids = [str(r["id"]) for r in rows]

        deleted: list[MemoryRecord] = []
        for mid in matched_ids:
            rec = self.get_memory(mid)
            if rec is not None and self.delete_memory(mid):
                deleted.append(rec)
        return deleted

    def list_memories(
        self,
        *,
        memory_type: str | None = None,
        limit: int = 50,
    ) -> tuple[list[MemoryRecord], dict[str, int], int]:
        """List memories (optionally filtered by type) alongside counts_by_type and total."""
        if memory_type is not None and memory_type not in MEMORY_TYPES:
            raise MemoryValidationError(f"Invalid memory_type: {memory_type!r}")
        bounded_limit = max(1, min(200, limit))

        counts: dict[str, int] = {mtype: 0 for mtype in MEMORY_TYPES}
        count_rows = self.db.connection.execute(
            "SELECT memory_type, COUNT(*) AS cnt FROM memories GROUP BY memory_type"
        ).fetchall()
        for cr in count_rows:
            if cr["memory_type"] in counts:
                counts[cr["memory_type"]] = int(cr["cnt"])
        total = sum(counts.values())

        if memory_type is not None:
            rows = self.db.connection.execute(
                """
                SELECT * FROM memories
                WHERE memory_type = ?
                ORDER BY importance DESC, updated_at DESC, rowid DESC
                LIMIT ?
                """,
                (memory_type, bounded_limit),
            ).fetchall()
        else:
            rows = self.db.connection.execute(
                """
                SELECT * FROM memories
                ORDER BY importance DESC, updated_at DESC, rowid DESC
                LIMIT ?
                """,
                (bounded_limit,),
            ).fetchall()
        return [_row_to_memory(r) for r in rows], counts, total

    async def search_memories(
        self,
        query: str,
        *,
        memory_type: str | None = None,
        exclude_types: Iterable[str] = (),
        limit: int = 5,
        min_score: float = 0.0,
    ) -> list[MemoryRecord]:
        """Hybrid FTS5 + cosine vector search with importance boost and graceful FTS5 fallback."""
        if memory_type is not None and memory_type not in MEMORY_TYPES:
            raise MemoryValidationError(f"Invalid memory_type: {memory_type!r}")
        excluded = set(exclude_types)
        bounded_limit = max(1, min(50, limit))
        cleaned_query = query.strip()
        if not cleaned_query:
            return []

        fts_scores: dict[str, float] = {}
        fts_query = _sanitize_fts_query(cleaned_query)
        if fts_query:
            sql = """
                SELECT f.memory_id, bm25(memories_fts) AS rank
                FROM memories_fts f
                JOIN memories m ON m.id = f.memory_id
                WHERE memories_fts MATCH ?
            """
            params: list[Any] = [fts_query]
            if memory_type is not None:
                sql += " AND m.memory_type = ?"
                params.append(memory_type)
            sql += " ORDER BY rank ASC LIMIT ?"
            params.append(max(20, bounded_limit * 4))
            fts_rows = self.db.connection.execute(sql, params).fetchall()
            for r in fts_rows:
                # SQLite bm25() returns <= 0 (more negative = better match)
                raw_rank = float(r["rank"])
                mag = max(0.0, -raw_rank)
                # Map any FTS5 hit into [0.5, 1.0) monotonically
                fts_scores[str(r["memory_id"])] = 0.5 + 0.5 * (mag / (1.0 + mag))

        query_vec = await self._try_embed(cleaned_query)
        vec_scores: dict[str, float] = {}

        if memory_type is not None:
            candidate_rows = self.db.connection.execute(
                "SELECT * FROM memories WHERE memory_type = ?",
                (memory_type,),
            ).fetchall()
        else:
            candidate_rows = self.db.connection.execute("SELECT * FROM memories").fetchall()

        rows_by_id: dict[str, sqlite3.Row] = {}
        for row in candidate_rows:
            if row["memory_type"] in excluded:
                continue
            mid = str(row["id"])
            rows_by_id[mid] = row
            if query_vec is not None and row["embedding_json"]:
                try:
                    emb = json.loads(row["embedding_json"])
                except ValueError:
                    emb = None
                if isinstance(emb, list) and emb:
                    sim = _cosine_similarity(query_vec, [float(x) for x in emb])
                    if sim > 0.0:
                        vec_scores[mid] = sim

        candidate_ids = (set(fts_scores.keys()) | set(vec_scores.keys())) & set(rows_by_id.keys())
        scored: list[tuple[float, str, str]] = []
        for mid in candidate_ids:
            row = rows_by_id[mid]
            f_score = fts_scores.get(mid, 0.0)
            v_score = vec_scores.get(mid, 0.0)
            has_fts = mid in fts_scores
            has_vec = mid in vec_scores

            if has_fts and has_vec:
                mode = "hybrid"
                base = 0.65 * v_score + 0.35 * f_score
            elif has_vec:
                mode = "vector_only"
                base = 0.65 * v_score
            else:
                mode = "fts_only"
                base = 0.65 * f_score

            importance_boost = 0.1 * (int(row["importance"]) / 5.0)
            total_score = round(base + importance_boost, 4)
            if total_score >= min_score:
                scored.append((total_score, mid, mode))

        scored.sort(key=lambda item: item[0], reverse=True)
        top = scored[:bounded_limit]
        if not top:
            return []

        now = _utc_now_iso()
        with self.db.connection:
            for _, mid, _ in top:
                self.db.connection.execute(
                    "UPDATE memories SET last_accessed_at = ? WHERE id = ?",
                    (now, mid),
                )

        results: list[MemoryRecord] = []
        for score, mid, mode in top:
            updated_row = self.db.connection.execute(
                "SELECT * FROM memories WHERE id = ?",
                (mid,),
            ).fetchone()
            if updated_row is not None:
                results.append(_row_to_memory(updated_row, score=score, retrieval_mode=mode))
        return results

    def get_core_memories(self, limit: int = 8) -> list[MemoryRecord]:
        """Return highest-importance core memories for static system prompt inclusion."""
        rows = self.db.connection.execute(
            """
            SELECT * FROM memories
            WHERE memory_type = 'core'
            ORDER BY importance DESC, updated_at DESC
            LIMIT ?
            """,
            (max(1, min(20, limit)),),
        ).fetchall()
        return [_row_to_memory(r) for r in rows]

    def format_core_memories_block(self, limit: int = 8) -> str:
        """Render core memories as a compact bullet list, or '' if none exist."""
        cores = self.get_core_memories(limit=limit)
        if not cores:
            return ""
        lines = ["Core User & System Preferences:"]
        for item in cores:
            lines.append(f"- {item.content}")
        return "\n".join(lines)

    async def retrieve_turn_context(self, user_message: str, limit: int = 5) -> str:
        """Retrieve relevant non-core memories for injection before the latest user turn."""
        hits = await self.search_memories(
            user_message,
            exclude_types=("core",),
            limit=limit,
            min_score=0.25,
        )
        if not hits:
            return ""
        lines = ["[Relevant Local Memory]"]
        for item in hits:
            lines.append(f"- ({item.memory_type}) {item.content}")
        return "\n".join(lines)

    async def summarize_session(self, session_id: str) -> MemoryRecord:
        """Summarize a session into a single deduplicated episodic memory using fast profile."""
        sessions = {s.id for s in self.db.list_sessions(limit=1000)}
        if session_id not in sessions:
            raise KeyError(f"Session not found: {session_id!r}")

        messages = [
            m
            for m in self.db.get_messages(session_id)
            if m.role in ("user", "assistant") and m.content.strip()
        ]
        if len(messages) < 2:
            raise MemoryValidationError(
                "At least 2 non-empty user/assistant messages are required to summarize a session"
            )

        transcript_lines: list[str] = []
        for msg in messages[-12:]:
            snippet = redact_secrets(msg.content.strip(), self._extra_secrets())[:300]
            transcript_lines.append(f"{msg.role}: {snippet}")

        profile = self.config.get_profile("fast")
        target = resolve_prompt_target("fast", self.config.model_profiles, model_profile=profile)
        sys_prompt = resolve_worker_system_prompt(
            "memory_summarizer",
            registry=self.prompt_registry,
            db=self.db,
            target=target,
            fallback_text=(
                "Summarize the following conversation in 1-2 concise, factual sentences "
                "capturing what was accomplished or decided. Never include passwords, "
                "tokens, API keys, or secrets."
            ),
        )
        prompt_messages = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": "\n".join(transcript_lines)},
        ]
        resp = await self.llm_client.chat_completion(
            profile,
            prompt_messages,
            tools=None,
            max_tokens=200,
        )
        summary_text = resp.content.strip()
        if not summary_text:
            raise MemoryValidationError("LLM returned an empty session summary")
        summary_text = summary_text[:MAX_MEMORY_CHARS]

        return await self.save_memory(
            memory_type="episodic",
            content=summary_text,
            tags=["session"],
            source="episodic_summary",
            session_id=session_id,
            importance=3,
        )
