"""SQLite WAL storage layer for sessions, messages, audit logs, and approvals."""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from assistant_agent.utils import utc_now_iso as _utc_now_iso


class ApprovalStatus(StrEnum):
    """Lifecycle states for a Tier 1 or Tier 2 tool approval request."""

    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"


_TERMINAL_APPROVAL_STATUSES = frozenset(
    {ApprovalStatus.APPROVED, ApprovalStatus.DENIED, ApprovalStatus.EXPIRED}
)


ALLOWED_SESSION_MODES: frozenset[str] = frozenset({"solo", "orchestrator"})
ALLOWED_CODING_MODES: frozenset[str] = frozenset({"plan", "ask", "code"})
ALLOWED_PERMISSION_MODES: frozenset[str] = frozenset({"request_review", "auto", "turbo"})
ALLOWED_REASONING_EFFORTS: frozenset[str] = frozenset({"low", "medium", "high", "xhigh"})
DEFAULT_SESSION_REASONING_EFFORT = "high"
ALLOWED_CLIENT_SOURCES: frozenset[str] = frozenset({"web", "ide", "telegram"})
_UNSET: Any = object()


@dataclass(frozen=True, slots=True)
class SessionRecord:
    """Persisted conversation session metadata."""

    id: str
    title: str
    model_profile: str
    created_at: str
    updated_at: str
    mode: str = "solo"
    coding_mode: str | None = None
    client_source: str = "web"
    pinned_skills_json: str | None = None
    last_prompt_tokens: int = 0
    last_completion_tokens: int = 0
    last_context_window: int = 32768
    last_model_id: str | None = None
    workspace_path: str | None = None
    workspace_trusted: bool = True
    permission_mode: str = "request_review"
    auto_apply_edits: bool = False
    reasoning_effort: str = "high"
    is_automation_hidden: bool = False
    automation_run_id: str | None = None


ALLOWED_AUTOMATION_KINDS: frozenset[str] = frozenset({"task", "workflow"})
ALLOWED_AUTOMATION_SCHEDULE_TYPES: frozenset[str] = frozenset(
    {"manual", "once", "interval", "cron"}
)
ALLOWED_AUTOMATION_APPROVAL_POLICIES: frozenset[str] = frozenset(
    {"read_only_safe", "pause_and_notify", "scoped_workspace_auto_apply"}
)
ALLOWED_AUTOMATION_MODES: frozenset[str] = frozenset({"single", "orchestrator"})
ALLOWED_AUTOMATION_TRIGGER_TYPES: frozenset[str] = frozenset(
    {"manual", "schedule", "catch_up", "chain"}
)
ALLOWED_AUTOMATION_RUN_STATUSES: frozenset[str] = frozenset(
    {
        "queued",
        "running",
        "awaiting_approval",
        "completed",
        "failed",
        "cancelled",
        "timed_out",
    }
)
ALLOWED_AUTOMATION_STEP_STATUSES: frozenset[str] = frozenset(
    {
        "pending",
        "queued",
        "running",
        "awaiting_approval",
        "completed",
        "failed",
        "skipped",
        "cancelled",
    }
)
DEFAULT_AUTOMATION_TIMEZONE = "Asia/Kolkata"
DEFAULT_AUTOMATION_APPROVAL_TIMEOUT_S = 21600


@dataclass(frozen=True, slots=True)
class AutomationRecord:
    """Persisted scheduled task or multi-step workflow definition (no TTL)."""

    id: str
    name: str
    description: str
    kind: str
    enabled: bool
    schedule_type: str
    schedule_expr: str | None
    timezone: str
    catch_up_missed: bool
    approval_policy: str
    approval_timeout_s: int
    default_model: str | None
    default_reasoning_effort: str
    default_mode: str
    default_coding_mode: str
    default_workspace_path: str | None
    steps_json: str
    save_to_history: bool
    notify_telegram: bool
    notify_desktop: bool
    on_complete_automation_id: str | None
    next_run_at: float | None
    last_run_at: float | None
    last_status: str | None
    created_at: float
    updated_at: float


@dataclass(frozen=True, slots=True)
class AutomationRunRecord:
    """Persisted execution record for an automation run (30-day TTL)."""

    id: str
    automation_id: str
    trigger_type: str
    status: str
    session_id: str | None
    promoted_to_chat: bool
    summary: str
    error: str | None
    started_at: float
    finished_at: float | None
    expires_at: float


@dataclass(frozen=True, slots=True)
class AutomationStepRunRecord:
    """Persisted execution record for a single step in an automation run (30-day TTL)."""

    id: str
    run_id: str
    step_id: str
    step_name: str
    step_index: int
    status: str
    lane: str | None
    model_used: str | None
    attempt: int
    rendered_prompt: str
    output_text: str
    error: str | None
    started_at: float | None
    finished_at: float | None
    expires_at: float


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
    stopped: bool = False
    duration_ms: int | None = None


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
    event_scope: str = ""
    action_type: str = ""
    target_resource: str = ""
    model_profile: str = ""


@dataclass(frozen=True, slots=True)
class ActivityRecord:
    """Enriched unified activity ledger entry returned by Database.query_activity."""

    id: str
    session_id: str | None
    session_title: str | None
    event_scope: str
    action_type: str
    tool_name: str
    target_resource: str
    arguments_json: str
    policy_tier: str
    decision: str
    status: str
    dry_run_preview: str | None
    approval_status: str | None
    approved_by: str | None
    result_summary: str | None
    error_text: str | None
    duration_ms: int | None
    model_profile: str
    created_at: str


@dataclass(frozen=True, slots=True)
class ActivitySessionRef:
    """Distinct session reference present in the activity ledger."""

    id: str
    title: str


@dataclass(frozen=True, slots=True)
class ActivityQueryResult:
    """Paginated and faceted activity ledger query response."""

    items: list[ActivityRecord]
    total: int
    counts_by_action: dict[str, int]
    counts_by_scope: dict[str, int]
    sessions: list[ActivitySessionRef]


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
    payload_sha256: str = ""
    payload_preview_json: str = "{}"
    requires_send_pin: bool = False
    consumed_at: str | None = None
    batch_id: str | None = None
    subagent_id: str | None = None
    subagent_role: str | None = None
    subagent_model: str | None = None


@dataclass(frozen=True, slots=True)
class SubagentBatchRecord:
    """Persisted orchestrator subagent delegation batch."""

    id: str
    session_id: str
    parent_turn_user_message_id: str | None
    coordinator_tool_call_id: str
    coordinator_model_profile: str
    status: str
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class SubagentRunRecord:
    """Persisted individual subagent execution state and trace."""

    id: str
    batch_id: str
    session_id: str
    slot_index: int
    role: str
    goal: str
    connectors_json: str
    model_profile: str
    provider_id: str | None
    key_id: str | None
    key_label: str | None
    status: str
    pending_approval_id: str | None
    messages_json: str
    tool_trace_json: str
    summary: str | None
    error: str | None
    duration_ms: int | None
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class ExternalSendSecurityState:
    """Persisted Tier 3 external-send security state (never exposes PIN hash)."""

    external_send_enabled: bool
    pin_configured: bool
    pin_updated_at: str | None
    failed_pin_attempts: int
    is_locked: bool
    locked_until: str | None
    retry_after_seconds: int
    updated_at: str


@dataclass(frozen=True, slots=True)
class CloudUsageRecord:
    """Persisted cloud LLM usage, cost, privacy, and error audit entry."""

    id: str
    created_at: str
    caller: str
    session_id: str | None
    provider_id: str
    model_slug: str
    upstream_model_id: str
    pool: str
    prompt_tokens: int
    completion_tokens: int
    estimated_cost_usd: float
    status: str
    latency_ms: int | None
    pii_redacted: bool
    error_summary: str | None
    key_id: str | None = None
    key_label: str | None = None


@dataclass(frozen=True, slots=True)
class BrowserDomainHistoryRecord:
    """Persisted browser navigation domain visit history."""

    domain: str
    first_visited_at: str
    last_visited_at: str
    visit_count: int
    last_url: str
    last_mode: str
    last_decision: str


@dataclass(frozen=True, slots=True)
class CodingCommandHistoryRecord:
    """Persisted shell/sandbox command history entry for Phase 14 coding tools."""

    id: int
    command: str
    cwd: str
    exit_code: int
    duration_ms: int
    decision: str
    sandboxed: bool
    created_at: str


@dataclass(frozen=True, slots=True)
class UnreviewedFileChangeRecord:
    """Tier 1 heavy earliest-baseline review tray row (deleted immediately on review)."""

    session_id: str
    canonical_path: str
    rel_path: str
    status: Literal["created", "modified", "deleted"]
    existed_before: bool
    content_before: str | None
    sha256_before: str | None
    additions: int
    deletions: int
    first_turn_id: str | None
    last_turn_id: str | None
    updated_at: float


@dataclass(frozen=True, slots=True)
class TurnDiffSummaryRecord:
    """Tier 2 lightweight per-turn inline diff summary row (30-day TTL)."""

    id: str
    session_id: str
    message_id: str | None
    turn_id: str
    total_files: int
    total_additions: int
    total_deletions: int
    files_json: str
    created_at: float
    expires_at: float


def _serialize_json_arg(value: Mapping[str, Any] | str) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(dict(value), sort_keys=True, separators=(",", ":"))


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    model_profile TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'solo',
    coding_mode TEXT,
    client_source TEXT NOT NULL DEFAULT 'web',
    pinned_skills_json TEXT,
    last_prompt_tokens INTEGER NOT NULL DEFAULT 0,
    last_completion_tokens INTEGER NOT NULL DEFAULT 0,
    last_context_window INTEGER NOT NULL DEFAULT 32768,
    last_model_id TEXT,
    workspace_path TEXT,
    workspace_trusted INTEGER NOT NULL DEFAULT 1,
    permission_mode TEXT NOT NULL DEFAULT 'request_review',
    auto_apply_edits INTEGER NOT NULL DEFAULT 0,
    reasoning_effort TEXT NOT NULL DEFAULT 'high',
    is_automation_hidden INTEGER NOT NULL DEFAULT 0,
    automation_run_id TEXT,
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
    stopped INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER,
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
    event_scope TEXT NOT NULL DEFAULT '',
    action_type TEXT NOT NULL DEFAULT '',
    target_resource TEXT NOT NULL DEFAULT '',
    model_profile TEXT NOT NULL DEFAULT '',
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
    resolved_at TEXT,
    payload_sha256 TEXT NOT NULL DEFAULT '',
    payload_preview_json TEXT NOT NULL DEFAULT '{}',
    requires_send_pin INTEGER NOT NULL DEFAULT 0,
    consumed_at TEXT,
    batch_id TEXT,
    subagent_id TEXT,
    subagent_role TEXT,
    subagent_model TEXT
);

CREATE INDEX IF NOT EXISTS idx_approvals_status_created
    ON approvals (status, created_at);

CREATE TABLE IF NOT EXISTS subagent_batches (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    parent_turn_user_message_id TEXT,
    coordinator_tool_call_id TEXT NOT NULL,
    coordinator_model_profile TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('running', 'awaiting_approval', 'completed', 'failed', 'cancelled')
    ),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_subagent_batches_session_created
    ON subagent_batches (session_id, created_at);

CREATE TABLE IF NOT EXISTS subagent_runs (
    id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL REFERENCES subagent_batches(id) ON DELETE CASCADE,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    slot_index INTEGER NOT NULL,
    role TEXT NOT NULL,
    goal TEXT NOT NULL,
    connectors_json TEXT NOT NULL DEFAULT '[]',
    model_profile TEXT NOT NULL DEFAULT '',
    provider_id TEXT,
    key_id TEXT,
    key_label TEXT,
    status TEXT NOT NULL CHECK (
        status IN (
            'queued', 'running', 'awaiting_approval', 'completed',
            'denied', 'failed', 'cancelled'
        )
    ),
    pending_approval_id TEXT,
    messages_json TEXT NOT NULL DEFAULT '[]',
    tool_trace_json TEXT NOT NULL DEFAULT '[]',
    summary TEXT,
    error TEXT,
    duration_ms INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_subagent_runs_batch_slot
    ON subagent_runs (batch_id, slot_index);

CREATE INDEX IF NOT EXISTS idx_subagent_runs_session_created
    ON subagent_runs (session_id, created_at);

CREATE TABLE IF NOT EXISTS security_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    external_send_enabled INTEGER NOT NULL DEFAULT 0,
    send_pin_hash TEXT,
    send_pin_updated_at TEXT,
    failed_pin_attempts INTEGER NOT NULL DEFAULT 0,
    pin_locked_until TEXT,
    updated_at TEXT NOT NULL
);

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

CREATE TABLE IF NOT EXISTS cloud_usage_log (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    caller TEXT NOT NULL,
    session_id TEXT REFERENCES sessions(id) ON DELETE SET NULL,
    provider_id TEXT NOT NULL,
    model_slug TEXT NOT NULL,
    upstream_model_id TEXT NOT NULL,
    pool TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL,
    latency_ms INTEGER,
    pii_redacted INTEGER NOT NULL DEFAULT 0,
    error_summary TEXT,
    key_id TEXT,
    key_label TEXT
);

CREATE INDEX IF NOT EXISTS idx_cloud_usage_created
    ON cloud_usage_log (created_at);
CREATE INDEX IF NOT EXISTS idx_cloud_usage_pool_created
    ON cloud_usage_log (pool, created_at);

