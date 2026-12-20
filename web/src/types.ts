export type ReasoningEffort = "low" | "medium" | "high";
export type ThinkingMode = "effort" | "toggle" | "none";
export type ThinkingLevel = "low" | "medium" | "high" | "off" | "on";

export interface HealthResponse {
  status: string;
  daemon_host: string;
  daemon_port: number;
  db_path: string;
  llm_base_url: string;
  llm_reachable: boolean;
  mcp_servers: Record<string, number>;
}

export type CloudModelCapability = "text" | "text+vision";
export type CloudModelSource = "discovered" | "manual";
export type CloudMetadataSource =
  | "openrouter_api"
  | "gemini_api"
  | "ngc_catalog"
  | "models_dev"
  | "heuristic"
  | "manual";

export interface ModelProfileSummary {
  name: string;
  model: string;
  temperature: number;
  top_p: number;
  top_k: number;
  min_p: number;
  repeat_penalty: number;
  presence_penalty: number;
  reasoning_effort: ReasoningEffort | null;
  enable_thinking: boolean | null;
  display_name?: string;
  parameter_size?: string;
  short_label?: string;
  supports_reasoning_effort?: boolean;
  reasoning_efforts?: ReasoningEffort[];
  default_reasoning_effort?: ReasoningEffort | null;
  thinking_mode?: ThinkingMode;
  thinking_options?: ThinkingLevel[];
  default_thinking?: ThinkingLevel | null;
  context_window?: number;
  supports_vision?: boolean;
  supports_tools?: boolean;
  supports_parallel_tool_calls?: boolean;
  resource_pool?: string;
  hidden_in_selector?: boolean;
  is_cloud?: boolean;
  provider_id?: string | null;
  pool?: CloudPoolKind | null;
  health_status?: CloudHealthStatus | string | null;
  capability?: CloudModelCapability | null;
  quality_score?: number | null;
  effective_quality_score?: number | null;
  reliability_penalty?: number;
  reliability_sample_count?: number;
  reliability_success_rate?: number | null;
  user_overridden_score?: boolean;
  auto_quality_score?: number | null;
  metadata_source?: CloudMetadataSource | null;
  is_meta_router?: boolean;
  provider_may_log?: boolean;
  supports_reasoning?: boolean;
  deprecated?: boolean;
  source?: CloudModelSource | null;
}

export type SessionMode = "solo" | "orchestrator";
export type CodingMode = "plan" | "ask" | "code";
export type ExecutionMode = "individual" | "orchestrator";
export type SessionClientSource = "web" | "ide" | "telegram";

export interface CreateSessionRequest {
  title: string;
  model_profile?: string | null;
  last_model_id?: string | null;
  mode?: SessionMode;
  coding_mode?: CodingMode | null;
}

export interface RenameSessionRequest {
  title?: string | null;
  last_model_id?: string | null;
  mode?: SessionMode | null;
  coding_mode?: CodingMode | null;
}

export interface UpdateSessionRequest {
  title?: string | null;
  last_model_id?: string | null;
  mode?: SessionMode | null;
  coding_mode?: CodingMode | null;
}

export interface DeleteSessionResponse {
  deleted: boolean;
  session_id: string;
}

export interface SessionResponse {
  id: string;
  title: string;
  model_profile: string;
  last_model_id?: string | null;
  last_model_available?: boolean | null;
  mode?: SessionMode;
  coding_mode?: CodingMode | null;
  client_source?: SessionClientSource;
  pinned_skills?: string[];
  created_at: string;
  updated_at: string;
}

export interface ToolTraceItem {
  call_id: string;
  tool_name: string;
  arguments: unknown;
  output: string | null;
  tier: string;
  decision: string;
  duration_ms: number | null;
  status: string;
}

export type SubagentRunStatus =
  | "queued"
  | "running"
  | "awaiting_approval"
  | "completed"
  | "denied"
  | "failed"
  | "cancelled";

export interface SubagentRunResponse {
  id: string;
  batch_id: string;
  session_id: string;
  slot_index: number;
  role: string;
  goal: string;
  connectors: string[];
  model_profile: string;
  provider_id: string | null;
  key_id: string | null;
  key_label: string | null;
  status: SubagentRunStatus | string;
  pending_approval_id: string | null;
  tool_trace: ToolTraceItem[];
  summary: string | null;
  error: string | null;
  duration_ms: number | null;
  created_at: string;
  updated_at: string;
}

export interface SubagentBatchResponse {
  id: string;
  session_id: string;
  parent_turn_user_message_id: string | null;
  coordinator_tool_call_id: string;
  coordinator_model_profile: string;
  status: string;
  runs: SubagentRunResponse[];
  created_at: string;
  updated_at: string;
}

export interface SessionSubagentsResponse {
  session_id: string;
  batches: SubagentBatchResponse[];
}

export interface LiveSubagentRunSnapshot {
  subagent_id: string;
  slot_index: number | null;
  role: string | null;
  goal?: string | null;
  connectors?: string[];
  model?: string | null;
  provider_id?: string | null;
  key_id?: string | null;
  key_label?: string | null;
  status: string | null;
  pending_approval_id?: string | null;
  summary?: string | null;
  error?: string | null;
  duration_ms?: number | null;
  tool_trace?: ToolTraceItem[];
}

export interface LiveSubagentBatchSnapshot {
  batch_id: string;
  status: string;
  runs: LiveSubagentRunSnapshot[];
}

export interface MessageResponse {
  id: string;
  session_id: string;
  role: string;
  content: string;
  reasoning_content: string | null;
  tool_calls_json: string | null;
  tool_trace?: ToolTraceItem[];
  attachments?: string[];
  subagent_batches?: SubagentBatchResponse[];
  stopped?: boolean;
  created_at: string;
}

export interface ChatRequest {
  content: string;
  model_profile?: string | null;
  reasoning_effort?: ThinkingLevel | null;
  mode?: SessionMode | null;
  attachments?: string[];
  active_skills?: string[];
  connectors?: string[];
}

export interface ToolEventResponse {
  audit_id: string;
  tool_name: string;
  policy_tier: string;
  decision: string;
  approval_status: string | null;
  result_summary: string | null;
  error_text: string | null;
  duration_ms: number | null;
}

export interface PayloadPreview {
  tool_name: string;
  summary_fields: Record<string, unknown>;
  payload_sha256: string;
  short_fingerprint: string;
}

export interface ApprovalResponse {
  id: string;
  audit_id: string;
  session_id: string | null;
  tool_name: string;
  arguments_json: string;
  policy_tier: string;
  dry_run_preview: string | null;
  status: string;
  created_at: string;
  resolved_at: string | null;
  payload_sha256?: string;
  payload_preview?: PayloadPreview | Record<string, unknown> | null;
  requires_send_pin?: boolean;
  consumed_at?: string | null;
  batch_id?: string | null;
  subagent_id?: string | null;
  subagent_role?: string | null;
  subagent_model?: string | null;
}

export type ApprovalItem = ApprovalResponse;

export interface ContextUsage {
  prompt_tokens: number;
  context_window: number;
  fill_ratio: number;
  auto_compact_threshold: number;
  compaction_count: number;
  last_compacted_at: string | null;
}

