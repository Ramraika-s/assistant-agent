export type ReasoningEffort = "low" | "medium" | "high";

export interface HealthResponse {
  status: string;
  daemon_host: string;
  daemon_port: number;
  db_path: string;
  llm_base_url: string;
  llm_reachable: boolean;
  mcp_servers: Record<string, number>;
}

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
}

export interface CreateSessionRequest {
  title: string;
  model_profile?: string | null;
}

export interface RenameSessionRequest {
  title: string;
}

export interface DeleteSessionResponse {
  deleted: boolean;
  session_id: string;
}

export interface SessionResponse {
  id: string;
  title: string;
  model_profile: string;
  created_at: string;
  updated_at: string;
}

export interface MessageResponse {
  id: string;
  session_id: string;
  role: string;
  content: string;
  reasoning_content: string | null;
  tool_calls_json: string | null;
  created_at: string;
}

export interface ChatRequest {
  content: string;
  model_profile?: string | null;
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
}

export interface ChatResponse {
  session_id: string;
  status: "completed" | "awaiting_approval";
  assistant_message: MessageResponse | null;
  tool_events: ToolEventResponse[];
  pending_approvals: ApprovalResponse[];
}

export interface ResolveApprovalRequest {
  decision: "approved" | "denied";
  approved_by?: string;
}

export interface ResolveApprovalResponse {
  approval: ApprovalResponse;
  assistant_message: MessageResponse | null;
  result_summary: string | null;
  error_text: string | null;
  duration_ms: number | null;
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

export type SessionWsEvent =
  | {
      type: "turn_started";
      session_id: string;
      model_profile: string;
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
    }
  | {
      type: "assistant_message";
      session_id: string;
      message_id: string;
      content: string;
      reasoning_content: string | null;
    }
  | {
      type: "approval_resolved";
      approval_id: string;
      status: string;
      tool_name: string;
      result_summary?: string | null;
      error_text?: string | null;
      duration_ms?: number | null;
    }
  | {
      type: "error";
      detail: string;
    };
