export type SessionReasoningEffort = "low" | "medium" | "high" | "xhigh";
export type ReasoningEffort = SessionReasoningEffort;
export type ThinkingMode = "effort" | "toggle" | "none";
export type ThinkingLevel = "low" | "medium" | "high" | "xhigh" | "off" | "on";

export interface HealthResponse {
  status: string;
  daemon_host: string;
  daemon_port: number;
  db_path: string;
  llm_base_url: string;
  llm_reachable: boolean;
  mcp_servers: Record<string, number>;
}

export type CloudPoolKind = "free" | "paid";
export type CloudHealthStatus = "healthy" | "cooling_down" | "rate_limited" | "unusable";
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
  supported_reasoning_efforts?: SessionReasoningEffort[];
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
export type PermissionMode = "request_review" | "auto" | "turbo";
export type ExecutionMode = "individual" | "orchestrator";
export type SessionClientSource = "web" | "ide" | "telegram";

export interface CreateSessionRequest {
  title: string;
  model_profile?: string | null;
  model?: string | null;
  last_model_id?: string | null;
  mode?: SessionMode;
  execution_mode?: ExecutionMode | null;
  coding_mode?: CodingMode | null;
  client_source?: SessionClientSource;
  cwd?: string | null;
  workspace_path?: string | null;
  workspace_trusted?: boolean;
  permission_mode?: PermissionMode;
  auto_apply_edits?: boolean;
  reasoning_effort?: SessionReasoningEffort;
}

export interface RenameSessionRequest {
  title?: string | null;
  model_profile?: string | null;
  model?: string | null;
  last_model_id?: string | null;
  mode?: SessionMode | null;
  execution_mode?: ExecutionMode | null;
  coding_mode?: CodingMode | null;
  workspace_path?: string | null;
  workspace_trusted?: boolean | null;
  permission_mode?: PermissionMode | null;
  auto_apply_edits?: boolean | null;
  reasoning_effort?: SessionReasoningEffort | null;
}

export type UpdateSessionRequest = RenameSessionRequest;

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
  workspace_path?: string | null;
  workspace_exists?: boolean | null;
  workspace_trusted?: boolean;
  permission_mode?: PermissionMode;
  auto_apply_edits?: boolean;
  reasoning_effort?: SessionReasoningEffort;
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
  duration_ms?: number | null;
  turn_diff_summary?: TurnDiffSummary | null;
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
  workspace_trusted?: boolean | null;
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

export interface SessionDetailResponse extends SessionResponse {
  context_usage: ContextUsage;
  compactions: CompactionRecord[];
  subagent_batches: SubagentBatchResponse[];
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
  status: "running" | "completed" | "awaiting_approval" | "paused" | "stopped";
  run_id?: string | null;
  pause_reason?: string | null;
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
  session_title?: string | null;
  resource_pool: string;
  lane?: "local" | "cloud";
  workspace_path?: string | null;
  status: string;
  started_at: string;
  phase?: string | null;
  phase_detail?: string | null;
  pause_reason?: string | null;
  partial_content: string;
  partial_reasoning: string;
  tool_trace: ToolTraceItem[];
}