export interface CompactionRecord {
  id: string;
  session_id: string;
  compacted_through_message_id: string;
  summary_text: string;
  tokens_before: number;
  tokens_after: number;
  messages_compacted: number;
  tool_outputs_pruned: number;
  trigger: string;
  model_profile: string;
  created_at: string;
}

export interface SessionContextResponse {
  session_id: string;
  context_usage: ContextUsage;
  compactions: CompactionRecord[];
}

export interface CompactSessionRequest {
  focus?: string | null;
  keep_recent_turns?: number;
  model_profile?: string | null;
}

export interface CompactSessionResponse {
  session_id: string;
  compacted: boolean;
  reason: string;
  compaction: CompactionRecord | null;
  context_usage: ContextUsage;
  tokens_before: number;
  tokens_after: number;
  messages_compacted: number;
  tool_outputs_pruned: number;
}

export interface ChatResponse {
  session_id: string;
  status: "completed" | "awaiting_approval";
  assistant_message: MessageResponse | null;
  tool_events: ToolEventResponse[];
  pending_approvals: ApprovalResponse[];
  tool_trace?: ToolTraceItem[];
  subagent_batches?: SubagentBatchResponse[];
  compaction?: CompactSessionResponse | null;
  connector_warnings?: string[];
}

export interface ActiveRunResponse {
  run_id: string;
  session_id: string;
  resource_pool: string;
  status: string;
  started_at: string;
  partial_content: string;
  partial_reasoning: string;
  tool_trace: ToolTraceItem[];
}

export interface SessionRunResponse {
  active: boolean;
  run_id: string | null;
  session_id: string;
  resource_pool: string | null;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  partial_content: string;
  partial_reasoning: string;
  tool_trace: ToolTraceItem[];
  subagent_batches?: LiveSubagentBatchSnapshot[];
  events: Array<Record<string, unknown>>;
}

export interface StopRunResponse {
  ok: boolean;
  session_id: string;
  stopped: boolean;
  status: string;
  run_id: string | null;
  assistant_message: MessageResponse | null;
}

export interface EditImpactResponse {
  session_id: string;
  message_id: string;
  deleted_messages_count: number;
  later_messages_count: number;
  pending_approvals_count: number;
}

export interface EditMessageRequest {
  content: string;
  connectors?: string[];
  model_profile?: string | null;
  reasoning_effort?: ThinkingLevel | null;
  mode?: SessionMode | null;
}

export interface RegenerateMessageRequest {
  model_profile?: string | null;
  reasoning_effort?: ThinkingLevel | null;
  mode?: SessionMode | null;
}

export type ApprovalDecision =
  | "approved"
  | "denied"
  | "approve"
  | "deny"
  | "request_changes"
  | "allow_once"
  | "always_allow"
  | "deny_once"
  | "block";

export interface ResolveApprovalRequest {
  decision: ApprovalDecision;
  approved_by?: string;
  send_pin?: string;
  payload_sha256?: string;
  feedback?: string;
}

export type ResolveApprovalPayload = ResolveApprovalRequest;

export interface ExternalSendSecurityStatus {
  external_send_enabled: boolean;
  pin_configured: boolean;
  pin_updated_at: string | null;
  failed_pin_attempts: number;
  is_locked: boolean;
  locked_until: string | null;
  retry_after_seconds: number;
  polkit_available: boolean;
}

export interface ResolveApprovalResponse {
  approval: ApprovalResponse;
  assistant_message: MessageResponse | null;
  result_summary: string | null;
  error_text: string | null;
  duration_ms: number | null;
  status?: "completed" | "awaiting_approval";
  pending_approvals?: ApprovalResponse[];
  tool_trace?: ToolTraceItem[];
  batch_id?: string | null;
  batch_status?: string | null;
  batch_remaining_approvals?: number | null;
  subagent_batches?: SubagentBatchResponse[];
}

export interface AuditEventResponse {
  id: string;
  session_id: string | null;
  tool_name: string;
  arguments_json: string;
  policy_tier: string;
  decision: string;
  dry_run_preview: string | null;
  approval_status: string | null;
  approved_by: string | null;
  result_summary: string | null;
  error_text: string | null;
  duration_ms: number | null;
  created_at: string;
}

export interface VisionInspectRequest {
  path: string;
  prompt?: string | null;
  dry_run?: boolean;
}

export interface VisionInspectResponse {
  ok: boolean;
  status: "completed" | "approval_required" | "preview";
  policy_tier: string;
  decision: string;
  path: string;
  mime_type: string;
  size_bytes: number;
  model_profile: string | null;
  analysis: string | null;
  usage: Record<string, unknown>;
  message: string | null;
}

export interface UploadImageRequest {
  filename: string;
  mime_type: "image/png" | "image/jpeg" | "image/webp";
  data_base64: string;
}

export interface UploadImageResponse {
  filename: string;
  path: string;
  mime_type: "image/png" | "image/jpeg" | "image/webp";
  size_bytes: number;
  url: string;
}

export interface BrowserSubagentStepEvent {
  type: "browser_subagent_step";
  run_id: string;
  session_id?: string | null;
  step: number;
  action: string;
  target?: string;
  status: string;
  url?: string;
  summary?: string;
  steps_completed?: number;
  step_limit?: number;
  repeated_failure?: Record<string, unknown> | null;
}

export interface LiveBrowserRunState {
  run_id: string;
  session_id: string | null;
  step: number;
  steps_completed: number;
  step_limit: number;
  action: string;
  target: string;
  status: string;
  url: string;
  summary: string;
  error?: string | null;
}

