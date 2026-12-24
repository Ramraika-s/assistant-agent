import type {
  ActiveRunResponse,
  AgentsMdSummary,
  ApprovalDecision,
  ApprovalResponse,
  ChatRequest,
  ChatResponse,
  CheckpointRecord,
  CheckpointRestoreResponse,
  CodingChangeActionResponse,
  CodingPolicyResponse,
  CodingStagedChange,
  CompactSessionResponse,
  ConnectorItem,
  CreateSessionRequest,
  DeleteSessionResponse,
  GenerateCommitMessageRequest,
  GenerateCommitMessageResponse,
  HealthResponse,
  MessageResponse,
  ModelProfileSummary,
  ResolveApprovalResponse,
  SessionChangeDiffResponse,
  SessionChangesActionResponse,
  SessionChangesResponse,
  SessionContextResponse,
  SessionMode,
  SessionResponse,
  SessionRunResponse,
  SessionSubagentsResponse,
  SessionWsEvent,
  SkillListResponse,
  SkillSummaryResponse,
  SkillWarning,
  SlashCommandItem,
  StopRunResponse,
  ThinkingLevel,
  UpdateCodingPolicyRequest,
  UpdateSessionRequest,
  UploadImageRequest,
  UploadImageResponse,
  WebLlmStatusResponse,
} from "@assistant-agent/ui/types";

export interface EditorSelectionContext {
  id: string;
  filePath: string;
  displayPath: string;
  startLine: number;
  endLine: number;
  languageId: string;
  text: string;
}

export interface PromptContextPayload {
  id: string;
  kind: "diagnostics" | "terminal";
  label: string;
  title: string;
  text: string;
}

export interface HostBootstrapPayload {
  socketPath: string;
  workspaceFolder: string | null;
  workspaceExists?: boolean;
  workspaceBranch: string | null;
  workspaceTrusted: boolean;
  workspaceWarning: string | null;
  lastSessionId: string | null;
  health: HealthResponse | null;
  healthError: string | null;
  models: ModelProfileSummary[];
  sessions: SessionResponse[];
  codingPolicy: CodingPolicyResponse | null;
  pendingApprovals: ApprovalResponse[];
  pendingChanges: CodingStagedChange[];
  activeRuns: ActiveRunResponse[];
  connectors: ConnectorItem[];
  slashCommands: SlashCommandItem[];
  availableSkills: SkillSummaryResponse[];
  agentsMd?: AgentsMdSummary | null;
  skillWarnings?: SkillWarning[];
  webLlmStatus: WebLlmStatusResponse | null;
}

