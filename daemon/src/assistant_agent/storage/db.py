"""SQLite WAL storage layer for sessions, messages, audit logs, and approvals."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from assistant_agent.agent.prompts import DEFAULT_PROMPT_SECTIONS, PROMPT_SECTION_SPECS


class ApprovalStatus(StrEnum):
    """Lifecycle states for a Tier 1 or Tier 2 tool approval request."""

    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"


_TERMINAL_APPROVAL_STATUSES = frozenset(
    {ApprovalStatus.APPROVED, ApprovalStatus.DENIED, ApprovalStatus.EXPIRED}
)


@dataclass(frozen=True, slots=True)
class SessionRecord:
    """Persisted conversation session metadata."""

    id: str
    title: str
    model_profile: str
    created_at: str
    updated_at: str
    pinned_skills_json: str | None = None
    last_prompt_tokens: int = 0
    last_completion_tokens: int = 0
    last_context_window: int = 32768


@dataclass(frozen=True, slots=True)
class CompactionRecord:
    """Persisted lossless context compaction checkpoint for a session."""

    id: str
    session_id: str
    compacted_through_message_id: str
    summary_text: str
    tokens_before: int
    tokens_after: int
    messages_compacted: int
    tool_outputs_pruned: int
    trigger: str
    model_profile: str
    created_at: str


@dataclass(frozen=True, slots=True)
class SessionAttachmentRecord:
    """Persisted per-session workspace file or image attachment."""

    id: str
    session_id: str
    filename: str
    rel_path: str
    abs_path: str
    file_type: str
    is_image: bool
    size_bytes: int
    extracted_text: str
    char_count: int
    parse_error: str | None
    created_at: str
    session_title: str | None = None


@dataclass(frozen=True, slots=True)
class WorkspaceRepoRecord:
    """Persisted cloned GitHub repository in runtime/workspace/repos."""

    id: str
    owner: str
    repo: str
    slug: str
    repo_url: str
    local_path: str
    branch: str
    is_full_clone: bool
    used_private_auth: bool
    file_count: int
    dir_count: int
    size_bytes: int
    tree_text: str
    tree_truncated: bool
    created_at: str
    updated_at: str
    linked_session_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MessageRecord:
    """Persisted conversation message."""

    id: str
    session_id: str
    role: str
    content: str
    reasoning_content: str | None
    tool_calls_json: str | None
    created_at: str
    tool_trace_json: str | None = None
    attachments_json: str | None = None


@dataclass(frozen=True, slots=True)
class AuditRecord:
    """Persisted tool policy evaluation and execution audit entry."""

    id: str
    session_id: str | None
    tool_name: str
    arguments_json: str
    policy_tier: str
    decision: str
    dry_run_preview: str | None
    approval_status: str | None
    approved_by: str | None
    result_summary: str | None
    error_text: str | None
    duration_ms: int | None
    created_at: str


@dataclass(frozen=True, slots=True)
class ApprovalRecord:
    """Persisted approval gate record linked to an audit_log entry."""

    id: str
    audit_id: str
    session_id: str | None
    tool_name: str
    arguments_json: str
    policy_tier: str
    dry_run_preview: str | None
    status: ApprovalStatus
    created_at: str
    resolved_at: str | None


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _serialize_json_arg(value: Mapping[str, Any] | str) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(dict(value), sort_keys=True, separators=(",", ":"))


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    model_profile TEXT NOT NULL,
    pinned_skills_json TEXT,
    last_prompt_tokens INTEGER NOT NULL DEFAULT 0,
    last_completion_tokens INTEGER NOT NULL DEFAULT 0,
    last_context_window INTEGER NOT NULL DEFAULT 32768,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_compactions (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    compacted_through_message_id TEXT NOT NULL,
    summary_text TEXT NOT NULL,
    tokens_before INTEGER NOT NULL,
    tokens_after INTEGER NOT NULL,
    messages_compacted INTEGER NOT NULL,
    tool_outputs_pruned INTEGER NOT NULL DEFAULT 0,
    trigger TEXT NOT NULL,
    model_profile TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_session_compactions_session_created
    ON session_compactions (session_id, created_at);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    reasoning_content TEXT,
    tool_calls_json TEXT,
    tool_trace_json TEXT,
    attachments_json TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_session_created
    ON messages (session_id, created_at);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id TEXT PRIMARY KEY,
    session_id TEXT REFERENCES sessions(id) ON DELETE SET NULL,
    tool_name TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    policy_tier TEXT NOT NULL,
    decision TEXT NOT NULL,
    dry_run_preview TEXT,
    approval_status TEXT,
    approved_by TEXT,
    result_summary TEXT,
    error_text TEXT,
    duration_ms INTEGER,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_log_session_created
    ON audit_log (session_id, created_at);

CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    audit_id TEXT NOT NULL REFERENCES audit_log(id) ON DELETE CASCADE,
    session_id TEXT REFERENCES sessions(id) ON DELETE SET NULL,
    tool_name TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    policy_tier TEXT NOT NULL,
    dry_run_preview TEXT,
    status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'denied', 'expired')),
    created_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_approvals_status_created
    ON approvals (status, created_at);

CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY,
    memory_type TEXT NOT NULL CHECK (memory_type IN ('core', 'semantic', 'episodic', 'procedural')),
    content TEXT NOT NULL,
    tags_json TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL CHECK (source IN ('user', 'assistant_tool', 'episodic_summary')),
    session_id TEXT REFERENCES sessions(id) ON DELETE SET NULL,
    importance INTEGER NOT NULL DEFAULT 3 CHECK (importance BETWEEN 1 AND 5),
    embedding_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_accessed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_memories_type_updated
    ON memories (memory_type, updated_at);

CREATE INDEX IF NOT EXISTS idx_memories_session_type
    ON memories (session_id, memory_type);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    memory_id UNINDEXED,
    content,
    tags
);

CREATE TABLE IF NOT EXISTS data_files (
    rel_path TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    file_type TEXT NOT NULL,
    is_image INTEGER NOT NULL DEFAULT 0,
    size_bytes INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    chunk_count INTEGER NOT NULL DEFAULT 0,
    char_count INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    parse_error TEXT,
    indexed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS data_chunks (
    id TEXT PRIMARY KEY,
    rel_path TEXT NOT NULL REFERENCES data_files(rel_path) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    content TEXT NOT NULL,
    embedding_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_data_chunks_rel_path
    ON data_chunks (rel_path, chunk_index);

CREATE VIRTUAL TABLE IF NOT EXISTS data_chunks_fts USING fts5(
    chunk_id UNINDEXED,
    rel_path,
    content
);

CREATE TABLE IF NOT EXISTS session_attachments (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    abs_path TEXT NOT NULL,
    file_type TEXT NOT NULL,
    is_image INTEGER NOT NULL DEFAULT 0,
    size_bytes INTEGER NOT NULL,
    extracted_text TEXT NOT NULL DEFAULT '',
    char_count INTEGER NOT NULL DEFAULT 0,
    parse_error TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_session_attachments_session_created
    ON session_attachments (session_id, created_at);

CREATE TABLE IF NOT EXISTS workspace_repos (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    repo TEXT NOT NULL,
    slug TEXT NOT NULL UNIQUE,
    repo_url TEXT NOT NULL,
    local_path TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT '',
    is_full_clone INTEGER NOT NULL DEFAULT 0,
    used_private_auth INTEGER NOT NULL DEFAULT 0,
    file_count INTEGER NOT NULL DEFAULT 0,
    dir_count INTEGER NOT NULL DEFAULT 0,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    tree_text TEXT NOT NULL DEFAULT '',
    tree_truncated INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_repos (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    repo_id TEXT NOT NULL REFERENCES workspace_repos(id) ON DELETE CASCADE,
    attached_at TEXT NOT NULL,
    PRIMARY KEY (session_id, repo_id)
);
"""