export type SessionWsEvent =
  | {
      type: "run_snapshot";
      run_id: string;
      session_id: string;
      resource_pool: string;
      status: string;
      started_at: string;
      finished_at: string | null;
      partial_content: string;
      partial_reasoning: string;
      tool_trace: ToolTraceItem[];
      subagent_batches?: LiveSubagentBatchSnapshot[];
      events?: Array<Record<string, unknown>>;
    }
  | {
      type: "turn_started";
      session_id: string;
      model_profile: string;
      reasoning_effort?: ThinkingLevel | null;
    }
  | {
      type: "content_chunk";
      session_id?: string;
      step?: number;
      text: string;
    }
  | {
      type: "reasoning_chunk";
      session_id: string;
      step: number;
      text: string;
    }
  | {
      type: "reasoning_done";
      session_id: string;
      step: number;
      reasoning_content: string;
    }
  | {
      type: "tool_call_started";
      session_id: string;
      call_id: string;
      tool_name: string;
      arguments: unknown;
    }
  | {
      type: "tool_call_finished";
      session_id: string;
      call_id: string;
      tool_name: string;
      arguments: unknown;
      output: string | null;
      tier: string;
      decision: string;
      duration_ms: number | null;
      status: string;
    }
  | {
      type: "tool_event";
      audit_id: string;
      tool_name: string;
      policy_tier: string;
      decision: string;
      approval_status: string | null;
      result_summary: string | null;
      error_text: string | null;
      duration_ms: number | null;
    }
  | {
      type: "approval_required";
      approval_id: string;
      audit_id: string;
      session_id: string;
      tool_name: string;
      policy_tier: string;
      dry_run_preview: string | null;
      payload_sha256?: string;
      payload_preview?: PayloadPreview | Record<string, unknown> | null;
      requires_send_pin?: boolean;
      batch_id?: string | null;
      subagent_id?: string | null;
      subagent_role?: string | null;
      subagent_model?: string | null;
    }
  | {
      type: "assistant_message";
      session_id: string;
      message_id: string;
      content: string;
      reasoning_content: string | null;
      tool_trace?: ToolTraceItem[];
      connector_warnings?: string[];
    }
  | {
      type: "run_stopped";
      session_id: string;
      run_id: string;
      message_id: string | null;
      content?: string;
      reasoning_content?: string | null;
      tool_trace?: ToolTraceItem[];
      stopped: boolean;
    }
  | {
      type: "connectors_resolved";
      session_id: string;
      resolved: Array<Record<string, unknown>>;
      warnings: string[];
    }
  | {
      type: "approval_resolved";
      approval_id: string;
      status: string;
      tool_name: string;
      decision?: string;
      feedback?: string;
      result_summary?: string | null;
      error_text?: string | null;
      duration_ms?: number | null;
      batch_id?: string | null;
      subagent_id?: string | null;
    }
  | {
      type: "subagent_batch_started";
      session_id: string;
      batch_id: string;
      tasks: Array<{
        subagent_id: string;
        slot_index: number;
        role: string;
        goal?: string;
        connectors?: string[];
        model?: string;
        provider_id?: string | null;
        key_id?: string | null;
        key_label?: string | null;
        status: string;
      }>;
    }
  | {
      type: "subagent_status";
      session_id: string;
      batch_id: string;
      subagent_id: string;
      slot_index: number;
      role: string;
      status: string;
      model?: string;
      provider_id?: string | null;
      key_id?: string | null;
      key_label?: string | null;
      pending_approval_id?: string | null;
      summary?: string | null;
      error?: string | null;
      duration_ms?: number | null;
      tool_trace?: ToolTraceItem[];
    }
  | {
      type: "subagent_batch_completed";
      session_id: string;
      batch_id: string;
      status: string;
    }
  | {
      type: "context_compacted";
      session_id: string;
      compacted: boolean;
      reason: string;
      trigger: string;
      tokens_before: number;
      tokens_after: number;
      messages_compacted: number;
      tool_outputs_pruned: number;
      compaction: CompactionRecord | null;
      context_usage: ContextUsage;
    }
  | BrowserSubagentStepEvent
  | {
      type: "coding_pending_changes_updated";
      action?: string;
      change_id?: string;
      session_id?: string | null;
      pending_count?: number;
    }
  | {
      type: "session_created";
      session: SessionResponse;
    }
  | {
      type: "session_updated";
      session: SessionResponse;
    }
  | {
      type: "orchestrator_settings_updated";
      default_execution_mode: ExecutionMode;
      custom_subagent_models_enabled: boolean;
      subagent_model_pool: string[];
    }
  | {
      type: "error";
      detail: string;
      code?: string;
      active_session_id?: string;
      active_run_id?: string;
      resource_pool?: string;
    };

export type MemoryType = "core" | "semantic" | "episodic" | "procedural";

export interface UserProfileResponse {
  display_name: string;
  preferred_model: string;
  default_reasoning_effort: ReasoningEffort;
  auto_episodic_summary: boolean;
  memory_enabled: boolean;
}

export interface UpdateUserProfileRequest {
  display_name?: string;
  preferred_model?: string;
  default_reasoning_effort?: ReasoningEffort;
  auto_episodic_summary?: boolean;
  memory_enabled?: boolean;
}

export interface PromptSectionResponse {
  key: string;
  title: string;
  description: string;
  content: string;
  default_content: string;
  warn_on_edit: boolean;
  is_customized: boolean;
}

export interface PromptSettingsResponse {
  sections: PromptSectionResponse[];
  composed_preview: string;
}

export interface ResetPromptSettingsRequest {
  section?: string | null;
}

export interface MemoryItemResponse {
  id: string;
  memory_type: MemoryType;
  content: string;
  tags: string[];
  source: string;
  session_id: string | null;
  importance: number;
  has_embedding: boolean;
  created_at: string;
  updated_at: string;
  last_accessed_at: string | null;
  score: number | null;
  retrieval_mode: string | null;
}

export interface MemoryListResponse {
  memories: MemoryItemResponse[];
  counts_by_type: Record<string, number>;
  total: number;
}

export interface CreateMemoryRequest {
  memory_type: MemoryType;
  content: string;
  tags: string[];
  importance: number;
}

export interface UpdateMemoryRequest {
  memory_type?: MemoryType;
  content?: string;
  tags?: string[];
  importance?: number;
}

export interface DeleteMemoryResponse {
  deleted: boolean;
  memory_id: string;
}

export interface SummarizeSessionResponse {
  session_id: string;
  memory: MemoryItemResponse;
}

export interface SystemToolItem {
  canonical_name: string;
  short_name: string;
  server: string;
  description: string;
  tier: string;
  decision: string;
  requires_dry_run: boolean;
  category: string;
  parameters_summary: string;
}

export interface SystemToolServerGroup {
  server: string;
  tool_count: number;
  tools: SystemToolItem[];
}

export interface SystemToolsResponse {
  servers: SystemToolServerGroup[];
  total_tools: number;
  tier_counts: Record<string, number>;
}

export type OpsServiceName = "daemon" | "llm" | "searxng" | "krunner" | "tray";

export interface OpsDbStat {
  exists: boolean;
  size_bytes: number;
  wal_bytes: number;
  shm_bytes: number;
  total_bytes: number;
}

export interface OpsDirectorySummary {
  exists: boolean;
  size_bytes: number;
  item_count: number;
  permission_error?: boolean;
}

export interface OpsBackupsSummary {
  count: number;
  latest_backup: string | null;
  latest_backup_utc: string | null;
}

export interface OpsDaemonTokenStatus {
  exists: boolean;
  mode: string | null;
}

export interface BackupDbInfo {
  filename: string;
  size_bytes: number;
  sha256: string;
  integrity_check: string | null;
}

export interface BackupItemResponse {
  name: string;
  path: string;
  created_at_utc: string | null;
  total_size_bytes: number;
  databases: BackupDbInfo[];
  manifest_valid: boolean;
}

export interface BackupListResponse {
  ok: boolean;
  count: number;
  backups: BackupItemResponse[];
}

export interface CreateBackupResponse {
  ok: boolean;
  backup_dir: string;
  created_at_utc: string;
  databases: BackupDbInfo[];
  kept_backups: string[];
  pruned_backups: string[];
}

export interface VerifyBackupResponse {
  ok: boolean;
  backup_name: string;
  backup_dir: string;
  created_at_utc: string | null;
  verified_databases: BackupDbInfo[];
  error: string | null;
}

export interface DeleteBackupResponse {
  ok: boolean;
  deleted: boolean;
  name: string;
  reclaimed_bytes: number;
  remaining_backups: string[];
}

export interface CleanupItemResponse {
  category: string;
  path: string;
  relative_path: string;
  size_bytes: number;
  age_days: number;
  kind: "file" | "dir";
  deleted: boolean;
}