export interface RpcMethodMap {
  bootstrap: {
    params: Record<string, never>;
    result: HostBootstrapPayload;
  };
  getHealth: {
    params: Record<string, never>;
    result: HealthResponse;
  };
  listSessions: {
    params: { limit?: number };
    result: SessionResponse[];
  };
  getSession: {
    params: { sessionId: string };
    result: SessionResponse;
  };
  getMessages: {
    params: { sessionId: string };
    result: MessageResponse[];
  };
  getSessionContext: {
    params: { sessionId: string; modelProfile?: string; reasoningEffort?: string };
    result: SessionContextResponse;
  };
  compactSession: {
    params: { sessionId: string; modelProfile?: string };
    result: CompactSessionResponse;
  };
  getSessionSubagents: {
    params: { sessionId: string };
    result: SessionSubagentsResponse;
  };
  getSessionRun: {
    params: { sessionId: string };
    result: SessionRunResponse;
  };
  createSession: {
    params: Omit<CreateSessionRequest, "client_source"> & {
      client_source?: "ide";
      cwd?: string | null;
    };
    result: SessionResponse;
  };
  patchSession: {
    params: { sessionId: string; body: UpdateSessionRequest };
    result: SessionResponse;
  };
  deleteSession: {
    params: { sessionId: string };
    result: DeleteSessionResponse;
  };
  listModels: {
    params: Record<string, never>;
    result: ModelProfileSummary[];
  };
  listSkills: {
    params: { workspacePath?: string | null; workspaceTrusted?: boolean };
    result: SkillListResponse;
  };
  getCodingPolicy: {
    params: Record<string, never>;
    result: CodingPolicyResponse;
  };
  patchCodingPolicy: {
    params: { body: UpdateCodingPolicyRequest };
    result: CodingPolicyResponse;
  };
  getPendingChanges: {
    params: { sessionId?: string | null };
    result: CodingStagedChange[];
  };
  acceptStagedChange: {
    params: { changeId: string };
    result: CodingChangeActionResponse;
  };
  revertStagedChange: {
    params: { changeId: string; force?: boolean };
    result: CodingChangeActionResponse;
  };
  acceptAllStagedChanges: {
    params: { sessionId?: string | null };
    result: CodingChangeActionResponse;
  };
  revertAllStagedChanges: {
    params: { sessionId?: string | null; force?: boolean };
    result: CodingChangeActionResponse;
  };
  openStagedDiff: {
    params: { change: CodingStagedChange };
    result: { ok: boolean };
  };
  openCheckpointDiff: {
    params: { filePath: string };
    result: { ok: boolean };
  };
  getSessionChanges: {
    params: { sessionId: string };
    result: SessionChangesResponse;
  };
  getChangeDiff: {
    params: { sessionId: string; path: string };
    result: SessionChangeDiffResponse;
  };
  keepChanges: {
    params: { sessionId: string; paths?: string[] };
    result: SessionChangesActionResponse;
  };
  undoChanges: {
    params: { sessionId: string; paths?: string[] };
    result: SessionChangesActionResponse;
  };
  openChangeDiff: {
    params: { sessionId: string; path: string };
    result: { ok: boolean };
  };
  getActiveDiagnostics: {
    params: Record<string, never>;
    result: PromptContextPayload | null;
  };
  manageWorkspaceTrust: {
    params: Record<string, never>;
    result: { ok: boolean };
  };
  openFolder: {
    params: { currentPath?: string | null };
    result: { ok: boolean };
  };
  recreateWorkspaceFolder: {
    params: { path: string };
    result: { ok: boolean; path: string; branch: string | null };
  };
  setActiveSessionMemory: {
    params: { sessionId: string | null; modelId?: string | null; modelAvailable?: boolean };
    result: { ok: boolean };
  };
  reportStatus: {
    params: {
      offline: boolean;
      running: boolean;
      stagedCount: number;
      approvalCount: number;
    };
    result: { ok: boolean };
  };
  listCheckpoints: {
    params: { sessionId?: string | null };
    result: CheckpointRecord[];
  };
  restoreCheckpoint: {
    params: { turnId: string; sessionId: string; force?: boolean };
    result: CheckpointRestoreResponse;
  };
  generateCommitMessage: {
    params: GenerateCommitMessageRequest;
    result: GenerateCommitMessageResponse;
  };
  listApprovals: {
    params: { status?: "pending" | "approved" | "denied" | "expired"; sessionId?: string | null };
    result: ApprovalResponse[];
  };
  resolveApproval: {
    params: {
      approvalId: string;
      decision: ApprovalDecision;
      approved_by?: string;
      send_pin?: string;
      payload_sha256?: string;
      feedback?: string;
    };
    result: ResolveApprovalResponse;
  };
  sendMessage: {
    params: {
      sessionId: string;
      body: ChatRequest & {
        model_profile?: string;
        reasoning_effort?: ThinkingLevel;
        mode?: SessionMode;
      };
    };
    result: ChatResponse;
  };
  cancelRun: {
    params: { sessionId: string };
    result: StopRunResponse;
  };
  uploadImage: {
    params: { body: UploadImageRequest };
    result: UploadImageResponse;
  };
  subscribeSession: {
    params: { sessionId: string | null };
    result: { ok: boolean };
  };
}

export type RpcMethod = keyof RpcMethodMap;

export type WebviewToHostMessage =
  | {
    type: "rpc_request";
    id: string;
    method: RpcMethod;
    params: Record<string, unknown>;
  }
  | {
    type: "webview_ready";
  };

export type HostToWebviewMessage =
  | {
    type: "rpc_response";
    id: string;
    ok: true;
    result: unknown;
  }
  | {
    type: "rpc_response";
    id: string;
    ok: false;
    error: {
      message: string;
      status?: number;
      code?: string | null;
      active_session_id?: string | null;
      active_session_title?: string | null;
      active_run_id?: string | null;
      resource_pool?: string | null;
      drifted_files?: string[];
    };
  }
  | {
    type: "ws_event";
    sessionId: string | null;
    event: SessionWsEvent | Record<string, unknown>;
  }
  | {
    type: "sessions_synced";
    sessions: SessionResponse[];
  }
  | {
    type: "ws_status";
    sessionId: string | null;
    state: "connected" | "reconnecting" | "disconnected";
    attempt?: number;
  }
  | {
    type: "workspace_folder";
    path: string | null;
    branch?: string | null;
    exists?: boolean;
  }
  | {
    type: "workspace_trust";
    trusted: boolean;
  }
  | {
    type: "workspace_branch";
    branch: string | null;
  }
  | {
    type: "workspace_warning";
    message: string | null;
  }
  | {
    type: "workspace_skills";
    skills: SkillSummaryResponse[];
    agentsMd: AgentsMdSummary | null;
    warnings: SkillWarning[];
  }
  | {
    type: "selection_context";
    selection: EditorSelectionContext;
  }
  | {
    type: "prompt_context";
    context: PromptContextPayload;
  }
  | {
    type: "new_chat_command";
  };