CREATE TABLE IF NOT EXISTS browser_domain_history (
    domain TEXT PRIMARY KEY,
    first_visited_at TEXT NOT NULL,
    last_visited_at TEXT NOT NULL,
    visit_count INTEGER NOT NULL DEFAULT 1,
    last_url TEXT NOT NULL,
    last_mode TEXT NOT NULL,
    last_decision TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_browser_domain_history_last_visited
    ON browser_domain_history (last_visited_at DESC);

CREATE TABLE IF NOT EXISTS coding_command_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    command TEXT NOT NULL,
    cwd TEXT NOT NULL,
    exit_code INTEGER NOT NULL,
    duration_ms INTEGER NOT NULL,
    decision TEXT NOT NULL,
    sandboxed INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_coding_command_history_created
    ON coding_command_history (created_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS unreviewed_file_changes (
    session_id TEXT NOT NULL,
    canonical_path TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    status TEXT NOT NULL,
    existed_before INTEGER NOT NULL,
    content_before TEXT,
    sha256_before TEXT,
    additions INTEGER NOT NULL DEFAULT 0,
    deletions INTEGER NOT NULL DEFAULT 0,
    first_turn_id TEXT,
    last_turn_id TEXT,
    updated_at REAL NOT NULL,
    PRIMARY KEY (session_id, canonical_path),
    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_unreviewed_file_changes_session_updated
    ON unreviewed_file_changes (session_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS turn_diff_summaries (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    message_id TEXT,
    turn_id TEXT NOT NULL,
    total_files INTEGER NOT NULL,
    total_additions INTEGER NOT NULL,
    total_deletions INTEGER NOT NULL,
    files_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_turn_diff_summaries_session_created
    ON turn_diff_summaries (session_id, created_at ASC);
CREATE INDEX IF NOT EXISTS idx_turn_diff_summaries_expires_at
    ON turn_diff_summaries (expires_at);

CREATE TABLE IF NOT EXISTS automations (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'task' CHECK (kind IN ('task', 'workflow')),
    enabled INTEGER NOT NULL DEFAULT 1,
    schedule_type TEXT NOT NULL DEFAULT 'manual'
        CHECK (schedule_type IN ('manual', 'once', 'interval', 'cron')),
    schedule_expr TEXT,
    timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata',
    catch_up_missed INTEGER NOT NULL DEFAULT 0,
    approval_policy TEXT NOT NULL DEFAULT 'read_only_safe'
        CHECK (approval_policy IN (
            'read_only_safe', 'pause_and_notify', 'scoped_workspace_auto_apply'
        )),
    approval_timeout_s INTEGER NOT NULL DEFAULT 21600,
    default_model TEXT,
    default_reasoning_effort TEXT NOT NULL DEFAULT 'high',
    default_mode TEXT NOT NULL DEFAULT 'single' CHECK (default_mode IN ('single', 'orchestrator')),
    default_coding_mode TEXT NOT NULL DEFAULT 'ask'
        CHECK (default_coding_mode IN ('ask', 'plan', 'code')),
    default_workspace_path TEXT,
    steps_json TEXT NOT NULL,
    save_to_history INTEGER NOT NULL DEFAULT 1,
    notify_telegram INTEGER NOT NULL DEFAULT 1,
    notify_desktop INTEGER NOT NULL DEFAULT 1,
    on_complete_automation_id TEXT,
    next_run_at REAL,
    last_run_at REAL,
    last_status TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_automations_enabled_next_run
    ON automations (enabled, next_run_at);

CREATE TABLE IF NOT EXISTS automation_runs (
    id TEXT PRIMARY KEY,
    automation_id TEXT NOT NULL REFERENCES automations(id) ON DELETE CASCADE,
    trigger_type TEXT NOT NULL CHECK (trigger_type IN ('manual', 'schedule', 'catch_up', 'chain')),
    status TEXT NOT NULL CHECK (status IN (
        'queued', 'running', 'awaiting_approval', 'completed',
        'failed', 'cancelled', 'timed_out'
    )),
    session_id TEXT,
    promoted_to_chat INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT '',
    error TEXT,
    started_at REAL NOT NULL,
    finished_at REAL,
    expires_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_automation_runs_automation_started
    ON automation_runs (automation_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_automation_runs_status
    ON automation_runs (status);
CREATE INDEX IF NOT EXISTS idx_automation_runs_expires_at
    ON automation_runs (expires_at);

CREATE TABLE IF NOT EXISTS automation_step_runs (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES automation_runs(id) ON DELETE CASCADE,
    step_id TEXT NOT NULL,
    step_name TEXT NOT NULL,
    step_index INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'pending', 'queued', 'running', 'awaiting_approval',
        'completed', 'failed', 'skipped', 'cancelled'
    )),
    lane TEXT,
    model_used TEXT,
    attempt INTEGER NOT NULL DEFAULT 1,
    rendered_prompt TEXT NOT NULL DEFAULT '',
    output_text TEXT NOT NULL DEFAULT '',
    error TEXT,
    started_at REAL,
    finished_at REAL,
    expires_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_automation_step_runs_run_index
    ON automation_step_runs (run_id, step_index ASC);
CREATE INDEX IF NOT EXISTS idx_automation_step_runs_expires_at
    ON automation_step_runs (expires_at);
"""


SQLITE_HYGIENE_INTERVAL_SECONDS = 6 * 3600
DEFAULT_SQLITE_HYGIENE_TTL_DAYS = 30
_SAFE_SQL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class Database:
    """SQLite WAL database wrapper for assistant-agent daemon state and audit logs."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._ttl_tables: list[tuple[str, str]] = []
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        self._configure_connection()
        self._migrate()
        self.ensure_incremental_auto_vacuum()
        self.register_ttl_table("turn_diff_summaries", "expires_at")
        self.register_ttl_table("automation_step_runs", "expires_at")
        self.register_ttl_table("automation_runs", "expires_at")

    def _configure_connection(self) -> None:
        page_count = int(self._conn.execute("PRAGMA page_count;").fetchone()[0])
        auto_vac = int(self._conn.execute("PRAGMA auto_vacuum;").fetchone()[0])
        if page_count == 0 and auto_vac == 0:
            self._conn.execute("PRAGMA auto_vacuum=INCREMENTAL;")
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._conn.execute("PRAGMA busy_timeout=5000;")

    def ensure_incremental_auto_vacuum(self) -> bool:
        """Ensure PRAGMA auto_vacuum is INCREMENTAL (2); migrate legacy DBs once safely."""
        current = int(self._conn.execute("PRAGMA auto_vacuum;").fetchone()[0])
        if current == 2:
            return False
        if self._conn.in_transaction:
            self._conn.commit()
        with contextlib.suppress(sqlite3.OperationalError):
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        self._conn.execute("PRAGMA auto_vacuum=INCREMENTAL;")
        self._conn.execute("VACUUM;")
        updated = int(self._conn.execute("PRAGMA auto_vacuum;").fetchone()[0])
        return updated == 2

    def register_ttl_table(self, table_name: str, expires_column: str = "expires_at") -> None:
        """Register a table/column pair for automatic TTL pruning during SQLite hygiene."""
        if not _SAFE_SQL_IDENT_RE.fullmatch(table_name) or not _SAFE_SQL_IDENT_RE.fullmatch(
            expires_column
        ):
            raise ValueError(f"Invalid SQL identifier: {table_name}.{expires_column}")
        pair = (table_name, expires_column)
        if pair not in self._ttl_tables:
            self._ttl_tables.append(pair)

    def _incremental_vacuum_safe(self, pages: int = 200) -> None:
        if self._conn.in_transaction:
            return
        try:
            bounded = max(1, int(pages))
            self._conn.execute(f"PRAGMA incremental_vacuum({bounded});")
        except sqlite3.OperationalError:
            pass

    def run_sqlite_hygiene(
        self,
        *,
        ttl_days: int = DEFAULT_SQLITE_HYGIENE_TTL_DAYS,
        force: bool = False,
        vacuum_pages: int = 200,
    ) -> dict[str, int]:
        """Prune expired approvals/subagents/orphans/TTL rows and reclaim freelist pages."""
        now_dt = datetime.now(UTC)
        now_iso = now_dt.isoformat()
        if not force:
            row = self._conn.execute(
                "SELECT value_json FROM app_settings WHERE key = ?",
                ("sqlite_hygiene_last_run_at",),
            ).fetchone()
            if row is not None:
                try:
                    last_raw = json.loads(row["value_json"])
                    if isinstance(last_raw, str):
                        last_dt = datetime.fromisoformat(last_raw)
                        if last_dt.tzinfo is None:
                            last_dt = last_dt.replace(tzinfo=UTC)
                        if (now_dt - last_dt).total_seconds() < SQLITE_HYGIENE_INTERVAL_SECONDS:
                            freelist = int(
                                self._conn.execute("PRAGMA freelist_count;").fetchone()[0]
                            )
                            auto_vac = int(self._conn.execute("PRAGMA auto_vacuum;").fetchone()[0])
                            return {
                                "skipped": 1,
                                "approvals_pruned": 0,
                                "orphan_approvals_pruned": 0,
                                "subagent_batches_pruned": 0,
                                "ttl_rows_pruned": 0,
                                "automation_sessions_pruned": 0,
                                "freelist_before": freelist,
                                "freelist_after": freelist,
                                "auto_vacuum": auto_vac,
                            }
                except (ValueError, TypeError):
                    pass

        cutoff_iso = (now_dt - timedelta(days=max(1, int(ttl_days)))).isoformat()
        freelist_before = int(self._conn.execute("PRAGMA freelist_count;").fetchone()[0])

        with self._conn:
            ap_cur = self._conn.execute(
                """
                DELETE FROM approvals
                WHERE status != ?
                  AND COALESCE(resolved_at, created_at) < ?
                """,
                (ApprovalStatus.PENDING.value, cutoff_iso),
            )
            approvals_pruned = max(0, int(ap_cur.rowcount))

            orphan_cur = self._conn.execute(
                """
                DELETE FROM approvals
                WHERE (session_id IS NULL AND status != ?)
                   OR (session_id IS NOT NULL AND session_id NOT IN (SELECT id FROM sessions))
                """,
                (ApprovalStatus.PENDING.value,),
            )
            orphan_approvals_pruned = max(0, int(orphan_cur.rowcount))

            batch_cur = self._conn.execute(
                """
                DELETE FROM subagent_batches
                WHERE status IN ('completed', 'failed', 'cancelled')
                  AND updated_at < ?
                """,
                (cutoff_iso,),
            )
            subagent_batches_pruned = max(0, int(batch_cur.rowcount))

            ttl_rows_pruned = 0
            automation_sessions_pruned = 0
            existing_tables = {
                str(r["name"])
                for r in self._conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            now_epoch = now_dt.timestamp()
            expired_auto_sids: list[str] = []
            if "automation_runs" in existing_tables:
                expired_auto_sids = [
                    str(r["session_id"])
                    for r in self._conn.execute(
                        """
                        SELECT session_id
                        FROM automation_runs
                        WHERE expires_at <= ?
                          AND promoted_to_chat = 0
                          AND session_id IS NOT NULL
                        """,
                        (now_epoch,),
                    ).fetchall()
                ]
            for table_name, expires_col in self._ttl_tables:
                if table_name not in existing_tables:
                    continue
                t_cur = self._conn.execute(
                    f"DELETE FROM {table_name} "
                    f"WHERE {expires_col} IS NOT NULL AND ("
                    f"(typeof({expires_col}) IN ('real', 'integer') AND {expires_col} <= ?) "
                    f"OR (typeof({expires_col}) = 'text' AND {expires_col} < ?)"
                    f")",
                    (now_epoch, now_iso),
                )
                ttl_rows_pruned += max(0, int(t_cur.rowcount))

            if "automation_runs" in existing_tables:
                if expired_auto_sids:
                    placeholders = ",".join("?" for _ in expired_auto_sids)
                    self._conn.execute(
                        f"DELETE FROM approvals WHERE session_id IN ({placeholders})",
                        expired_auto_sids,
                    )
                    s_cur = self._conn.execute(
                        f"""
                        DELETE FROM sessions
                        WHERE is_automation_hidden = 1
                          AND (
                              id IN ({placeholders})
                              OR (
                                  automation_run_id IS NOT NULL
                                  AND automation_run_id NOT IN (SELECT id FROM automation_runs)
                              )
                          )
                        """,
                        expired_auto_sids,
                    )
                else:
                    s_cur = self._conn.execute(
                        """
                        DELETE FROM sessions
                        WHERE is_automation_hidden = 1
                          AND automation_run_id IS NOT NULL
                          AND automation_run_id NOT IN (SELECT id FROM automation_runs)
                        """
                    )
                automation_sessions_pruned = max(0, int(s_cur.rowcount))

            self._conn.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                ("sqlite_hygiene_last_run_at", json.dumps(now_iso), now_iso),
            )

        total_deleted = (
            approvals_pruned
            + orphan_approvals_pruned
            + subagent_batches_pruned
            + ttl_rows_pruned
            + automation_sessions_pruned
        )
        if total_deleted > 0 or freelist_before > 0:
            self._incremental_vacuum_safe(vacuum_pages)

        freelist_after = int(self._conn.execute("PRAGMA freelist_count;").fetchone()[0])
        auto_vac = int(self._conn.execute("PRAGMA auto_vacuum;").fetchone()[0])
        return {
            "skipped": 0,
            "approvals_pruned": approvals_pruned,
            "orphan_approvals_pruned": orphan_approvals_pruned,
            "subagent_batches_pruned": subagent_batches_pruned,
            "ttl_rows_pruned": ttl_rows_pruned,
            "automation_sessions_pruned": automation_sessions_pruned,
            "freelist_before": freelist_before,
            "freelist_after": freelist_after,
            "auto_vacuum": auto_vac,
        }

    def _migrate(self) -> None:
        self._conn.executescript(_SCHEMA_SQL)
        session_cols = {
            row["name"] for row in self._conn.execute("PRAGMA table_info(sessions);").fetchall()
        }
        if "mode" not in session_cols:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN mode TEXT NOT NULL DEFAULT 'solo';")
        if "coding_mode" not in session_cols:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN coding_mode TEXT;")
        if "client_source" not in session_cols:
            self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN client_source TEXT NOT NULL DEFAULT 'web';"
            )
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
        if "last_model_id" not in session_cols:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN last_model_id TEXT;")
        if "workspace_path" not in session_cols:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN workspace_path TEXT;")
        if "workspace_trusted" not in session_cols:
            self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN workspace_trusted INTEGER NOT NULL DEFAULT 1;"
            )
        if "permission_mode" not in session_cols:
            self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN permission_mode TEXT "
                "NOT NULL DEFAULT 'request_review';"
            )
        if "auto_apply_edits" not in session_cols:
            self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN auto_apply_edits INTEGER NOT NULL DEFAULT 0;"
            )
        if "reasoning_effort" not in session_cols:
            self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN reasoning_effort TEXT NOT NULL DEFAULT 'high';"
            )
        if "is_automation_hidden" not in session_cols:
            self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN is_automation_hidden INTEGER NOT NULL DEFAULT 0;"
            )
        if "automation_run_id" not in session_cols:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN automation_run_id TEXT;")
        cols = {
            row["name"] for row in self._conn.execute("PRAGMA table_info(messages);").fetchall()
        }
        if "reasoning_content" not in cols:
            self._conn.execute("ALTER TABLE messages ADD COLUMN reasoning_content TEXT;")
        if "tool_trace_json" not in cols:
            self._conn.execute("ALTER TABLE messages ADD COLUMN tool_trace_json TEXT;")
        if "attachments_json" not in cols:
            self._conn.execute("ALTER TABLE messages ADD COLUMN attachments_json TEXT;")
        if "stopped" not in cols:
            self._conn.execute(
                "ALTER TABLE messages ADD COLUMN stopped INTEGER NOT NULL DEFAULT 0;"
            )
        if "duration_ms" not in cols:
            self._conn.execute("ALTER TABLE messages ADD COLUMN duration_ms INTEGER;")
        audit_cols = {
            row["name"] for row in self._conn.execute("PRAGMA table_info(audit_log);").fetchall()
        }
        if "event_scope" not in audit_cols:
            self._conn.execute(
                "ALTER TABLE audit_log ADD COLUMN event_scope TEXT NOT NULL DEFAULT '';"
            )
        if "action_type" not in audit_cols:
            self._conn.execute(
                "ALTER TABLE audit_log ADD COLUMN action_type TEXT NOT NULL DEFAULT '';"
            )
        if "target_resource" not in audit_cols:
            self._conn.execute(
                "ALTER TABLE audit_log ADD COLUMN target_resource TEXT NOT NULL DEFAULT '';"
            )
        if "duration_ms" not in audit_cols:
            self._conn.execute("ALTER TABLE audit_log ADD COLUMN duration_ms INTEGER;")
        if "model_profile" not in audit_cols:
            self._conn.execute(
                "ALTER TABLE audit_log ADD COLUMN model_profile TEXT NOT NULL DEFAULT '';"
            )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_audit_log_scope_created "
            "ON audit_log (event_scope, created_at);"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_audit_log_action_created "
            "ON audit_log (action_type, created_at);"
        )
        approval_cols = {
            row["name"] for row in self._conn.execute("PRAGMA table_info(approvals);").fetchall()
        }
        if "payload_sha256" not in approval_cols:
            self._conn.execute(
                "ALTER TABLE approvals ADD COLUMN payload_sha256 TEXT NOT NULL DEFAULT '';"
            )
        if "payload_preview_json" not in approval_cols:
            self._conn.execute(
                "ALTER TABLE approvals ADD COLUMN payload_preview_json TEXT NOT NULL DEFAULT '{}';"
            )
        if "requires_send_pin" not in approval_cols:
            self._conn.execute(
                "ALTER TABLE approvals ADD COLUMN requires_send_pin INTEGER NOT NULL DEFAULT 0;"
            )
        if "consumed_at" not in approval_cols:
            self._conn.execute("ALTER TABLE approvals ADD COLUMN consumed_at TEXT;")
        if "batch_id" not in approval_cols:
            self._conn.execute("ALTER TABLE approvals ADD COLUMN batch_id TEXT;")
        if "subagent_id" not in approval_cols:
            self._conn.execute("ALTER TABLE approvals ADD COLUMN subagent_id TEXT;")
        if "subagent_role" not in approval_cols:
            self._conn.execute("ALTER TABLE approvals ADD COLUMN subagent_role TEXT;")
        if "subagent_model" not in approval_cols:
            self._conn.execute("ALTER TABLE approvals ADD COLUMN subagent_model TEXT;")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_approvals_batch_status ON approvals (batch_id, status);"
        )
        cloud_usage_cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(cloud_usage_log);").fetchall()
        }
        if "key_id" not in cloud_usage_cols:
            self._conn.execute("ALTER TABLE cloud_usage_log ADD COLUMN key_id TEXT;")
        if "key_label" not in cloud_usage_cols:
            self._conn.execute("ALTER TABLE cloud_usage_log ADD COLUMN key_label TEXT;")
        with self._conn:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO security_settings (
                    id, external_send_enabled, failed_pin_attempts, updated_at
                )
                VALUES (1, 0, 0, ?)
                """,
                (_utc_now_iso(),),
            )
        self._backfill_legacy_activity_rows()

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
        raw_mode = row["mode"] if "mode" in keys else "solo"
        mode = raw_mode if raw_mode in ALLOWED_SESSION_MODES else "solo"
        raw_coding_mode = row["coding_mode"] if "coding_mode" in keys else None
        coding_mode = (
            raw_coding_mode
            if isinstance(raw_coding_mode, str) and raw_coding_mode in ALLOWED_CODING_MODES
            else None
        )
        raw_client_source = row["client_source"] if "client_source" in keys else "web"
        if raw_client_source == "zed":
            client_source = "ide"
        elif isinstance(raw_client_source, str) and raw_client_source in ALLOWED_CLIENT_SOURCES:
            client_source = raw_client_source
        else:
            client_source = "web"
        return SessionRecord(
            id=row["id"],
            title=row["title"],
            model_profile=row["model_profile"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            mode=mode,
            coding_mode=coding_mode,
            client_source=client_source,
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
            last_model_id=(
                str(row["last_model_id"])
                if "last_model_id" in keys and row["last_model_id"] is not None
                else None
            ),
            workspace_path=(
                str(row["workspace_path"])
                if "workspace_path" in keys and row["workspace_path"] is not None
                else None
            ),
            workspace_trusted=(
                bool(row["workspace_trusted"]) if "workspace_trusted" in keys else True
            ),
            permission_mode=(
                str(row["permission_mode"])
                if "permission_mode" in keys and row["permission_mode"] in ALLOWED_PERMISSION_MODES
                else "request_review"
            ),
            auto_apply_edits=(
                bool(row["auto_apply_edits"]) if "auto_apply_edits" in keys else False
            ),
            reasoning_effort=(
                str(row["reasoning_effort"])
                if "reasoning_effort" in keys
                and row["reasoning_effort"] in ALLOWED_REASONING_EFFORTS
                else DEFAULT_SESSION_REASONING_EFFORT
            ),
            is_automation_hidden=(
                bool(row["is_automation_hidden"]) if "is_automation_hidden" in keys else False
            ),
            automation_run_id=(
                str(row["automation_run_id"])
                if "automation_run_id" in keys and row["automation_run_id"] is not None
                else None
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
        keys = row.keys()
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
            stopped=bool(row["stopped"]) if "stopped" in keys else False,
            duration_ms=(
                int(row["duration_ms"])
                if "duration_ms" in keys and row["duration_ms"] is not None
                else None
            ),
        )

    @staticmethod
    def _row_to_audit(row: sqlite3.Row) -> AuditRecord:
        keys = row.keys()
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
            event_scope=row["event_scope"] if "event_scope" in keys else "",
            action_type=row["action_type"] if "action_type" in keys else "",
            target_resource=row["target_resource"] if "target_resource" in keys else "",
            model_profile=row["model_profile"] if "model_profile" in keys else "",
        )

    _APPROVAL_COLUMNS: str = (
        "id, audit_id, session_id, tool_name, arguments_json, policy_tier, "
        "dry_run_preview, status, created_at, resolved_at, payload_sha256, "
        "payload_preview_json, requires_send_pin, consumed_at, "
        "batch_id, subagent_id, subagent_role, subagent_model"
    )

    @staticmethod
    def _row_to_approval(row: sqlite3.Row) -> ApprovalRecord:
        keys = row.keys()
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
            payload_sha256=str(row["payload_sha256"] or "") if "payload_sha256" in keys else "",
            payload_preview_json=(
                str(row["payload_preview_json"] or "{}") if "payload_preview_json" in keys else "{}"
            ),
            requires_send_pin=(
                bool(row["requires_send_pin"]) if "requires_send_pin" in keys else False
            ),
            consumed_at=row["consumed_at"] if "consumed_at" in keys else None,
            batch_id=row["batch_id"] if "batch_id" in keys else None,
            subagent_id=row["subagent_id"] if "subagent_id" in keys else None,
            subagent_role=row["subagent_role"] if "subagent_role" in keys else None,
            subagent_model=row["subagent_model"] if "subagent_model" in keys else None,
        )

    def create_session(
        self,
        title: str,
        model_profile: str = "primary",
        *,
        session_id: str | None = None,
        mode: str = "solo",
        coding_mode: str | None = None,
        client_source: str = "web",
        last_model_id: str | None = None,
        workspace_path: str | None = None,
        workspace_trusted: bool = True,
        permission_mode: str = "request_review",
        auto_apply_edits: bool = False,
        reasoning_effort: str = DEFAULT_SESSION_REASONING_EFFORT,
        is_automation_hidden: bool = False,
        automation_run_id: str | None = None,
    ) -> SessionRecord:
        """Create and persist a new conversation session."""
        if mode not in ALLOWED_SESSION_MODES:
            raise ValueError(f"Unsupported session mode: {mode!r}")
        if coding_mode is not None and coding_mode not in ALLOWED_CODING_MODES:
            raise ValueError(f"Unsupported coding mode: {coding_mode!r}")
        if permission_mode not in ALLOWED_PERMISSION_MODES:
            raise ValueError(f"Unsupported permission_mode: {permission_mode!r}")
        if reasoning_effort not in ALLOWED_REASONING_EFFORTS:
            raise ValueError(f"Unsupported reasoning_effort: {reasoning_effort!r}")
        if client_source not in ALLOWED_CLIENT_SOURCES:
            raise ValueError(f"Unsupported client_source: {client_source!r}")
        sid = session_id or str(uuid.uuid4())
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO sessions (
                    id, title, model_profile, mode, coding_mode, client_source,
                    last_model_id, workspace_path, workspace_trusted, permission_mode,
                    auto_apply_edits, reasoning_effort, is_automation_hidden,
                    automation_run_id, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sid,
                    title,
                    model_profile,
                    mode,
                    coding_mode,
                    client_source,
                    last_model_id,
                    workspace_path,
                    1 if workspace_trusted else 0,
                    permission_mode,
                    1 if auto_apply_edits else 0,
                    reasoning_effort,
                    1 if is_automation_hidden else 0,
                    automation_run_id,
                    now,
                    now,
                ),
            )
        return SessionRecord(
            id=sid,
            title=title,
            model_profile=model_profile,
            created_at=now,
            updated_at=now,
            mode=mode,
            coding_mode=coding_mode,
            client_source=client_source,
            last_model_id=last_model_id,
            workspace_path=workspace_path,
            workspace_trusted=bool(workspace_trusted),
            permission_mode=permission_mode,
            auto_apply_edits=bool(auto_apply_edits),
            reasoning_effort=reasoning_effort,
            is_automation_hidden=bool(is_automation_hidden),
            automation_run_id=automation_run_id,
        )

    def list_sessions(
        self,
        *,
        limit: int = 100,
        include_automation: bool = False,
    ) -> list[SessionRecord]:
        """List sessions ordered by most recently updated first."""
        where_clause = "" if include_automation else "WHERE is_automation_hidden = 0"
        rows = self._conn.execute(
            f"""
            SELECT id, title, model_profile, mode, coding_mode, client_source,
                   pinned_skills_json, last_prompt_tokens, last_completion_tokens,
                   last_context_window, last_model_id, workspace_path, workspace_trusted,
                   permission_mode, auto_apply_edits, reasoning_effort,
                   is_automation_hidden, automation_run_id, created_at, updated_at
            FROM sessions
            {where_clause}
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
            SELECT id, title, model_profile, mode, coding_mode, client_source,
                   pinned_skills_json, last_prompt_tokens, last_completion_tokens,
                   last_context_window, last_model_id, workspace_path, workspace_trusted,
                   permission_mode, auto_apply_edits, reasoning_effort,
                   is_automation_hidden, automation_run_id, created_at, updated_at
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
                SELECT id, title, model_profile, mode, coding_mode, client_source,
                       pinned_skills_json, last_prompt_tokens, last_completion_tokens,
                       last_context_window, last_model_id, workspace_path, workspace_trusted,
                       permission_mode, auto_apply_edits, reasoning_effort,
                       is_automation_hidden, automation_run_id, created_at, updated_at
                FROM sessions
                WHERE id = ?
                """,
                (session_id,),
            ).fetchone()
        return self._row_to_session(row) if row is not None else None

    def rename_session(self, session_id: str, title: str) -> SessionRecord | None:
        """Update a session's title and updated_at timestamp, or return None if missing."""
        return self.update_session(session_id, title=title)

    def update_session(
        self,
        session_id: str,
        *,
        title: str | None = None,
        mode: str | None = None,
        coding_mode: str | None = None,
        model_profile: str | None = None,
        last_model_id: str | None = None,
        workspace_path: Any = _UNSET,
        workspace_trusted: bool | None = None,
        permission_mode: str | None = None,
        auto_apply_edits: bool | None = None,
        reasoning_effort: str | None = None,
        is_automation_hidden: bool | None = None,
        automation_run_id: Any = _UNSET,
    ) -> SessionRecord | None:
        """Update a session's title, modes, workspace scope, trust, permissions, and/or model ID."""
        updates: list[str] = []
        params: list[Any] = []
        if title is not None:
            updates.append("title = ?")
            params.append(title)
        if mode is not None:
            if mode not in ALLOWED_SESSION_MODES:
                raise ValueError(f"Unsupported session mode: {mode!r}")
            updates.append("mode = ?")
            params.append(mode)
        if coding_mode is not None:
            if coding_mode not in ALLOWED_CODING_MODES:
                raise ValueError(f"Unsupported coding mode: {coding_mode!r}")
            updates.append("coding_mode = ?")
            params.append(coding_mode)
        if model_profile is not None:
            updates.append("model_profile = ?")
            params.append(model_profile)
        if last_model_id is not None:
            updates.append("last_model_id = ?")
            params.append(last_model_id)
        if workspace_path is not _UNSET:
            updates.append("workspace_path = ?")
            params.append(workspace_path)
        if workspace_trusted is not None:
            updates.append("workspace_trusted = ?")
            params.append(1 if workspace_trusted else 0)
        if permission_mode is not None:
            if permission_mode not in ALLOWED_PERMISSION_MODES:
                raise ValueError(f"Unsupported permission_mode: {permission_mode!r}")
            updates.append("permission_mode = ?")
            params.append(permission_mode)
        if auto_apply_edits is not None:
            updates.append("auto_apply_edits = ?")
            params.append(1 if auto_apply_edits else 0)
        if reasoning_effort is not None:
            if reasoning_effort not in ALLOWED_REASONING_EFFORTS:
                raise ValueError(f"Unsupported reasoning_effort: {reasoning_effort!r}")
            updates.append("reasoning_effort = ?")
            params.append(reasoning_effort)
        if is_automation_hidden is not None:
            updates.append("is_automation_hidden = ?")
            params.append(1 if is_automation_hidden else 0)
        if automation_run_id is not _UNSET:
            updates.append("automation_run_id = ?")
            params.append(automation_run_id)
        if not updates:
            return self.get_session(session_id)
        now = _utc_now_iso()
        updates.append("updated_at = ?")
        params.append(now)
        params.append(session_id)
        with self._conn:
            cursor = self._conn.execute(
                f"UPDATE sessions SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            if cursor.rowcount == 0:
                return None
            row = self._conn.execute(
                """
                SELECT id, title, model_profile, mode, coding_mode, client_source,
                       pinned_skills_json, last_prompt_tokens, last_completion_tokens,
                       last_context_window, last_model_id, workspace_path, workspace_trusted,
                       permission_mode, auto_apply_edits, reasoning_effort,
                       is_automation_hidden, automation_run_id, created_at, updated_at
                FROM sessions
                WHERE id = ?
                """,
                (session_id,),
            ).fetchone()
        return self._row_to_session(row) if row is not None else None

    def delete_session(self, session_id: str) -> bool:
        """Delete a session and its owned rows (incl. approvals) while keeping audit/memories."""
        with self._conn:
            existing = self._conn.execute(
                "SELECT 1 FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
            if existing is None:
                return False
            self._conn.execute(
                "DELETE FROM approvals WHERE session_id = ?",
                (session_id,),
            )
            self._conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        self._incremental_vacuum_safe(200)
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
        stopped: bool = False,
        duration_ms: int | None = None,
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
                    tool_calls_json, tool_trace_json, attachments_json, stopped,
                    duration_ms, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    1 if stopped else 0,
                    int(duration_ms) if duration_ms is not None else None,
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
            stopped=bool(stopped),
            duration_ms=int(duration_ms) if duration_ms is not None else None,
        )

    def get_messages(self, session_id: str) -> list[MessageRecord]:
        """Return all messages for a session in chronological order."""
        rows = self._conn.execute(
            """
            SELECT id, session_id, role, content, reasoning_content,
                   tool_calls_json, tool_trace_json, attachments_json, stopped,
                   duration_ms, created_at
            FROM messages
            WHERE session_id = ?
            ORDER BY created_at ASC, rowid ASC
            """,
            (session_id,),
        ).fetchall()
        return [self._row_to_message(row) for row in rows]

    def _get_message_with_rowid(
        self, session_id: str, message_id: str
    ) -> tuple[MessageRecord, int]:
        if self.get_session(session_id) is None:
            raise KeyError(f"Session not found: {session_id!r}")
        row = self._conn.execute(
            """
            SELECT rowid AS _rowid, id, session_id, role, content, reasoning_content,
                   tool_calls_json, tool_trace_json, attachments_json, stopped,
                   duration_ms, created_at
            FROM messages
            WHERE id = ? AND session_id = ?
            """,
            (message_id, session_id),
        ).fetchone()
        if row is None:
            raise KeyError(f"Message {message_id!r} not found in session {session_id!r}")
        return self._row_to_message(row), int(row["_rowid"])

    def get_edit_impact(self, session_id: str, message_id: str) -> dict[str, int]:
        """Return counts of messages and pending approvals that editing message_id will delete."""
        target_msg, target_rowid = self._get_message_with_rowid(session_id, message_id)
        if target_msg.role != "user":
            raise ValueError(
                f"Message {message_id!r} has role {target_msg.role!r}; expected 'user'"
            )
        msg_row = self._conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM messages
            WHERE session_id = ?
              AND (created_at > ? OR (created_at = ? AND rowid >= ?))
            """,
            (session_id, target_msg.created_at, target_msg.created_at, target_rowid),
        ).fetchone()
        deleted_messages = int(msg_row["cnt"]) if msg_row is not None else 0
        ap_row = self._conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM approvals
            WHERE session_id = ? AND status = ? AND created_at >= ?
            """,
            (session_id, ApprovalStatus.PENDING.value, target_msg.created_at),
        ).fetchone()
        pending_approvals = int(ap_row["cnt"]) if ap_row is not None else 0
        return {
            "deleted_messages_count": deleted_messages,
            "later_messages_count": max(0, deleted_messages - 1),
            "pending_approvals_count": pending_approvals,
        }

    def truncate_session_from_message(
        self,
        session_id: str,
        message_id: str,
        *,
        include_target: bool = True,
    ) -> dict[str, int]:
        """Atomically delete messages from message_id onward and matching pending approvals."""
        target_msg, target_rowid = self._get_message_with_rowid(session_id, message_id)
        op = ">=" if include_target else ">"
        now = _utc_now_iso()
        with self._conn:
            del_rows = self._conn.execute(
                f"""
                SELECT id
                FROM messages
                WHERE session_id = ?
                  AND (created_at > ? OR (created_at = ? AND rowid {op} ?))
                """,
                (session_id, target_msg.created_at, target_msg.created_at, target_rowid),
            ).fetchall()
            del_ids = [str(r["id"]) for r in del_rows]
            if del_ids:
                placeholders = ",".join("?" for _ in del_ids)
                self._conn.execute(
                    f"""
                    DELETE FROM session_compactions
                    WHERE session_id = ?
                      AND (compacted_through_message_id IN ({placeholders}) OR created_at >= ?)
                    """,
                    [session_id, *del_ids, target_msg.created_at],
                )
            else:
                self._conn.execute(
                    "DELETE FROM session_compactions WHERE session_id = ? AND created_at >= ?",
                    (session_id, target_msg.created_at),
                )
            ap_cur = self._conn.execute(
                """
                DELETE FROM approvals
                WHERE session_id = ? AND status = ? AND created_at >= ?
                """,
                (session_id, ApprovalStatus.PENDING.value, target_msg.created_at),
            )
            self._conn.execute(
                """
                DELETE FROM subagent_batches
                WHERE session_id = ? AND created_at >= ?
                """,
                (session_id, target_msg.created_at),
            )
            msg_cur = self._conn.execute(
                f"""
                DELETE FROM messages
                WHERE session_id = ?
                  AND (created_at > ? OR (created_at = ? AND rowid {op} ?))
                """,
                (session_id, target_msg.created_at, target_msg.created_at, target_rowid),
            )
            self._conn.execute(
                """
                UPDATE sessions
                SET last_prompt_tokens = 0, last_completion_tokens = 0, updated_at = ?
                WHERE id = ?
                """,
                (now, session_id),
            )
        return {
            "deleted_messages_count": int(msg_cur.rowcount),
            "deleted_approvals_count": int(ap_cur.rowcount),
        }

    def get_preceding_user_message(
        self, session_id: str, assistant_message_id: str
    ) -> MessageRecord:
        """Find the nearest preceding user message before an assistant message."""
        if self.get_session(session_id) is None:
            raise KeyError(f"Session not found: {session_id!r}")
        messages = self.get_messages(session_id)
        target_idx = -1
        for idx, msg in enumerate(messages):
            if msg.id == assistant_message_id:
                target_idx = idx
                break
        if target_idx == -1:
            raise KeyError(f"Message {assistant_message_id!r} not found in session {session_id!r}")
        target_msg = messages[target_idx]
        if target_msg.role != "assistant":
            raise ValueError(
                f"Message {assistant_message_id!r} has role {target_msg.role!r}; "
                "expected 'assistant'"
            )
        for idx in range(target_idx - 1, -1, -1):
            if messages[idx].role == "user":
                return messages[idx]
        raise ValueError(
            f"No preceding user message found before assistant message {assistant_message_id!r}"
        )

    def branch_session_from_message(self, session_id: str, message_id: str) -> SessionRecord:
        """Clone messages up through an assistant message into a new branched session."""
        session = self.get_session(session_id)
        if session is None:
            raise KeyError(f"Session not found: {session_id!r}")
        target_msg, target_rowid = self._get_message_with_rowid(session_id, message_id)
        if target_msg.role != "assistant":
            raise ValueError(
                f"Message {message_id!r} has role {target_msg.role!r}; expected 'assistant'"
            )

        base_title = session.title.strip()
        while base_title.startswith("Branch: "):
            base_title = base_title[len("Branch: ") :].strip()
        branch_title = f"Branch: {base_title}"[:200] if base_title else "Branch"

        new_sid = str(uuid.uuid4())
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO sessions (
                    id, title, model_profile, mode, pinned_skills_json,
                    last_prompt_tokens, last_completion_tokens, last_context_window,
                    last_model_id, workspace_path, permission_mode, auto_apply_edits,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_sid,
                    branch_title,
                    session.model_profile,
                    session.mode,
                    session.pinned_skills_json,
                    session.last_context_window,
                    session.last_model_id,
                    session.workspace_path,
                    session.permission_mode,
                    1 if session.auto_apply_edits else 0,
                    now,
                    now,
                ),
            )
            rows = self._conn.execute(
                """
                SELECT role, content, reasoning_content, tool_calls_json,
                       tool_trace_json, attachments_json, stopped, created_at
                FROM messages
                WHERE session_id = ?
                  AND (created_at < ? OR (created_at = ? AND rowid <= ?))
                ORDER BY created_at ASC, rowid ASC
                """,
                (session_id, target_msg.created_at, target_msg.created_at, target_rowid),
            ).fetchall()
            for r in rows:
                self._conn.execute(
                    """
                    INSERT INTO messages (
                        id, session_id, role, content, reasoning_content,
                        tool_calls_json, tool_trace_json, attachments_json, stopped, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid.uuid4()),
                        new_sid,
                        r["role"],
                        r["content"],
                        r["reasoning_content"],
                        r["tool_calls_json"],
                        r["tool_trace_json"],
                        r["attachments_json"],
                        int(r["stopped"] or 0),
                        r["created_at"],
                    ),
                )
        return SessionRecord(
            id=new_sid,
            title=branch_title,
            model_profile=session.model_profile,
            created_at=now,
            updated_at=now,
            mode=session.mode,
            pinned_skills_json=session.pinned_skills_json,
            last_prompt_tokens=0,
            last_completion_tokens=0,
            last_context_window=session.last_context_window,
            last_model_id=session.last_model_id,
        )

    def _backfill_legacy_activity_rows(self) -> None:
        from assistant_agent.agent.activity import classify_activity, extract_target_resource

        rows = self._conn.execute(
            """
            SELECT id, session_id, tool_name, arguments_json, policy_tier,
                   event_scope, action_type, target_resource, result_summary
            FROM audit_log
            WHERE event_scope = '' OR action_type = ''
            """
        ).fetchall()
        if not rows:
            return
        with self._conn:
            for row in rows:
                inferred_scope, inferred_action = classify_activity(
                    "tool_call",
                    row["tool_name"],
                    row["policy_tier"],
                    session_id=row["session_id"],
                )
                new_scope = row["event_scope"] or inferred_scope
                new_action = row["action_type"] or inferred_action
                new_target = row["target_resource"] or extract_target_resource(
                    row["tool_name"],
                    row["arguments_json"],
                    row["result_summary"],
                )
                self._conn.execute(
                    """
                    UPDATE audit_log
                    SET event_scope = ?, action_type = ?, target_resource = ?
                    WHERE id = ?
                    """,
                    (new_scope, new_action, new_target, row["id"]),
                )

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
        event_scope: str | None = None,
        action_type: str | None = None,
        target_resource: str | None = None,
        model_profile: str | None = None,
        event_type: str = "tool_call",
    ) -> AuditRecord:
        """Insert a tool policy evaluation and execution record into audit_log."""
        from assistant_agent.agent.activity import (
            classify_activity,
            extract_target_resource,
            sanitize_target_resource,
        )

        aid = audit_id or str(uuid.uuid4())
        args_json = _serialize_json_arg(arguments)
        inferred_scope, inferred_action = classify_activity(
            event_type,
            tool_name,
            policy_tier,
            session_id=session_id,
        )
        resolved_scope = event_scope if event_scope is not None else inferred_scope
        resolved_action = action_type if action_type is not None else inferred_action
        if target_resource is not None:
            resolved_target = sanitize_target_resource(target_resource)
        else:
            resolved_target = extract_target_resource(
                tool_name,
                arguments if isinstance(arguments, Mapping) else args_json,
                result_summary,
            )
        resolved_model = (model_profile or "").strip()
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO audit_log (
                    id, session_id, tool_name, arguments_json, policy_tier, decision,
                    dry_run_preview, approval_status, approved_by, result_summary,
                    error_text, duration_ms, event_scope, action_type, target_resource,
                    model_profile, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    resolved_scope,
                    resolved_action,
                    resolved_target,
                    resolved_model,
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
            event_scope=resolved_scope,
            action_type=resolved_action,
            target_resource=resolved_target,
            model_profile=resolved_model,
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
                       error_text, duration_ms, event_scope, action_type, target_resource,
                       model_profile, created_at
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
                       error_text, duration_ms, event_scope, action_type, target_resource,
                       model_profile, created_at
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
                       error_text, duration_ms, event_scope, action_type, target_resource,
                       model_profile, created_at
                FROM audit_log
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [self._row_to_audit(row) for row in rows]

    _ACTIVITY_SCOPES: frozenset[str] = frozenset({"all", "agent_chat", "system_ops"})
    _ACTIVITY_ACTIONS: tuple[str, ...] = (
        "read",
        "local_write",
        "external_send",
        "privileged",
        "system",
    )
    _ACTIVITY_STATUS_CASE_SQL: str = (
        "CASE "
        "WHEN COALESCE(a.approval_status, '') = 'denied' OR a.decision = 'deny' THEN 'denied' "
        "WHEN COALESCE(a.approval_status, '') = 'pending' THEN 'pending' "
        "WHEN COALESCE(a.approval_status, '') = 'expired' THEN 'expired' "
        "WHEN COALESCE(a.error_text, '') != '' THEN 'error' "
        "ELSE 'completed' "
        "END"
    )
    _ACTIVITY_SORT_COLUMNS: dict[str, str] = {
        "created_at": "a.created_at",
        "action_type": "a.action_type",
        "tool_name": "a.tool_name",
        "session_title": "LOWER(COALESCE(s.title, ''))",
        "status": _ACTIVITY_STATUS_CASE_SQL,
        "duration_ms": "COALESCE(a.duration_ms, -1)",
    }
    _ACTIVITY_SORT_DIRS: dict[str, str] = {"asc": "ASC", "desc": "DESC"}

    @staticmethod
    def _escape_like(value: str) -> str:
        return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    def query_activity(
        self,
        *,
        scope: str = "agent_chat",
        action_type: str | None = None,
        session_id: str | None = None,
        tool_name: str | None = None,
        status: str | None = None,
        q: str | None = None,
        from_date: str | None = None,
        to_date: str | None = None,
        sort_by: str = "created_at",
        sort_dir: str = "desc",
        limit: int = 100,
        offset: int = 0,
    ) -> ActivityQueryResult:
        """Query the unified activity ledger with strict sort allowlists and faceted counts."""
        if scope not in self._ACTIVITY_SCOPES:
            raise ValueError(f"Unsupported activity scope: {scope!r}")
        sort_col = self._ACTIVITY_SORT_COLUMNS.get(sort_by)
        if sort_col is None:
            raise ValueError(f"Unsupported sort_by column: {sort_by!r}")
        sort_sql = self._ACTIVITY_SORT_DIRS.get(sort_dir.lower())
        if sort_sql is None:
            raise ValueError(f"Unsupported sort_dir: {sort_dir!r}")

        self._backfill_legacy_activity_rows()

        base_clauses: list[str] = []
        base_params: list[Any] = []
        if session_id:
            base_clauses.append("a.session_id = ?")
            base_params.append(session_id)
        if tool_name:
            base_clauses.append("a.tool_name = ?")
            base_params.append(tool_name)
        if status:
            norm_status = status.strip().lower()
            if norm_status in {"auto_allowed", "approved"}:
                base_clauses.append("a.approval_status = ?")
                base_params.append(norm_status)
            elif norm_status == "awaiting_approval":
                base_clauses.append(f"({self._ACTIVITY_STATUS_CASE_SQL}) = 'pending'")
            else:
                base_clauses.append(f"({self._ACTIVITY_STATUS_CASE_SQL}) = ?")
                base_params.append(norm_status)
        if q and q.strip():
            pattern = f"%{self._escape_like(q.strip().lower())}%"
            base_clauses.append(
                "("
                "LOWER(a.tool_name) LIKE ? ESCAPE '\\' OR "
                "LOWER(a.target_resource) LIKE ? ESCAPE '\\' OR "
                "LOWER(a.arguments_json) LIKE ? ESCAPE '\\' OR "
                "LOWER(COALESCE(a.result_summary, '')) LIKE ? ESCAPE '\\' OR "
                "LOWER(COALESCE(a.error_text, '')) LIKE ? ESCAPE '\\' OR "
                "LOWER(COALESCE(s.title, '')) LIKE ? ESCAPE '\\' OR "
                "LOWER(a.model_profile) LIKE ? ESCAPE '\\' OR "
                "LOWER(COALESCE(a.approved_by, '')) LIKE ? ESCAPE '\\'"
                ")"
            )
            base_params.extend([pattern] * 8)
        if from_date:
            base_clauses.append("a.created_at >= ?")
            base_params.append(from_date)
        if to_date:
            base_clauses.append("a.created_at <= ?")
            base_params.append(to_date)

        scope_clauses = list(base_clauses)
        scope_params = list(base_params)
        if scope != "all":
            scope_clauses.append("a.event_scope = ?")
            scope_params.append(scope)

        full_clauses = list(scope_clauses)
        full_params = list(scope_params)
        if action_type:
            full_clauses.append("a.action_type = ?")
            full_params.append(action_type)

        base_where = f"WHERE {' AND '.join(base_clauses)}" if base_clauses else ""
        scope_where = f"WHERE {' AND '.join(scope_clauses)}" if scope_clauses else ""
        full_where = f"WHERE {' AND '.join(full_clauses)}" if full_clauses else ""

        total_row = self._conn.execute(
            f"""
            SELECT COUNT(*) AS cnt
            FROM audit_log a
            LEFT JOIN sessions s ON s.id = a.session_id
            {full_where}
            """,
            full_params,
        ).fetchone()
        total = int(total_row["cnt"]) if total_row is not None else 0

        rows = self._conn.execute(
            f"""
            SELECT a.id, a.session_id, s.title AS session_title,
                   a.event_scope, a.action_type, a.tool_name, a.target_resource,
                   a.arguments_json, a.policy_tier, a.decision,
                   ({self._ACTIVITY_STATUS_CASE_SQL}) AS computed_status,
                   a.dry_run_preview, a.approval_status, a.approved_by,
                   a.result_summary, a.error_text, a.duration_ms,
                   a.model_profile, a.created_at
            FROM audit_log a
            LEFT JOIN sessions s ON s.id = a.session_id
            {full_where}
            ORDER BY {sort_col} {sort_sql}, a.created_at DESC, a.rowid DESC
            LIMIT ? OFFSET ?
            """,
            [*full_params, limit, offset],
        ).fetchall()

        items = [
            ActivityRecord(
                id=row["id"],
                session_id=row["session_id"],
                session_title=row["session_title"],
                event_scope=row["event_scope"],
                action_type=row["action_type"],
                tool_name=row["tool_name"],
                target_resource=row["target_resource"],
                arguments_json=row["arguments_json"],
                policy_tier=row["policy_tier"],
                decision=row["decision"],
                status=row["computed_status"],
                dry_run_preview=row["dry_run_preview"],
                approval_status=row["approval_status"],
                approved_by=row["approved_by"],
                result_summary=row["result_summary"],
                error_text=row["error_text"],
                duration_ms=row["duration_ms"],
                model_profile=row["model_profile"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

        counts_by_action: dict[str, int] = {k: 0 for k in self._ACTIVITY_ACTIONS}
        action_rows = self._conn.execute(
            f"""
            SELECT a.action_type, COUNT(*) AS cnt
            FROM audit_log a
            LEFT JOIN sessions s ON s.id = a.session_id
            {scope_where}
            GROUP BY a.action_type
            """,
            scope_params,
        ).fetchall()
        for r in action_rows:
            atype = r["action_type"]
            if atype:
                counts_by_action[atype] = int(r["cnt"])

        counts_by_scope: dict[str, int] = {"agent_chat": 0, "system_ops": 0}
        scope_rows = self._conn.execute(
            f"""
            SELECT a.event_scope, COUNT(*) AS cnt
            FROM audit_log a
            LEFT JOIN sessions s ON s.id = a.session_id
            {base_where}
            GROUP BY a.event_scope
            """,
            base_params,
        ).fetchall()
        for r in scope_rows:
            escope = r["event_scope"]
            if escope:
                counts_by_scope[escope] = int(r["cnt"])

        sess_clauses = ["a.session_id IS NOT NULL"]
        sess_params: list[Any] = []
        if scope != "all":
            sess_clauses.append("a.event_scope = ?")
            sess_params.append(scope)
        sess_rows = self._conn.execute(
            f"""
            SELECT a.session_id, COALESCE(s.title, '(Deleted session)') AS title,
                   MAX(a.created_at) AS last_at
            FROM audit_log a
            LEFT JOIN sessions s ON s.id = a.session_id
            WHERE {" AND ".join(sess_clauses)}
            GROUP BY a.session_id
            ORDER BY last_at DESC
            """,
            sess_params,
        ).fetchall()
        sessions = [ActivitySessionRef(id=r["session_id"], title=r["title"]) for r in sess_rows]

        return ActivityQueryResult(
            items=items,
            total=total,
            counts_by_action=counts_by_action,
            counts_by_scope=counts_by_scope,
            sessions=sessions,
        )

    def delete_activity_entry(self, entry_id: str | int) -> bool:
        """Delete a single activity ledger entry by ID; return True if a row was deleted."""
        target_id = str(entry_id)
        with self._conn:
            cur = self._conn.execute("DELETE FROM audit_log WHERE id = ?", (target_id,))
        return cur.rowcount > 0

    def delete_activity_range(
        self,
        *,
        from_date: str | None = None,
        to_date: str | None = None,
        scope: str | None = None,
    ) -> int:
        """Delete activity ledger entries within an explicit ISO date range (fail-closed)."""
        if from_date is None and to_date is None:
            raise ValueError("At least one of from_date or to_date is required for range deletion")
        if scope is not None and scope not in self._ACTIVITY_SCOPES:
            raise ValueError(f"Unsupported activity scope: {scope!r}")

        if scope is not None and scope != "all":
            self._backfill_legacy_activity_rows()

        clauses: list[str] = []
        params: list[Any] = []
        if from_date is not None:
            clauses.append("created_at >= ?")
            params.append(from_date)
        if to_date is not None:
            clauses.append("created_at <= ?")
            params.append(to_date)
        if scope is not None and scope != "all":
            clauses.append("event_scope = ?")
            params.append(scope)

        with self._conn:
            cur = self._conn.execute(
                f"DELETE FROM audit_log WHERE {' AND '.join(clauses)}",
                params,
            )
        return int(cur.rowcount)

    def delete_activity_older_than(
        self,
        *,
        older_than_days: int,
        scope: str | None = None,
    ) -> tuple[int, str]:
        """Delete activity entries older than N days and return (deleted_count, cutoff_iso)."""
        if isinstance(older_than_days, bool) or older_than_days < 1:
            raise ValueError("older_than_days must be an integer >= 1")
        if scope is not None and scope not in self._ACTIVITY_SCOPES:
            raise ValueError(f"Unsupported activity scope: {scope!r}")

        if scope is not None and scope != "all":
            self._backfill_legacy_activity_rows()

        cutoff_iso = (datetime.now(UTC) - timedelta(days=older_than_days)).isoformat()
        clauses = ["created_at < ?"]
        params: list[Any] = [cutoff_iso]
        if scope is not None and scope != "all":
            clauses.append("event_scope = ?")
            params.append(scope)

        with self._conn:
            cur = self._conn.execute(
                f"DELETE FROM audit_log WHERE {' AND '.join(clauses)}",
                params,
            )
        return int(cur.rowcount), cutoff_iso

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
        payload_sha256: str = "",
        payload_preview: Mapping[str, Any] | str | None = None,
        requires_send_pin: bool = False,
        batch_id: str | None = None,
        subagent_id: str | None = None,
        subagent_role: str | None = None,
        subagent_model: str | None = None,
    ) -> ApprovalRecord:
        """Create a pending approval record and mark the linked audit entry pending."""
        apid = approval_id or str(uuid.uuid4())
        args_json = _serialize_json_arg(arguments)
        preview_json = _serialize_json_arg(payload_preview) if payload_preview is not None else "{}"
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO approvals (
                    id, audit_id, session_id, tool_name, arguments_json,
                    policy_tier, dry_run_preview, status, created_at, resolved_at,
                    payload_sha256, payload_preview_json, requires_send_pin, consumed_at,
                    batch_id, subagent_id, subagent_role, subagent_model
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, NULL, ?, ?, ?, ?)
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
                    payload_sha256,
                    preview_json,
                    1 if requires_send_pin else 0,
                    batch_id,
                    subagent_id,
                    subagent_role,
                    subagent_model,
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
            payload_sha256=payload_sha256,
            payload_preview_json=preview_json,
            requires_send_pin=bool(requires_send_pin),
            consumed_at=None,
            batch_id=batch_id,
            subagent_id=subagent_id,
            subagent_role=subagent_role,
            subagent_model=subagent_model,
        )

    def get_approval(self, approval_id: str) -> ApprovalRecord | None:
        """Fetch a single approval record by ID, or return None if missing."""
        row = self._conn.execute(
            f"SELECT {self._APPROVAL_COLUMNS} FROM approvals WHERE id = ?",
            (approval_id,),
        ).fetchone()
        return self._row_to_approval(row) if row is not None else None

    def mark_approval_consumed(self, approval_id: str) -> bool:
        """Atomically mark an approval consumed once (returns True only on first claim)."""
        now = _utc_now_iso()
        with self._conn:
            cur = self._conn.execute(
                "UPDATE approvals SET consumed_at = ? WHERE id = ? AND consumed_at IS NULL",
                (now, approval_id),
            )
        return cur.rowcount == 1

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
                """
                UPDATE approvals
                SET status = ?, resolved_at = ?, consumed_at = COALESCE(consumed_at, ?)
                WHERE id = ?
                """,
                (target_status.value, now, now, approval_id),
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
                f"SELECT {self._APPROVAL_COLUMNS} FROM approvals WHERE id = ?",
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
                f"""
                SELECT {self._APPROVAL_COLUMNS}
                FROM approvals
                WHERE status = ? AND session_id = ?
                ORDER BY created_at ASC, rowid ASC
                """,
                (ApprovalStatus.PENDING.value, session_id),
            ).fetchall()
        else:
            rows = self._conn.execute(
                f"""
                SELECT {self._APPROVAL_COLUMNS}
                FROM approvals
                WHERE status = ?
                ORDER BY created_at ASC, rowid ASC
                """,
                (ApprovalStatus.PENDING.value,),
            ).fetchall()
        return [self._row_to_approval(row) for row in rows]

    def list_approvals(
        self,
        *,
        status: ApprovalStatus | str | None = None,
        session_id: str | None = None,
        limit: int = 200,
    ) -> list[ApprovalRecord]:
        """List approvals with optional status and session_id filters, newest first."""
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(ApprovalStatus(status).value)
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"""
            SELECT {self._APPROVAL_COLUMNS}
            FROM approvals
            {where_sql}
            ORDER BY created_at DESC, rowid DESC
            LIMIT ?
            """,
            [*params, limit],
        ).fetchall()
        return [self._row_to_approval(row) for row in rows]

    def list_pending_approvals_for_batch(self, batch_id: str) -> list[ApprovalRecord]:
        """List all pending approvals belonging to a specific subagent batch."""
        rows = self._conn.execute(
            f"""
            SELECT {self._APPROVAL_COLUMNS}
            FROM approvals
            WHERE status = ? AND batch_id = ?
            ORDER BY created_at ASC, rowid ASC
            """,
            (ApprovalStatus.PENDING.value, batch_id),
        ).fetchall()
        return [self._row_to_approval(row) for row in rows]

    @staticmethod
    def _row_to_subagent_batch(row: sqlite3.Row) -> SubagentBatchRecord:
        return SubagentBatchRecord(
            id=row["id"],
            session_id=row["session_id"],
            parent_turn_user_message_id=row["parent_turn_user_message_id"],
            coordinator_tool_call_id=row["coordinator_tool_call_id"],
            coordinator_model_profile=row["coordinator_model_profile"],
            status=row["status"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_subagent_run(row: sqlite3.Row) -> SubagentRunRecord:
        return SubagentRunRecord(
            id=row["id"],
            batch_id=row["batch_id"],
            session_id=row["session_id"],
            slot_index=int(row["slot_index"]),
            role=row["role"],
            goal=row["goal"],
            connectors_json=row["connectors_json"] or "[]",
            model_profile=row["model_profile"] or "",
            provider_id=row["provider_id"],
            key_id=row["key_id"],
            key_label=row["key_label"],
            status=row["status"],
            pending_approval_id=row["pending_approval_id"],
            messages_json=row["messages_json"] or "[]",
            tool_trace_json=row["tool_trace_json"] or "[]",
            summary=row["summary"],
            error=row["error"],
            duration_ms=int(row["duration_ms"]) if row["duration_ms"] is not None else None,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def create_subagent_batch(
        self,
        *,
        session_id: str,
        coordinator_tool_call_id: str,
        coordinator_model_profile: str,
        parent_turn_user_message_id: str | None = None,
        status: str = "running",
        batch_id: str | None = None,
    ) -> SubagentBatchRecord:
        """Create and persist a subagent delegation batch."""
        bid = batch_id or str(uuid.uuid4())
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO subagent_batches (
                    id, session_id, parent_turn_user_message_id, coordinator_tool_call_id,
                    coordinator_model_profile, status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    bid,
                    session_id,
                    parent_turn_user_message_id,
                    coordinator_tool_call_id,
                    coordinator_model_profile,
                    status,
                    now,
                    now,
                ),
            )
        return SubagentBatchRecord(
            id=bid,
            session_id=session_id,
            parent_turn_user_message_id=parent_turn_user_message_id,
            coordinator_tool_call_id=coordinator_tool_call_id,
            coordinator_model_profile=coordinator_model_profile,
            status=status,
            created_at=now,
            updated_at=now,
        )

    def get_subagent_batch(self, batch_id: str) -> SubagentBatchRecord | None:
        """Fetch a subagent batch by ID."""
        row = self._conn.execute(
            "SELECT * FROM subagent_batches WHERE id = ?",
            (batch_id,),
        ).fetchone()
        return self._row_to_subagent_batch(row) if row is not None else None

    def update_subagent_batch_status(self, batch_id: str, status: str) -> SubagentBatchRecord:
        """Update status and updated_at on a subagent batch."""
        now = _utc_now_iso()
        with self._conn:
            cur = self._conn.execute(
                "UPDATE subagent_batches SET status = ?, updated_at = ? WHERE id = ?",
                (status, now, batch_id),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Subagent batch not found: {batch_id!r}")
        rec = self.get_subagent_batch(batch_id)
        assert rec is not None
        return rec

    def list_subagent_batches(self, session_id: str) -> list[SubagentBatchRecord]:
        """List all subagent batches for a session in chronological order."""
        rows = self._conn.execute(
            """
            SELECT * FROM subagent_batches
            WHERE session_id = ?
            ORDER BY created_at ASC, rowid ASC
            """,
            (session_id,),
        ).fetchall()
        return [self._row_to_subagent_batch(row) for row in rows]

    def create_subagent_run(
        self,
        *,
        batch_id: str,
        session_id: str,
        slot_index: int,
        role: str,
        goal: str,
        connectors: list[str] | tuple[str, ...] = (),
        model_profile: str = "",
        provider_id: str | None = None,
        key_id: str | None = None,
        key_label: str | None = None,
        status: str = "queued",
        subagent_id: str | None = None,
    ) -> SubagentRunRecord:
        """Create and persist a single subagent run row."""
        sid = subagent_id or str(uuid.uuid4())
        now = _utc_now_iso()
        connectors_json = json.dumps(list(connectors), separators=(",", ":"))
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO subagent_runs (
                    id, batch_id, session_id, slot_index, role, goal, connectors_json,
                    model_profile, provider_id, key_id, key_label, status,
                    pending_approval_id, messages_json, tool_trace_json, summary, error,
                    duration_ms, created_at, updated_at
                )
                VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    NULL, '[]', '[]', NULL, NULL, NULL, ?, ?
                )
                """,
                (
                    sid,
                    batch_id,
                    session_id,
                    int(slot_index),
                    role,
                    goal,
                    connectors_json,
                    model_profile,
                    provider_id,
                    key_id,
                    key_label,
                    status,
                    now,
                    now,
                ),
            )
        return SubagentRunRecord(
            id=sid,
            batch_id=batch_id,
            session_id=session_id,
            slot_index=int(slot_index),
            role=role,
            goal=goal,
            connectors_json=connectors_json,
            model_profile=model_profile,
            provider_id=provider_id,
            key_id=key_id,
            key_label=key_label,
            status=status,
            pending_approval_id=None,
            messages_json="[]",
            tool_trace_json="[]",
            summary=None,
            error=None,
            duration_ms=None,
            created_at=now,
            updated_at=now,
        )

    def get_subagent_run(self, subagent_id: str) -> SubagentRunRecord | None:
        """Fetch a single subagent run by ID."""
        row = self._conn.execute(
            "SELECT * FROM subagent_runs WHERE id = ?",
            (subagent_id,),
        ).fetchone()
        return self._row_to_subagent_run(row) if row is not None else None

    def update_subagent_run(
        self,
        subagent_id: str,
        *,
        status: str | None = None,
        model_profile: str | None = None,
        provider_id: str | None = None,
        key_id: str | None = None,
        key_label: str | None = None,
        pending_approval_id: str | None = None,
        clear_pending_approval_id: bool = False,
        messages: list[dict[str, Any]] | None = None,
        tool_trace: list[dict[str, Any]] | None = None,
        summary: str | None = None,
        error: str | None = None,
        duration_ms: int | None = None,
    ) -> SubagentRunRecord:
        """Update execution state, messages, and trace fields for a subagent run."""
        updates: list[str] = []
        params: list[Any] = []
        if status is not None:
            updates.append("status = ?")
            params.append(status)
        if model_profile is not None:
            updates.append("model_profile = ?")
            params.append(model_profile)
        if provider_id is not None:
            updates.append("provider_id = ?")
            params.append(provider_id)
        if key_id is not None:
            updates.append("key_id = ?")
            params.append(key_id)
        if key_label is not None:
            updates.append("key_label = ?")
            params.append(key_label)
        if clear_pending_approval_id:
            updates.append("pending_approval_id = NULL")
        elif pending_approval_id is not None:
            updates.append("pending_approval_id = ?")
            params.append(pending_approval_id)
        if messages is not None:
            updates.append("messages_json = ?")
            params.append(json.dumps(messages, separators=(",", ":")))
        if tool_trace is not None:
            updates.append("tool_trace_json = ?")
            params.append(json.dumps(tool_trace, separators=(",", ":")))
        if summary is not None:
            updates.append("summary = ?")
            params.append(summary)
        if error is not None:
            updates.append("error = ?")
            params.append(error)
        if duration_ms is not None:
            updates.append("duration_ms = ?")
            params.append(int(duration_ms))

        now = _utc_now_iso()
        updates.append("updated_at = ?")
        params.append(now)
        params.append(subagent_id)
        with self._conn:
            cur = self._conn.execute(
                f"UPDATE subagent_runs SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            if cur.rowcount == 0:
                raise KeyError(f"Subagent run not found: {subagent_id!r}")
        rec = self.get_subagent_run(subagent_id)
        assert rec is not None
        return rec

    def list_subagent_runs(self, batch_id: str) -> list[SubagentRunRecord]:
        """List all subagent runs in a batch ordered by slot_index."""
        rows = self._conn.execute(
            """
            SELECT * FROM subagent_runs
            WHERE batch_id = ?
            ORDER BY slot_index ASC, created_at ASC
            """,
            (batch_id,),
        ).fetchall()
        return [self._row_to_subagent_run(row) for row in rows]

    def list_session_subagent_runs(self, session_id: str) -> list[SubagentRunRecord]:
        """List all subagent runs for a session ordered chronologically."""
        rows = self._conn.execute(
            """
            SELECT * FROM subagent_runs
            WHERE session_id = ?
            ORDER BY created_at ASC, slot_index ASC
            """,
            (session_id,),
        ).fetchall()
        return [self._row_to_subagent_run(row) for row in rows]

    def update_tool_message_content_by_call_id(
        self,
        session_id: str,
        tool_call_id: str,
        content: str,
    ) -> bool:
        """Update the persisted tool message content for a specific tool_call_id."""
        rows = self._conn.execute(
            """
            SELECT id, tool_calls_json
            FROM messages
            WHERE session_id = ? AND role = 'tool' AND tool_calls_json IS NOT NULL
            ORDER BY rowid DESC
            """,
            (session_id,),
        ).fetchall()
        target_msg_id: str | None = None
        for row in rows:
            try:
                meta = json.loads(row["tool_calls_json"])
            except ValueError:
                continue
            if isinstance(meta, Mapping) and meta.get("tool_call_id") == tool_call_id:
                target_msg_id = str(row["id"])
                break
        if target_msg_id is None:
            return False
        with self._conn:
            cur = self._conn.execute(
                "UPDATE messages SET content = ? WHERE id = ?",
                (content, target_msg_id),
            )
        return cur.rowcount == 1

    def _ensure_security_settings_row(self) -> sqlite3.Row:
        row = self._conn.execute(
            """
            SELECT id, external_send_enabled, send_pin_hash, send_pin_updated_at,
                   failed_pin_attempts, pin_locked_until, updated_at
            FROM security_settings
            WHERE id = 1
            """
        ).fetchone()
        if row is not None:
            return row
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO security_settings (
                    id, external_send_enabled, failed_pin_attempts, updated_at
                )
                VALUES (1, 0, 0, ?)
                """,
                (now,),
            )
        refreshed = self._conn.execute(
            """
            SELECT id, external_send_enabled, send_pin_hash, send_pin_updated_at,
                   failed_pin_attempts, pin_locked_until, updated_at
            FROM security_settings
            WHERE id = 1
            """
        ).fetchone()
        assert refreshed is not None
        return refreshed

    @staticmethod
    def _row_to_external_send_security(row: sqlite3.Row) -> ExternalSendSecurityState:
        from assistant_agent.security.external_auth import compute_lockout_status

        is_locked, retry_after = compute_lockout_status(row["pin_locked_until"])
        pin_hash = row["send_pin_hash"]
        return ExternalSendSecurityState(
            external_send_enabled=bool(row["external_send_enabled"]),
            pin_configured=isinstance(pin_hash, str) and bool(pin_hash.strip()),
            pin_updated_at=row["send_pin_updated_at"],
            failed_pin_attempts=int(row["failed_pin_attempts"] or 0),
            is_locked=is_locked,
            locked_until=row["pin_locked_until"] if is_locked else None,
            retry_after_seconds=retry_after,
            updated_at=row["updated_at"],
        )

    def get_external_send_security(self) -> ExternalSendSecurityState:
        """Return current Tier 3 external-send kill-switch and PIN lockout status."""
        row = self._ensure_security_settings_row()
        return self._row_to_external_send_security(row)

    def get_send_pin_hash(self) -> str | None:
        """Return the stored salted scrypt hash for internal PIN verification only."""
        row = self._ensure_security_settings_row()
        raw = row["send_pin_hash"]
        return raw if isinstance(raw, str) and raw.strip() else None

    def set_external_send_enabled(self, enabled: bool) -> ExternalSendSecurityState:
        """Persist the global Tier 3 External Send kill-switch state."""
        self._ensure_security_settings_row()
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                UPDATE security_settings
                SET external_send_enabled = ?, updated_at = ?
                WHERE id = 1
                """,
                (1 if enabled else 0, now),
            )
        return self.get_external_send_security()

    def set_send_pin_hash(self, pin_hash: str | None) -> ExternalSendSecurityState:
        """Set or clear the scrypt Send PIN hash and reset failed attempts/lockout."""
        self._ensure_security_settings_row()
        now = _utc_now_iso()
        pin_updated = now if pin_hash is not None else None
        with self._conn:
            self._conn.execute(
                """
                UPDATE security_settings
                SET send_pin_hash = ?,
                    send_pin_updated_at = ?,
                    failed_pin_attempts = 0,
                    pin_locked_until = NULL,
                    updated_at = ?
                WHERE id = 1
                """,
                (pin_hash, pin_updated, now),
            )
        return self.get_external_send_security()

    def record_failed_pin_attempt(
        self,
        *,
        max_attempts: int = 5,
        lockout_seconds: int = 300,
    ) -> ExternalSendSecurityState:
        """Increment consecutive failed Send PIN attempts and enforce timed lockout."""
        row = self._ensure_security_settings_row()
        from assistant_agent.security.external_auth import compute_lockout_status

        now_dt = datetime.now(UTC)
        now_iso = now_dt.isoformat()
        currently_locked, _ = compute_lockout_status(row["pin_locked_until"], now=now_dt)
        if currently_locked:
            return self._row_to_external_send_security(row)

        # If a previous lockout expired, start a fresh attempt window from 0.
        base_attempts = (
            0 if row["pin_locked_until"] is not None else int(row["failed_pin_attempts"] or 0)
        )
        new_attempts = base_attempts + 1
        new_locked_until: str | None = None
        if new_attempts >= max_attempts:
            new_locked_until = (now_dt + timedelta(seconds=lockout_seconds)).isoformat()
        with self._conn:
            self._conn.execute(
                """
                UPDATE security_settings
                SET failed_pin_attempts = ?,
                    pin_locked_until = ?,
                    updated_at = ?
                WHERE id = 1
                """,
                (new_attempts, new_locked_until, now_iso),
            )
        return self.get_external_send_security()

    def reset_failed_pin_attempts(self) -> ExternalSendSecurityState:
        """Reset consecutive failed Send PIN attempts and clear any lockout."""
        self._ensure_security_settings_row()
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                UPDATE security_settings
                SET failed_pin_attempts = 0,
                    pin_locked_until = NULL,
                    updated_at = ?
                WHERE id = 1
                """,
                (now,),
            )
        return self.get_external_send_security()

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

    def get_prompt_overrides(self) -> dict[str, dict[str, str]]:
        """Return normalized tier-aware prompt overrides ({key: {'full'?: str, 'compact'?: str}}).

        Legacy flat string entries ({key: str}) are normalized transparently as 'full' overrides.
        """
        stored = self._get_setting_json("prompt_sections")
        normalized: dict[str, dict[str, str]] = {}
        for key, val in stored.items():
            if not isinstance(key, str) or not key:
                continue
            if isinstance(val, str):
                normalized[key] = {"full": val}
            elif isinstance(val, Mapping):
                tier_map: dict[str, str] = {}
                for tname in ("full", "compact"):
                    tval = val.get(tname)
                    if isinstance(tval, str):
                        tier_map[tname] = tval
                if tier_map:
                    normalized[key] = tier_map
        return normalized

    def get_prompt_sections(
        self,
        *,
        tier: Literal["full", "compact"] = "full",
        registry: Any | None = None,
    ) -> dict[str, str]:
        """Return effective prompt sections for a tier (stored overrides merged over defaults)."""
        from assistant_agent.agent.prompts import DEFAULT_PROMPT_SECTIONS, PROMPT_SECTION_SPECS

        if tier not in {"full", "compact"}:
            raise ValueError(f"Unsupported prompt tier: {tier!r}")
        overrides = self.get_prompt_overrides()
        if registry is not None:
            result: dict[str, str] = {}
            for spec in registry.list_specs():
                default_text = spec.body_for_tier(tier)
                tier_override = overrides.get(spec.key, {}).get(tier)
                raw = tier_override if isinstance(tier_override, str) else default_text
                result[spec.key] = raw[: spec.max_length]
            return result

        result = dict(DEFAULT_PROMPT_SECTIONS)
        for key, spec in PROMPT_SECTION_SPECS.items():
            tier_override = overrides.get(key, {}).get(tier)
            if isinstance(tier_override, str):
                result[key] = tier_override[: spec.max_length]
        return result

    def update_prompt_sections(
        self,
        updates: Mapping[str, str],
        *,
        tier: Literal["full", "compact"] = "full",
        registry: Any | None = None,
    ) -> dict[str, str]:
        """Validate and persist tier-aware prompt overrides (auto-pruning values == default)."""
        from assistant_agent.agent.prompts import PROMPT_SECTION_SPECS

        if tier not in {"full", "compact"}:
            raise ValueError(f"Unsupported prompt tier: {tier!r}")
        if not updates:
            raise ValueError("At least one prompt section update is required")

        spec_map: dict[str, Any] = (
            {spec.key: spec for spec in registry.list_specs()}
            if registry is not None
            else dict(PROMPT_SECTION_SPECS)
        )
        stored = self.get_prompt_overrides()
        for key, value in updates.items():
            if key not in spec_map:
                raise ValueError(f"Unknown prompt section: {key!r}")
            if not isinstance(value, str):
                raise ValueError(f"Prompt section {key!r} content must be a string")
            spec = spec_map[key]
            if len(value) > spec.max_length:
                raise ValueError(
                    f"Prompt section {key!r} exceeds max length ({len(value)} > {spec.max_length})"
                )
            default_text = (
                spec.body_for_tier(tier) if hasattr(spec, "body_for_tier") else spec.default_content
            )
            if value == default_text:
                tier_entry = stored.get(key)
                if tier_entry is not None:
                    tier_entry.pop(tier, None)
                    if not tier_entry:
                        stored.pop(key, None)
            else:
                stored.setdefault(key, {})[tier] = value
        self._set_setting_json("prompt_sections", stored)
        return self.get_prompt_sections(tier=tier, registry=registry)

    def reset_prompt_sections(
        self,
        section_key: str | None = None,
        *,
        tier: Literal["full", "compact", "all"] = "all",
        registry: Any | None = None,
    ) -> dict[str, str]:
        """Reset a single prompt section or all sections (per-tier or both) back to defaults."""
        from assistant_agent.agent.prompts import PROMPT_SECTION_SPECS

        if tier not in {"full", "compact", "all"}:
            raise ValueError(f"Unsupported prompt reset tier: {tier!r}")
        spec_map: dict[str, Any] = (
            {spec.key: spec for spec in registry.list_specs()}
            if registry is not None
            else dict(PROMPT_SECTION_SPECS)
        )
        result_tier: Literal["full", "compact"] = "compact" if tier == "compact" else "full"
        if section_key is None:
            if tier == "all":
                self._set_setting_json("prompt_sections", {})
            else:
                stored = self.get_prompt_overrides()
                for key in list(stored.keys()):
                    stored[key].pop(tier, None)
                    if not stored[key]:
                        stored.pop(key, None)
                self._set_setting_json("prompt_sections", stored)
            return self.get_prompt_sections(tier=result_tier, registry=registry)

        if section_key not in spec_map:
            raise ValueError(f"Unknown prompt section: {section_key!r}")
        stored = self.get_prompt_overrides()
        if tier == "all":
            stored.pop(section_key, None)
        else:
            tier_entry = stored.get(section_key)
            if tier_entry is not None:
                tier_entry.pop(tier, None)
                if not tier_entry:
                    stored.pop(section_key, None)
        self._set_setting_json("prompt_sections", stored)
        return self.get_prompt_sections(tier=result_tier, registry=registry)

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

    @staticmethod
    def _row_to_cloud_usage(row: sqlite3.Row) -> CloudUsageRecord:
        keys = row.keys()
        return CloudUsageRecord(
            id=row["id"],
            created_at=row["created_at"],
            caller=row["caller"],
            session_id=row["session_id"],
            provider_id=row["provider_id"],
            model_slug=row["model_slug"],
            upstream_model_id=row["upstream_model_id"],
            pool=row["pool"],
            prompt_tokens=int(row["prompt_tokens"] or 0),
            completion_tokens=int(row["completion_tokens"] or 0),
            estimated_cost_usd=float(row["estimated_cost_usd"] or 0.0),
            status=row["status"],
            latency_ms=int(row["latency_ms"]) if row["latency_ms"] is not None else None,
            pii_redacted=bool(row["pii_redacted"]),
            error_summary=row["error_summary"],
            key_id=row["key_id"] if "key_id" in keys else None,
            key_label=row["key_label"] if "key_label" in keys else None,
        )

    def record_cloud_usage(
        self,
        *,
        caller: str,
        session_id: str | None,
        provider_id: str,
        model_slug: str,
        upstream_model_id: str,
        pool: str,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        estimated_cost_usd: float = 0.0,
        status: str = "ok",
        latency_ms: int | None = None,
        pii_redacted: bool = False,
        error_summary: str | None = None,
        key_id: str | None = None,
        key_label: str | None = None,
        created_at: str | None = None,
    ) -> CloudUsageRecord:
        """Persist a cloud LLM request usage and privacy audit row."""
        entry_id = str(uuid.uuid4())
        timestamp = created_at or _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO cloud_usage_log (
                    id, created_at, caller, session_id, provider_id, model_slug,
                    upstream_model_id, pool, prompt_tokens, completion_tokens,
                    estimated_cost_usd, status, latency_ms, pii_redacted, error_summary,
                    key_id, key_label
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry_id,
                    timestamp,
                    caller,
                    session_id,
                    provider_id,
                    model_slug,
                    upstream_model_id,
                    pool,
                    max(0, int(prompt_tokens)),
                    max(0, int(completion_tokens)),
                    max(0.0, float(estimated_cost_usd)),
                    status,
                    int(latency_ms) if latency_ms is not None else None,
                    1 if pii_redacted else 0,
                    error_summary,
                    key_id,
                    key_label,
                ),
            )
        row = self._conn.execute(
            "SELECT * FROM cloud_usage_log WHERE id = ?",
            (entry_id,),
        ).fetchone()
        assert row is not None
        return self._row_to_cloud_usage(row)

    def get_cloud_daily_totals(
        self,
        *,
        pool: str | None = None,
        utc_date: str | None = None,
    ) -> dict[str, Any]:
        """Return aggregated token, USD spend, and request counts for a UTC date."""
        day = utc_date or datetime.now(UTC).date().isoformat()
        start_iso = f"{day}T00:00:00"
        next_day = (datetime.fromisoformat(day).date() + timedelta(days=1)).isoformat()
        end_iso = f"{next_day}T00:00:00"
        clauses = ["created_at >= ?", "created_at < ?"]
        params: list[Any] = [start_iso, end_iso]
        if pool is not None:
            clauses.append("pool = ?")
            params.append(pool)
        where_sql = " AND ".join(clauses)
        row = self._conn.execute(
            f"""
            SELECT
                COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS total_tokens,
                COALESCE(SUM(estimated_cost_usd), 0.0) AS total_cost_usd,
                COUNT(*) AS request_count,
                COALESCE(SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END), 0) AS success_count,
                COALESCE(SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END), 0) AS error_count
            FROM cloud_usage_log
            WHERE {where_sql}
            """,
            params,
        ).fetchone()
        assert row is not None
        return {
            "utc_date": day,
            "prompt_tokens": int(row["prompt_tokens"] or 0),
            "completion_tokens": int(row["completion_tokens"] or 0),
            "total_tokens": int(row["total_tokens"] or 0),
            "total_cost_usd": round(float(row["total_cost_usd"] or 0.0), 6),
            "request_count": int(row["request_count"] or 0),
            "success_count": int(row["success_count"] or 0),
            "error_count": int(row["error_count"] or 0),
        }

    def list_cloud_usage(
        self,
        *,
        days: int = 7,
        limit: int = 200,
    ) -> list[CloudUsageRecord]:
        """List recent cloud_usage_log entries within the last N UTC days."""
        bounded_days = max(1, min(90, int(days)))
        bounded_limit = max(1, min(1000, int(limit)))
        cutoff = (datetime.now(UTC) - timedelta(days=bounded_days)).isoformat()
        rows = self._conn.execute(
            """
            SELECT *
            FROM cloud_usage_log
            WHERE created_at >= ?
            ORDER BY created_at DESC, rowid DESC
            LIMIT ?
            """,
            (cutoff, bounded_limit),
        ).fetchall()
        return [self._row_to_cloud_usage(r) for r in rows]

    def get_cloud_usage_summary(self, *, days: int = 7) -> dict[str, Any]:
        """Return today's Free/Paid totals and per-day breakdown over the last N days."""
        today_str = datetime.now(UTC).date().isoformat()
        today_free = self.get_cloud_daily_totals(pool="free", utc_date=today_str)
        today_paid = self.get_cloud_daily_totals(pool="paid", utc_date=today_str)
        bounded_days = max(1, min(90, int(days)))
        cutoff_day = (datetime.now(UTC).date() - timedelta(days=bounded_days - 1)).isoformat()
        rows = self._conn.execute(
            """
            SELECT
                substr(created_at, 1, 10) AS utc_date,
                pool,
                COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS total_tokens,
                COALESCE(SUM(estimated_cost_usd), 0.0) AS total_cost_usd,
                COUNT(*) AS request_count
            FROM cloud_usage_log
            WHERE substr(created_at, 1, 10) >= ?
            GROUP BY substr(created_at, 1, 10), pool
            ORDER BY utc_date DESC, pool ASC
            """,
            (cutoff_day,),
        ).fetchall()
        daily_breakdown = [
            {
                "utc_date": str(r["utc_date"]),
                "pool": str(r["pool"]),
                "prompt_tokens": int(r["prompt_tokens"] or 0),
                "completion_tokens": int(r["completion_tokens"] or 0),
                "total_tokens": int(r["total_tokens"] or 0),
                "total_cost_usd": round(float(r["total_cost_usd"] or 0.0), 6),
                "request_count": int(r["request_count"] or 0),
            }
            for r in rows
        ]
        return {
            "utc_date": today_str,
            "today_free": today_free,
            "today_paid": today_paid,
            "daily_breakdown": daily_breakdown,
        }

    def get_cloud_model_reliability_stats(
        self,
        *,
        window_hours: int = 24,
        now: datetime | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Aggregate rolling N-hour real execution outcomes per model_slug.

        Counts only caller IN ('chat', 'cloud.consult') and excludes rate-limit (429/RPM/RPD)
        and auth/billing key errors (401/402/403) so key throttling never penalizes model Q.
        """
        ref_now = now if now is not None else datetime.now(UTC)
        if ref_now.tzinfo is None:
            ref_now = ref_now.replace(tzinfo=UTC)
        bounded_hours = max(1, min(168, int(window_hours)))
        cutoff_dt = ref_now - timedelta(hours=bounded_hours)
        sql_prefilter = (cutoff_dt - timedelta(hours=2)).date().isoformat()

        rows = self._conn.execute(
            """
            SELECT model_slug, status, error_summary, created_at
            FROM cloud_usage_log
            WHERE caller IN ('chat', 'cloud.consult')
              AND created_at >= ?
            """,
            (sql_prefilter,),
        ).fetchall()

        excluded_err_re = re.compile(
            r"(?:\bhttp\s*(?:429|401|402|403)\b|rate[\s_-]*limit|rpm limit|rpd limit|"
            r"unauthorized|forbidden|invalid[\s_-]*api[\s_-]*key)",
            re.IGNORECASE,
        )

        counts: dict[str, list[int]] = {}
        for row in rows:
            raw_ts = str(row["created_at"] or "").strip()
            if not raw_ts:
                continue
            try:
                ts = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=UTC)
            except ValueError:
                continue
            if ts < cutoff_dt or ts > ref_now + timedelta(minutes=5):
                continue

            slug = str(row["model_slug"] or "").strip().lower()
            if not slug:
                continue
            status_val = str(row["status"] or "").strip().lower()
            if status_val == "rate_limited":
                continue

            bucket = counts.setdefault(slug, [0, 0])
            if status_val in {"ok", "success"}:
                bucket[0] += 1
            else:
                err_text = str(row["error_summary"] or "")
                if excluded_err_re.search(err_text):
                    continue
                bucket[1] += 1

        out: dict[str, dict[str, Any]] = {}
        for slug, (passes, failures) in counts.items():
            calls = passes + failures
            if calls <= 0:
                continue
            out[slug] = {
                "passes": passes,
                "failures": failures,
                "calls": calls,
                "success_rate": round(passes / float(calls), 4),
            }
        return out

    # ------------------------------------------------------------------
    # Browser domain visit history
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_browser_domain_history(row: sqlite3.Row) -> BrowserDomainHistoryRecord:
        return BrowserDomainHistoryRecord(
            domain=str(row["domain"]),
            first_visited_at=str(row["first_visited_at"]),
            last_visited_at=str(row["last_visited_at"]),
            visit_count=int(row["visit_count"]),
            last_url=str(row["last_url"]),
            last_mode=str(row["last_mode"]),
            last_decision=str(row["last_decision"]),
        )

    def record_domain_visit(
        self,
        domain: str,
        url: str,
        mode: str,
        decision: str,
    ) -> BrowserDomainHistoryRecord:
        """Insert or increment a visited domain entry in browser_domain_history."""
        norm_domain = domain.strip().lower().rstrip(".")
        if not norm_domain:
            raise ValueError("domain must be non-empty")
        now = _utc_now_iso()
        self._conn.execute(
            """
            INSERT INTO browser_domain_history (
                domain, first_visited_at, last_visited_at, visit_count,
                last_url, last_mode, last_decision
            )
            VALUES (?, ?, ?, 1, ?, ?, ?)
            ON CONFLICT(domain) DO UPDATE SET
                last_visited_at = excluded.last_visited_at,
                visit_count = browser_domain_history.visit_count + 1,
                last_url = excluded.last_url,
                last_mode = excluded.last_mode,
                last_decision = excluded.last_decision
            """,
            (norm_domain, now, now, url, mode, decision),
        )
        self._conn.commit()
        row = self._conn.execute(
            "SELECT * FROM browser_domain_history WHERE domain = ?",
            (norm_domain,),
        ).fetchone()
        assert row is not None
        return self._row_to_browser_domain_history(row)

    def list_domain_history(self, limit: int = 100) -> list[BrowserDomainHistoryRecord]:
        """Return visited domain records ordered by most recently visited first."""
        bounded_limit = max(1, int(limit))
        rows = self._conn.execute(
            """
            SELECT * FROM browser_domain_history
            ORDER BY last_visited_at DESC, domain ASC
            LIMIT ?
            """,
            (bounded_limit,),
        ).fetchall()
        return [self._row_to_browser_domain_history(row) for row in rows]

    def delete_domain_history_entry(self, domain: str) -> bool:
        """Delete a single domain from browser_domain_history; return True if deleted."""
        norm_domain = domain.strip().lower().rstrip(".")
        if not norm_domain:
            return False
        cur = self._conn.execute(
            "DELETE FROM browser_domain_history WHERE domain = ?",
            (norm_domain,),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def clear_domain_history(self) -> int:
        """Delete all entries from browser_domain_history; return deleted row count."""
        cur = self._conn.execute("DELETE FROM browser_domain_history")
        self._conn.commit()
        return int(cur.rowcount or 0)

    # ------------------------------------------------------------------
    # Coding command history (Phase 14)
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_coding_command_history(row: sqlite3.Row) -> CodingCommandHistoryRecord:
        return CodingCommandHistoryRecord(
            id=int(row["id"]),
            command=str(row["command"]),
            cwd=str(row["cwd"]),
            exit_code=int(row["exit_code"]),
            duration_ms=int(row["duration_ms"]),
            decision=str(row["decision"]),
            sandboxed=bool(row["sandboxed"]),
            created_at=str(row["created_at"]),
        )

    def record_coding_command(
        self,
        *,
        command: str,
        cwd: str,
        exit_code: int,
        duration_ms: int,
        decision: str,
        sandboxed: bool = True,
    ) -> CodingCommandHistoryRecord:
        """Insert a coding command execution record into coding_command_history."""
        now = _utc_now_iso()
        cur = self._conn.execute(
            """
            INSERT INTO coding_command_history (
                command, cwd, exit_code, duration_ms, decision, sandboxed, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                command,
                cwd,
                int(exit_code),
                int(duration_ms),
                decision,
                1 if sandboxed else 0,
                now,
            ),
        )
        self._conn.commit()
        row_id = int(cur.lastrowid or 0)
        row = self._conn.execute(
            "SELECT * FROM coding_command_history WHERE id = ?",
            (row_id,),
        ).fetchone()
        assert row is not None
        return self._row_to_coding_command_history(row)

    def list_coding_command_history(self, limit: int = 100) -> list[CodingCommandHistoryRecord]:
        """Return recent coding command history records newest-first."""
        bounded_limit = max(1, int(limit))
        rows = self._conn.execute(
            """
            SELECT * FROM coding_command_history
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (bounded_limit,),
        ).fetchall()
        return [self._row_to_coding_command_history(row) for row in rows]

    def clear_coding_command_history(self) -> int:
        """Delete all entries from coding_command_history; return deleted row count."""
        cur = self._conn.execute("DELETE FROM coding_command_history")
        self._conn.commit()
        return int(cur.rowcount or 0)

    # ------------------------------------------------------------------
    # Phase 20B — Two-tier changed-files review tray & 30-day TTL diffs
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_unreviewed_file_change(row: sqlite3.Row) -> UnreviewedFileChangeRecord:
        raw_status = str(row["status"] or "modified")
        status: Literal["created", "modified", "deleted"] = (
            raw_status
            if raw_status in {"created", "modified", "deleted"}  # type: ignore[assignment]
            else "modified"
        )
        return UnreviewedFileChangeRecord(
            session_id=str(row["session_id"]),
            canonical_path=str(row["canonical_path"]),
            rel_path=str(row["rel_path"]),
            status=status,
            existed_before=bool(row["existed_before"]),
            content_before=(
                str(row["content_before"]) if row["content_before"] is not None else None
            ),
            sha256_before=(str(row["sha256_before"]) if row["sha256_before"] is not None else None),
            additions=int(row["additions"] or 0),
            deletions=int(row["deletions"] or 0),
            first_turn_id=str(row["first_turn_id"]) if row["first_turn_id"] is not None else None,
            last_turn_id=str(row["last_turn_id"]) if row["last_turn_id"] is not None else None,
            updated_at=float(row["updated_at"]),
        )

    def upsert_unreviewed_file_change(
        self,
        *,
        session_id: str,
        canonical_path: str,
        rel_path: str,
        existed_before: bool,
        content_before: str | None,
        sha256_before: str | None,
        after_text: str | None,
        turn_id: str | None = None,
    ) -> UnreviewedFileChangeRecord | None:
        """Upsert an unreviewed tray entry preserving the earliest baseline.

        Returns ``None`` if the net diff against the original baseline becomes empty
        (in which case any existing row is deleted cleanly).
        """
        from assistant_agent.coding.diff_stats import compute_unified_diff_stats

        now_ts = time.time()
        with self._conn:
            existing = self._conn.execute(
                """
                SELECT * FROM unreviewed_file_changes
                WHERE session_id = ? AND canonical_path = ?
                """,
                (session_id, canonical_path),
            ).fetchone()

            if existing is not None:
                base_existed = bool(existing["existed_before"])
                base_content = (
                    str(existing["content_before"])
                    if existing["content_before"] is not None
                    else None
                )
                base_sha = (
                    str(existing["sha256_before"])
                    if existing["sha256_before"] is not None
                    else None
                )
                first_turn_id = (
                    str(existing["first_turn_id"])
                    if existing["first_turn_id"] is not None
                    else turn_id
                )
            else:
                base_existed = bool(existed_before)
                base_content = content_before if base_existed else None
                base_sha = sha256_before if base_existed else None
                first_turn_id = turn_id

            if not base_existed and after_text is None:
                if existing is not None:
                    self._conn.execute(
                        "DELETE FROM unreviewed_file_changes "
                        "WHERE session_id = ? AND canonical_path = ?",
                        (session_id, canonical_path),
                    )
                return None

            if base_existed and after_text is not None and base_content == after_text:
                if existing is not None:
                    self._conn.execute(
                        "DELETE FROM unreviewed_file_changes "
                        "WHERE session_id = ? AND canonical_path = ?",
                        (session_id, canonical_path),
                    )
                return None

            status: Literal["created", "modified", "deleted"]
            if not base_existed:
                status = "created"
            elif after_text is None:
                status = "deleted"
            else:
                status = "modified"

            _diff, additions, deletions = compute_unified_diff_stats(
                base_content if base_existed else None,
                after_text,
                rel_path,
                max_diff_chars=0,
            )

            self._conn.execute(
                """
                INSERT INTO unreviewed_file_changes (
                    session_id, canonical_path, rel_path, status,
                    existed_before, content_before, sha256_before,
                    additions, deletions, first_turn_id, last_turn_id, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id, canonical_path) DO UPDATE SET
                    rel_path = excluded.rel_path,
                    status = excluded.status,
                    additions = excluded.additions,
                    deletions = excluded.deletions,
                    last_turn_id = excluded.last_turn_id,
                    updated_at = excluded.updated_at
                """,
                (
                    session_id,
                    canonical_path,
                    rel_path,
                    status,
                    1 if base_existed else 0,
                    base_content,
                    base_sha,
                    int(additions),
                    int(deletions),
                    first_turn_id,
                    turn_id,
                    now_ts,
                ),
            )
            row = self._conn.execute(
                """
                SELECT * FROM unreviewed_file_changes
                WHERE session_id = ? AND canonical_path = ?
                """,
                (session_id, canonical_path),
            ).fetchone()
        self._incremental_vacuum_safe(64)
        assert row is not None
        return self._row_to_unreviewed_file_change(row)

    def list_unreviewed_file_changes(self, session_id: str) -> list[UnreviewedFileChangeRecord]:
        """Return unreviewed tray rows for session_id ordered newest-updated first."""
        rows = self._conn.execute(
            """
            SELECT * FROM unreviewed_file_changes
            WHERE session_id = ?
            ORDER BY updated_at DESC, rel_path ASC
            """,
            (session_id,),
        ).fetchall()
        return [self._row_to_unreviewed_file_change(r) for r in rows]

    def get_unreviewed_file_change(
        self, session_id: str, path_or_rel: str
    ) -> UnreviewedFileChangeRecord | None:
        """Fetch a single unreviewed tray row by canonical_path or rel_path."""
        row = self._conn.execute(
            """
            SELECT * FROM unreviewed_file_changes
            WHERE session_id = ? AND (canonical_path = ? OR rel_path = ?)
            LIMIT 1
            """,
            (session_id, path_or_rel, path_or_rel),
        ).fetchone()
        return self._row_to_unreviewed_file_change(row) if row is not None else None

    def delete_unreviewed_file_changes(
        self,
        session_id: str,
        paths: list[str] | None = None,
    ) -> list[UnreviewedFileChangeRecord]:
        """Delete matched (or all) unreviewed tray rows immediately and vacuum pages."""
        all_rows = self.list_unreviewed_file_changes(session_id)
        if not all_rows:
            return []
        if paths:
            wanted = {p.strip() for p in paths if p and p.strip()}
            targets = [r for r in all_rows if r.canonical_path in wanted or r.rel_path in wanted]
        else:
            targets = all_rows
        if not targets:
            return []
        with self._conn:
            for rec in targets:
                self._conn.execute(
                    """
                    DELETE FROM unreviewed_file_changes
                    WHERE session_id = ? AND canonical_path = ?
                    """,
                    (session_id, rec.canonical_path),
                )
        self._incremental_vacuum_safe(200)
        return targets

    @staticmethod
    def _row_to_turn_diff_summary(row: sqlite3.Row) -> TurnDiffSummaryRecord:
        return TurnDiffSummaryRecord(
            id=str(row["id"]),
            session_id=str(row["session_id"]),
            message_id=str(row["message_id"]) if row["message_id"] is not None else None,
            turn_id=str(row["turn_id"]),
            total_files=int(row["total_files"] or 0),
            total_additions=int(row["total_additions"] or 0),
            total_deletions=int(row["total_deletions"] or 0),
            files_json=str(row["files_json"] or "[]"),
            created_at=float(row["created_at"]),
            expires_at=float(row["expires_at"]),
        )

    def save_turn_diff_summary(
        self,
        *,
        session_id: str,
        turn_id: str,
        files: list[dict[str, Any]],
        message_id: str | None = None,
        ttl_days: int = DEFAULT_SQLITE_HYGIENE_TTL_DAYS,
    ) -> TurnDiffSummaryRecord:
        """Persist a lightweight per-turn inline diff summary with a 30-day TTL."""
        from assistant_agent.coding.diff_stats import DEFAULT_MAX_DIFF_PREVIEW_CHARS

        normalized: list[dict[str, Any]] = []
        total_add = 0
        total_del = 0
        for item in files:
            add = int(item.get("additions") or 0)
            rem = int(item.get("deletions") or 0)
            preview = str(item.get("diff_preview") or "")
            if len(preview) > DEFAULT_MAX_DIFF_PREVIEW_CHARS:
                preview = preview[:DEFAULT_MAX_DIFF_PREVIEW_CHARS] + "\n... [diff truncated]"
            status = str(item.get("status") or "modified")
            if status not in {"created", "modified", "deleted"}:
                status = "modified"
            normalized.append(
                {
                    "path": str(item.get("path") or ""),
                    "rel_path": str(item.get("rel_path") or ""),
                    "status": status,
                    "additions": add,
                    "deletions": rem,
                    "diff_preview": preview,
                }
            )
            total_add += add
            total_del += rem

        summary_id = str(uuid.uuid4())
        created_at = time.time()
        expires_at = created_at + max(1, int(ttl_days)) * 86400.0
        files_json = json.dumps(normalized, separators=(",", ":"))
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO turn_diff_summaries (
                    id, session_id, message_id, turn_id,
                    total_files, total_additions, total_deletions,
                    files_json, created_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    summary_id,
                    session_id,
                    message_id,
                    turn_id,
                    len(normalized),
                    total_add,
                    total_del,
                    files_json,
                    created_at,
                    expires_at,
                ),
            )
        return TurnDiffSummaryRecord(
            id=summary_id,
            session_id=session_id,
            message_id=message_id,
            turn_id=turn_id,
            total_files=len(normalized),
            total_additions=total_add,
            total_deletions=total_del,
            files_json=files_json,
            created_at=created_at,
            expires_at=expires_at,
        )

    def list_turn_diff_summaries(
        self,
        session_id: str,
        *,
        include_expired: bool = False,
    ) -> list[TurnDiffSummaryRecord]:
        """Return lightweight per-turn diff summaries ordered oldest-first."""
        if include_expired:
            rows = self._conn.execute(
                """
                SELECT * FROM turn_diff_summaries
                WHERE session_id = ?
                ORDER BY created_at ASC, id ASC
                """,
                (session_id,),
            ).fetchall()
        else:
            now_epoch = time.time()
            rows = self._conn.execute(
                """
                SELECT * FROM turn_diff_summaries
                WHERE session_id = ? AND expires_at > ?
                ORDER BY created_at ASC, id ASC
                """,
                (session_id, now_epoch),
            ).fetchall()
        return [self._row_to_turn_diff_summary(r) for r in rows]

    # ------------------------------------------------------------------
    # Automations, Runs & Step Runs (Task 22A)
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_automation(row: sqlite3.Row) -> AutomationRecord:
        return AutomationRecord(
            id=str(row["id"]),
            name=str(row["name"]),
            description=str(row["description"] or ""),
            kind=str(row["kind"]),
            enabled=bool(row["enabled"]),
            schedule_type=str(row["schedule_type"]),
            schedule_expr=(str(row["schedule_expr"]) if row["schedule_expr"] is not None else None),
            timezone=str(row["timezone"] or DEFAULT_AUTOMATION_TIMEZONE),
            catch_up_missed=bool(row["catch_up_missed"]),
            approval_policy=str(row["approval_policy"]),
            approval_timeout_s=int(row["approval_timeout_s"] or 0),
            default_model=(str(row["default_model"]) if row["default_model"] is not None else None),
            default_reasoning_effort=str(row["default_reasoning_effort"] or "high"),
            default_mode=str(row["default_mode"] or "single"),
            default_coding_mode=str(row["default_coding_mode"] or "ask"),
            default_workspace_path=(
                str(row["default_workspace_path"])
                if row["default_workspace_path"] is not None
                else None
            ),
            steps_json=str(row["steps_json"]),
            save_to_history=bool(row["save_to_history"]),
            notify_telegram=bool(row["notify_telegram"]),
            notify_desktop=bool(row["notify_desktop"]),
            on_complete_automation_id=(
                str(row["on_complete_automation_id"])
                if row["on_complete_automation_id"] is not None
                else None
            ),
            next_run_at=(float(row["next_run_at"]) if row["next_run_at"] is not None else None),
            last_run_at=(float(row["last_run_at"]) if row["last_run_at"] is not None else None),
            last_status=(str(row["last_status"]) if row["last_status"] is not None else None),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )

    @staticmethod
    def _row_to_automation_run(row: sqlite3.Row) -> AutomationRunRecord:
        return AutomationRunRecord(
            id=str(row["id"]),
            automation_id=str(row["automation_id"]),
            trigger_type=str(row["trigger_type"]),
            status=str(row["status"]),
            session_id=(str(row["session_id"]) if row["session_id"] is not None else None),
            promoted_to_chat=bool(row["promoted_to_chat"]),
            summary=str(row["summary"] or ""),
            error=(str(row["error"]) if row["error"] is not None else None),
            started_at=float(row["started_at"]),
            finished_at=(float(row["finished_at"]) if row["finished_at"] is not None else None),
            expires_at=float(row["expires_at"]),
        )

    @staticmethod
    def _row_to_automation_step_run(row: sqlite3.Row) -> AutomationStepRunRecord:
        return AutomationStepRunRecord(
            id=str(row["id"]),
            run_id=str(row["run_id"]),
            step_id=str(row["step_id"]),
            step_name=str(row["step_name"]),
            step_index=int(row["step_index"]),
            status=str(row["status"]),
            lane=(str(row["lane"]) if row["lane"] is not None else None),
            model_used=(str(row["model_used"]) if row["model_used"] is not None else None),
            attempt=int(row["attempt"] or 1),
            rendered_prompt=str(row["rendered_prompt"] or ""),
            output_text=str(row["output_text"] or ""),
            error=(str(row["error"]) if row["error"] is not None else None),
            started_at=(float(row["started_at"]) if row["started_at"] is not None else None),
            finished_at=(float(row["finished_at"]) if row["finished_at"] is not None else None),
            expires_at=float(row["expires_at"]),
        )

    def create_automation(
        self,
        *,
        name: str,
        steps_json: str,
        automation_id: str | None = None,
        description: str = "",
        kind: str = "task",
        enabled: bool = True,
        schedule_type: str = "manual",
        schedule_expr: str | None = None,
        timezone: str = DEFAULT_AUTOMATION_TIMEZONE,
        catch_up_missed: bool = False,
        approval_policy: str = "read_only_safe",
        approval_timeout_s: int = DEFAULT_AUTOMATION_APPROVAL_TIMEOUT_S,
        default_model: str | None = None,
        default_reasoning_effort: str = DEFAULT_SESSION_REASONING_EFFORT,
        default_mode: str = "single",
        default_coding_mode: str = "ask",
        default_workspace_path: str | None = None,
        save_to_history: bool = True,
        notify_telegram: bool = True,
        notify_desktop: bool = True,
        on_complete_automation_id: str | None = None,
        next_run_at: float | None = None,
    ) -> AutomationRecord:
        """Persist a new scheduled task or multi-step workflow definition."""
        if kind not in ALLOWED_AUTOMATION_KINDS:
            raise ValueError(f"Unsupported automation kind: {kind!r}")
        if schedule_type not in ALLOWED_AUTOMATION_SCHEDULE_TYPES:
            raise ValueError(f"Unsupported schedule_type: {schedule_type!r}")
        if approval_policy not in ALLOWED_AUTOMATION_APPROVAL_POLICIES:
            raise ValueError(f"Unsupported approval_policy: {approval_policy!r}")
        if default_reasoning_effort not in ALLOWED_REASONING_EFFORTS:
            raise ValueError(f"Unsupported default_reasoning_effort: {default_reasoning_effort!r}")
        if default_mode not in ALLOWED_AUTOMATION_MODES:
            raise ValueError(f"Unsupported default_mode: {default_mode!r}")
        if default_coding_mode not in ALLOWED_CODING_MODES:
            raise ValueError(f"Unsupported default_coding_mode: {default_coding_mode!r}")
        aid = automation_id or str(uuid.uuid4())
        now = time.time()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO automations (
                    id, name, description, kind, enabled,
                    schedule_type, schedule_expr, timezone, catch_up_missed,
                    approval_policy, approval_timeout_s,
                    default_model, default_reasoning_effort, default_mode,
                    default_coding_mode, default_workspace_path, steps_json,
                    save_to_history, notify_telegram, notify_desktop,
                    on_complete_automation_id, next_run_at, last_run_at, last_status,
                    created_at, updated_at
                )
                VALUES (
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, NULL, NULL,
                    ?, ?
                )
                """,
                (
                    aid,
                    name,
                    description,
                    kind,
                    1 if enabled else 0,
                    schedule_type,
                    schedule_expr,
                    timezone,
                    1 if catch_up_missed else 0,
                    approval_policy,
                    max(1, int(approval_timeout_s)),
                    default_model,
                    default_reasoning_effort,
                    default_mode,
                    default_coding_mode,
                    default_workspace_path,
                    steps_json,
                    1 if save_to_history else 0,
                    1 if notify_telegram else 0,
                    1 if notify_desktop else 0,
                    on_complete_automation_id,
                    next_run_at,
                    now,
                    now,
                ),
            )
        rec = self.get_automation(aid)
        assert rec is not None
        return rec

    def get_automation(self, automation_id: str) -> AutomationRecord | None:
        """Fetch a single automation definition by ID."""
        row = self._conn.execute(
            "SELECT * FROM automations WHERE id = ?",
            (automation_id,),
        ).fetchone()
        return self._row_to_automation(row) if row is not None else None

    def list_automations(self, *, enabled_only: bool = False) -> list[AutomationRecord]:
        """List automation definitions ordered by newest created first."""
        if enabled_only:
            rows = self._conn.execute(
                "SELECT * FROM automations WHERE enabled = 1 ORDER BY created_at DESC, id ASC"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM automations ORDER BY created_at DESC, id ASC"
            ).fetchall()
        return [self._row_to_automation(r) for r in rows]

    def update_automation(
        self,
        automation_id: str,
        *,
        name: str | None = None,
        description: str | None = None,
        kind: str | None = None,
        enabled: bool | None = None,
        schedule_type: str | None = None,
        schedule_expr: Any = _UNSET,
        timezone: str | None = None,
        catch_up_missed: bool | None = None,
        approval_policy: str | None = None,
        approval_timeout_s: int | None = None,
        default_model: Any = _UNSET,
        default_reasoning_effort: str | None = None,
        default_mode: str | None = None,
        default_coding_mode: str | None = None,
        default_workspace_path: Any = _UNSET,
        steps_json: str | None = None,
        save_to_history: bool | None = None,
        notify_telegram: bool | None = None,
        notify_desktop: bool | None = None,
        on_complete_automation_id: Any = _UNSET,
        next_run_at: Any = _UNSET,
    ) -> AutomationRecord | None:
        """Update fields on an existing automation definition."""
        updates: list[str] = []
        params: list[Any] = []
        if name is not None:
            updates.append("name = ?")
            params.append(name)
        if description is not None:
            updates.append("description = ?")
            params.append(description)
        if kind is not None:
            if kind not in ALLOWED_AUTOMATION_KINDS:
                raise ValueError(f"Unsupported automation kind: {kind!r}")
            updates.append("kind = ?")
            params.append(kind)
        if enabled is not None:
            updates.append("enabled = ?")
            params.append(1 if enabled else 0)
        if schedule_type is not None:
            if schedule_type not in ALLOWED_AUTOMATION_SCHEDULE_TYPES:
                raise ValueError(f"Unsupported schedule_type: {schedule_type!r}")
            updates.append("schedule_type = ?")
            params.append(schedule_type)
        if schedule_expr is not _UNSET:
            updates.append("schedule_expr = ?")
            params.append(schedule_expr)
        if timezone is not None:
            updates.append("timezone = ?")
            params.append(timezone)
        if catch_up_missed is not None:
            updates.append("catch_up_missed = ?")
            params.append(1 if catch_up_missed else 0)
        if approval_policy is not None:
            if approval_policy not in ALLOWED_AUTOMATION_APPROVAL_POLICIES:
                raise ValueError(f"Unsupported approval_policy: {approval_policy!r}")
            updates.append("approval_policy = ?")
            params.append(approval_policy)
        if approval_timeout_s is not None:
            updates.append("approval_timeout_s = ?")
            params.append(max(1, int(approval_timeout_s)))
        if default_model is not _UNSET:
            updates.append("default_model = ?")
            params.append(default_model)
        if default_reasoning_effort is not None:
            if default_reasoning_effort not in ALLOWED_REASONING_EFFORTS:
                raise ValueError(
                    f"Unsupported default_reasoning_effort: {default_reasoning_effort!r}"
                )
            updates.append("default_reasoning_effort = ?")
            params.append(default_reasoning_effort)
        if default_mode is not None:
            if default_mode not in ALLOWED_AUTOMATION_MODES:
                raise ValueError(f"Unsupported default_mode: {default_mode!r}")
            updates.append("default_mode = ?")
            params.append(default_mode)
        if default_coding_mode is not None:
            if default_coding_mode not in ALLOWED_CODING_MODES:
                raise ValueError(f"Unsupported default_coding_mode: {default_coding_mode!r}")
            updates.append("default_coding_mode = ?")
            params.append(default_coding_mode)
        if default_workspace_path is not _UNSET:
            updates.append("default_workspace_path = ?")
            params.append(default_workspace_path)
        if steps_json is not None:
            updates.append("steps_json = ?")
            params.append(steps_json)
        if save_to_history is not None:
            updates.append("save_to_history = ?")
            params.append(1 if save_to_history else 0)
        if notify_telegram is not None:
            updates.append("notify_telegram = ?")
            params.append(1 if notify_telegram else 0)
        if notify_desktop is not None:
            updates.append("notify_desktop = ?")
            params.append(1 if notify_desktop else 0)
        if on_complete_automation_id is not _UNSET:
            updates.append("on_complete_automation_id = ?")
            params.append(on_complete_automation_id)
        if next_run_at is not _UNSET:
            updates.append("next_run_at = ?")
            params.append(next_run_at)
        if not updates:
            return self.get_automation(automation_id)
        updates.append("updated_at = ?")
        params.append(time.time())
        params.append(automation_id)
        with self._conn:
            cur = self._conn.execute(
                f"UPDATE automations SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            if cur.rowcount == 0:
                return None
        return self.get_automation(automation_id)

    def update_automation_schedule_state(
        self,
        automation_id: str,
        *,
        next_run_at: Any = _UNSET,
        last_run_at: Any = _UNSET,
        last_status: Any = _UNSET,
        enabled: bool | None = None,
    ) -> AutomationRecord | None:
        """Update scheduler bookkeeping timestamps/status without touching user definitions."""
        updates: list[str] = []
        params: list[Any] = []
        if next_run_at is not _UNSET:
            updates.append("next_run_at = ?")
            params.append(next_run_at)
        if last_run_at is not _UNSET:
            updates.append("last_run_at = ?")
            params.append(last_run_at)
        if last_status is not _UNSET:
            updates.append("last_status = ?")
            params.append(last_status)
        if enabled is not None:
            updates.append("enabled = ?")
            params.append(1 if enabled else 0)
        if not updates:
            return self.get_automation(automation_id)
        updates.append("updated_at = ?")
        params.append(time.time())
        params.append(automation_id)
        with self._conn:
            cur = self._conn.execute(
                f"UPDATE automations SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            if cur.rowcount == 0:
                return None
        return self.get_automation(automation_id)

    def delete_automation(self, automation_id: str) -> bool:
        """Delete an automation, cascading runs/step runs and unpromoted hidden backing sessions."""
        with self._conn:
            existing = self._conn.execute(
                "SELECT 1 FROM automations WHERE id = ?",
                (automation_id,),
            ).fetchone()
            if existing is None:
                return False
            hidden_sids = [
                str(r["session_id"])
                for r in self._conn.execute(
                    """
                    SELECT session_id
                    FROM automation_runs
                    WHERE automation_id = ?
                      AND promoted_to_chat = 0
                      AND session_id IS NOT NULL
                    """,
                    (automation_id,),
                ).fetchall()
            ]
            run_ids = [
                str(r["id"])
                for r in self._conn.execute(
                    "SELECT id FROM automation_runs WHERE automation_id = ?",
                    (automation_id,),
                ).fetchall()
            ]
            self._conn.execute(
                "UPDATE automations SET on_complete_automation_id = NULL "
                "WHERE on_complete_automation_id = ?",
                (automation_id,),
            )
            self._conn.execute("DELETE FROM automations WHERE id = ?", (automation_id,))
            if hidden_sids:
                ph = ",".join("?" for _ in hidden_sids)
                self._conn.execute(
                    f"DELETE FROM approvals WHERE session_id IN ({ph})",
                    hidden_sids,
                )
                self._conn.execute(
                    f"DELETE FROM sessions WHERE is_automation_hidden = 1 AND id IN ({ph})",
                    hidden_sids,
                )
            if run_ids:
                rph = ",".join("?" for _ in run_ids)
                self._conn.execute(
                    f"DELETE FROM sessions WHERE is_automation_hidden = 1 "
                    f"AND automation_run_id IN ({rph})",
                    run_ids,
                )
        self._incremental_vacuum_safe(200)
        return True

    def create_automation_run(
        self,
        *,
        automation_id: str,
        trigger_type: str,
        status: str = "queued",
        run_id: str | None = None,
        session_id: str | None = None,
        summary: str = "",
        error: str | None = None,
        ttl_days: int = DEFAULT_SQLITE_HYGIENE_TTL_DAYS,
    ) -> AutomationRunRecord:
        """Create a new automation run row carrying a 30-day TTL."""
        if trigger_type not in ALLOWED_AUTOMATION_TRIGGER_TYPES:
            raise ValueError(f"Unsupported trigger_type: {trigger_type!r}")
        if status not in ALLOWED_AUTOMATION_RUN_STATUSES:
            raise ValueError(f"Unsupported run status: {status!r}")
        rid = run_id or str(uuid.uuid4())
        started_at = time.time()
        expires_at = started_at + max(1, int(ttl_days)) * 86400.0
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO automation_runs (
                    id, automation_id, trigger_type, status, session_id,
                    promoted_to_chat, summary, error, started_at, finished_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, NULL, ?)
                """,
                (
                    rid,
                    automation_id,
                    trigger_type,
                    status,
                    session_id,
                    summary,
                    error,
                    started_at,
                    expires_at,
                ),
            )
        rec = self.get_automation_run(rid)
        assert rec is not None
        return rec

    def get_automation_run(self, run_id: str) -> AutomationRunRecord | None:
        """Fetch an automation run by ID."""
        row = self._conn.execute(
            "SELECT * FROM automation_runs WHERE id = ?",
            (run_id,),
        ).fetchone()
        return self._row_to_automation_run(row) if row is not None else None

    def list_automation_runs(
        self,
        *,
        automation_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[AutomationRunRecord]:
        """List recent automation runs newest-first with optional filters."""
        clauses: list[str] = []
        params: list[Any] = []
        if automation_id is not None:
            clauses.append("automation_id = ?")
            params.append(automation_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(500, int(limit))))
        rows = self._conn.execute(
            f"SELECT * FROM automation_runs {where_sql} ORDER BY started_at DESC, id DESC LIMIT ?",
            params,
        ).fetchall()
        return [self._row_to_automation_run(r) for r in rows]

    def update_automation_run(
        self,
        run_id: str,
        *,
        status: str | None = None,
        session_id: Any = _UNSET,
        promoted_to_chat: bool | None = None,
        summary: str | None = None,
        error: Any = _UNSET,
        finished_at: Any = _UNSET,
    ) -> AutomationRunRecord | None:
        """Update status/summary/session/timestamps on an automation run."""
        updates: list[str] = []
        params: list[Any] = []
        if status is not None:
            if status not in ALLOWED_AUTOMATION_RUN_STATUSES:
                raise ValueError(f"Unsupported run status: {status!r}")
            updates.append("status = ?")
            params.append(status)
        if session_id is not _UNSET:
            updates.append("session_id = ?")
            params.append(session_id)
        if promoted_to_chat is not None:
            updates.append("promoted_to_chat = ?")
            params.append(1 if promoted_to_chat else 0)
        if summary is not None:
            updates.append("summary = ?")
            params.append(summary)
        if error is not _UNSET:
            updates.append("error = ?")
            params.append(error)
        if finished_at is not _UNSET:
            updates.append("finished_at = ?")
            params.append(finished_at)
        if not updates:
            return self.get_automation_run(run_id)
        params.append(run_id)
        with self._conn:
            cur = self._conn.execute(
                f"UPDATE automation_runs SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            if cur.rowcount == 0:
                return None
        return self.get_automation_run(run_id)

    def mark_orphaned_automation_runs_failed(
        self,
        error_message: str = "Daemon restarted during run",
    ) -> int:
        """Recover from unclean daemon shutdown by failing orphaned active runs and steps."""
        now = time.time()
        with self._conn:
            active_run_ids = [
                str(r["id"])
                for r in self._conn.execute(
                    """
                    SELECT id FROM automation_runs
                    WHERE status IN ('queued', 'running', 'awaiting_approval')
                    """
                ).fetchall()
            ]
            if not active_run_ids:
                return 0
            ph = ",".join("?" for _ in active_run_ids)
            self._conn.execute(
                f"""
                UPDATE automation_step_runs
                SET status = 'failed',
                    error = COALESCE(error, ?),
                    finished_at = COALESCE(finished_at, ?)
                WHERE run_id IN ({ph})
                  AND status IN ('pending', 'queued', 'running', 'awaiting_approval')
                """,
                [error_message, now, *active_run_ids],
            )
            cur = self._conn.execute(
                f"""
                UPDATE automation_runs
                SET status = 'failed',
                    error = COALESCE(error, ?),
                    finished_at = COALESCE(finished_at, ?)
                WHERE id IN ({ph})
                """,
                [error_message, now, *active_run_ids],
            )
        return max(0, int(cur.rowcount))

    def create_automation_step_run(
        self,
        *,
        run_id: str,
        step_id: str,
        step_name: str,
        step_index: int,
        status: str = "pending",
        step_run_id: str | None = None,
        lane: str | None = None,
        model_used: str | None = None,
        attempt: int = 1,
        rendered_prompt: str = "",
        output_text: str = "",
        error: str | None = None,
        ttl_days: int = DEFAULT_SQLITE_HYGIENE_TTL_DAYS,
    ) -> AutomationStepRunRecord:
        """Create a step execution record carrying a 30-day TTL."""
        if status not in ALLOWED_AUTOMATION_STEP_STATUSES:
            raise ValueError(f"Unsupported step status: {status!r}")
        srid = step_run_id or str(uuid.uuid4())
        expires_at = time.time() + max(1, int(ttl_days)) * 86400.0
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO automation_step_runs (
                    id, run_id, step_id, step_name, step_index, status,
                    lane, model_used, attempt, rendered_prompt, output_text,
                    error, started_at, finished_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?)
                """,
                (
                    srid,
                    run_id,
                    step_id,
                    step_name,
                    int(step_index),
                    status,
                    lane,
                    model_used,
                    max(1, int(attempt)),
                    rendered_prompt,
                    output_text,
                    error,
                    expires_at,
                ),
            )
        row = self._conn.execute(
            "SELECT * FROM automation_step_runs WHERE id = ?",
            (srid,),
        ).fetchone()
        assert row is not None
        return self._row_to_automation_step_run(row)

    def list_automation_step_runs(self, run_id: str) -> list[AutomationStepRunRecord]:
        """Return ordered step run rows for an automation run."""
        rows = self._conn.execute(
            """
            SELECT * FROM automation_step_runs
            WHERE run_id = ?
            ORDER BY step_index ASC, rowid ASC
            """,
            (run_id,),
        ).fetchall()
        return [self._row_to_automation_step_run(r) for r in rows]

    def update_automation_step_run(
        self,
        step_run_id: str,
        *,
        status: str | None = None,
        lane: Any = _UNSET,
        model_used: Any = _UNSET,
        attempt: int | None = None,
        rendered_prompt: str | None = None,
        output_text: str | None = None,
        error: Any = _UNSET,
        started_at: Any = _UNSET,
        finished_at: Any = _UNSET,
    ) -> AutomationStepRunRecord | None:
        """Update status, output, lane, attempt, or timestamps on a step run."""
        updates: list[str] = []
        params: list[Any] = []
        if status is not None:
            if status not in ALLOWED_AUTOMATION_STEP_STATUSES:
                raise ValueError(f"Unsupported step status: {status!r}")
            updates.append("status = ?")
            params.append(status)
        if lane is not _UNSET:
            updates.append("lane = ?")
            params.append(lane)
        if model_used is not _UNSET:
            updates.append("model_used = ?")
            params.append(model_used)
        if attempt is not None:
            updates.append("attempt = ?")
            params.append(max(1, int(attempt)))
        if rendered_prompt is not None:
            updates.append("rendered_prompt = ?")
            params.append(rendered_prompt)
        if output_text is not None:
            updates.append("output_text = ?")
            params.append(output_text)
        if error is not _UNSET:
            updates.append("error = ?")
            params.append(error)
        if started_at is not _UNSET:
            updates.append("started_at = ?")
            params.append(started_at)
        if finished_at is not _UNSET:
            updates.append("finished_at = ?")
            params.append(finished_at)
        if not updates:
            row = self._conn.execute(
                "SELECT * FROM automation_step_runs WHERE id = ?",
                (step_run_id,),
            ).fetchone()
            return self._row_to_automation_step_run(row) if row is not None else None
        params.append(step_run_id)
        with self._conn:
            cur = self._conn.execute(
                f"UPDATE automation_step_runs SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            if cur.rowcount == 0:
                return None
            row = self._conn.execute(
                "SELECT * FROM automation_step_runs WHERE id = ?",
                (step_run_id,),
            ).fetchone()
        return self._row_to_automation_step_run(row) if row is not None else None

    def promote_automation_run_session(self, run_id: str) -> SessionRecord | None:
        """Promote an automation run's hidden backing session into the interactive chat sidebar."""
        run = self.get_automation_run(run_id)
        if run is None or not run.session_id:
            return None
        now_iso = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                "UPDATE sessions SET is_automation_hidden = 0, updated_at = ? WHERE id = ?",
                (now_iso, run.session_id),
            )
            self._conn.execute(
                "UPDATE automation_runs SET promoted_to_chat = 1 WHERE id = ?",
                (run_id,),
            )
        return self.get_session(run.session_id)