export interface CleanupCategorySummary {
  count: number;
  size_bytes: number;
}

export interface CleanupResponse {
  ok: boolean;
  dry_run: boolean;
  days: number;
  count: number;
  reclaimed_bytes: number;
  items: CleanupItemResponse[];
  summary_by_category: Record<string, CleanupCategorySummary>;
  protected_paths: string[];
  skipped_referenced_uploads: number;
  skipped_referenced_workspace_assets?: number;
  db_stats: Record<string, OpsDbStat>;
}

export interface SqliteCheckpointResponse {
  ok: boolean;
  busy: number;
  log_frames: number;
  checkpointed_frames: number;
  wal_bytes_before: number;
  wal_bytes_after: number;
}

export interface ServiceLogsResponse {
  service: string;
  unit: string;
  lines: number;
  log_text: string;
}

export interface DoctorCheckItem {
  name: string;
  status: "pass" | "warn" | "fail";
  summary: string;
  details: Record<string, unknown>;
}

export interface OpsDoctorResponse {
  overall_status: "pass" | "warn" | "fail";
  timestamp_utc: string;
  runtime_dir: string;
  checks: DoctorCheckItem[];
}

export interface OpsStatusResponse {
  ok: boolean;
  runtime_dir: string;
  databases: Record<string, OpsDbStat>;
  directories: Record<string, OpsDirectorySummary>;
  backups_summary: OpsBackupsSummary;
  backups: BackupItemResponse[];
  daemon_token: OpsDaemonTokenStatus;
  audit_running: boolean;
}

export interface AuditJobResponse {
  status: "idle" | "running" | "passed" | "failed";
  job_id: string | null;
  started_at: string | null;
  finished_at: string | null;
  duration_ms: number | null;
  exit_code: number | null;
  output_lines: string[];
}

export interface SkillSummaryResponse {
  slug: string;
  name: string;
  description: string;
  tags: string[];
  enabled: boolean;
  path: string;
  references: string[];
  updated_at: string;
  line_count: number;
  char_count: number;
  argument_hint: string;
  license: string;
  compatibility: string;
  parse_error: string | null;
  revision: number;
}

export interface SkillDetailResponse extends SkillSummaryResponse {
  body: string;
  frontmatter: Record<string, unknown>;
}

export interface SkillListResponse {
  skills: SkillSummaryResponse[];
  skills_dir: string;
  revision: number;
  total: number;
  enabled_count: number;
}

export interface CreateSkillRequest {
  slug: string;
  description: string;
  body: string;
  tags?: string[];
  enabled?: boolean;
  argument_hint?: string;
}

export interface UpdateSkillRequest {
  description?: string;
  body?: string;
  tags?: string[];
  enabled?: boolean;
  argument_hint?: string;
}

export interface DeleteSkillResponse {
  deleted: boolean;
  slug: string;
}

export interface DataFileItemResponse {
  rel_path: string;
  category: string;
  file_type: string;
  is_image: boolean;
  size_bytes: number;
  mtime_ns: number;
  sha256: string;
  chunk_count: number;
  char_count: number;
  metadata: Record<string, unknown>;
  parse_error: string | null;
  indexed_at: string;
}

export interface DataFilesListResponse {
  data_dir: string;
  total: number;
  total_bytes: number;
  counts_by_category: Record<string, number>;
  files: DataFileItemResponse[];
}

export interface DataSearchHitResponse {
  rel_path: string;
  category: string;
  file_type: string;
  is_image: boolean;
  chunk_index: number;
  snippet: string;
  score: number;
  retrieval_mode: string;
}

export interface DataSearchResponse {
  query: string;
  retrieval_mode: string;
  hits: DataSearchHitResponse[];
}

export interface DataReindexResponse {
  data_dir: string;
  indexed: number;
  skipped: number;
  removed: number;
  errors: number;
  total: number;
  total_bytes: number;
  counts_by_category: Record<string, number>;
  files: DataFileItemResponse[];
}

export interface DataDeleteResponse {
  deleted: boolean;
  rel_path: string;
}

export interface WorkspaceAttachmentResponse {
  id: string;
  session_id: string;
  session_title?: string | null;
  filename: string;
  rel_path: string;
  abs_path: string;
  file_type: string;
  is_image: boolean;
  size_bytes: number;
  char_count: number;
  extracted_preview: string;
  parse_error: string | null;
  created_at: string;
}

export interface WorkspaceAttachmentsListResponse {
  attachments: WorkspaceAttachmentResponse[];
  total: number;
  total_bytes: number;
}

export interface DeleteWorkspaceAttachmentResponse {
  deleted: boolean;
  attachment_id: string;
  session_id: string;
  filename: string;
}

export interface WorkspaceRepoResponse {
  id: string;
  owner: string;
  repo: string;
  slug: string;
  repo_url: string;
  local_path: string;
  branch: string;
  is_full_clone: boolean;
  used_private_auth: boolean;
  file_count: number;
  dir_count: number;
  size_bytes: number;
  tree_text: string;
  tree_truncated: boolean;
  linked_session_ids: string[];
  created_at: string;
  updated_at: string;
}

export interface WorkspaceReposListResponse {
  repos: WorkspaceRepoResponse[];
  total: number;
  total_bytes: number;
}

export interface CloneWorkspaceRepoRequest {
  repo_url: string;
  session_id?: string | null;
  full_clone?: boolean;
  allow_private_auth?: boolean;
  branch?: string | null;
}

export interface SessionWorkspaceResponse {
  session_id: string;
  attachments: WorkspaceAttachmentResponse[];
  repos: WorkspaceRepoResponse[];
}

export interface DetachSessionRepoResponse {
  detached: boolean;
  session_id: string;
  repo_id: string;
}

export interface DeleteWorkspaceRepoResponse {
  deleted: boolean;
  repo_id: string;
  slug: string;
}

export interface ConnectorItem {
  id: string;
  mention: string;
  label: string;
  kind: "mcp" | "builtin";
  description: string;
  requires_argument: boolean;
  argument_hint: string;
  tool_count: number;
  available: boolean;
}

export interface SlashCommandItem {
  name: string;
  command: string;
  argument_hint: string;
  description: string;
}

export interface ConnectorsResponse {
  connectors: ConnectorItem[];
  commands: SlashCommandItem[];
  total: number;
  mcp_count: number;
  builtin_count: number;
}

export interface SessionSkillsResponse {
  session_id: string;
  pinned_skills: string[];
}

export type ActivityScope = "all" | "agent_chat" | "system_ops";
export type ActivityActionType =
  | "read"
  | "local_write"
  | "external_send"
  | "privileged"
  | "system";
export type ActivitySortBy =
  | "created_at"
  | "action_type"
  | "tool_name"
  | "session_title"
  | "status"
  | "duration_ms";
export type ActivitySortDir = "asc" | "desc";

export interface ActivitySessionOption {
  id: string;
  title: string;
}