export interface SessionRunResponse {
  active: boolean;
  run_id: string | null;
  session_id: string;
  session_title?: string | null;
  resource_pool: string | null;
  lane?: "local" | "cloud" | null;
  workspace_path?: string | null;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  phase?: string | null;
  phase_detail?: string | null;
  pause_reason?: string | null;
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

export interface ResolveApprovalResponse {
  approval: ApprovalResponse;
  assistant_message: MessageResponse | null;
  result_summary: string | null;
  error_text: string | null;
  duration_ms: number | null;
  status?: "running" | "completed" | "awaiting_approval" | "paused" | "stopped";
  run_id?: string | null;
  pause_reason?: string | null;
  pending_approvals?: ApprovalResponse[];
  tool_trace?: ToolTraceItem[];
  batch_id?: string | null;
  batch_status?: string | null;
  batch_remaining_approvals?: number | null;
  subagent_batches?: SubagentBatchResponse[];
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

export type SkillSource = "system" | "workspace";

export interface SkillWarning {
  code: string;
  message: string;
  skill_name?: string | null;
  path?: string | null;
}

export type AgentsMdStatus =
  | "loaded"
  | "missing"
  | "skipped_untrusted"
  | "blocked_symlink"
  | "blocked_protected"
  | "invalid_encoding";

export type AgentsMdMode = "full" | "heading_map";

export interface AgentsMdSummary {
  exists: boolean;
  path: string;
  status: AgentsMdStatus;
  mode?: AgentsMdMode | null;
  chars: number;
  lines: number;
  est_tokens: number;
  budget_compact: number;
  budget_full: number;
  headings_count: number;
  warning?: SkillWarning | null;
}

export interface SkillSummaryResponse {
  slug: string;
  name: string;
  description: string;
  tags: string[];
  enabled: boolean;
  path: string;
  references: string[];
  resources?: string[];
  source?: SkillSource;
  updated_at: string;
  line_count: number;
  char_count: number;
  argument_hint: string;
  license: string;
  compatibility: string;
  parse_error: string | null;
  revision: number;
}

export interface SkillListResponse {
  skills: SkillSummaryResponse[];
  skills_dir: string;
  revision: number;
  total: number;
  enabled_count: number;
  warnings?: SkillWarning[];
  agents_md?: AgentsMdSummary | null;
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

export interface CodingPolicyResponse {
  allowed_directories: string[];
  protected_directories: string[];
  block_git_hooks_write: boolean;
  allowed_commands: string[];
  blocked_commands: string[];
  sandbox_enabled: boolean;
  sandbox_network_enabled: boolean;
  default_coding_mode: CodingMode;
  default_permission_mode?: PermissionMode;
  default_auto_apply_edits?: boolean;
}

export interface UpdateCodingPolicyRequest {
  allowed_directories?: string[];
  allowed_commands?: string[];
  blocked_commands?: string[];
  sandbox_enabled?: boolean;
  sandbox_network_enabled?: boolean;
  default_coding_mode?: CodingMode;
  default_permission_mode?: PermissionMode;
  default_auto_apply_edits?: boolean;
}

export interface UpdateProtectedCodingPolicyRequest {
  confirm_protected_override: boolean;
  confirmation_text: string;
  protected_directories?: string[];
  block_git_hooks_write?: boolean;
}

export interface CodingStagedChange {
  change_id: string;
  run_id: string;
  session_id: string | null;
  path: string;
  rel_path?: string;
  operation: "create" | "edit" | "write";
  existed_before: boolean;
  sha256_before: string | null;
  sha256_after: string;
  unified_diff: string;
  additions?: number;
  deletions?: number;
  created_at: string;
}

export type FileChangeStatus = "created" | "modified" | "deleted";

export interface UnreviewedFileChange {
  session_id: string;
  path: string;
  canonical_path: string;
  rel_path: string;
  status: FileChangeStatus;
  existed_before: boolean;
  sha256_before: string | null;
  additions: number;
  deletions: number;
  first_turn_id: string | null;
  last_turn_id: string | null;
  updated_at: number;
}

export interface TurnDiffFileItem {
  path: string;
  rel_path: string;
  status: FileChangeStatus;
  additions: number;
  deletions: number;
  diff_preview: string;
}

export interface TurnDiffSummary {
  id: string;
  session_id: string;
  message_id: string | null;
  turn_id: string;
  total_files: number;
  total_additions: number;
  total_deletions: number;
  files: TurnDiffFileItem[];
  created_at: number;
  expires_at: number;
}

export interface SessionChangesResponse {
  session_id: string;
  unreviewed_files: UnreviewedFileChange[];
  staged_changes: CodingStagedChange[];
  turn_summaries: TurnDiffSummary[];
}

export interface SessionChangeDiffResponse {
  session_id: string;
  path: string;
  rel_path: string;
  source: "unreviewed" | "staged" | "summary";
  status: FileChangeStatus;
  existed_before: boolean;
  content_before: string | null;
  content_after: string | null;
  unified_diff: string;
  additions: number;
  deletions: number;
}

export interface SessionChangesActionResponse {
  ok: boolean;
  action: "keep" | "undo";
  affected_paths: string[];
  restored_paths: string[];
  removed_paths: string[];
  remaining_count: number;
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

// ---------------------------------------------------------------------------
// Task 16A.1 / 16A.2: Hash-Verified Turn Checkpoints & Commit Message API
// ---------------------------------------------------------------------------

export interface CheckpointFileRecord {
  path: string;
  existed: boolean;
  pre_sha256: string | null;
  post_sha256: string | null;
}

export interface CheckpointRecord {
  turn_id: string;
  session_id: string;
  created_at: string;
  restored_at: string | null;
  files: CheckpointFileRecord[];
}

export interface CheckpointsListResponse {
  checkpoints: CheckpointRecord[];
}

export interface CheckpointRestoreRequest {
  session_id: string;
  force?: boolean;
}

export interface CheckpointRestoreResponse {
  ok: boolean;
  turn_id: string;
  restored_files: string[];
  removed_files: string[];
}

export interface CheckpointDriftConflict {
  message: string;
  drifted_files: string[];
}

export interface GenerateCommitMessageRequest {
  repo_path?: string | null;
  session_id?: string | null;
  model_id?: string | null;
}

export interface GenerateCommitMessageResponse {
  message: string;
  model_id: string;
  staged_files: string[];
  repo_path: string;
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
      duration_ms?: number | null;
      turn_diff_summary?: TurnDiffSummary | null;
    }
  | {
      type: "run_heartbeat";
      session_id: string;
      run_id: string;
      phase:
        | "thinking"
        | "reading_file"
        | "editing_file"
        | "running_command"
        | "running_tool"
        | "awaiting_approval"
        | string;
      detail?: string;
      elapsed_ms: number;
    }
  | {
      type: "run_paused";
      session_id: string;
      run_id?: string;
      reason: "user_stop" | "doom_loop" | string;
      message?: string;
      message_id?: string | null;
      content?: string;
      reasoning_content?: string | null;
      tool_name?: string;
      error?: string;
      tool_trace?: ToolTraceItem[];
    }
  | {
      type: "run_stopped";
      session_id: string;
      run_id?: string;
      message_id: string | null;
      content?: string;
      reasoning_content?: string | null;
      tool_trace?: ToolTraceItem[];
      reason?: "user_stop" | "doom_loop" | string;
      message?: string;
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
      mid_turn?: boolean;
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
      type: "session_changes_updated";
      session_id: string;
      action?: string;
      path?: string;
      summary_id?: string;
      affected_paths?: string[];
      unreviewed_count?: number;
    }
  | {
      type: "checkpoint_created";
      session_id: string;
      turn_id: string;
      created_at: string;
      path: string;
      files_count: number;
    }
  | {
      type: "checkpoint_restored";
      session_id: string;
      turn_id: string;
      restored_at: string | null;
      restored_files: string[];
      removed_files: string[];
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
      type: "session_deleted";
      session_id: string;
    }
  | {
      type: "run_started";
      session_id: string;
      session_title?: string | null;
      run_id: string;
      lane?: "local" | "cloud";
      resource_pool?: string;
      workspace_path?: string | null;
      status?: string;
      started_at?: string;
    }
  | {
      type: "run_finished";
      session_id: string;
      session_title?: string | null;
      run_id: string;
      lane?: "local" | "cloud";
      resource_pool?: string;
      workspace_path?: string | null;
      status?: string;
      finished_at?: string | null;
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
      active_session_title?: string | null;
      active_run_id?: string;
      resource_pool?: string;
      lane?: "local" | "cloud";
    };