class Database:
    """SQLite WAL database wrapper for assistant-agent daemon state and audit logs."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        self._configure_connection()
        self._migrate()

    def _configure_connection(self) -> None:
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._conn.execute("PRAGMA busy_timeout=5000;")

    def _migrate(self) -> None:
        self._conn.executescript(_SCHEMA_SQL)
        session_cols = {
            row["name"] for row in self._conn.execute("PRAGMA table_info(sessions);").fetchall()
        }
        if "pinned_skills_json" not in session_cols:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN pinned_skills_json TEXT;")
        if "last_prompt_tokens" not in session_cols:
            self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN last_prompt_tokens INTEGER NOT NULL DEFAULT 0;"
            )
        if "last_completion_tokens" not in session_cols:
            self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN last_completion_tokens INTEGER NOT NULL DEFAULT 0;"
            )
        if "last_context_window" not in session_cols:
            self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN last_context_window "
                "INTEGER NOT NULL DEFAULT 32768;"
            )
        cols = {
            row["name"] for row in self._conn.execute("PRAGMA table_info(messages);").fetchall()
        }
        if "reasoning_content" not in cols:
            self._conn.execute("ALTER TABLE messages ADD COLUMN reasoning_content TEXT;")
        if "tool_trace_json" not in cols:
            self._conn.execute("ALTER TABLE messages ADD COLUMN tool_trace_json TEXT;")
        if "attachments_json" not in cols:
            self._conn.execute("ALTER TABLE messages ADD COLUMN attachments_json TEXT;")

    @property
    def connection(self) -> sqlite3.Connection:
        """Return the underlying sqlite3 connection."""
        return self._conn

    def close(self) -> None:
        """Close the database connection."""
        self._conn.close()

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @staticmethod
    def _row_to_session(row: sqlite3.Row) -> SessionRecord:
        keys = row.keys()
        return SessionRecord(
            id=row["id"],
            title=row["title"],
            model_profile=row["model_profile"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            pinned_skills_json=row["pinned_skills_json"] if "pinned_skills_json" in keys else None,
            last_prompt_tokens=(
                int(row["last_prompt_tokens"] or 0) if "last_prompt_tokens" in keys else 0
            ),
            last_completion_tokens=(
                int(row["last_completion_tokens"] or 0) if "last_completion_tokens" in keys else 0
            ),
            last_context_window=(
                int(row["last_context_window"] or 32768) if "last_context_window" in keys else 32768
            ),
        )

    @staticmethod
    def _row_to_compaction(row: sqlite3.Row) -> CompactionRecord:
        return CompactionRecord(
            id=row["id"],
            session_id=row["session_id"],
            compacted_through_message_id=row["compacted_through_message_id"],
            summary_text=row["summary_text"],
            tokens_before=int(row["tokens_before"]),
            tokens_after=int(row["tokens_after"]),
            messages_compacted=int(row["messages_compacted"]),
            tool_outputs_pruned=int(row["tool_outputs_pruned"]),
            trigger=row["trigger"],
            model_profile=row["model_profile"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> MessageRecord:
        return MessageRecord(
            id=row["id"],
            session_id=row["session_id"],
            role=row["role"],
            content=row["content"],
            reasoning_content=row["reasoning_content"],
            tool_calls_json=row["tool_calls_json"],
            created_at=row["created_at"],
            tool_trace_json=row["tool_trace_json"],
            attachments_json=row["attachments_json"],
        )

    @staticmethod
    def _row_to_audit(row: sqlite3.Row) -> AuditRecord:
        return AuditRecord(
            id=row["id"],
            session_id=row["session_id"],
            tool_name=row["tool_name"],
            arguments_json=row["arguments_json"],
            policy_tier=row["policy_tier"],
            decision=row["decision"],
            dry_run_preview=row["dry_run_preview"],
            approval_status=row["approval_status"],
            approved_by=row["approved_by"],
            result_summary=row["result_summary"],
            error_text=row["error_text"],
            duration_ms=row["duration_ms"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_approval(row: sqlite3.Row) -> ApprovalRecord:
        return ApprovalRecord(
            id=row["id"],
            audit_id=row["audit_id"],
            session_id=row["session_id"],
            tool_name=row["tool_name"],
            arguments_json=row["arguments_json"],
            policy_tier=row["policy_tier"],
            dry_run_preview=row["dry_run_preview"],
            status=ApprovalStatus(row["status"]),
            created_at=row["created_at"],
            resolved_at=row["resolved_at"],
        )

    def create_session(
        self,
        title: str,
        model_profile: str = "primary",
        *,
        session_id: str | None = None,
    ) -> SessionRecord:
        """Create and persist a new conversation session."""
        sid = session_id or str(uuid.uuid4())
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO sessions (id, title, model_profile, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (sid, title, model_profile, now, now),
            )
        return SessionRecord(
            id=sid,
            title=title,
            model_profile=model_profile,
            created_at=now,
            updated_at=now,
        )

    def list_sessions(self, *, limit: int = 100) -> list[SessionRecord]:
        """List sessions ordered by most recently updated first."""
        rows = self._conn.execute(
            """
            SELECT id, title, model_profile, pinned_skills_json,
                   last_prompt_tokens, last_completion_tokens, last_context_window,
                   created_at, updated_at
            FROM sessions
            ORDER BY updated_at DESC, rowid DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [self._row_to_session(row) for row in rows]

    def get_session(self, session_id: str) -> SessionRecord | None:
        """Fetch a single session by ID, or return None if missing."""
        row = self._conn.execute(
            """
            SELECT id, title, model_profile, pinned_skills_json,
                   last_prompt_tokens, last_completion_tokens, last_context_window,
                   created_at, updated_at
            FROM sessions
            WHERE id = ?
            """,
            (session_id,),
        ).fetchone()
        return self._row_to_session(row) if row is not None else None

    def update_session_token_usage(
        self,
        session_id: str,
        prompt_tokens: int,
        completion_tokens: int,
        context_window: int,
    ) -> None:
        """Persist the latest server-reported or compacted context token usage for a session."""
        with self._conn:
            self._conn.execute(
                """
                UPDATE sessions
                SET last_prompt_tokens = ?, last_completion_tokens = ?, last_context_window = ?
                WHERE id = ?
                """,
                (
                    max(0, int(prompt_tokens)),
                    max(0, int(completion_tokens)),
                    max(1024, int(context_window)),
                    session_id,
                ),
            )

    def create_compaction(
        self,
        *,
        session_id: str,
        compacted_through_message_id: str,
        summary_text: str,
        tokens_before: int,
        tokens_after: int,
        messages_compacted: int,
        tool_outputs_pruned: int = 0,
        trigger: str = "manual",
        model_profile: str = "primary",
        compaction_id: str | None = None,
    ) -> CompactionRecord:
        """Persist a lossless compaction checkpoint without deleting raw messages."""
        cid = compaction_id or str(uuid.uuid4())
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO session_compactions (
                    id, session_id, compacted_through_message_id, summary_text,
                    tokens_before, tokens_after, messages_compacted, tool_outputs_pruned,
                    trigger, model_profile, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cid,
                    session_id,
                    compacted_through_message_id,
                    summary_text,
                    max(0, int(tokens_before)),
                    max(0, int(tokens_after)),
                    max(0, int(messages_compacted)),
                    max(0, int(tool_outputs_pruned)),
                    trigger,
                    model_profile,
                    now,
                ),
            )
            self._conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?",
                (now, session_id),
            )
        return CompactionRecord(
            id=cid,
            session_id=session_id,
            compacted_through_message_id=compacted_through_message_id,
            summary_text=summary_text,
            tokens_before=max(0, int(tokens_before)),
            tokens_after=max(0, int(tokens_after)),
            messages_compacted=max(0, int(messages_compacted)),
            tool_outputs_pruned=max(0, int(tool_outputs_pruned)),
            trigger=trigger,
            model_profile=model_profile,
            created_at=now,
        )

    def list_compactions(self, session_id: str) -> list[CompactionRecord]:
        """Return all compaction checkpoints for a session in chronological order."""
        rows = self._conn.execute(
            """
            SELECT id, session_id, compacted_through_message_id, summary_text,
                   tokens_before, tokens_after, messages_compacted, tool_outputs_pruned,
                   trigger, model_profile, created_at
            FROM session_compactions
            WHERE session_id = ?
            ORDER BY created_at ASC, rowid ASC
            """,
            (session_id,),
        ).fetchall()
        return [self._row_to_compaction(row) for row in rows]

    def get_latest_compaction(self, session_id: str) -> CompactionRecord | None:
        """Return the most recent compaction checkpoint for a session, or None."""
        row = self._conn.execute(
            """
            SELECT id, session_id, compacted_through_message_id, summary_text,
                   tokens_before, tokens_after, messages_compacted, tool_outputs_pruned,
                   trigger, model_profile, created_at
            FROM session_compactions
            WHERE session_id = ?
            ORDER BY created_at DESC, rowid DESC
            LIMIT 1
            """,
            (session_id,),
        ).fetchone()
        return self._row_to_compaction(row) if row is not None else None

    @staticmethod
    def parse_pinned_skills_json(raw: str | None) -> list[str]:
        """Parse and deduplicate pinned skill slugs from sessions.pinned_skills_json."""
        if not isinstance(raw, str) or not raw.strip():
            return []
        try:
            parsed = json.loads(raw)
        except ValueError:
            return []
        if not isinstance(parsed, list):
            return []
        seen: set[str] = set()
        out: list[str] = []
        for item in parsed:
            if isinstance(item, str):
                cleaned = item.strip()
                if cleaned and cleaned not in seen:
                    seen.add(cleaned)
                    out.append(cleaned)
        return out

    def get_session_pinned_skills(self, session_id: str) -> list[str]:
        """Return pinned skill slugs for a session, raising KeyError if missing."""
        session = self.get_session(session_id)
        if session is None:
            raise KeyError(f"Session not found: {session_id!r}")
        return self.parse_pinned_skills_json(session.pinned_skills_json)

    def update_session_pinned_skills(
        self, session_id: str, skill_slugs: list[str]
    ) -> SessionRecord | None:
        """Normalize/deduplicate and persist pinned skill slugs for a session."""
        seen: set[str] = set()
        cleaned: list[str] = []
        for raw in skill_slugs:
            slug = str(raw).strip()
            if slug and slug not in seen:
                seen.add(slug)
                cleaned.append(slug)
        return self.set_session_pinned_skills(session_id, cleaned)

    def set_session_pinned_skills(self, session_id: str, slugs: list[str]) -> SessionRecord | None:
        """Update pinned skills JSON for a session, or return None if missing."""
        now = _utc_now_iso()
        serialized = json.dumps(slugs, separators=(",", ":")) if slugs else None
        with self._conn:
            cursor = self._conn.execute(
                """
                UPDATE sessions
                SET pinned_skills_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (serialized, now, session_id),
            )
            if cursor.rowcount == 0:
                return None
            row = self._conn.execute(
                """
                SELECT id, title, model_profile, pinned_skills_json,
                       last_prompt_tokens, last_completion_tokens, last_context_window,
                       created_at, updated_at
                FROM sessions
                WHERE id = ?
                """,
                (session_id,),
            ).fetchone()
        return self._row_to_session(row) if row is not None else None

    def rename_session(self, session_id: str, title: str) -> SessionRecord | None:
        """Update a session's title and updated_at timestamp, or return None if missing."""
        now = _utc_now_iso()
        with self._conn:
            cursor = self._conn.execute(
                """
                UPDATE sessions
                SET title = ?, updated_at = ?
                WHERE id = ?
                """,
                (title, now, session_id),
            )
            if cursor.rowcount == 0:
                return None
            row = self._conn.execute(
                """
                SELECT id, title, model_profile, pinned_skills_json,
                       last_prompt_tokens, last_completion_tokens, last_context_window,
                       created_at, updated_at
                FROM sessions
                WHERE id = ?
                """,
                (session_id,),
            ).fetchone()
        return self._row_to_session(row) if row is not None else None

    def delete_session(self, session_id: str) -> bool:
        """Delete a session, its messages, and pending approvals while keeping audit_log."""
        with self._conn:
            existing = self._conn.execute(
                "SELECT 1 FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
            if existing is None:
                return False
            self._conn.execute(
                "DELETE FROM approvals WHERE session_id = ? AND status = ?",
                (session_id, ApprovalStatus.PENDING.value),
            )
            self._conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        return True

    def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
        *,
        reasoning_content: str | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        tool_calls_json: str | None = None,
        tool_trace: list[dict[str, Any]] | None = None,
        tool_trace_json: str | None = None,
        attachments: list[str] | None = None,
        attachments_json: str | None = None,
        message_id: str | None = None,
    ) -> MessageRecord:
        """Append a message to a session and bump the session's updated_at timestamp."""
        if tool_calls is not None and tool_calls_json is not None:
            raise ValueError("Specify either tool_calls or tool_calls_json, not both")
        if tool_trace is not None and tool_trace_json is not None:
            raise ValueError("Specify either tool_trace or tool_trace_json, not both")
        if attachments is not None and attachments_json is not None:
            raise ValueError("Specify either attachments or attachments_json, not both")
        serialized_tool_calls = (
            json.dumps(tool_calls, sort_keys=True, separators=(",", ":"))
            if tool_calls is not None
            else tool_calls_json
        )
        serialized_tool_trace = (
            json.dumps(tool_trace, sort_keys=True, separators=(",", ":"))
            if tool_trace is not None
            else tool_trace_json
        )
        serialized_attachments = (
            json.dumps(attachments, separators=(",", ":"))
            if attachments is not None
            else attachments_json
        )
        mid = message_id or str(uuid.uuid4())
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO messages (
                    id, session_id, role, content, reasoning_content,
                    tool_calls_json, tool_trace_json, attachments_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mid,
                    session_id,
                    role,
                    content,
                    reasoning_content,
                    serialized_tool_calls,
                    serialized_tool_trace,
                    serialized_attachments,
                    now,
                ),
            )
            self._conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?",
                (now, session_id),
            )
        return MessageRecord(
            id=mid,
            session_id=session_id,
            role=role,
            content=content,
            reasoning_content=reasoning_content,
            tool_calls_json=serialized_tool_calls,
            created_at=now,
            tool_trace_json=serialized_tool_trace,
            attachments_json=serialized_attachments,
        )

    def get_messages(self, session_id: str) -> list[MessageRecord]:
        """Return all messages for a session in chronological order."""
        rows = self._conn.execute(
            """
            SELECT id, session_id, role, content, reasoning_content,
                   tool_calls_json, tool_trace_json, attachments_json, created_at
            FROM messages
            WHERE session_id = ?
            ORDER BY created_at ASC, rowid ASC
            """,
            (session_id,),
        ).fetchall()
        return [self._row_to_message(row) for row in rows]

    def record_audit_event(
        self,
        *,
        tool_name: str,
        arguments: Mapping[str, Any] | str,
        policy_tier: str,
        decision: str,
        session_id: str | None = None,
        dry_run_preview: str | None = None,
        approval_status: str | None = None,
        approved_by: str | None = None,
        result_summary: str | None = None,
        error_text: str | None = None,
        duration_ms: int | None = None,
        audit_id: str | None = None,
    ) -> AuditRecord:
        """Insert a tool policy evaluation and execution record into audit_log."""
        aid = audit_id or str(uuid.uuid4())
        args_json = _serialize_json_arg(arguments)
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO audit_log (
                    id, session_id, tool_name, arguments_json, policy_tier, decision,
                    dry_run_preview, approval_status, approved_by, result_summary,
                    error_text, duration_ms, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    aid,
                    session_id,
                    tool_name,
                    args_json,
                    policy_tier,
                    decision,
                    dry_run_preview,
                    approval_status,
                    approved_by,
                    result_summary,
                    error_text,
                    duration_ms,
                    now,
                ),
            )
        return AuditRecord(
            id=aid,
            session_id=session_id,
            tool_name=tool_name,
            arguments_json=args_json,
            policy_tier=policy_tier,
            decision=decision,
            dry_run_preview=dry_run_preview,
            approval_status=approval_status,
            approved_by=approved_by,
            result_summary=result_summary,
            error_text=error_text,
            duration_ms=duration_ms,
            created_at=now,
        )

    def update_audit_result(
        self,
        audit_id: str,
        *,
        approval_status: str | None = None,
        approved_by: str | None = None,
        result_summary: str | None = None,
        error_text: str | None = None,
        duration_ms: int | None = None,
    ) -> AuditRecord:
        """Update execution or approval outcome fields on an existing audit_log entry."""
        updates: list[str] = []
        params: list[Any] = []
        if approval_status is not None:
            updates.append("approval_status = ?")
            params.append(approval_status)
        if approved_by is not None:
            updates.append("approved_by = ?")
            params.append(approved_by)
        if result_summary is not None:
            updates.append("result_summary = ?")
            params.append(result_summary)
        if error_text is not None:
            updates.append("error_text = ?")
            params.append(error_text)
        if duration_ms is not None:
            updates.append("duration_ms = ?")
            params.append(duration_ms)

        with self._conn:
            if updates:
                params.append(audit_id)
                cur = self._conn.execute(
                    f"UPDATE audit_log SET {', '.join(updates)} WHERE id = ?",
                    params,
                )
                if cur.rowcount == 0:
                    raise KeyError(f"Audit entry not found: {audit_id!r}")
            row = self._conn.execute(
                """
                SELECT id, session_id, tool_name, arguments_json, policy_tier, decision,
                       dry_run_preview, approval_status, approved_by, result_summary,
                       error_text, duration_ms, created_at
                FROM audit_log
                WHERE id = ?
                """,
                (audit_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"Audit entry not found: {audit_id!r}")
        return self._row_to_audit(row)

    def list_audit_events(
        self,
        *,
        session_id: str | None = None,
        limit: int = 100,
    ) -> list[AuditRecord]:
        """List audit_log entries, optionally filtered by session_id, newest first."""
        if session_id is not None:
            rows = self._conn.execute(
                """
                SELECT id, session_id, tool_name, arguments_json, policy_tier, decision,
                       dry_run_preview, approval_status, approved_by, result_summary,
                       error_text, duration_ms, created_at
                FROM audit_log
                WHERE session_id = ?
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (session_id, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT id, session_id, tool_name, arguments_json, policy_tier, decision,
                       dry_run_preview, approval_status, approved_by, result_summary,
                       error_text, duration_ms, created_at
                FROM audit_log
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [self._row_to_audit(row) for row in rows]

    def create_approval(
        self,
        *,
        audit_id: str,
        tool_name: str,
        arguments: Mapping[str, Any] | str,
        policy_tier: str,
        session_id: str | None = None,
        dry_run_preview: str | None = None,
        approval_id: str | None = None,
    ) -> ApprovalRecord:
        """Create a pending approval record and mark the linked audit entry pending."""
        apid = approval_id or str(uuid.uuid4())
        args_json = _serialize_json_arg(arguments)
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO approvals (
                    id, audit_id, session_id, tool_name, arguments_json,
                    policy_tier, dry_run_preview, status, created_at, resolved_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    apid,
                    audit_id,
                    session_id,
                    tool_name,
                    args_json,
                    policy_tier,
                    dry_run_preview,
                    ApprovalStatus.PENDING.value,
                    now,
                ),
            )
            self._conn.execute(
                "UPDATE audit_log SET approval_status = ? WHERE id = ?",
                (ApprovalStatus.PENDING.value, audit_id),
            )
        return ApprovalRecord(
            id=apid,
            audit_id=audit_id,
            session_id=session_id,
            tool_name=tool_name,
            arguments_json=args_json,
            policy_tier=policy_tier,
            dry_run_preview=dry_run_preview,
            status=ApprovalStatus.PENDING,
            created_at=now,
            resolved_at=None,
        )

    def resolve_approval(
        self,
        approval_id: str,
        status: ApprovalStatus | str,
        *,
        resolved_by: str | None = None,
    ) -> ApprovalRecord:
        """Transition a pending approval to approved, denied, or expired and sync audit_log."""
        target_status = ApprovalStatus(status)
        if target_status not in _TERMINAL_APPROVAL_STATUSES:
            raise ValueError(
                f"Cannot resolve approval to {target_status!r}; "
                "must be 'approved', 'denied', or 'expired'"
            )
        now = _utc_now_iso()
        with self._conn:
            existing = self._conn.execute(
                "SELECT id, audit_id, status FROM approvals WHERE id = ?",
                (approval_id,),
            ).fetchone()
            if existing is None:
                raise KeyError(f"Approval not found: {approval_id!r}")
            if existing["status"] != ApprovalStatus.PENDING.value:
                raise ValueError(
                    f"Approval {approval_id!r} is already {existing['status']!r}; "
                    "cannot be resolved"
                )
            self._conn.execute(
                "UPDATE approvals SET status = ?, resolved_at = ? WHERE id = ?",
                (target_status.value, now, approval_id),
            )
            self._conn.execute(
                """
                UPDATE audit_log
                SET approval_status = ?, approved_by = COALESCE(?, approved_by)
                WHERE id = ?
                """,
                (target_status.value, resolved_by, existing["audit_id"]),
            )
            row = self._conn.execute(
                """
                SELECT id, audit_id, session_id, tool_name, arguments_json,
                       policy_tier, dry_run_preview, status, created_at, resolved_at
                FROM approvals
                WHERE id = ?
                """,
                (approval_id,),
            ).fetchone()
        assert row is not None
        return self._row_to_approval(row)

    def list_pending_approvals(
        self,
        *,
        session_id: str | None = None,
    ) -> list[ApprovalRecord]:
        """List all pending approvals in chronological order."""
        if session_id is not None:
            rows = self._conn.execute(
                """
                SELECT id, audit_id, session_id, tool_name, arguments_json,
                       policy_tier, dry_run_preview, status, created_at, resolved_at
                FROM approvals
                WHERE status = ? AND session_id = ?
                ORDER BY created_at ASC, rowid ASC
                """,
                (ApprovalStatus.PENDING.value, session_id),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT id, audit_id, session_id, tool_name, arguments_json,
                       policy_tier, dry_run_preview, status, created_at, resolved_at
                FROM approvals
                WHERE status = ?
                ORDER BY created_at ASC, rowid ASC
                """,
                (ApprovalStatus.PENDING.value,),
            ).fetchall()
        return [self._row_to_approval(row) for row in rows]

    DEFAULT_USER_PROFILE: dict[str, Any] = {
        "display_name": "",
        "preferred_model": "primary",
        "default_reasoning_effort": "medium",
        "auto_episodic_summary": True,
        "memory_enabled": True,
    }
    _ALLOWED_EFFORTS: frozenset[str] = frozenset({"low", "medium", "high"})

    def _get_setting_json(self, key: str) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT value_json FROM app_settings WHERE key = ?",
            (key,),
        ).fetchone()
        if row is None:
            return {}
        try:
            parsed = json.loads(row["value_json"])
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def _set_setting_json(self, key: str, value: Mapping[str, Any]) -> None:
        now = _utc_now_iso()
        payload = json.dumps(dict(value), sort_keys=True, separators=(",", ":"))
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (key, payload, now),
            )

    def get_prompt_sections(self) -> dict[str, str]:
        """Return effective prompt sections (stored overrides merged over defaults)."""
        stored = self._get_setting_json("prompt_sections")
        result = dict(DEFAULT_PROMPT_SECTIONS)
        for key, spec in PROMPT_SECTION_SPECS.items():
            val = stored.get(key)
            if isinstance(val, str):
                result[key] = val[: spec.max_length]
        return result

    def update_prompt_sections(self, updates: Mapping[str, str]) -> dict[str, str]:
        """Validate and persist prompt section overrides."""
        if not updates:
            raise ValueError("At least one prompt section update is required")
        stored = self._get_setting_json("prompt_sections")
        for key, value in updates.items():
            if key not in PROMPT_SECTION_SPECS:
                raise ValueError(f"Unknown prompt section: {key!r}")
            if not isinstance(value, str):
                raise ValueError(f"Prompt section {key!r} content must be a string")
            spec = PROMPT_SECTION_SPECS[key]
            if len(value) > spec.max_length:
                raise ValueError(
                    f"Prompt section {key!r} exceeds max length ({len(value)} > {spec.max_length})"
                )
            if value == spec.default_content:
                stored.pop(key, None)
            else:
                stored[key] = value
        self._set_setting_json("prompt_sections", stored)
        return self.get_prompt_sections()

    def reset_prompt_sections(self, section_key: str | None = None) -> dict[str, str]:
        """Reset a single prompt section or all sections back to defaults."""
        if section_key is None:
            self._set_setting_json("prompt_sections", {})
            return self.get_prompt_sections()
        if section_key not in PROMPT_SECTION_SPECS:
            raise ValueError(f"Unknown prompt section: {section_key!r}")
        stored = self._get_setting_json("prompt_sections")
        stored.pop(section_key, None)
        self._set_setting_json("prompt_sections", stored)
        return self.get_prompt_sections()

    def get_user_profile(self) -> dict[str, Any]:
        """Return persisted user profile settings merged with defaults."""
        stored = self._get_setting_json("user_profile")
        profile = dict(self.DEFAULT_USER_PROFILE)
        if isinstance(stored.get("display_name"), str):
            profile["display_name"] = stored["display_name"][:80]
        if isinstance(stored.get("preferred_model"), str) and stored["preferred_model"].strip():
            profile["preferred_model"] = stored["preferred_model"].strip()
        if stored.get("default_reasoning_effort") in self._ALLOWED_EFFORTS:
            profile["default_reasoning_effort"] = stored["default_reasoning_effort"]
        if isinstance(stored.get("auto_episodic_summary"), bool):
            profile["auto_episodic_summary"] = stored["auto_episodic_summary"]
        if isinstance(stored.get("memory_enabled"), bool):
            profile["memory_enabled"] = stored["memory_enabled"]
        return profile

    def update_user_profile(
        self,
        *,
        display_name: str | None = None,
        preferred_model: str | None = None,
        default_reasoning_effort: str | None = None,
        auto_episodic_summary: bool | None = None,
        memory_enabled: bool | None = None,
    ) -> dict[str, Any]:
        """Validate and persist user profile fields."""
        current = self.get_user_profile()
        if display_name is not None:
            cleaned = display_name.strip()
            if len(cleaned) > 80:
                raise ValueError("display_name must be 0..80 characters")
            current["display_name"] = cleaned
        if preferred_model is not None:
            cleaned_model = preferred_model.strip()
            if not cleaned_model:
                raise ValueError("preferred_model must be non-empty")
            current["preferred_model"] = cleaned_model
        if default_reasoning_effort is not None:
            if default_reasoning_effort not in self._ALLOWED_EFFORTS:
                raise ValueError(
                    f"default_reasoning_effort must be one of {sorted(self._ALLOWED_EFFORTS)}"
                )
            current["default_reasoning_effort"] = default_reasoning_effort
        if auto_episodic_summary is not None:
            if not isinstance(auto_episodic_summary, bool):
                raise ValueError("auto_episodic_summary must be a boolean")
            current["auto_episodic_summary"] = auto_episodic_summary
        if memory_enabled is not None:
            if not isinstance(memory_enabled, bool):
                raise ValueError("memory_enabled must be a boolean")
            current["memory_enabled"] = memory_enabled
        self._set_setting_json("user_profile", current)
        return current

    @staticmethod
    def _row_to_session_attachment(row: sqlite3.Row) -> SessionAttachmentRecord:
        keys = row.keys()
        return SessionAttachmentRecord(
            id=row["id"],
            session_id=row["session_id"],
            filename=row["filename"],
            rel_path=row["rel_path"],
            abs_path=row["abs_path"],
            file_type=row["file_type"],
            is_image=bool(row["is_image"]),
            size_bytes=int(row["size_bytes"]),
            extracted_text=row["extracted_text"] or "",
            char_count=int(row["char_count"] or 0),
            parse_error=row["parse_error"],
            created_at=row["created_at"],
            session_title=row["session_title"] if "session_title" in keys else None,
        )

    def _linked_session_ids_for_repos(self, repo_ids: list[str]) -> dict[str, tuple[str, ...]]:
        if not repo_ids:
            return {}
        placeholders = ", ".join("?" for _ in repo_ids)
        rows = self._conn.execute(
            f"""
            SELECT repo_id, session_id
            FROM session_repos
            WHERE repo_id IN ({placeholders})
            ORDER BY attached_at ASC, rowid ASC
            """,
            repo_ids,
        ).fetchall()
        grouped: dict[str, list[str]] = {}
        for row in rows:
            grouped.setdefault(row["repo_id"], []).append(row["session_id"])
        return {k: tuple(v) for k, v in grouped.items()}

    @staticmethod
    def _row_to_workspace_repo(
        row: sqlite3.Row,
        *,
        linked_session_ids: tuple[str, ...] = (),
    ) -> WorkspaceRepoRecord:
        return WorkspaceRepoRecord(
            id=row["id"],
            owner=row["owner"],
            repo=row["repo"],
            slug=row["slug"],
            repo_url=row["repo_url"],
            local_path=row["local_path"],
            branch=row["branch"] or "",
            is_full_clone=bool(row["is_full_clone"]),
            used_private_auth=bool(row["used_private_auth"]),
            file_count=int(row["file_count"] or 0),
            dir_count=int(row["dir_count"] or 0),
            size_bytes=int(row["size_bytes"] or 0),
            tree_text=row["tree_text"] or "",
            tree_truncated=bool(row["tree_truncated"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            linked_session_ids=linked_session_ids,
        )

    def create_session_attachment(
        self,
        *,
        session_id: str,
        filename: str,
        rel_path: str,
        abs_path: str,
        file_type: str,
        is_image: bool,
        size_bytes: int,
        extracted_text: str = "",
        char_count: int = 0,
        parse_error: str | None = None,
        attachment_id: str | None = None,
    ) -> SessionAttachmentRecord:
        """Persist a per-session workspace file or image attachment."""
        aid = attachment_id or str(uuid.uuid4())
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO session_attachments (
                    id, session_id, filename, rel_path, abs_path, file_type,
                    is_image, size_bytes, extracted_text, char_count, parse_error, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    aid,
                    session_id,
                    filename,
                    rel_path,
                    abs_path,
                    file_type,
                    1 if is_image else 0,
                    int(size_bytes),
                    extracted_text,
                    int(char_count),
                    parse_error,
                    now,
                ),
            )
            self._conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?",
                (now, session_id),
            )
        return SessionAttachmentRecord(
            id=aid,
            session_id=session_id,
            filename=filename,
            rel_path=rel_path,
            abs_path=abs_path,
            file_type=file_type,
            is_image=bool(is_image),
            size_bytes=int(size_bytes),
            extracted_text=extracted_text,
            char_count=int(char_count),
            parse_error=parse_error,
            created_at=now,
        )

    def get_session_attachment(self, attachment_id: str) -> SessionAttachmentRecord | None:
        """Return a single session attachment by ID, or None."""
        row = self._conn.execute(
            """
            SELECT a.id, a.session_id, a.filename, a.rel_path, a.abs_path, a.file_type,
                   a.is_image, a.size_bytes, a.extracted_text, a.char_count, a.parse_error,
                   a.created_at, s.title AS session_title
            FROM session_attachments a
            LEFT JOIN sessions s ON s.id = a.session_id
            WHERE a.id = ?
            """,
            (attachment_id,),
        ).fetchone()
        return self._row_to_session_attachment(row) if row is not None else None

    def list_session_attachments(self, session_id: str) -> list[SessionAttachmentRecord]:
        """List attachments for a session in chronological order."""
        rows = self._conn.execute(
            """
            SELECT a.id, a.session_id, a.filename, a.rel_path, a.abs_path, a.file_type,
                   a.is_image, a.size_bytes, a.extracted_text, a.char_count, a.parse_error,
                   a.created_at, s.title AS session_title
            FROM session_attachments a
            LEFT JOIN sessions s ON s.id = a.session_id
            WHERE a.session_id = ?
            ORDER BY a.created_at ASC, a.rowid ASC
            """,
            (session_id,),
        ).fetchall()
        return [self._row_to_session_attachment(r) for r in rows]

    def list_all_session_attachments(self, *, limit: int = 500) -> list[SessionAttachmentRecord]:
        """List workspace attachments across all sessions, newest first."""
        rows = self._conn.execute(
            """
            SELECT a.id, a.session_id, a.filename, a.rel_path, a.abs_path, a.file_type,
                   a.is_image, a.size_bytes, a.extracted_text, a.char_count, a.parse_error,
                   a.created_at, s.title AS session_title
            FROM session_attachments a
            LEFT JOIN sessions s ON s.id = a.session_id
            ORDER BY a.created_at DESC, a.rowid DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [self._row_to_session_attachment(r) for r in rows]

    def delete_session_attachment(
        self, attachment_id: str, *, session_id: str | None = None
    ) -> SessionAttachmentRecord | None:
        """Delete a session attachment row and return it, or None if missing."""
        existing = self.get_session_attachment(attachment_id)
        if existing is None:
            return None
        if session_id is not None and existing.session_id != session_id:
            return None
        with self._conn:
            self._conn.execute(
                "DELETE FROM session_attachments WHERE id = ?",
                (attachment_id,),
            )
        return existing

    def upsert_workspace_repo(
        self,
        *,
        owner: str,
        repo: str,
        slug: str,
        repo_url: str,
        local_path: str,
        branch: str = "",
        is_full_clone: bool = False,
        used_private_auth: bool = False,
        file_count: int = 0,
        dir_count: int = 0,
        size_bytes: int = 0,
        tree_text: str = "",
        tree_truncated: bool = False,
        repo_id: str | None = None,
    ) -> WorkspaceRepoRecord:
        """Insert or update a cloned GitHub repository record keyed by slug."""
        now = _utc_now_iso()
        existing = self.get_workspace_repo_by_slug(slug)
        if existing is None:
            rid = repo_id or str(uuid.uuid4())
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO workspace_repos (
                        id, owner, repo, slug, repo_url, local_path, branch,
                        is_full_clone, used_private_auth, file_count, dir_count,
                        size_bytes, tree_text, tree_truncated, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rid,
                        owner,
                        repo,
                        slug,
                        repo_url,
                        local_path,
                        branch,
                        1 if is_full_clone else 0,
                        1 if used_private_auth else 0,
                        int(file_count),
                        int(dir_count),
                        int(size_bytes),
                        tree_text,
                        1 if tree_truncated else 0,
                        now,
                        now,
                    ),
                )
        else:
            rid = existing.id
            with self._conn:
                self._conn.execute(
                    """
                    UPDATE workspace_repos
                    SET owner = ?, repo = ?, repo_url = ?, local_path = ?, branch = ?,
                        is_full_clone = ?, used_private_auth = ?, file_count = ?,
                        dir_count = ?, size_bytes = ?, tree_text = ?, tree_truncated = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        owner,
                        repo,
                        repo_url,
                        local_path,
                        branch,
                        1 if is_full_clone else 0,
                        1 if used_private_auth else 0,
                        int(file_count),
                        int(dir_count),
                        int(size_bytes),
                        tree_text,
                        1 if tree_truncated else 0,
                        now,
                        rid,
                    ),
                )
        refreshed = self.get_workspace_repo(rid)
        assert refreshed is not None
        return refreshed

    def update_workspace_repo_metadata(
        self,
        repo_id: str,
        *,
        branch: str | None = None,
        is_full_clone: bool | None = None,
        used_private_auth: bool | None = None,
        file_count: int | None = None,
        dir_count: int | None = None,
        size_bytes: int | None = None,
        tree_text: str | None = None,
        tree_truncated: bool | None = None,
    ) -> WorkspaceRepoRecord | None:
        """Update tree/clone metadata on an existing workspace repository."""
        updates: list[str] = []
        params: list[Any] = []
        if branch is not None:
            updates.append("branch = ?")
            params.append(branch)
        if is_full_clone is not None:
            updates.append("is_full_clone = ?")
            params.append(1 if is_full_clone else 0)
        if used_private_auth is not None:
            updates.append("used_private_auth = ?")
            params.append(1 if used_private_auth else 0)
        if file_count is not None:
            updates.append("file_count = ?")
            params.append(int(file_count))
        if dir_count is not None:
            updates.append("dir_count = ?")
            params.append(int(dir_count))
        if size_bytes is not None:
            updates.append("size_bytes = ?")
            params.append(int(size_bytes))
        if tree_text is not None:
            updates.append("tree_text = ?")
            params.append(tree_text)
        if tree_truncated is not None:
            updates.append("tree_truncated = ?")
            params.append(1 if tree_truncated else 0)
        updates.append("updated_at = ?")
        params.append(_utc_now_iso())
        params.append(repo_id)

        with self._conn:
            cur = self._conn.execute(
                f"UPDATE workspace_repos SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            if cur.rowcount == 0:
                return None
        return self.get_workspace_repo(repo_id)

    def get_workspace_repo(self, repo_id: str) -> WorkspaceRepoRecord | None:
        """Fetch a cloned workspace repository by ID."""
        row = self._conn.execute(
            """
            SELECT id, owner, repo, slug, repo_url, local_path, branch,
                   is_full_clone, used_private_auth, file_count, dir_count,
                   size_bytes, tree_text, tree_truncated, created_at, updated_at
            FROM workspace_repos
            WHERE id = ?
            """,
            (repo_id,),
        ).fetchone()
        if row is None:
            return None
        linked = self._linked_session_ids_for_repos([row["id"]])
        return self._row_to_workspace_repo(row, linked_session_ids=linked.get(row["id"], ()))

    def get_workspace_repo_by_slug(self, slug: str) -> WorkspaceRepoRecord | None:
        """Fetch a cloned workspace repository by unique slug."""
        row = self._conn.execute(
            """
            SELECT id, owner, repo, slug, repo_url, local_path, branch,
                   is_full_clone, used_private_auth, file_count, dir_count,
                   size_bytes, tree_text, tree_truncated, created_at, updated_at
            FROM workspace_repos
            WHERE slug = ?
            """,
            (slug,),
        ).fetchone()
        if row is None:
            return None
        linked = self._linked_session_ids_for_repos([row["id"]])
        return self._row_to_workspace_repo(row, linked_session_ids=linked.get(row["id"], ()))

    def list_workspace_repos(self) -> list[WorkspaceRepoRecord]:
        """List all cloned workspace repositories, newest updated first."""
        rows = self._conn.execute(
            """
            SELECT id, owner, repo, slug, repo_url, local_path, branch,
                   is_full_clone, used_private_auth, file_count, dir_count,
                   size_bytes, tree_text, tree_truncated, created_at, updated_at
            FROM workspace_repos
            ORDER BY updated_at DESC, rowid DESC
            """
        ).fetchall()
        linked = self._linked_session_ids_for_repos([r["id"] for r in rows])
        return [
            self._row_to_workspace_repo(r, linked_session_ids=linked.get(r["id"], ())) for r in rows
        ]

    def list_session_repos(self, session_id: str) -> list[WorkspaceRepoRecord]:
        """List cloned repositories attached to a specific session."""
        rows = self._conn.execute(
            """
            SELECT r.id, r.owner, r.repo, r.slug, r.repo_url, r.local_path, r.branch,
                   r.is_full_clone, r.used_private_auth, r.file_count, r.dir_count,
                   r.size_bytes, r.tree_text, r.tree_truncated, r.created_at, r.updated_at
            FROM workspace_repos r
            INNER JOIN session_repos sr ON sr.repo_id = r.id
            WHERE sr.session_id = ?
            ORDER BY sr.attached_at ASC, sr.rowid ASC
            """,
            (session_id,),
        ).fetchall()
        linked = self._linked_session_ids_for_repos([r["id"] for r in rows])
        return [
            self._row_to_workspace_repo(r, linked_session_ids=linked.get(r["id"], ())) for r in rows
        ]

    def attach_repo_to_session(self, session_id: str, repo_id: str) -> None:
        """Attach an existing workspace repository to a session idempotently."""
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO session_repos (session_id, repo_id, attached_at)
                VALUES (?, ?, ?)
                """,
                (session_id, repo_id, now),
            )
            self._conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?",
                (now, session_id),
            )

    def detach_repo_from_session(self, session_id: str, repo_id: str) -> bool:
        """Detach a workspace repository from a session without deleting the clone."""
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM session_repos WHERE session_id = ? AND repo_id = ?",
                (session_id, repo_id),
            )
        return cur.rowcount > 0

    def delete_workspace_repo(self, repo_id: str) -> WorkspaceRepoRecord | None:
        """Delete a workspace repository row (cascading session_repos links)."""
        existing = self.get_workspace_repo(repo_id)
        if existing is None:
            return None
        with self._conn:
            self._conn.execute("DELETE FROM workspace_repos WHERE id = ?", (repo_id,))
        return existing