export interface ActivityEntry {
  id: string;
  session_id: string | null;
  session_title: string | null;
  event_scope: ActivityScope | string;
  action_type: ActivityActionType | string;
  tool_name: string;
  target_resource: string;
  arguments_json: string;
  policy_tier: string;
  decision: string;
  status: string;
  dry_run_preview: string | null;
  approval_status: string | null;
  approved_by: string | null;
  result_summary: string | null;
  error_text: string | null;
  duration_ms: number | null;
  model_profile: string;
  created_at: string;
}

export interface ActivityListResponse {
  items: ActivityEntry[];
  total: number;
  limit: number;
  offset: number;
  scope: ActivityScope;
  counts_by_action: Record<string, number>;
  counts_by_scope: Record<string, number>;
  sessions: ActivitySessionOption[];
}

export interface ActivityDeleteResponse {
  deleted: boolean;
  id: string;
}

export interface ActivityBulkDeleteResponse {
  deleted_count: number;
  mode: "range" | "older_than_days";
  scope: ActivityScope;
  from_date: string | null;
  to_date: string | null;
  older_than_days: number | null;
  cutoff_iso: string | null;
}

export interface ActivityQueryParams {
  scope?: ActivityScope;
  action_type?: string;
  session_id?: string;
  tool_name?: string;
  status?: string;
  q?: string;
  from_date?: string;
  to_date?: string;
  sort_by?: ActivitySortBy;
  sort_dir?: ActivitySortDir;
  limit?: number;
  offset?: number;
}

export type CustomMcpDefaultTier =
  | "tier_0_read_only"
  | "tier_1_workspace_write"
  | "tier_3_external_send";

export interface CustomMcpServerItem {
  id: string;
  label: string;
  description: string;
  command: string;
  args: string[];
  cwd: string | null;
  env_keys: string[];
  default_tier: CustomMcpDefaultTier;
  untrusted_output: boolean;
  enabled: boolean;
  connected: boolean;
  tool_count: number;
  tools: string[];
  last_error: string | null;
  updated_at: string;
}

export interface BuiltinExternalMcpStatus {
  id: string;
  label: string;
  configured: boolean;
  connected: boolean;
  tool_count: number;
  credentials_path: string;
  setup_command: string;
}

export interface CustomMcpListResponse {
  servers: CustomMcpServerItem[];
  builtin_external: BuiltinExternalMcpStatus[];
}

export interface CustomMcpCreatePayload {
  id: string;
  label?: string | null;
  description?: string;
  command: string;
  args?: string[];
  cwd?: string | null;
  env?: Record<string, string>;
  default_tier?: CustomMcpDefaultTier;
  untrusted_output?: boolean;
  enabled?: boolean;
}

export interface CustomMcpUpdatePayload {
  label?: string | null;
  description?: string | null;
  command?: string | null;
  args?: string[] | null;
  cwd?: string | null;
  clear_cwd?: boolean;
  env?: Record<string, string> | null;
  replace_env?: boolean;
  clear_env_keys?: string[];
  default_tier?: CustomMcpDefaultTier | null;
  untrusted_output?: boolean | null;
  enabled?: boolean | null;
}

export interface CustomMcpDeleteResponse {
  deleted: boolean;
  id: string;
}

export type ExternalAccountHealth = "active" | "needs_reauth" | "error";

export interface GoogleServicesConfig {
  gmail: boolean;
  calendar: boolean;
  drive: boolean;
}

