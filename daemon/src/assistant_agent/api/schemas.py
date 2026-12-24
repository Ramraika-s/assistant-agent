"""Pydantic v2 HTTP and WebSocket schemas for assistant-agent daemon API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from assistant_agent.mcp.custom_registry import CustomMcpDefaultTier
from assistant_agent.skills.workspace_context import (
    AGENTS_MD_BUDGET_COMPACT,
    AGENTS_MD_BUDGET_FULL,
)

CloudMetadataSource = Literal[
    "openrouter_api",
    "gemini_api",
    "ngc_catalog",
    "models_dev",
    "heuristic",
    "manual",
]


class HealthResponse(BaseModel):
    status: str
    daemon_host: str
    daemon_port: int
    db_path: str
    llm_base_url: str
    llm_reachable: bool
    mcp_servers: dict[str, int]


class ModelProfileSummary(BaseModel):
    name: str
    model: str
    temperature: float
    top_p: float
    top_k: int
    min_p: float
    repeat_penalty: float
    presence_penalty: float
    reasoning_effort: Literal["low", "medium", "high"] | None = None
    enable_thinking: bool | None = None
    display_name: str = ""
    parameter_size: str = ""
    short_label: str = ""
    supports_reasoning_effort: bool = False
    reasoning_efforts: list[Literal["low", "medium", "high"]] = Field(default_factory=list)
    supported_reasoning_efforts: list[SessionReasoningEffort] = Field(default_factory=list)
    default_reasoning_effort: Literal["low", "medium", "high"] | None = None
    thinking_mode: Literal["effort", "toggle", "none"] = "none"
    thinking_options: list[str] = Field(default_factory=list)
    default_thinking: str | None = None
    context_window: int = 32768
    supports_vision: bool = False
    supports_tools: bool = True
    supports_parallel_tool_calls: bool = True
    resource_pool: str = "local_gpu"
    hidden_in_selector: bool = False
    is_cloud: bool = False
    provider_id: str | None = None
    pool: Literal["free", "paid"] | None = None
    health_status: str | None = None
    capability: Literal["text", "text+vision"] | None = None
    quality_score: int | None = None
    effective_quality_score: int | None = None
    reliability_penalty: int = 0
    reliability_sample_count: int = 0
    reliability_success_rate: float | None = None
    user_overridden_score: bool = False
    auto_quality_score: int | None = None
    metadata_source: CloudMetadataSource | None = None
    is_meta_router: bool = False
    provider_may_log: bool = False
    supports_reasoning: bool = False
    deprecated: bool = False
    source: Literal["discovered", "manual"] | None = None


SessionMode = Literal["solo", "orchestrator"]
CodingMode = Literal["plan", "ask", "code"]
PermissionMode = Literal["request_review", "auto", "turbo"]
SessionReasoningEffort = Literal["low", "medium", "high", "xhigh"]
ExecutionMode = Literal["individual", "orchestrator"]
SessionClientSource = Literal["web", "ide", "telegram"]


class CreateSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    model_profile: str | None = None
    model: str | None = None
    last_model_id: str | None = Field(default=None, min_length=1, max_length=256)
    mode: SessionMode | None = None
    execution_mode: ExecutionMode | None = None
    coding_mode: CodingMode | None = None
    client_source: SessionClientSource = "web"
    cwd: str | None = None
    workspace_path: str | None = None
    workspace_trusted: bool = True
    permission_mode: PermissionMode = "request_review"
    auto_apply_edits: bool = False
    reasoning_effort: SessionReasoningEffort = "high"


class RenameSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=120)
    mode: SessionMode | None = None
    execution_mode: ExecutionMode | None = None
    coding_mode: CodingMode | None = None
    model_profile: str | None = None
    model: str | None = None
    last_model_id: str | None = Field(default=None, min_length=1, max_length=256)
    workspace_path: str | None = None
    workspace_trusted: bool | None = None
    permission_mode: PermissionMode | None = None
    auto_apply_edits: bool | None = None
    reasoning_effort: SessionReasoningEffort | None = None

    @field_validator("title")
    @classmethod
    def _strip_non_empty(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("title must not be empty or whitespace-only")
        return cleaned

    @model_validator(mode="after")
    def _require_at_least_one_field(self) -> RenameSessionRequest:
        if (
            self.title is None
            and self.mode is None
            and self.execution_mode is None
            and self.coding_mode is None
            and self.model_profile is None
            and self.model is None
            and self.last_model_id is None
            and "workspace_path" not in self.model_fields_set
            and self.workspace_trusted is None
            and self.permission_mode is None
            and self.auto_apply_edits is None
            and self.reasoning_effort is None
        ):
            raise ValueError(
                "At least one of 'title', 'mode', 'execution_mode', 'coding_mode', "
                "'model_profile', 'model', 'last_model_id', 'workspace_path', "
                "'workspace_trusted', 'permission_mode', 'auto_apply_edits', or "
                "'reasoning_effort' must be provided"
            )
        return self


class DeleteSessionResponse(BaseModel):
    deleted: bool
    session_id: str


class SessionResponse(BaseModel):
    id: str
    title: str
    model_profile: str
    last_model_id: str | None = None
    last_model_available: bool = False
    mode: SessionMode = "solo"
    coding_mode: CodingMode | None = None
    client_source: SessionClientSource = "web"
    workspace_path: str | None = None
    workspace_exists: bool | None = None
    workspace_trusted: bool = True
    permission_mode: PermissionMode = "request_review"
    auto_apply_edits: bool = False
    reasoning_effort: SessionReasoningEffort = "high"
    pinned_skills: list[str] = Field(default_factory=list)
    created_at: str
    updated_at: str


class ToolTraceItem(BaseModel):
    call_id: str
    tool_name: str
    arguments: Any = None
    output: str | None = None
    tier: str
    decision: str
    duration_ms: int | None = None
    status: str


class SubagentRunResponse(BaseModel):
    id: str
    batch_id: str
    session_id: str
    slot_index: int
    role: str
    goal: str
    connectors: list[str] = Field(default_factory=list)
    model_profile: str = ""
    provider_id: str | None = None
    key_id: str | None = None
    key_label: str | None = None
    status: str
    pending_approval_id: str | None = None
    tool_trace: list[ToolTraceItem] = Field(default_factory=list)
    summary: str | None = None
    error: str | None = None
    duration_ms: int | None = None
    created_at: str
    updated_at: str


class SubagentBatchResponse(BaseModel):
    id: str
    session_id: str
    parent_turn_user_message_id: str | None = None
    coordinator_tool_call_id: str
    coordinator_model_profile: str
    status: str
    runs: list[SubagentRunResponse] = Field(default_factory=list)
    created_at: str
    updated_at: str


class SessionSubagentsResponse(BaseModel):
    session_id: str
    batches: list[SubagentBatchResponse] = Field(default_factory=list)


class MessageResponse(BaseModel):
    id: str
    session_id: str
    role: str
    content: str
    reasoning_content: str | None = None
    tool_calls_json: str | None = None
    tool_trace: list[ToolTraceItem] = Field(default_factory=list)
    attachments: list[str] = Field(default_factory=list)
    subagent_batches: list[SubagentBatchResponse] = Field(default_factory=list)
    stopped: bool = False
    duration_ms: int | None = None
    turn_diff_summary: TurnDiffSummaryResponse | None = None
    created_at: str


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1)
    model_profile: str | None = None
    reasoning_effort: Literal["low", "medium", "high", "xhigh", "off", "on"] | None = None
    mode: SessionMode | None = None
    attachments: list[str] = Field(default_factory=list, max_length=4)
    active_skills: list[str] = Field(default_factory=list, max_length=6)
    connectors: list[str] = Field(default_factory=list, max_length=8)
    workspace_trusted: bool | None = None


class ToolEventResponse(BaseModel):
    audit_id: str
    tool_name: str
    policy_tier: str
    decision: str
    approval_status: str | None = None
    result_summary: str | None = None
    error_text: str | None = None
    duration_ms: int | None = None


class ApprovalResponse(BaseModel):
    id: str
    audit_id: str
    session_id: str | None = None
    tool_name: str
    arguments_json: str
    policy_tier: str
    dry_run_preview: str | None = None
    status: str
    created_at: str
    resolved_at: str | None = None
    payload_sha256: str = ""
    payload_preview: dict[str, Any] = Field(default_factory=dict)
    requires_send_pin: bool = False
    consumed_at: str | None = None
    batch_id: str | None = None
    subagent_id: str | None = None
    subagent_role: str | None = None
    subagent_model: str | None = None


class ContextUsageResponse(BaseModel):
    prompt_tokens: int
    context_window: int
    fill_ratio: float
    auto_compact_threshold: float
    compaction_count: int
    last_compacted_at: str | None = None


class CompactionRecordResponse(BaseModel):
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


class SessionContextResponse(BaseModel):
    session_id: str
    context_usage: ContextUsageResponse
    compactions: list[CompactionRecordResponse] = Field(default_factory=list)


class SessionDetailResponse(SessionResponse):
    context_usage: ContextUsageResponse
    compactions: list[CompactionRecordResponse] = Field(default_factory=list)
    subagent_batches: list[SubagentBatchResponse] = Field(default_factory=list)


class CompactSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    focus: str | None = Field(default=None, max_length=500)
    keep_recent_turns: int = Field(default=4, ge=1, le=10)
    model_profile: str | None = None


class CompactSessionResponse(BaseModel):
    session_id: str
    compacted: bool
    reason: str
    compaction: CompactionRecordResponse | None = None
    context_usage: ContextUsageResponse
    tokens_before: int
    tokens_after: int
    messages_compacted: int
    tool_outputs_pruned: int


class ChatResponse(BaseModel):
    session_id: str
    status: Literal["running", "completed", "awaiting_approval", "paused", "stopped"]
    run_id: str | None = None
    pause_reason: str | None = None
    assistant_message: MessageResponse | None = None
    tool_events: list[ToolEventResponse]
    pending_approvals: list[ApprovalResponse]
    tool_trace: list[ToolTraceItem] = Field(default_factory=list)
    subagent_batches: list[SubagentBatchResponse] = Field(default_factory=list)
    compaction: CompactSessionResponse | None = None
    connector_warnings: list[str] = Field(default_factory=list)


class ActiveRunResponse(BaseModel):
    run_id: str
    session_id: str
    session_title: str | None = None
    resource_pool: str
    lane: Literal["local", "cloud"] = "local"
    workspace_path: str | None = None
    status: str
    started_at: str
    phase: str | None = None
    phase_detail: str | None = None
    pause_reason: str | None = None
    partial_content: str = ""
    partial_reasoning: str = ""
    tool_trace: list[ToolTraceItem] = Field(default_factory=list)


class SessionRunResponse(BaseModel):
    active: bool
    run_id: str | None = None
    session_id: str
    session_title: str | None = None
    resource_pool: str | None = None
    lane: Literal["local", "cloud"] | None = None
    workspace_path: str | None = None
    status: str = "idle"
    started_at: str | None = None
    finished_at: str | None = None
    phase: str | None = None
    phase_detail: str | None = None
    pause_reason: str | None = None
    partial_content: str = ""
    partial_reasoning: str = ""
    tool_trace: list[ToolTraceItem] = Field(default_factory=list)
    subagent_batches: list[dict[str, Any]] = Field(default_factory=list)
    events: list[dict[str, Any]] = Field(default_factory=list)


class StopRunResponse(BaseModel):
    ok: bool = True
    session_id: str
    stopped: bool
    status: str
    run_id: str | None = None
    assistant_message: MessageResponse | None = None


class EditImpactResponse(BaseModel):
    session_id: str
    message_id: str
    deleted_messages_count: int
    later_messages_count: int
    pending_approvals_count: int


class EditMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1)
    connectors: list[str] = Field(default_factory=list, max_length=8)
    model_profile: str | None = None
    reasoning_effort: Literal["low", "medium", "high", "xhigh", "off", "on"] | None = None
    mode: SessionMode | None = None

    @field_validator("content")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("content must not be empty or whitespace-only")
        return cleaned


class RegenerateMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model_profile: str | None = None
    reasoning_effort: Literal["low", "medium", "high", "xhigh", "off", "on"] | None = None
    mode: SessionMode | None = None


class ResolveApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal[
        "approved",
        "denied",
        "approve",
        "deny",
        "request_changes",
        "allow_once",
        "always_allow",
        "deny_once",
        "block",
    ]
    approved_by: str = Field(default="user", min_length=1, max_length=64)
    send_pin: str | None = Field(default=None, max_length=128)
    payload_sha256: str | None = Field(default=None, max_length=128)
    feedback: str | None = Field(default=None, max_length=4000)


class ExternalSendSecurityResponse(BaseModel):
    external_send_enabled: bool
    pin_configured: bool
    pin_updated_at: str | None = None
    failed_pin_attempts: int
    is_locked: bool
    locked_until: str | None = None
    retry_after_seconds: int
    polkit_available: bool


class ToggleExternalSendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool


class SetSendPinRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_pin: str = Field(min_length=1, max_length=128)
    current_pin: str | None = Field(default=None, max_length=128)


class PolkitResetSendPinRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_pin: str | None = Field(default=None, max_length=128)


class ResolveApprovalResponse(BaseModel):
    approval: ApprovalResponse
    assistant_message: MessageResponse | None = None
    result_summary: str | None = None
    error_text: str | None = None
    duration_ms: int | None = None
    status: Literal["running", "completed", "awaiting_approval", "paused", "stopped"] = "completed"
    run_id: str | None = None
    pause_reason: str | None = None
    pending_approvals: list[ApprovalResponse] = Field(default_factory=list)
    tool_trace: list[ToolTraceItem] = Field(default_factory=list)
    batch_id: str | None = None
    batch_status: str | None = None
    batch_remaining_approvals: int | None = None
    subagent_batches: list[SubagentBatchResponse] = Field(default_factory=list)


class AuditEventResponse(BaseModel):
    id: str
    session_id: str | None = None
    tool_name: str
    arguments_json: str
    policy_tier: str
    decision: str
    dry_run_preview: str | None = None
    approval_status: str | None = None
    approved_by: str | None = None
    result_summary: str | None = None
    error_text: str | None = None
    duration_ms: int | None = None
    created_at: str


class VisionInspectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=4096)
    prompt: str | None = Field(default=None, min_length=1, max_length=2000)
    dry_run: bool = False


class VisionInspectResponse(BaseModel):
    ok: bool
    status: Literal["completed", "approval_required", "preview"]
    policy_tier: str
    decision: str
    path: str
    mime_type: str
    size_bytes: int
    model_profile: str | None = None
    analysis: str | None = None
    usage: dict[str, Any] = Field(default_factory=dict)
    message: str | None = None


class PromptSectionResponse(BaseModel):
    key: str
    title: str
    description: str
    content: str
    default_content: str
    warn_on_edit: bool
    is_customized: bool
    is_overridden: bool = False
    group: Literal["core", "modes", "workers", "namespaces"] = "core"
    max_length: int = 4000
    full_content: str = ""
    compact_content: str = ""
    default_full: str = ""
    default_compact: str = ""
    is_overridden_full: bool = False
    is_overridden_compact: bool = False
    source_path: str = ""


class PromptSettingsResponse(BaseModel):
    sections: list[PromptSectionResponse]
    groups: dict[str, list[PromptSectionResponse]] = Field(default_factory=dict)
    total: int = 0
    composed_preview: str


class PromptPreviewResponse(BaseModel):
    tier: Literal["full", "compact"]
    family: Literal["flat", "markdown", "xml"]
    coding_mode: Literal["ask", "plan", "code"]
    static_core: str
    dynamic_suffix: str
    composed_prompt: str
    static_core_chars: int
    static_core_estimated_tokens: int


class UpdatePromptSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tier: Literal["full", "compact"] = "full"
    updates: dict[str, str] | None = None
    sections: dict[str, str] | None = None

    @model_validator(mode="after")
    def _validate_updates(self) -> UpdatePromptSettingsRequest:
        merged: dict[str, str] = {}
        if self.sections:
            merged.update(self.sections)
        if self.updates:
            merged.update(self.updates)
        if not merged:
            raise ValueError("updates (or legacy sections) must contain at least one prompt key")
        self.updates = merged
        return self


class ResetPromptSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    section_key: str | None = None
    section: str | None = None
    tier: Literal["full", "compact", "all"] = "all"

    def resolved_section_key(self) -> str | None:
        return self.section_key if self.section_key is not None else self.section


class UserProfileResponse(BaseModel):
    display_name: str
    preferred_model: str
    default_reasoning_effort: Literal["low", "medium", "high"]
    auto_episodic_summary: bool
    memory_enabled: bool = True


class UpdateUserProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str | None = None
    preferred_model: str | None = None
    default_reasoning_effort: Literal["low", "medium", "high"] | None = None
    auto_episodic_summary: bool | None = None
    memory_enabled: bool | None = None

    @field_validator("display_name")
    @classmethod
    def _validate_display_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) > 80:
            raise ValueError("display_name must be at most 80 characters")
        return cleaned


class SystemToolItem(BaseModel):
    canonical_name: str
    short_name: str
    server: str
    description: str
    tier: str
    decision: str
    requires_dry_run: bool
    category: str
    parameters_summary: str


class SystemToolServerGroup(BaseModel):
    server: str
    tool_count: int
    tools: list[SystemToolItem]


class SystemToolsResponse(BaseModel):
    servers: list[SystemToolServerGroup]
    total_tools: int
    tier_counts: dict[str, int]


class MemoryItemResponse(BaseModel):
    id: str
    memory_type: Literal["core", "semantic", "episodic", "procedural"]
    content: str
    tags: list[str]
    source: str
    session_id: str | None = None
    importance: int
    has_embedding: bool
    created_at: str
    updated_at: str
    last_accessed_at: str | None = None
    score: float | None = None
    retrieval_mode: str | None = None


class MemoryListResponse(BaseModel):
    memories: list[MemoryItemResponse]
    counts_by_type: dict[str, int]
    total: int


class CreateMemoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memory_type: Literal["core", "semantic", "episodic", "procedural"] = "semantic"
    content: str = Field(min_length=3, max_length=600)
    tags: list[str] = Field(default_factory=list, max_length=10)
    importance: int = Field(default=3, ge=1, le=5)


class UpdateMemoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memory_type: Literal["core", "semantic", "episodic", "procedural"] | None = None
    content: str | None = Field(default=None, min_length=3, max_length=600)
    tags: list[str] | None = Field(default=None, max_length=10)
    importance: int | None = Field(default=None, ge=1, le=5)


class DeleteMemoryResponse(BaseModel):
    deleted: bool
    memory_id: str


class SummarizeSessionResponse(BaseModel):
    session_id: str
    memory: MemoryItemResponse


class UploadImageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filename: str = Field(min_length=1, max_length=255)
    mime_type: Literal["image/png", "image/jpeg", "image/webp"]
    data_base64: str = Field(min_length=1, max_length=20_000_000)


class UploadImageResponse(BaseModel):
    filename: str
    path: str
    mime_type: Literal["image/png", "image/jpeg", "image/webp"]
    size_bytes: int
    url: str


class BackupDbInfo(BaseModel):
    filename: str
    size_bytes: int
    sha256: str
    integrity_check: str | None = None


class BackupItemResponse(BaseModel):
    name: str
    path: str
    created_at_utc: str | None = None
    total_size_bytes: int
    databases: list[BackupDbInfo] = Field(default_factory=list)
    manifest_valid: bool


class BackupListResponse(BaseModel):
    ok: bool = True
    count: int
    backups: list[BackupItemResponse]


class CreateBackupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    keep: int = Field(default=7, ge=1, le=50)


class CreateBackupResponse(BaseModel):
    ok: bool
    backup_dir: str
    created_at_utc: str
    databases: list[BackupDbInfo]
    kept_backups: list[str]
    pruned_backups: list[str]


class VerifyBackupResponse(BaseModel):
    ok: bool
    backup_name: str
    backup_dir: str
    created_at_utc: str | None = None
    verified_databases: list[BackupDbInfo] = Field(default_factory=list)
    error: str | None = None


class DeleteBackupResponse(BaseModel):
    ok: bool
    deleted: bool
    name: str
    reclaimed_bytes: int
    remaining_backups: list[str]


class CleanupItemResponse(BaseModel):
    category: str
    path: str
    relative_path: str
    size_bytes: int
    age_days: float
    kind: Literal["file", "dir"]
    deleted: bool


class CleanupCategorySummary(BaseModel):
    count: int
    size_bytes: int


class CleanupApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: int = Field(default=7, ge=0, le=365)


class CleanupResponse(BaseModel):
    ok: bool
    dry_run: bool
    days: float
    count: int
    reclaimed_bytes: int
    items: list[CleanupItemResponse]
    summary_by_category: dict[str, CleanupCategorySummary] = Field(default_factory=dict)
    protected_paths: list[str] = Field(default_factory=list)
    skipped_referenced_uploads: int = 0
    skipped_referenced_workspace_assets: int = 0
    db_stats: dict[str, Any] = Field(default_factory=dict)


class SqliteCheckpointResponse(BaseModel):
    ok: bool
    busy: int
    log_frames: int
    checkpointed_frames: int
    wal_bytes_before: int
    wal_bytes_after: int


class ServiceLogsResponse(BaseModel):
    service: str
    unit: str
    lines: int
    log_text: str


class DoctorCheckItem(BaseModel):
    name: str
    status: Literal["pass", "warn", "fail"]
    summary: str
    details: dict[str, Any] = Field(default_factory=dict)


class OpsDoctorResponse(BaseModel):
    overall_status: Literal["pass", "warn", "fail"]
    timestamp_utc: str
    runtime_dir: str
    checks: list[DoctorCheckItem]


class OpsStatusResponse(BaseModel):
    ok: bool = True
    runtime_dir: str
    databases: dict[str, Any]
    directories: dict[str, Any]
    backups_summary: dict[str, Any]
    backups: list[BackupItemResponse]
    daemon_token: dict[str, Any]
    audit_running: bool


class AuditJobResponse(BaseModel):
    status: Literal["idle", "running", "passed", "failed"]
    job_id: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    duration_ms: int | None = None
    exit_code: int | None = None
    output_lines: list[str] = Field(default_factory=list)


class SkillWarningResponse(BaseModel):
    code: str
    message: str
    skill_name: str | None = None
    path: str | None = None


class AgentsMdSummaryResponse(BaseModel):
    exists: bool
    path: str
    status: Literal[
        "loaded",
        "missing",
        "skipped_untrusted",
        "blocked_symlink",
        "blocked_protected",
        "invalid_encoding",
    ]
    mode: Literal["full", "heading_map"] | None = None
    chars: int = 0
    lines: int = 0
    est_tokens: int = 0
    budget_compact: int = AGENTS_MD_BUDGET_COMPACT
    budget_full: int = AGENTS_MD_BUDGET_FULL
    headings_count: int = 0
    warning: SkillWarningResponse | None = None


class SkillSummaryResponse(BaseModel):
    slug: str
    name: str
    description: str
    tags: list[str] = Field(default_factory=list)
    enabled: bool
    path: str
    references: list[str] = Field(default_factory=list)
    resources: list[str] = Field(default_factory=list)
    source: Literal["system", "workspace"] = "system"
    updated_at: str
    line_count: int
    char_count: int
    argument_hint: str = ""
    license: str = ""
    compatibility: str = ""
    parse_error: str | None = None
    revision: int = 0


class SkillDetailResponse(SkillSummaryResponse):
    body: str
    frontmatter: dict[str, Any] = Field(default_factory=dict)


class SkillListResponse(BaseModel):
    skills: list[SkillSummaryResponse]
    skills_dir: str
    revision: int
    total: int
    enabled_count: int
    warnings: list[SkillWarningResponse] = Field(default_factory=list)
    agents_md: AgentsMdSummaryResponse | None = None


class CreateSkillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=1024)
    body: str = Field(default="", max_length=65536)
    tags: list[str] = Field(default_factory=list, max_length=16)
    enabled: bool = True
    argument_hint: str = Field(default="", max_length=200)


class UpdateSkillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str | None = Field(default=None, min_length=1, max_length=1024)
    body: str | None = Field(default=None, max_length=65536)
    tags: list[str] | None = Field(default=None, max_length=16)
    enabled: bool | None = None
    argument_hint: str | None = Field(default=None, max_length=200)


class ToggleSkillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool


class DeleteSkillResponse(BaseModel):
    deleted: bool
    slug: str


class DataFileItemResponse(BaseModel):
    rel_path: str
    category: str
    file_type: str
    is_image: bool
    size_bytes: int
    mtime_ns: int
    sha256: str
    chunk_count: int
    char_count: int
    metadata: dict[str, Any] = Field(default_factory=dict)
    parse_error: str | None = None
    indexed_at: str


class DataFilesListResponse(BaseModel):
    data_dir: str
    total: int
    total_bytes: int
    counts_by_category: dict[str, int] = Field(default_factory=dict)
    files: list[DataFileItemResponse] = Field(default_factory=list)


class DataSearchHitResponse(BaseModel):
    rel_path: str
    category: str
    file_type: str
    is_image: bool
    chunk_index: int
    snippet: str
    score: float
    retrieval_mode: str


class DataSearchResponse(BaseModel):
    query: str
    retrieval_mode: str
    hits: list[DataSearchHitResponse] = Field(default_factory=list)


class DataReindexResponse(BaseModel):
    data_dir: str
    indexed: int
    skipped: int
    removed: int
    errors: int
    total: int
    total_bytes: int
    counts_by_category: dict[str, int] = Field(default_factory=dict)
    files: list[DataFileItemResponse] = Field(default_factory=list)


class DataDeleteResponse(BaseModel):
    deleted: bool
    rel_path: str


class WorkspaceAttachmentResponse(BaseModel):
    id: str
    session_id: str
    session_title: str | None = None
    filename: str
    rel_path: str
    abs_path: str
    file_type: str
    is_image: bool
    size_bytes: int
    char_count: int
    extracted_preview: str = ""
    parse_error: str | None = None
    created_at: str


class WorkspaceAttachmentsListResponse(BaseModel):
    attachments: list[WorkspaceAttachmentResponse] = Field(default_factory=list)
    total: int
    total_bytes: int


class DeleteWorkspaceAttachmentResponse(BaseModel):
    deleted: bool
    attachment_id: str
    session_id: str
    filename: str


class WorkspaceRepoResponse(BaseModel):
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
    linked_session_ids: list[str] = Field(default_factory=list)
    created_at: str
    updated_at: str


class WorkspaceReposListResponse(BaseModel):
    repos: list[WorkspaceRepoResponse] = Field(default_factory=list)
    total: int
    total_bytes: int


class CloneWorkspaceRepoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repo_url: str = Field(min_length=1, max_length=300)
    session_id: str | None = Field(default=None, min_length=1, max_length=120)
    full_clone: bool = False
    allow_private_auth: bool = False
    branch: str | None = Field(default=None, min_length=1, max_length=120)


class SessionWorkspaceResponse(BaseModel):
    session_id: str
    attachments: list[WorkspaceAttachmentResponse] = Field(default_factory=list)
    repos: list[WorkspaceRepoResponse] = Field(default_factory=list)


class DetachSessionRepoResponse(BaseModel):
    detached: bool
    session_id: str
    repo_id: str


class DeleteWorkspaceRepoResponse(BaseModel):
    deleted: bool
    repo_id: str
    slug: str


class UpdateSessionSkillsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pinned_skills: list[str] = Field(default_factory=list, max_length=10)


class SessionSkillsResponse(BaseModel):
    session_id: str
    pinned_skills: list[str] = Field(default_factory=list)


class ConnectorDescriptorResponse(BaseModel):
    id: str
    mention: str
    label: str
    kind: Literal["mcp", "builtin"]
    description: str
    requires_argument: bool = False
    argument_hint: str = ""
    tool_count: int = 0
    available: bool = True


class SlashCommandResponse(BaseModel):
    name: str
    command: str
    argument_hint: str
    description: str


class ConnectorsListResponse(BaseModel):
    connectors: list[ConnectorDescriptorResponse] = Field(default_factory=list)
    commands: list[SlashCommandResponse] = Field(default_factory=list)
    total: int
    mcp_count: int
    builtin_count: int


class ActivityItemResponse(BaseModel):
    id: str
    session_id: str | None = None
    session_title: str | None = None
    event_scope: str
    action_type: str
    tool_name: str
    target_resource: str = ""
    arguments_json: str
    policy_tier: str
    decision: str
    status: str
    dry_run_preview: str | None = None
    approval_status: str | None = None
    approved_by: str | None = None
    result_summary: str | None = None
    error_text: str | None = None
    duration_ms: int | None = None
    model_profile: str = ""
    created_at: str


class ActivitySessionOption(BaseModel):
    id: str
    title: str


class ActivityListResponse(BaseModel):
    items: list[ActivityItemResponse] = Field(default_factory=list)
    total: int
    limit: int
    offset: int
    scope: Literal["all", "agent_chat", "system_ops"]
    counts_by_action: dict[str, int] = Field(default_factory=dict)
    counts_by_scope: dict[str, int] = Field(default_factory=dict)
    sessions: list[ActivitySessionOption] = Field(default_factory=list)


class DeleteActivityEntryResponse(BaseModel):
    deleted: bool
    id: str


class DeleteActivityBulkResponse(BaseModel):
    deleted_count: int
    mode: Literal["range", "older_than_days"]
    scope: Literal["all", "agent_chat", "system_ops"]
    from_date: str | None = None
    to_date: str | None = None
    older_than_days: int | None = None
    cutoff_iso: str | None = None


class BuiltinExternalMcpStatusResponse(BaseModel):
    id: str
    label: str
    configured: bool
    connected: bool
    tool_count: int
    account_count: int = 0
    credentials_path: str
    setup_command: str


class CustomMcpServerResponse(BaseModel):
    id: str
    label: str
    description: str
    command: str
    args: list[str]
    cwd: str | None = None
    env_keys: list[str] = Field(default_factory=list)
    default_tier: CustomMcpDefaultTier
    untrusted_output: bool
    enabled: bool
    connected: bool
    tool_count: int
    tools: list[str] = Field(default_factory=list)
    last_error: str | None = None
    updated_at: str


class CustomMcpListResponse(BaseModel):
    servers: list[CustomMcpServerResponse] = Field(default_factory=list)
    builtin_external: list[BuiltinExternalMcpStatusResponse] = Field(default_factory=list)


class CreateCustomMcpRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=2, max_length=32)
    label: str | None = Field(default=None, max_length=80)
    description: str = Field(default="", max_length=500)
    command: str = Field(min_length=1, max_length=512)
    args: list[str] = Field(default_factory=list, max_length=32)
    cwd: str | None = Field(default=None, max_length=1024)
    env: dict[str, str] = Field(default_factory=dict)
    default_tier: CustomMcpDefaultTier = "tier_1_workspace_write"
    untrusted_output: bool = True
    enabled: bool = True


class UpdateCustomMcpRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(default=None, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    command: str | None = Field(default=None, min_length=1, max_length=512)
    args: list[str] | None = Field(default=None, max_length=32)
    cwd: str | None = Field(default=None, max_length=1024)
    clear_cwd: bool = False
    env: dict[str, str] | None = None
    replace_env: bool = False
    clear_env_keys: list[str] = Field(default_factory=list, max_length=64)
    default_tier: CustomMcpDefaultTier | None = None
    untrusted_output: bool | None = None
    enabled: bool | None = None


class DeleteCustomMcpResponse(BaseModel):
    deleted: bool
    id: str


class GoogleAccountResponse(BaseModel):
    id: str
    name: str
    email: str
    is_default: bool
    enabled: bool
    allow_writes: bool
    services: dict[str, bool]
    granted_scopes: list[str] = Field(default_factory=list)
    missing_services: list[str] = Field(default_factory=list)
    needs_reauth: bool = False
    health: Literal["active", "needs_reauth", "error"]
    last_error: str | None = None
    last_checked_at: str | None = None
    created_at: str
    updated_at: str


class GoogleMcpStatusResponse(BaseModel):
    client_secret_configured: bool
    client_id_hint: str | None = None
    connected: bool
    tool_count: int
    accounts: list[GoogleAccountResponse] = Field(default_factory=list)


class DeleteGoogleClientSecretResponse(BaseModel):
    deleted: bool
    client_secret_configured: bool = False
    client_id_hint: str | None = None


class StartGoogleOAuthRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: str | None = Field(default=None, max_length=64)
    id: str | None = Field(default=None, max_length=64)
    name: str = Field(default="", max_length=64)
    services: dict[str, bool] | None = None


class StartGoogleOAuthResponse(BaseModel):
    session_id: str
    auth_url: str
    expires_at: str
    redirect_uri: str


class GoogleOAuthStatusResponse(BaseModel):
    session_id: str
    status: Literal["pending", "completed", "error", "expired"]
    account_id: str | None = None
    account: GoogleAccountResponse | None = None
    error: str | None = None
    expires_at: str


class UpdateGoogleAccountRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=64)
    is_default: bool | None = None
    enabled: bool | None = None
    allow_writes: bool | None = None
    services: dict[str, bool] | None = None


class TestGoogleAccountResponse(BaseModel):
    ok: bool
    message: str
    account: GoogleAccountResponse


class DeleteGoogleAccountResponse(BaseModel):
    deleted: bool
    account_id: str
    revoked: bool
    connected: bool


class GitHubAccountResponse(BaseModel):
    id: str
    name: str
    username: str
    display_name: str | None = None
    token_type: Literal["pat_fine_grained", "pat_classic", "gh_cli", "oauth", "unknown"]
    scopes: list[str] = Field(default_factory=list)
    is_default: bool
    enabled: bool
    allow_writes: bool
    health: Literal["active", "needs_reauth", "error"]
    last_error: str | None = None
    last_checked_at: str | None = None
    created_at: str
    updated_at: str


class GitHubMcpStatusResponse(BaseModel):
    connected: bool
    tool_count: int
    gh_cli_available: bool
    accounts: list[GitHubAccountResponse] = Field(default_factory=list)


class CreateGitHubAccountRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(default=None, max_length=64)
    name: str = Field(default="", max_length=64)
    token: str = Field(min_length=1, max_length=512)


class ImportGitHubGhAccountRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(default=None, max_length=64)
    name: str = Field(default="", max_length=64)


class UpdateGitHubAccountRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=64)
    is_default: bool | None = None
    enabled: bool | None = None
    allow_writes: bool | None = None


class SwapGitHubTokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str | None = Field(default=None, max_length=512)
    from_gh: bool = False


class TestGitHubAccountResponse(BaseModel):
    ok: bool
    message: str
    account: GitHubAccountResponse


class DeleteGitHubAccountResponse(BaseModel):
    deleted: bool
    account_id: str
    connected: bool


class CloudProviderPresetResponse(BaseModel):
    id: str
    name: str
    adapter: Literal["openai_compatible", "anthropic"]
    base_url: str
    default_rpm_limit_enabled: bool
    default_rpm_limit: int
    default_pool: Literal["free", "paid"]
    default_redact_pii: bool
    default_anthropic_version: str
    optional_headers: list[str] = Field(default_factory=list)
    description: str = ""


class CloudPresetsResponse(BaseModel):
    presets: list[CloudProviderPresetResponse] = Field(default_factory=list)


class CloudApiKeyResponse(BaseModel):
    id: str
    label: str
    api_key_set: bool
    api_key_masked: str
    enabled: bool
    rpm_limit_enabled: bool
    rpm_limit: int
    rpd_limit_enabled: bool
    rpd_limit: int | None = None
    daily_quota_remaining: int | None = None
    quota_checked_at: str | None = None
    health_status: str = "healthy"
    last_error: str | None = None
    last_status_code: int | None = None
    last_error_at: str | None = None
    retry_after_seconds: int | None = None
    consecutive_failures: int = 0
    rpm_current: int = 0
    rpm_limit_effective: int | None = None


class CreateCloudApiKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(default=None, max_length=64)
    label: str | None = Field(default=None, max_length=80)
    api_key: str = Field(min_length=1, max_length=512)
    enabled: bool = True
    rpm_limit_enabled: bool | None = None
    rpm_limit: int | None = Field(default=None, ge=1, le=100000)
    rpd_limit_enabled: bool | None = None
    rpd_limit: int | None = Field(default=None, ge=1, le=10000000)


class UpdateCloudApiKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(default=None, min_length=1, max_length=80)
    api_key: str | None = Field(default=None, min_length=1, max_length=512)
    enabled: bool | None = None
    rpm_limit_enabled: bool | None = None
    rpm_limit: int | None = Field(default=None, ge=1, le=100000)
    rpd_limit_enabled: bool | None = None
    rpd_limit: int | None = Field(default=None, ge=1, le=10000000)
    clear_rpd_limit: bool = False


class DeleteCloudApiKeyResponse(BaseModel):
    deleted: bool
    provider_id: str
    key_id: str


class ResetCloudApiKeyResponse(BaseModel):
    ok: bool = True
    key: CloudApiKeyResponse


class CloudProviderResponse(BaseModel):
    id: str
    name: str
    preset: str
    adapter: Literal["openai_compatible", "anthropic"]
    base_url: str
    api_key_set: bool
    api_key_masked: str
    api_keys: list[CloudApiKeyResponse] = Field(default_factory=list)
    enabled: bool
    rpm_limit_enabled: bool
    rpm_limit: int
    rpd_limit_enabled: bool
    rpd_limit: int | None = None
    redact_pii: bool
    anthropic_version: str
    extra_headers: dict[str, str] = Field(default_factory=dict)
    catalog_pipeline: str = ""
    rpm_current: int = 0
    rpm_limit_effective: int | None = None
    created_at: str
    updated_at: str


class CreateCloudProviderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preset: str = "custom"
    id: str | None = Field(default=None, max_length=64)
    name: str | None = Field(default=None, max_length=120)
    adapter: Literal["openai_compatible", "anthropic"] | None = None
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, min_length=1, max_length=512)
    api_keys: list[CreateCloudApiKeyRequest] | None = None
    enabled: bool = True
    rpm_limit_enabled: bool | None = None
    rpm_limit: int | None = Field(default=None, ge=1, le=100000)
    rpd_limit_enabled: bool = False
    rpd_limit: int | None = Field(default=None, ge=1, le=10000000)
    redact_pii: bool | None = None
    anthropic_version: str | None = Field(default=None, max_length=32)
    extra_headers: dict[str, str] | None = None


class UpdateCloudProviderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    adapter: Literal["openai_compatible", "anthropic"] | None = None
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, min_length=1, max_length=512)
    enabled: bool | None = None
    rpm_limit_enabled: bool | None = None
    rpm_limit: int | None = Field(default=None, ge=1, le=100000)
    rpd_limit_enabled: bool | None = None
    rpd_limit: int | None = Field(default=None, ge=1, le=10000000)
    clear_rpd_limit: bool = False
    redact_pii: bool | None = None
    anthropic_version: str | None = Field(default=None, max_length=32)
    extra_headers: dict[str, str] | None = None


class DeleteCloudProviderResponse(BaseModel):
    deleted: bool
    provider_id: str
    removed_models: list[str] = Field(default_factory=list)


class CloudModelResponse(BaseModel):
    id: str
    provider_id: str
    display_name: str
    model_id: str
    pool: Literal["free", "paid"]
    priority: int
    enabled: bool
    context_window: int
    max_output_tokens: int
    input_cost_per_1m_usd: float
    output_cost_per_1m_usd: float
    supports_tools: bool
    supports_vision: bool
    allow_in_chat: bool
    allow_in_consult: bool
    capability: Literal["text", "text+vision"] = "text"
    supports_reasoning: bool = False
    quality_score: int = 50
    effective_quality_score: int = 50
    reliability_penalty: int = 0
    reliability_sample_count: int = 0
    reliability_success_rate: float | None = None
    is_meta_router: bool = False
    provider_may_log: bool = False
    deprecated: bool = False
    deprecated_at: str | None = None
    source: Literal["discovered", "manual"] = "manual"
    metadata_source: CloudMetadataSource = "manual"
    priority_override: bool = False
    user_overridden_score: bool = False
    auto_quality_score: int = 50
    temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
    health_status: str = "healthy"
    last_error: str | None = None
    last_status_code: int | None = None
    last_error_at: str | None = None
    retry_after_seconds: int | None = None
    consecutive_failures: int = 0
    rpm_current: int = 0
    rpm_limit: int | None = None
    created_at: str
    updated_at: str


class CreateCloudModelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_id: str = Field(min_length=1, max_length=64)
    model_id: str = Field(min_length=1, max_length=200)
    display_name: str | None = Field(default=None, max_length=160)
    model_key: str | None = Field(default=None, max_length=96)
    pool: Literal["free", "paid"] | None = None
    priority: int | None = Field(default=None, ge=0, le=100000)
    enabled: bool = True
    context_window: int = Field(default=128000, ge=1024, le=4000000)
    max_output_tokens: int = Field(default=4096, ge=1, le=512000)
    input_cost_per_1m_usd: float = Field(default=0.0, ge=0.0)
    output_cost_per_1m_usd: float = Field(default=0.0, ge=0.0)
    supports_tools: bool = True
    supports_vision: bool = False
    allow_in_chat: bool = True
    allow_in_consult: bool = True
    capability: Literal["text", "text+vision"] | None = None
    supports_reasoning: bool = False
    quality_score: int = Field(default=50, ge=0, le=100)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    top_p: float | None = Field(default=None, gt=0.0, le=1.0)
    top_k: int | None = Field(default=None, ge=1, le=1000)


class UpdateCloudModelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, min_length=1, max_length=160)
    model_id: str | None = Field(default=None, min_length=1, max_length=200)
    pool: Literal["free", "paid"] | None = None
    priority: int | None = Field(default=None, ge=1, le=999)
    enabled: bool | None = None
    context_window: int | None = Field(default=None, ge=1024, le=4000000)
    max_output_tokens: int | None = Field(default=None, ge=1, le=512000)
    input_cost_per_1m_usd: float | None = Field(default=None, ge=0.0)
    output_cost_per_1m_usd: float | None = Field(default=None, ge=0.0)
    supports_tools: bool | None = None
    supports_vision: bool | None = None
    allow_in_chat: bool | None = None
    allow_in_consult: bool | None = None
    capability: Literal["text", "text+vision"] | None = None
    supports_reasoning: bool | None = None
    quality_score: int | None = Field(default=None, ge=1, le=100)
    reset_score_override: bool = False
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    top_p: float | None = Field(default=None, gt=0.0, le=1.0)
    top_k: int | None = Field(default=None, ge=1, le=1000)


class DeleteCloudModelResponse(BaseModel):
    deleted: bool
    model_slug: str


class TestCloudModelResponse(BaseModel):
    ok: bool
    status_code: int | None = None
    latency_ms: int
    error: str | None = None
    model: CloudModelResponse


class ResetCloudModelResponse(BaseModel):
    ok: bool = True
    model: CloudModelResponse


class CloudSyncSettingsResponse(BaseModel):
    auto_sync_interval_hours: int = 6
    last_sync_at: str | None = None


class UpdateCloudSyncSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auto_sync_interval_hours: Literal[0, 1, 6, 12, 24]


class CloudSyncProviderResponse(BaseModel):
    provider_id: str
    added: int = 0
    updated: int = 0
    deprecated: int = 0
    quota_checked: bool = False
    error: str | None = None


class CloudSyncAllResponse(BaseModel):
    results: list[CloudSyncProviderResponse] = Field(default_factory=list)
    total_added: int = 0
    total_updated: int = 0
    total_deprecated: int = 0
    last_sync_at: str | None = None


class PruneDeprecatedModelsResponse(BaseModel):
    pruned_count: int
    pruned_slugs: list[str] = Field(default_factory=list)


class CloudBudgetResponse(BaseModel):
    daily_usd_cap: float
    daily_token_cap: int
    auto_spillover_to_paid: bool


class UpdateCloudBudgetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    daily_usd_cap: float | None = Field(default=None, ge=0.0)
    daily_token_cap: int | None = Field(default=None, ge=0)
    auto_spillover_to_paid: bool | None = None


class CloudPoolTotalsResponse(BaseModel):
    utc_date: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    total_cost_usd: float
    request_count: int
    success_count: int
    error_count: int


class CloudTodayUsageResponse(BaseModel):
    utc_date: str
    free: CloudPoolTotalsResponse
    paid: CloudPoolTotalsResponse
    remaining_paid_usd: float
    remaining_paid_tokens: int


class ModelsDevCacheSummaryResponse(BaseModel):
    available: bool = False
    fetched_at: str | None = None
    provider_count: int = 0
    model_count: int = 0


class CloudOverviewResponse(BaseModel):
    providers: list[CloudProviderResponse] = Field(default_factory=list)
    models: list[CloudModelResponse] = Field(default_factory=list)
    budgets: CloudBudgetResponse
    sync_settings: CloudSyncSettingsResponse = Field(default_factory=CloudSyncSettingsResponse)
    models_dev_cache: ModelsDevCacheSummaryResponse = Field(
        default_factory=ModelsDevCacheSummaryResponse
    )
    paid_within_budget: bool
    today_usage: CloudTodayUsageResponse


class CloudUsageEntryResponse(BaseModel):
    id: str
    created_at: str
    caller: str
    session_id: str | None = None
    provider_id: str
    model_slug: str
    upstream_model_id: str
    pool: str
    prompt_tokens: int
    completion_tokens: int
    estimated_cost_usd: float
    status: str
    latency_ms: int | None = None
    pii_redacted: bool
    error_summary: str | None = None
    key_id: str | None = None
    key_label: str | None = None


class CloudDailyBreakdownItem(BaseModel):
    utc_date: str
    pool: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    total_cost_usd: float
    request_count: int


class CloudUsageResponse(BaseModel):
    days: int
    today: CloudTodayUsageResponse
    daily_breakdown: list[CloudDailyBreakdownItem] = Field(default_factory=list)
    entries: list[CloudUsageEntryResponse] = Field(default_factory=list)


class WebLlmProviderStatusResponse(BaseModel):
    id: Literal["gemini", "chatgpt"]
    label: str
    url: str
    enabled: bool
    status: Literal["healthy", "needs_human_login", "cooling_down", "disabled"]
    last_error: str | None = None
    last_error_at: str | None = None
    retry_after_seconds: int | None = None


class WebLlmStatusResponse(BaseModel):
    enabled: bool
    default_provider: Literal["gemini", "chatgpt"]
    idle_close_seconds: int
    max_concurrent_tabs: int
    redact_pii: bool
    engine: str = "agent-browser"
    chrome_installed: bool
    chrome_path: str | None = None
    chrome_initialized: bool
    browser_open: bool
    active_tabs: int
    profile_path: str
    providers: dict[str, WebLlmProviderStatusResponse] = Field(default_factory=dict)


class UpdateWebLlmProviderPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None


class UpdateWebLlmSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    default_provider: Literal["gemini", "chatgpt"] | None = None
    idle_close_seconds: int | None = Field(default=None, ge=15, le=3600)
    max_concurrent_tabs: int | None = Field(default=None, ge=1, le=8)
    redact_pii: bool | None = None
    providers: dict[str, UpdateWebLlmProviderPatch] | None = None


class WebLlmOpenSignInRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    site: Literal["gemini", "chatgpt"] | None = None


class WebLlmSignInResponse(BaseModel):
    ok: bool = True
    message: str = ""
    chrome_path: str | None = None
    status: WebLlmStatusResponse


class WebLlmFocusResponse(BaseModel):
    ok: bool = True
    focused: bool
    status: WebLlmStatusResponse


class WebLlmResumeProviderResponse(BaseModel):
    ok: bool = True
    provider: WebLlmProviderStatusResponse
    status: WebLlmStatusResponse


class WebLlmTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    close_browser_after: bool = True


class WebLlmTestResponse(BaseModel):
    ok: bool
    site: Literal["gemini", "chatgpt"] | str | None = None
    latency_ms: int
    snippet: str = ""
    failover_attempts: list[str] = Field(default_factory=list)
    error: str | None = None
    status: WebLlmStatusResponse


class BrowserProfileItemResponse(BaseModel):
    id: Literal["web_llm", "browser_mcp"]
    label: str
    path: str
    exists: bool
    total_bytes: int
    cache_bytes: int
    is_active: bool


class BrowserProfilesListResponse(BaseModel):
    profiles: list[BrowserProfileItemResponse] = Field(default_factory=list)


class ClearBrowserProfileCacheResponse(BaseModel):
    ok: bool = True
    profile_id: Literal["web_llm", "browser_mcp"]
    cleared_bytes: int
    remaining_bytes: int


class ResetBrowserProfileDataResponse(BaseModel):
    ok: bool = True
    profile_id: Literal["web_llm", "browser_mcp"]
    cleared_bytes: int


class ActionGuardrailsResponse(BaseModel):
    confirm_uploads: bool = True
    confirm_downloads: bool = True
    confirm_auth_or_checkout_submits: bool = True


class ActionGuardrailsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm_uploads: bool | None = None
    confirm_downloads: bool | None = None
    confirm_auth_or_checkout_submits: bool | None = None


class BrowserActiveRunSummary(BaseModel):
    run_id: str
    session_id: str | None = None
    status: str
    steps_completed: int
    step_limit: int
    current_url: str = ""
    summary: str = ""


class BrowserPolicySummary(BaseModel):
    allowlist_count: int
    blocklist_count: int
    history_count: int


class BrowserStatusResponse(BaseModel):
    ready: bool
    error: str | None = None
    binary_available: bool
    binary_path: str | None = None
    chrome_installed: bool
    chrome_path: str | None = None
    profile_mode: Literal["isolated", "attach"]
    headless: bool
    idle_close_seconds: int
    step_checkpoint: int
    max_identical_failures: int
    action_guardrails: ActionGuardrailsResponse
    browser_open: bool
    session_name: str
    profile_path: str
    active_tabs: list[dict[str, Any]] = Field(default_factory=list)
    active_run: BrowserActiveRunSummary | None = None
    policy_summary: BrowserPolicySummary


class UpdateBrowserSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    headless: bool | None = None
    profile_mode: Literal["isolated", "attach"] | None = None
    idle_close_seconds: int | None = Field(default=None, ge=0, le=86400)
    step_checkpoint: int | None = Field(default=None, ge=1, le=500)
    max_identical_failures: int | None = Field(default=None, ge=1, le=50)
    action_guardrails: ActionGuardrailsPatch | None = None


class BrowserDomainHistoryItemResponse(BaseModel):
    domain: str
    first_visited_at: str
    last_visited_at: str
    visit_count: int
    last_url: str
    last_mode: str
    last_decision: str


class BrowserPolicyResponse(BaseModel):
    ok: bool = True
    allowlist: list[str] = Field(default_factory=list)
    blocklist: list[str] = Field(default_factory=list)
    history: list[BrowserDomainHistoryItemResponse] = Field(default_factory=list)
    action_guardrails: ActionGuardrailsResponse


class BrowserDomainRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domain: str = Field(min_length=1, max_length=512)


class BrowserHistoryDeleteResponse(BaseModel):
    ok: bool = True
    deleted: bool | None = None
    deleted_count: int | None = None
    domain: str | None = None


class BrowserCloseResponse(BaseModel):
    ok: bool = True
    closed: bool
    status: BrowserStatusResponse


class BrowserDoctorRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_live_check: bool = True


class BrowserDoctorResponse(BaseModel):
    ok: bool
    binary_check: dict[str, Any]
    chrome_check: dict[str, Any]
    live_snapshot_check: dict[str, Any]
    status: BrowserStatusResponse


class BrowserContinueRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    extra_steps: int | None = Field(default=None, ge=1, le=100)


class BrowserRunActionResponse(BaseModel):
    ok: bool = True
    run_id: str
    status: str
    steps_completed: int
    step_limit: int
    current_url: str = ""
    summary: str = ""
    error: str | None = None
    repeated_failure: dict[str, Any] | None = None
    run_allowed_domains: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Phase 14B: Coding & Orchestrator Settings Schemas
# ---------------------------------------------------------------------------


class CodingPolicyResponse(BaseModel):
    allowed_directories: list[str] = Field(default_factory=list)
    protected_directories: list[str] = Field(default_factory=list)
    block_git_hooks_write: bool = True
    allowed_commands: list[str] = Field(default_factory=list)
    blocked_commands: list[str] = Field(default_factory=list)
    sandbox_enabled: bool = True
    sandbox_network_enabled: bool = True
    default_coding_mode: CodingMode = "ask"
    default_permission_mode: PermissionMode = "request_review"
    default_auto_apply_edits: bool = False


class UpdateCodingPolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allowed_directories: list[str] | None = None
    allowed_commands: list[str] | None = None
    blocked_commands: list[str] | None = None
    sandbox_enabled: bool | None = None
    sandbox_network_enabled: bool | None = None
    default_coding_mode: CodingMode | None = None
    default_permission_mode: PermissionMode | None = None
    default_auto_apply_edits: bool | None = None


class UpdateProtectedCodingPolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm_protected_override: bool
    confirmation_text: str = Field(min_length=1, max_length=200)
    protected_directories: list[str] | None = None
    block_git_hooks_write: bool | None = None


class CodingCommandHistoryItemResponse(BaseModel):
    id: int
    command: str
    cwd: str
    exit_code: int
    duration_ms: int
    decision: str
    sandboxed: bool
    created_at: str


class CodingHistoryListResponse(BaseModel):
    entries: list[CodingCommandHistoryItemResponse] = Field(default_factory=list)


class CodingHistoryDeleteResponse(BaseModel):
    ok: bool = True
    deleted: int


class CodingStagedChangeResponse(BaseModel):
    change_id: str
    run_id: str
    session_id: str | None = None
    path: str
    rel_path: str = ""
    operation: Literal["create", "edit", "write"]
    existed_before: bool
    sha256_before: str | None = None
    sha256_after: str
    unified_diff: str
    additions: int = 0
    deletions: int = 0
    created_at: str


class CodingChangesListResponse(BaseModel):
    changes: list[CodingStagedChangeResponse] = Field(default_factory=list)


class UnreviewedFileChangeResponse(BaseModel):
    session_id: str
    path: str
    canonical_path: str
    rel_path: str
    status: Literal["created", "modified", "deleted"]
    existed_before: bool
    sha256_before: str | None = None
    additions: int = 0
    deletions: int = 0
    first_turn_id: str | None = None
    last_turn_id: str | None = None
    updated_at: float


class TurnDiffFileItem(BaseModel):
    path: str
    rel_path: str
    status: Literal["created", "modified", "deleted"]
    additions: int = 0
    deletions: int = 0
    diff_preview: str = ""


class TurnDiffSummaryResponse(BaseModel):
    id: str
    session_id: str
    message_id: str | None = None
    turn_id: str
    total_files: int
    total_additions: int
    total_deletions: int
    files: list[TurnDiffFileItem] = Field(default_factory=list)
    created_at: float
    expires_at: float


class SessionChangesResponse(BaseModel):
    session_id: str
    unreviewed_files: list[UnreviewedFileChangeResponse] = Field(default_factory=list)
    staged_changes: list[CodingStagedChangeResponse] = Field(default_factory=list)
    turn_summaries: list[TurnDiffSummaryResponse] = Field(default_factory=list)


class SessionChangeDiffResponse(BaseModel):
    session_id: str
    path: str
    rel_path: str
    source: Literal["unreviewed", "staged", "summary"]
    status: Literal["created", "modified", "deleted"]
    existed_before: bool
    content_before: str | None = None
    content_after: str | None = None
    unified_diff: str
    additions: int = 0
    deletions: int = 0


class SessionChangesActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paths: list[str] = Field(default_factory=list)


class SessionChangesActionResponse(BaseModel):
    ok: bool = True
    action: Literal["keep", "undo"]
    affected_paths: list[str] = Field(default_factory=list)
    restored_paths: list[str] = Field(default_factory=list)
    removed_paths: list[str] = Field(default_factory=list)
    remaining_count: int = 0


class CodingRevertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    force: bool = False


class CodingCacheClearResponse(BaseModel):
    ok: bool = True
    removed_entries: int


class CodingCheckpointFileResponse(BaseModel):
    path: str
    existed: bool
    pre_sha256: str | None = None
    post_sha256: str | None = None


class CodingCheckpointResponse(BaseModel):
    turn_id: str
    session_id: str
    created_at: str
    restored_at: str | None = None
    files: list[CodingCheckpointFileResponse] = Field(default_factory=list)


class CodingCheckpointsListResponse(BaseModel):
    checkpoints: list[CodingCheckpointResponse] = Field(default_factory=list)


class CodingCheckpointRestoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(min_length=1, max_length=128)
    force: bool = False


class CodingCheckpointRestoreResponse(BaseModel):
    ok: bool = True
    turn_id: str
    restored_files: list[str] = Field(default_factory=list)
    removed_files: list[str] = Field(default_factory=list)


class GenerateCommitMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repo_path: str | None = None
    session_id: str | None = None
    model_id: str | None = None


class GenerateCommitMessageResponse(BaseModel):
    message: str
    model_id: str
    staged_files: list[str] = Field(default_factory=list)
    repo_path: str


class OrchestratorSettingsResponse(BaseModel):
    default_execution_mode: ExecutionMode = "individual"
    custom_subagent_models_enabled: bool = False
    subagent_model_pool: list[str] = Field(default_factory=list)


class UpdateOrchestratorSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_execution_mode: ExecutionMode | None = None
    custom_subagent_models_enabled: bool | None = None
    subagent_model_pool: list[str] | None = None


AutomationKind = Literal["task", "workflow"]
AutomationScheduleType = Literal["manual", "once", "interval", "cron"]
AutomationApprovalPolicy = Literal[
    "read_only_safe", "pause_and_notify", "scoped_workspace_auto_apply"
]
AutomationMode = Literal["single", "orchestrator"]
AutomationStepErrorPolicy = Literal["stop", "continue", "retry"]


class AutomationStepSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=32000)
    depends_on: list[str] = Field(default_factory=list)
    model: str | None = Field(default=None, max_length=256)
    reasoning_effort: SessionReasoningEffort | None = None
    mode: AutomationMode | None = None
    coding_mode: CodingMode | None = None
    workspace_path: str | None = Field(default=None, max_length=1024)
    on_error: AutomationStepErrorPolicy = "stop"
    max_retries: int = Field(default=0, ge=0, le=3)


class CreateAutomationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=2000)
    kind: AutomationKind = "task"
    enabled: bool = True
    schedule_type: AutomationScheduleType = "manual"
    schedule_expr: str | None = Field(default=None, max_length=256)
    timezone: str = Field(default="Asia/Kolkata", min_length=1, max_length=64)
    catch_up_missed: bool = False
    approval_policy: AutomationApprovalPolicy = "read_only_safe"
    approval_timeout_s: int = Field(default=21600, ge=1, le=604800)
    default_model: str | None = Field(default=None, max_length=256)
    default_reasoning_effort: SessionReasoningEffort = "high"
    default_mode: AutomationMode = "single"
    default_coding_mode: CodingMode = "ask"
    default_workspace_path: str | None = Field(default=None, max_length=1024)
    steps: list[AutomationStepSpec] = Field(min_length=1, max_length=32)
    save_to_history: bool = True
    notify_telegram: bool = True
    notify_desktop: bool = True
    on_complete_automation_id: str | None = Field(default=None, max_length=128)


class UpdateAutomationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=2000)
    kind: AutomationKind | None = None
    enabled: bool | None = None
    schedule_type: AutomationScheduleType | None = None
    schedule_expr: str | None = Field(default=None, max_length=256)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    catch_up_missed: bool | None = None
    approval_policy: AutomationApprovalPolicy | None = None
    approval_timeout_s: int | None = Field(default=None, ge=1, le=604800)
    default_model: str | None = Field(default=None, max_length=256)
    default_reasoning_effort: SessionReasoningEffort | None = None
    default_mode: AutomationMode | None = None
    default_coding_mode: CodingMode | None = None
    default_workspace_path: str | None = Field(default=None, max_length=1024)
    steps: list[AutomationStepSpec] | None = Field(default=None, min_length=1, max_length=32)
    save_to_history: bool | None = None
    notify_telegram: bool | None = None
    notify_desktop: bool | None = None
    on_complete_automation_id: str | None = Field(default=None, max_length=128)


class AutomationStepRunResponse(BaseModel):
    id: str
    run_id: str
    step_id: str
    step_name: str
    step_index: int
    status: str
    lane: str | None = None
    model_used: str | None = None
    attempt: int = 1
    rendered_prompt: str = ""
    output_text: str = ""
    error: str | None = None
    started_at: float | None = None
    finished_at: float | None = None
    expires_at: float


class AutomationRunResponse(BaseModel):
    id: str
    automation_id: str
    trigger_type: str
    status: str
    session_id: str | None = None
    promoted_to_chat: bool = False
    summary: str = ""
    error: str | None = None
    started_at: float
    finished_at: float | None = None
    expires_at: float
    steps: list[AutomationStepRunResponse] = Field(default_factory=list)


class AutomationResponse(BaseModel):
    id: str
    name: str
    description: str
    kind: AutomationKind
    enabled: bool
    schedule_type: AutomationScheduleType
    schedule_expr: str | None = None
    timezone: str
    catch_up_missed: bool
    approval_policy: AutomationApprovalPolicy
    approval_timeout_s: int
    default_model: str | None = None
    default_reasoning_effort: SessionReasoningEffort
    default_mode: AutomationMode
    default_coding_mode: CodingMode
    default_workspace_path: str | None = None
    steps: list[dict[str, Any]] = Field(default_factory=list)
    save_to_history: bool
    notify_telegram: bool
    notify_desktop: bool
    on_complete_automation_id: str | None = None
    next_run_at: float | None = None
    last_run_at: float | None = None
    last_status: str | None = None
    active_run_id: str | None = None
    created_at: float
    updated_at: float


class AutomationDetailResponse(BaseModel):
    automation: AutomationResponse
    recent_runs: list[AutomationRunResponse] = Field(default_factory=list)


class TriggerAutomationRunResponse(BaseModel):
    run_id: str
    automation_id: str
    status: str
    session_id: str | None = None


class StopAutomationRunResponse(BaseModel):
    stopped: bool
    run_id: str
    status: str


class ContinueInChatResponse(BaseModel):
    session_id: str
    session: SessionResponse


class DeleteAutomationResponse(BaseModel):
    deleted: bool
    automation_id: str


class AutomationTemplateResponse(BaseModel):
    id: str
    name: str
    description: str
    kind: AutomationKind
    schedule_type: AutomationScheduleType
    schedule_expr: str | None = None
    timezone: str
    approval_policy: AutomationApprovalPolicy
    default_coding_mode: CodingMode
    default_reasoning_effort: SessionReasoningEffort
    steps: list[dict[str, Any]] = Field(default_factory=list)