export interface GoogleAccountItem {
  id: string;
  name: string;
  email: string;
  is_default: boolean;
  enabled: boolean;
  allow_writes: boolean;
  services: GoogleServicesConfig;
  granted_scopes: string[];
  missing_services: string[];
  needs_reauth: boolean;
  health: ExternalAccountHealth;
  last_error: string | null;
  last_checked_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface GoogleMcpStatusResponse {
  client_secret_configured: boolean;
  client_id_hint: string | null;
  connected: boolean;
  tool_count: number;
  accounts: GoogleAccountItem[];
}

export type GoogleClientSecretUploadPayload =
  | File
  | { client_secret_json: string | Record<string, unknown> }
  | { raw_json: string | Record<string, unknown> }
  | Record<string, unknown>;

export interface GoogleClientSecretStatusResponse {
  deleted?: boolean;
  client_secret_configured: boolean;
  client_id_hint: string | null;
}

export interface StartGoogleOAuthPayload {
  account_id?: string | null;
  id?: string | null;
  name?: string;
  services?: Partial<GoogleServicesConfig> | null;
}

export interface StartGoogleOAuthResponse {
  session_id: string;
  auth_url: string;
  expires_at: string;
  redirect_uri: string;
}

export type GoogleOAuthSessionStatus = "pending" | "completed" | "error" | "expired";

export interface GoogleOAuthStatusResponse {
  session_id: string;
  status: GoogleOAuthSessionStatus;
  account_id: string | null;
  account: GoogleAccountItem | null;
  error: string | null;
  expires_at: string;
}

export interface UpdateGoogleAccountPayload {
  name?: string | null;
  is_default?: boolean | null;
  enabled?: boolean | null;
  allow_writes?: boolean | null;
  services?: Partial<GoogleServicesConfig> | null;
}

export interface TestGoogleAccountResponse {
  ok: boolean;
  message: string;
  account: GoogleAccountItem;
}

export interface DeleteGoogleAccountResponse {
  deleted: boolean;
  account_id: string;
  revoked: boolean;
  connected: boolean;
}

export type GitHubTokenType =
  | "pat_fine_grained"
  | "pat_classic"
  | "gh_cli"
  | "oauth"
  | "unknown";

export interface GitHubAccountItem {
  id: string;
  name: string;
  username: string;
  display_name: string | null;
  token_type: GitHubTokenType;
  scopes: string[];
  is_default: boolean;
  enabled: boolean;
  allow_writes: boolean;
  health: ExternalAccountHealth;
  last_error: string | null;
  last_checked_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface GitHubMcpStatusResponse {
  connected: boolean;
  tool_count: number;
  gh_cli_available: boolean;
  accounts: GitHubAccountItem[];
}

export interface ConnectGitHubPatPayload {
  id?: string | null;
  name?: string;
  token: string;
}

export interface ImportGitHubGhPayload {
  id?: string | null;
  name?: string;
}

export interface UpdateGitHubAccountPayload {
  name?: string | null;
  is_default?: boolean | null;
  enabled?: boolean | null;
  allow_writes?: boolean | null;
}

export interface SwapGitHubTokenPayload {
  token?: string | null;
  from_gh?: boolean;
}

export interface TestGitHubAccountResponse {
  ok: boolean;
  message: string;
  account: GitHubAccountItem;
}

export interface DeleteGitHubAccountResponse {
  deleted: boolean;
  account_id: string;
  connected: boolean;
}

export type CloudAdapterKind = "openai_compatible" | "anthropic";
export type CloudPoolKind = "free" | "paid";
export type CloudHealthStatus = "healthy" | "cooling_down" | "rate_limited" | "unusable";

export interface CloudProviderPresetResponse {
  id: string;
  name: string;
  adapter: CloudAdapterKind;
  base_url: string;
  default_rpm_limit_enabled: boolean;
  default_rpm_limit: number;
  default_pool: CloudPoolKind;
  default_redact_pii: boolean;
  default_anthropic_version: string;
  optional_headers: string[];
  description: string;
}

export interface CloudPresetsResponse {
  presets: CloudProviderPresetResponse[];
}

export interface CloudApiKeySummary {
  id: string;
  label: string;
  api_key_set: boolean;
  api_key_masked: string;
  enabled: boolean;
  rpm_limit_enabled: boolean;
  rpm_limit: number;
  rpd_limit_enabled: boolean;
  rpd_limit: number | null;
  daily_quota_remaining: number | null;
  quota_checked_at: string | null;
  health_status: CloudHealthStatus | string;
  last_error: string | null;
  last_status_code: number | null;
  last_error_at: string | null;
  retry_after_seconds: number | null;
  consecutive_failures: number;
  rpm_current: number;
  rpm_limit_effective: number | null;
}

export type CloudApiKeyResponse = CloudApiKeySummary;

export interface CreateCloudApiKeyRequest {
  id?: string | null;
  label?: string | null;
  api_key: string;
  enabled?: boolean;
  rpm_limit_enabled?: boolean | null;
  rpm_limit?: number | null;
  rpd_limit_enabled?: boolean | null;
  rpd_limit?: number | null;
}

export interface UpdateCloudApiKeyRequest {
  label?: string | null;
  api_key?: string | null;
  enabled?: boolean | null;
  rpm_limit_enabled?: boolean | null;
  rpm_limit?: number | null;
  rpd_limit_enabled?: boolean | null;
  rpd_limit?: number | null;
  clear_rpd_limit?: boolean;
}

export interface DeleteCloudApiKeyResponse {
  deleted: boolean;
  provider_id: string;
  key_id: string;
}

export interface ResetCloudApiKeyResponse {
  ok: boolean;
  key: CloudApiKeySummary;
}

export interface CloudProviderResponse {
  id: string;
  name: string;
  preset: string;
  adapter: CloudAdapterKind;
  base_url: string;
  api_key_set: boolean;
  api_key_masked: string;
  api_keys?: CloudApiKeySummary[];
  enabled: boolean;
  rpm_limit_enabled: boolean;
  rpm_limit: number;
  rpd_limit_enabled: boolean;
  rpd_limit: number | null;
  redact_pii: boolean;
  anthropic_version: string;
  extra_headers: Record<string, string>;
  catalog_pipeline?: string;
  rpm_current: number;
  rpm_limit_effective: number | null;
  created_at: string;
  updated_at: string;
}

export type CloudProviderSummary = CloudProviderResponse;

export interface CreateCloudProviderRequest {
  preset?: string;
  id?: string | null;
  name?: string | null;
  adapter?: CloudAdapterKind | null;
  base_url?: string | null;
  api_key?: string | null;
  api_keys?: CreateCloudApiKeyRequest[] | null;
  enabled?: boolean;
  rpm_limit_enabled?: boolean | null;
  rpm_limit?: number | null;
  rpd_limit_enabled?: boolean;
  rpd_limit?: number | null;
  redact_pii?: boolean | null;
  anthropic_version?: string | null;
  extra_headers?: Record<string, string> | null;
}

export interface UpdateCloudProviderRequest {
  name?: string | null;
  adapter?: CloudAdapterKind | null;
  base_url?: string | null;
  api_key?: string | null;
  enabled?: boolean | null;
  rpm_limit_enabled?: boolean | null;
  rpm_limit?: number | null;
  rpd_limit_enabled?: boolean | null;
  rpd_limit?: number | null;
  clear_rpd_limit?: boolean;
  redact_pii?: boolean | null;
  anthropic_version?: string | null;
  extra_headers?: Record<string, string> | null;
}

export interface DeleteCloudProviderResponse {
  deleted: boolean;
  provider_id: string;
  removed_models: string[];
}

export interface CloudModelResponse {
  id: string;
  provider_id: string;
  display_name: string;
  model_id: string;
  pool: CloudPoolKind;
  priority: number;
  enabled: boolean;
  context_window: number;
  max_output_tokens: number;
  input_cost_per_1m_usd: number;
  output_cost_per_1m_usd: number;
  supports_tools: boolean;
  supports_vision: boolean;
  allow_in_chat: boolean;
  allow_in_consult: boolean;
  capability?: CloudModelCapability;
  supports_reasoning?: boolean;
  quality_score?: number;
  effective_quality_score?: number;
  reliability_penalty?: number;
  reliability_sample_count?: number;
  reliability_success_rate?: number | null;
  is_meta_router?: boolean;
  provider_may_log?: boolean;
  deprecated?: boolean;
  deprecated_at?: string | null;
  source?: CloudModelSource;
  metadata_source?: CloudMetadataSource;
  priority_override?: boolean;
  user_overridden_score?: boolean;
  auto_quality_score?: number;
  temperature?: number | null;
  top_p?: number | null;
  top_k?: number | null;
  health_status: CloudHealthStatus | string;
  last_error: string | null;
  last_status_code: number | null;
  last_error_at: string | null;
  retry_after_seconds: number | null;
  consecutive_failures: number;
  rpm_current: number;
  rpm_limit: number | null;
  created_at: string;
  updated_at: string;
}

export type CloudModelSummary = CloudModelResponse;

export interface CreateCloudModelRequest {
  provider_id: string;
  model_id: string;
  display_name?: string | null;
  model_key?: string | null;
  pool?: CloudPoolKind | null;
  priority?: number;
  enabled?: boolean;
  context_window?: number;
  max_output_tokens?: number;
  input_cost_per_1m_usd?: number;
  output_cost_per_1m_usd?: number;
  supports_tools?: boolean;
  supports_vision?: boolean;
  allow_in_chat?: boolean;
  allow_in_consult?: boolean;
  capability?: CloudModelCapability | null;
  supports_reasoning?: boolean;
  quality_score?: number;
}

export interface UpdateCloudModelRequest {
  display_name?: string | null;
  model_id?: string | null;
  pool?: CloudPoolKind | null;
  priority?: number | null;
  enabled?: boolean | null;
  context_window?: number | null;
  max_output_tokens?: number | null;
  input_cost_per_1m_usd?: number | null;
  output_cost_per_1m_usd?: number | null;
  supports_tools?: boolean | null;
  supports_vision?: boolean | null;
  allow_in_chat?: boolean | null;
  allow_in_consult?: boolean | null;
  capability?: CloudModelCapability | null;
  supports_reasoning?: boolean | null;
  quality_score?: number | null;
  reset_score_override?: boolean;
}

export interface DeleteCloudModelResponse {
  deleted: boolean;
  model_slug: string;
}

export interface TestCloudModelResponse {
  ok: boolean;
  status_code: number | null;
  latency_ms: number;
  error: string | null;
  model: CloudModelResponse;
}

export interface ResetCloudModelResponse {
  ok: boolean;
  model: CloudModelResponse;
}

export type CloudAutoSyncIntervalHours = 0 | 1 | 6 | 12 | 24;

export interface CloudSyncSettings {
  auto_sync_interval_hours: number;
  last_sync_at: string | null;
}

export interface UpdateCloudSyncSettingsRequest {
  auto_sync_interval_hours: CloudAutoSyncIntervalHours;
}

export interface CloudProviderSyncResult {
  provider_id: string;
  added: number;
  updated: number;
  deprecated: number;
  quota_checked: boolean;
  error: string | null;
}

export interface CloudSyncAllResponse {
  results: CloudProviderSyncResult[];
  total_added: number;
  total_updated: number;
  total_deprecated: number;
  last_sync_at: string | null;
}

export interface CloudPruneDeprecatedResponse {
  pruned_count: number;
  pruned_slugs: string[];
}

export interface CloudBudgetResponse {
  daily_usd_cap: number;
  daily_token_cap: number;
  auto_spillover_to_paid: boolean;
}

export interface UpdateCloudBudgetRequest {
  daily_usd_cap?: number | null;
  daily_token_cap?: number | null;
  auto_spillover_to_paid?: boolean | null;
}

export interface CloudPoolTotalsResponse {
  utc_date: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  total_cost_usd: number;
  request_count: number;
  success_count: number;
  error_count: number;
}

export interface CloudTodayUsageResponse {
  utc_date: string;
  free: CloudPoolTotalsResponse;
  paid: CloudPoolTotalsResponse;
  remaining_paid_usd: number;
  remaining_paid_tokens: number;
}

export interface ModelsDevCacheSummary {
  available: boolean;
  fetched_at: string | null;
  provider_count: number;
  model_count: number;
}

export interface CloudOverviewResponse {
  providers: CloudProviderResponse[];
  models: CloudModelResponse[];
  budgets: CloudBudgetResponse;
  sync_settings?: CloudSyncSettings;
  models_dev_cache?: ModelsDevCacheSummary;
  paid_within_budget: boolean;
  today_usage: CloudTodayUsageResponse;
}

export interface CloudUsageEntryResponse {
  id: string;
  created_at: string;
  caller: string;
  session_id: string | null;
  provider_id: string;
  model_slug: string;
  upstream_model_id: string;
  pool: string;
  prompt_tokens: number;
  completion_tokens: number;
  estimated_cost_usd: number;
  status: string;
  latency_ms: number | null;
  pii_redacted: boolean;
  error_summary: string | null;
  key_id?: string | null;
  key_label?: string | null;
}

export type CloudUsageEntry = CloudUsageEntryResponse;

export interface CloudDailyBreakdownItem {
  utc_date: string;
  pool: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  total_cost_usd: number;
  request_count: number;
}

export interface CloudUsageResponse {
  days: number;
  today: CloudTodayUsageResponse;
  daily_breakdown: CloudDailyBreakdownItem[];
  entries: CloudUsageEntryResponse[];
}

export type WebLlmSiteId = "gemini" | "chatgpt";

export type WebLlmSiteHealthStatus =
  | "healthy"
  | "needs_human_login"
  | "cooling_down"
  | "disabled";

export interface WebLlmProviderStatus {
  id: WebLlmSiteId;
  label: string;
  url: string;
  enabled: boolean;
  status: WebLlmSiteHealthStatus;
  last_error: string | null;
  last_error_at: string | null;
  retry_after_seconds: number | null;
}

export interface WebLlmStatusResponse {
  enabled: boolean;
  default_provider: WebLlmSiteId;
  idle_close_seconds: number;
  max_concurrent_tabs: number;
  redact_pii: boolean;
  engine?: string;
  chrome_installed: boolean;
  chrome_path: string | null;
  chrome_initialized: boolean;
  browser_open: boolean;
  active_tabs: number;
  profile_path: string;
  providers: Record<string, WebLlmProviderStatus>;
}

export interface UpdateWebLlmProviderPatch {
  enabled?: boolean | null;
}

export interface UpdateWebLlmSettingsRequest {
  enabled?: boolean | null;
  default_provider?: WebLlmSiteId | null;
  idle_close_seconds?: number | null;
  max_concurrent_tabs?: number | null;
  redact_pii?: boolean | null;
  providers?: Record<string, UpdateWebLlmProviderPatch> | null;
}

export interface WebLlmSignInResponse {
  ok: boolean;
  message: string;
  chrome_path: string | null;
  status: WebLlmStatusResponse;
}

export interface WebLlmFocusResponse {
  ok: boolean;
  focused: boolean;
  status: WebLlmStatusResponse;
}

export interface WebLlmResumeResponse {
  ok: boolean;
  provider: WebLlmProviderStatus;
  status: WebLlmStatusResponse;
}

export interface WebLlmCloseBrowserResponse {
  ok: boolean;
  closed: boolean;
  status: WebLlmStatusResponse;
}

export interface WebLlmTestRequest {
  close_browser_after?: boolean;
}

export interface WebLlmTestResponse {
  ok: boolean;
  site: WebLlmSiteId | string | null;
  latency_ms: number;
  snippet: string;
  failover_attempts: string[];
  error: string | null;
  status: WebLlmStatusResponse;
}

export type BrowserProfileMode = "isolated" | "attach";

export interface ActionGuardrails {
  confirm_uploads: boolean;
  confirm_downloads: boolean;
  confirm_auth_or_checkout_submits: boolean;
}

export interface ActionGuardrailsPatch {
  confirm_uploads?: boolean | null;
  confirm_downloads?: boolean | null;
  confirm_auth_or_checkout_submits?: boolean | null;
}

export interface BrowserActiveRunSummary {
  run_id: string;
  session_id: string | null;
  status: string;
  steps_completed: number;
  step_limit: number;
  current_url: string;
  summary: string;
}

export interface BrowserPolicySummary {
  allowlist_count: number;
  blocklist_count: number;
  history_count: number;
}

export interface BrowserStatusResponse {
  ready: boolean;
  error: string | null;
  binary_available: boolean;
  binary_path: string | null;
  chrome_installed: boolean;
  chrome_path: string | null;
  profile_mode: BrowserProfileMode;
  headless: boolean;
  idle_close_seconds: number;
  step_checkpoint: number;
  max_identical_failures: number;
  action_guardrails: ActionGuardrails;
  browser_open: boolean;
  session_name: string;
  profile_path: string;
  active_tabs: Array<Record<string, unknown>>;
  active_run: BrowserActiveRunSummary | null;
  policy_summary: BrowserPolicySummary;
}

export interface UpdateBrowserSettingsRequest {
  headless?: boolean | null;
  profile_mode?: BrowserProfileMode | null;
  idle_close_seconds?: number | null;
  step_checkpoint?: number | null;
  max_identical_failures?: number | null;
  action_guardrails?: ActionGuardrailsPatch | null;
}

export interface BrowserDomainHistoryItem {
  domain: string;
  first_visited_at: string;
  last_visited_at: string;
  visit_count: number;
  last_url: string;
  last_mode: string;
  last_decision: string;
}

export interface BrowserPolicyResponse {
  ok: boolean;
  allowlist: string[];
  blocklist: string[];
  history: BrowserDomainHistoryItem[];
  action_guardrails: ActionGuardrails;
}

export interface BrowserDomainRequest {
  domain: string;
}

export interface BrowserHistoryDeleteResponse {
  ok: boolean;
  deleted?: boolean | null;
  deleted_count?: number | null;
  domain?: string | null;
}

export interface BrowserCloseResponse {
  ok: boolean;
  closed: boolean;
  status: BrowserStatusResponse;
}

export interface BrowserDoctorRequest {
  run_live_check?: boolean;
}

export interface BrowserDoctorBinaryCheck {
  ok: boolean;
  path?: string | null;
  version?: string;
  error?: string | null;
}

export interface BrowserDoctorChromeCheck {
  ok: boolean;
  path?: string | null;
  version?: string;
  error?: string | null;
}

export interface BrowserDoctorLiveSnapshotCheck {
  ok: boolean;
  skipped?: boolean;
  reason?: string;
  url?: string;
  refs_count?: number;
  closed?: boolean;
  stray_pids?: number[];
  error?: string | null;
}

export interface BrowserDoctorResponse {
  ok: boolean;
  binary_check: BrowserDoctorBinaryCheck;
  chrome_check: BrowserDoctorChromeCheck;
  live_snapshot_check: BrowserDoctorLiveSnapshotCheck;
  status: BrowserStatusResponse;
}

export interface BrowserContinueRunRequest {
  extra_steps?: number | null;
}

export interface BrowserRunActionResponse {
  ok: boolean;
  run_id: string;
  status: string;
  steps_completed: number;
  step_limit: number;
  current_url: string;
  summary: string;
  error: string | null;
  repeated_failure: Record<string, unknown> | null;
  run_allowed_domains: string[];
}

export type BrowserProfileId = "web_llm" | "browser_mcp";

export interface BrowserProfileSummary {
  id: BrowserProfileId;
  label: string;
  path: string;
  exists: boolean;
  total_bytes: number;
  cache_bytes: number;
  is_active: boolean;
}

export interface BrowserProfilesResponse {
  profiles: BrowserProfileSummary[];
}

export interface ClearBrowserCacheResponse {
  ok: boolean;
  profile_id: BrowserProfileId;
  cleared_bytes: number;
  remaining_bytes: number;
}

export interface ResetBrowserProfileResponse {
  ok: boolean;
  profile_id: BrowserProfileId;
  cleared_bytes: number;
}

// ---------------------------------------------------------------------------
// Phase 14C: Coding Workspace, Orchestrator Settings & Pending Changes
// ---------------------------------------------------------------------------

export interface CodingPolicyResponse {
  allowed_directories: string[];
  protected_directories: string[];
  block_git_hooks_write: boolean;
  allowed_commands: string[];
  blocked_commands: string[];
  sandbox_enabled: boolean;
  sandbox_network_enabled: boolean;
  default_coding_mode: CodingMode;
  active_workspace: string | null;
}

export interface UpdateCodingPolicyRequest {
  allowed_directories?: string[];
  allowed_commands?: string[];
  blocked_commands?: string[];
  sandbox_enabled?: boolean;
  sandbox_network_enabled?: boolean;
  default_coding_mode?: CodingMode;
  active_workspace?: string | null;
}

export interface UpdateProtectedCodingPolicyRequest {
  confirm_protected_override: boolean;
  confirmation_text: string;
  protected_directories?: string[];
  block_git_hooks_write?: boolean;
}

export interface CodingCommandHistoryItem {
  id: number;
  command: string;
  cwd: string;
  exit_code: number;
  duration_ms: number;
  decision: string;
  sandboxed: boolean;
  created_at: string;
}

export interface CodingHistoryListResponse {
  entries: CodingCommandHistoryItem[];
}

export interface CodingHistoryDeleteResponse {
  ok: boolean;
  deleted: number;
}

export interface CodingStagedChange {
  change_id: string;
  run_id: string;
  session_id: string | null;
  path: string;
  operation: "create" | "edit" | "write";
  existed_before: boolean;
  sha256_before: string | null;
  sha256_after: string;
  unified_diff: string;
  created_at: string;
}

export interface CodingChangesListResponse {
  changes: CodingStagedChange[];
}

export interface CodingChangeActionResponse {
  ok: boolean;
  conflict?: boolean;
  change_id?: string;
  path?: string;
  operation?: string;
  decision?: string;
  reason?: string;
  error?: string;
  accepted?: number;
  reverted?: number;
  change_ids?: string[];
  reverted_ids?: string[];
  conflicts?: Array<{
    change_id?: string;
    path?: string;
    reason?: string;
  }>;
  errors?: Array<{
    change_id?: string;
    path?: string;
    reason?: string;
  }>;
}

export interface CodingDoctorToolCheck {
  ok: boolean;
  path?: string;
  version?: string | null;
  error?: string | null;
}

export interface CodingDoctorBinaryCheck {
  ok: boolean;
  path: string;
  status: string;
  executable: boolean;
}

export interface CodingDoctorDirCheck {
  ok: boolean;
  path: string;
  exists: boolean;
  mode: string | null;
  expected_mode: string | null;
}

export interface CodingDoctorSocketCheck {
  ok: boolean;
  path: string;
  exists: boolean;
  is_socket: boolean;
  mode: string | null;
  expected_mode: string | null;
  connectable: boolean;
  error: string | null;
}

export interface CodingDoctorResponse {
  ok: boolean;
  bwrap: CodingDoctorToolCheck;
  rustc: CodingDoctorToolCheck;
  cargo: CodingDoctorToolCheck;
  assistant_code: CodingDoctorBinaryCheck;
  ipc_socket: CodingDoctorSocketCheck;
  inotify_max_user_watches: {
    ok: boolean;
    value: number | null;
    error: string | null;
  };
  runtime_ipc_dir: CodingDoctorDirCheck;
  runtime_sandbox_cache_dir: CodingDoctorDirCheck;
  coding_mcp: {
    connected: boolean;
    tool_count: number;
    tools?: string[];
    last_error?: string | null;
  } | null;
}

export interface CodingCacheClearResponse {
  ok: boolean;
  removed_entries: number;
}

export interface OrchestratorSettingsResponse {
  default_execution_mode: ExecutionMode;
  custom_subagent_models_enabled: boolean;
  subagent_model_pool: string[];
}

export interface UpdateOrchestratorSettingsRequest {
  default_execution_mode?: ExecutionMode;
  custom_subagent_models_enabled?: boolean;
  subagent_model_pool?: string[];
}

// ---------------------------------------------------------------------------
// Phase 15C: Telegram Outbound Long-Polling Remote Settings
// ---------------------------------------------------------------------------

export type TelegramServiceState =
  | "unconfigured"
  | "disabled"
  | "starting"
  | "running"
  | "stopping"
  | "error";

export interface TelegramStatusResponse {
  configured: boolean;
  has_token: boolean;
  token_hint: string | null;
  enabled: boolean;
  running: boolean;
  state: TelegramServiceState;
  bot_username: string | null;
  allowed_user_ids: number[];
  default_model_id: string | null;
  default_coding_mode: CodingMode;
  last_error: string | null;
  active_chat_count: number;
}

export interface TelegramConfigUpdateRequest {
  bot_token?: string | null;
  enabled?: boolean | null;
  allowed_user_ids?: number[] | null;
  default_model_id?: string | null;
  default_coding_mode?: CodingMode | null;
}

export interface TelegramTestPingRequest {
  user_id?: number | null;
}

export interface TelegramTestPingResponse {
  ok: boolean;
  sent_to: number[];
  error: string | null;
}
