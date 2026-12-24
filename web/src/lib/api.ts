import type {
  ActiveRunResponse,
  ActivityBulkDeleteResponse,
  ActivityDeleteResponse,
  ActivityListResponse,
  ActivityQueryParams,
  ActivityScope,
  ApprovalResponse,
  AuditEventResponse,
  AuditJobResponse,
  BackupListResponse,
  BrowserCloseResponse,
  BrowserContinueRunRequest,
  BrowserDoctorRequest,
  BrowserDoctorResponse,
  BrowserPolicyResponse,
  BrowserProfilesResponse,
  BrowserRunActionResponse,
  BrowserStatusResponse,
  ChatRequest,
  CheckpointsListResponse,
  CheckpointRestoreRequest,
  CheckpointRestoreResponse,
  CodingCacheClearResponse,
  CodingChangeActionResponse,
  CodingChangesListResponse,
  CodingDoctorResponse,
  CodingHistoryDeleteResponse,
  CodingHistoryListResponse,
  CodingPolicyResponse,
  GenerateCommitMessageRequest,
  GenerateCommitMessageResponse,
  OrchestratorSettingsResponse,
  SessionChangeDiffResponse,
  SessionChangesActionResponse,
  SessionChangesResponse,
  UpdateCodingPolicyRequest,
  UpdateOrchestratorSettingsRequest,
  UpdateProtectedCodingPolicyRequest,
  ChatResponse,
  CleanupResponse,
  ClearBrowserCacheResponse,
  CloneWorkspaceRepoRequest,
  CloudApiKeySummary,
  CloudBudgetResponse,
  CloudModelResponse,
  CloudOverviewResponse,
  CloudPresetsResponse,
  CloudProviderResponse,
  CloudProviderSyncResult,
  CloudPruneDeprecatedResponse,
  CloudSyncAllResponse,
  CloudSyncSettings,
  CloudUsageResponse,
  CompactSessionRequest,
  CompactSessionResponse,
  ConnectGitHubPatPayload,
  ConnectorsResponse,
  CreateBackupResponse,
  CreateCloudApiKeyRequest,
  CreateCloudModelRequest,
  CreateCloudProviderRequest,
  CreateMemoryRequest,
  CreateSessionRequest,
  CreateSkillRequest,
  CustomMcpCreatePayload,
  CustomMcpDeleteResponse,
  CustomMcpListResponse,
  CustomMcpServerItem,
  CustomMcpUpdatePayload,
  DataDeleteResponse,
  DataFileItemResponse,
  DataFilesListResponse,
  DataReindexResponse,
  DataSearchResponse,
  DeleteBackupResponse,
  DeleteCloudApiKeyResponse,
  DeleteCloudModelResponse,
  DeleteCloudProviderResponse,
  DeleteGitHubAccountResponse,
  DeleteGoogleAccountResponse,
  DeleteMemoryResponse,
  DeleteSessionResponse,
  DeleteSkillResponse,
  DeleteWorkspaceAttachmentResponse,
  DeleteWorkspaceRepoResponse,
  DetachSessionRepoResponse,
  EditImpactResponse,
  EditMessageRequest,
  ExternalSendSecurityStatus,
  GitHubAccountItem,
  GitHubMcpStatusResponse,
  GoogleAccountItem,
  GoogleClientSecretStatusResponse,
  GoogleClientSecretUploadPayload,
  GoogleMcpStatusResponse,
  GoogleOAuthStatusResponse,
  HealthResponse,
  ImportGitHubGhPayload,
  MemoryItemResponse,
  MemoryListResponse,
  MemoryType,
  MessageResponse,
  ModelProfileSummary,
  OpsDoctorResponse,
  OpsServiceName,
  OpsStatusResponse,
  PromptFamily,
  PromptPreviewResponse,
  PromptSettingsResponse,
  PromptTier,
  RegenerateMessageRequest,
  ResetBrowserProfileResponse,
  ResetCloudApiKeyResponse,
  ResetCloudModelResponse,
  ResolveApprovalRequest,
  ResolveApprovalResponse,
  ServiceLogsResponse,
  SessionContextResponse,
  SessionResponse,
  SessionRunResponse,
  SessionSkillsResponse,
  SessionSubagentsResponse,
  SessionWsEvent,
  SessionWorkspaceResponse,
  SkillDetailResponse,
  SkillListResponse,
  SqliteCheckpointResponse,
  StartGoogleOAuthPayload,
  StartGoogleOAuthResponse,
  StopRunResponse,
  SummarizeSessionResponse,
  SwapGitHubTokenPayload,
  SystemToolsResponse,
  TelegramConfigUpdateRequest,
  TelegramStatusResponse,
  TelegramTestPingRequest,
  TelegramTestPingResponse,
  TestCloudModelResponse,
  TestGitHubAccountResponse,
  TestGoogleAccountResponse,
  UpdateBrowserSettingsRequest,
  UpdateCloudBudgetRequest,
  UpdateCloudApiKeyRequest,
  UpdateCloudModelRequest,
  UpdateCloudProviderRequest,
  UpdateCloudSyncSettingsRequest,
  UpdateGitHubAccountPayload,
  UpdateGoogleAccountPayload,
  UpdateMemoryRequest,
  UpdateSessionRequest,
  UpdateSkillRequest,
  UpdateUserProfileRequest,
  UpdateWebLlmSettingsRequest,
  UploadImageRequest,
  UploadImageResponse,
  UserProfileResponse,
  VerifyBackupResponse,
  VisionInspectResponse,
  WebLlmCloseBrowserResponse,
  WebLlmFocusResponse,
  WebLlmResumeResponse,
  WebLlmSignInResponse,
  WebLlmSiteId,
  WebLlmStatusResponse,
  WebLlmTestRequest,
  WebLlmTestResponse,
  WorkspaceAttachmentResponse,
  WorkspaceAttachmentsListResponse,
  WorkspaceRepoResponse,
  WorkspaceReposListResponse,
} from "../types";

const LOOPBACK_HOSTNAMES = new Set(["127.0.0.1", "localhost", "::1", "[::1]"]);

export function getDefaultDaemonUrl(): string {
  return import.meta.env.VITE_DAEMON_URL ?? "http://127.0.0.1:8787";
}

export function getDefaultDaemonToken(): string | null {
  if (typeof document !== "undefined") {
    const metaContent = document
      .querySelector('meta[name="assistant-token"]')
      ?.getAttribute("content")
      ?.trim();
    if (metaContent) {
      return metaContent;
    }
  }
  const envToken = (
    (import.meta.env as Record<string, string | undefined>).VITE_DAEMON_TOKEN ?? ""
  ).trim();
  return envToken || null;
}

export function validateLoopbackBaseUrl(rawUrl: string): string {
  let parsed: URL;
  try {
    parsed = new URL(rawUrl.trim());
  } catch {
    throw new Error(`Invalid daemon URL: ${rawUrl}`);
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error(`Daemon URL must use http or https (got ${parsed.protocol})`);
  }
  if (parsed.username !== "" || parsed.password !== "") {
    throw new Error("Daemon URL must not contain embedded credentials");
  }
  const hostname = parsed.hostname.toLowerCase();
  if (!LOOPBACK_HOSTNAMES.has(hostname)) {
    throw new Error(
      `Non-loopback daemon URL rejected (${rawUrl}): only 127.0.0.1, localhost, or ::1 are permitted`,
    );
  }
  return parsed.toString().replace(/\/+$/, "");
}

export function deriveWsUrl(baseUrl: string, sessionId: string, token?: string | null): string {
  const safeBase = validateLoopbackBaseUrl(baseUrl);
  const parsed = new URL(safeBase);
  parsed.protocol = parsed.protocol === "https:" ? "wss:" : "ws:";
  parsed.pathname = `${parsed.pathname.replace(/\/+$/, "")}/ws/sessions/${encodeURIComponent(sessionId)}`;
  const cleanToken = token?.trim();
  if (cleanToken) {
    parsed.search = `?token=${encodeURIComponent(cleanToken)}`;
  }
  return parsed.toString();
}

export function deriveGlobalEventsWsUrl(baseUrl: string, token?: string | null): string {
  const safeBase = validateLoopbackBaseUrl(baseUrl);
  const parsed = new URL(safeBase);
  parsed.protocol = parsed.protocol === "https:" ? "wss:" : "ws:";
  parsed.pathname = `${parsed.pathname.replace(/\/+$/, "")}/ws/events`;
  const cleanToken = token?.trim();
  if (cleanToken) {
    parsed.search = `?token=${encodeURIComponent(cleanToken)}`;
  }
  return parsed.toString();
}

export class DaemonApiError extends Error {
  readonly status: number;
  readonly detail: string;
  readonly code: string | null;
  readonly remaining_attempts: number | null;
  readonly retry_after_seconds: number | null;
  readonly active_session_id: string | null;
  readonly active_session_title: string | null;
  readonly active_run_id: string | null;
  readonly resource_pool: string | null;
  readonly drifted_files: string[];

  constructor(
    status: number,
    detail: string,
    code: string | null = null,
    options?: {
      remaining_attempts?: number | null;
      retry_after_seconds?: number | null;
      active_session_id?: string | null;
      active_session_title?: string | null;
      active_run_id?: string | null;
      resource_pool?: string | null;
      drifted_files?: string[];
    },
  ) {
    super(detail);
    this.name = "DaemonApiError";
    this.status = status;
    this.detail = detail;
    this.code = code;
    this.remaining_attempts = options?.remaining_attempts ?? null;
    this.retry_after_seconds = options?.retry_after_seconds ?? null;
    this.active_session_id = options?.active_session_id ?? null;
    this.active_session_title = options?.active_session_title ?? null;
    this.active_run_id = options?.active_run_id ?? null;
    this.resource_pool = options?.resource_pool ?? null;
    this.drifted_files = options?.drifted_files ?? [];
  }

  get isLlmUnavailable(): boolean {
    return this.status === 503;
  }

  get isLocalModelBusy(): boolean {
    return (
      this.status === 409 &&
      (this.code === "local_lane_busy" || this.code === "local_model_busy")
    );
  }
}

export class LocalModelBusyError extends DaemonApiError {
  declare readonly active_session_id: string;
  declare readonly active_session_title: string | null;
  declare readonly active_run_id: string;
  declare readonly resource_pool: string;

  constructor(
    detail: string,
    options: {
      active_session_id: string;
      active_session_title?: string | null;
      active_run_id: string;
      resource_pool?: string | null;
      code?: string | null;
    },
  ) {
    super(409, detail, options.code ?? "local_lane_busy", {
      active_session_id: options.active_session_id,
      active_session_title: options.active_session_title ?? null,
      active_run_id: options.active_run_id,
      resource_pool: options.resource_pool ?? "local_gpu",
    });
    this.name = "LocalModelBusyError";
  }
}

const defaultFetch: typeof fetch = (input, init) => globalThis.fetch(input, init);

export class DaemonApiClient {
  readonly baseUrl: string;
  private readonly fetchImpl: typeof fetch;
  private readonly token: string | null;

  constructor(
    baseUrl: string = getDefaultDaemonUrl(),
    fetchImpl?: typeof fetch,
    token?: string | null,
  ) {
    this.baseUrl = validateLoopbackBaseUrl(baseUrl);
    this.fetchImpl =
      !fetchImpl || fetchImpl === globalThis.fetch ? defaultFetch : fetchImpl;
    this.token = token === undefined ? getDefaultDaemonToken() : token?.trim() || null;
  }

  private async parseErrorResponse(response: Response): Promise<DaemonApiError> {
    let detail = `HTTP ${response.status}`;
    let code: string | null = null;
    let remainingAttempts: number | null = null;
    let retryAfterSeconds: number | null = null;
    let activeSessionId: string | null = null;
    let activeSessionTitle: string | null = null;
    let activeRunId: string | null = null;
    let resourcePool: string | null = null;
    let driftedFiles: string[] = [];
    try {
      const body = (await response.json()) as {
        detail?: unknown;
        code?: unknown;
        message?: unknown;
        remaining_attempts?: unknown;
        retry_after_seconds?: unknown;
        active_session_id?: unknown;
        active_session_title?: unknown;
        active_run_id?: unknown;
        resource_pool?: unknown;
      };
      const detailObj =
        body.detail && typeof body.detail === "object" && !Array.isArray(body.detail)
          ? (body.detail as Record<string, unknown>)
          : null;

      if (typeof body.detail === "string" && body.detail.trim()) {
        detail = body.detail;
      } else if (detailObj) {
        if (typeof detailObj.message === "string" && detailObj.message.trim()) {
          detail = detailObj.message;
        } else if (typeof detailObj.detail === "string" && detailObj.detail.trim()) {
          detail = detailObj.detail;
        }
      } else if (typeof body.message === "string" && body.message.trim()) {
        detail = body.message;
      } else if (Array.isArray(body.detail) && body.detail.length > 0) {
        const msgs = body.detail
          .map((item) =>
            item && typeof item === "object" && "msg" in item && typeof item.msg === "string"
              ? item.msg
              : "",
          )
          .filter(Boolean);
        if (msgs.length > 0) {
          detail = msgs.join("; ");
        }
      }

      const rawCode = detailObj?.code ?? body.code;
      if (typeof rawCode === "string" && rawCode.trim()) {
        code = rawCode;
      }
      if (typeof body.remaining_attempts === "number" && Number.isFinite(body.remaining_attempts)) {
        remainingAttempts = body.remaining_attempts;
      }
      if (
        typeof body.retry_after_seconds === "number" &&
        Number.isFinite(body.retry_after_seconds)
      ) {
        retryAfterSeconds = body.retry_after_seconds;
      }
      const rawSessionId = detailObj?.active_session_id ?? body.active_session_id;
      if (typeof rawSessionId === "string" && rawSessionId.trim()) {
        activeSessionId = rawSessionId;
      }
      const rawSessionTitle = detailObj?.active_session_title ?? body.active_session_title;
      if (typeof rawSessionTitle === "string" && rawSessionTitle.trim()) {
        activeSessionTitle = rawSessionTitle;
      }
      const rawRunId = detailObj?.active_run_id ?? body.active_run_id;
      if (typeof rawRunId === "string" && rawRunId.trim()) {
        activeRunId = rawRunId;
      }
      const rawPool = detailObj?.resource_pool ?? body.resource_pool;
      if (typeof rawPool === "string" && rawPool.trim()) {
        resourcePool = rawPool;
      }
      if (Array.isArray(detailObj?.drifted_files)) {
        driftedFiles = detailObj.drifted_files.filter(
          (f): f is string => typeof f === "string",
        );
      }
    } catch {
      const text = await response.text().catch(() => "");
      if (text.trim()) {
        detail = text.slice(0, 300);
      }
    }
    if (
      response.status === 409 &&
      (code === "local_lane_busy" || code === "local_model_busy")
    ) {
      return new LocalModelBusyError(detail, {
        active_session_id: activeSessionId ?? "",
        active_session_title: activeSessionTitle,
        active_run_id: activeRunId ?? "",
        resource_pool: resourcePool ?? "local_gpu",
        code,
      });
    }
    return new DaemonApiError(response.status, detail, code, {
      remaining_attempts: remainingAttempts,
      retry_after_seconds: retryAfterSeconds,
      active_session_id: activeSessionId,
      active_session_title: activeSessionTitle,
      active_run_id: activeRunId,
      resource_pool: resourcePool,
      drifted_files: driftedFiles,
    });
  }

  private async requestJson<T>(path: string, init?: RequestInit): Promise<T> {
    const fetchFn = this.fetchImpl;
    const response = await fetchFn(`${this.baseUrl}${path}`, {
      ...init,
      headers: {
        "Content-Type": "application/json",
        ...(this.token ? { Authorization: `Bearer ${this.token}` } : {}),
        ...(init?.headers ?? {}),
      },
    });

    if (!response.ok) {
      throw await this.parseErrorResponse(response);
    }

    return (await response.json()) as T;
  }

  private async requestMultipart<T>(path: string, formData: FormData): Promise<T> {
    const fetchFn = this.fetchImpl;
    const response = await fetchFn(`${this.baseUrl}${path}`, {
      method: "POST",
      body: formData,
      headers: {
        ...(this.token ? { Authorization: `Bearer ${this.token}` } : {}),
      },
    });

    if (!response.ok) {
      throw await this.parseErrorResponse(response);
    }

    return (await response.json()) as T;
  }

  getHealth(): Promise<HealthResponse> {
    return this.requestJson<HealthResponse>("/health");
  }

  getModels(): Promise<ModelProfileSummary[]> {
    return this.requestJson<ModelProfileSummary[]>("/models");
  }

  listSessions(limit = 100): Promise<SessionResponse[]> {
    return this.requestJson<SessionResponse[]>(`/sessions?limit=${limit}`);
  }

  createSession(payload: CreateSessionRequest): Promise<SessionResponse> {
    return this.requestJson<SessionResponse>("/sessions", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  updateSession(sessionId: string, payload: UpdateSessionRequest): Promise<SessionResponse> {
    return this.requestJson<SessionResponse>(`/sessions/${encodeURIComponent(sessionId)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  }

  renameSession(sessionId: string, title: string): Promise<SessionResponse> {
    return this.updateSession(sessionId, { title });
  }

  deleteSession(sessionId: string): Promise<DeleteSessionResponse> {
    return this.requestJson<DeleteSessionResponse>(
      `/sessions/${encodeURIComponent(sessionId)}`,
      {
        method: "DELETE",
      },
    );
  }

  inspectVision(path: string, prompt?: string): Promise<VisionInspectResponse> {
    const cleanPrompt = prompt?.trim();
    return this.requestJson<VisionInspectResponse>("/vision/inspect", {
      method: "POST",
      body: JSON.stringify({
        path,
        ...(cleanPrompt ? { prompt: cleanPrompt } : {}),
      }),
    });
  }

  uploadImage(payload: UploadImageRequest): Promise<UploadImageResponse> {
    return this.requestJson<UploadImageResponse>("/uploads/image", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  async fetchUploadedImageBlobUrl(urlOrPath: string): Promise<string> {
    const filename = urlOrPath.split("/").pop() ?? "";
    const fetchFn = this.fetchImpl;
    const response = await fetchFn(
      `${this.baseUrl}/uploads/image/${encodeURIComponent(filename)}`,
      {
        headers: {
          ...(this.token ? { Authorization: `Bearer ${this.token}` } : {}),
        },
      },
    );
    if (!response.ok) {
      throw new DaemonApiError(response.status, `Failed to load uploaded image (${response.status})`);
    }
    const blob = await response.blob();
    return URL.createObjectURL(blob);
  }

  getMessages(sessionId: string): Promise<MessageResponse[]> {
    return this.requestJson<MessageResponse[]>(
      `/sessions/${encodeURIComponent(sessionId)}/messages`,
    );
  }

  getSessionSubagents(sessionId: string): Promise<SessionSubagentsResponse> {
    return this.requestJson<SessionSubagentsResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/subagents`,
    );
  }

  getSessionContext(
    sessionId: string,
    params?: { modelProfile?: string; reasoningEffort?: string },
  ): Promise<SessionContextResponse> {
    const search = new URLSearchParams();
    if (params?.modelProfile) {
      search.set("model_profile", params.modelProfile);
    }
    if (params?.reasoningEffort) {
      search.set("reasoning_effort", params.reasoningEffort);
    }
    const qs = search.toString();
    return this.requestJson<SessionContextResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/context${qs ? `?${qs}` : ""}`,
    );
  }

  compactSession(
    sessionId: string,
    payload?: CompactSessionRequest,
  ): Promise<CompactSessionResponse> {
    return this.requestJson<CompactSessionResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/compact`,
      {
        method: "POST",
        body: JSON.stringify(payload ?? {}),
      },
    );
  }

  chat(sessionId: string, payload: ChatRequest): Promise<ChatResponse> {
    return this.requestJson<ChatResponse>(`/sessions/${encodeURIComponent(sessionId)}/chat`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  getActiveRuns(): Promise<ActiveRunResponse[]> {
    return this.requestJson<ActiveRunResponse[]>("/runs/active");
  }

  getSessionRun(sessionId: string): Promise<SessionRunResponse> {
    return this.requestJson<SessionRunResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/run`,
    );
  }

  stopSessionRun(sessionId: string): Promise<StopRunResponse> {
    return this.requestJson<StopRunResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/stop`,
      {
        method: "POST",
      },
    );
  }

  getMessageEditImpact(sessionId: string, messageId: string): Promise<EditImpactResponse> {
    return this.requestJson<EditImpactResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/messages/${encodeURIComponent(messageId)}/edit-impact`,
    );
  }

  editMessage(
    sessionId: string,
    messageId: string,
    payload: EditMessageRequest,
  ): Promise<ChatResponse> {
    return this.requestJson<ChatResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/messages/${encodeURIComponent(messageId)}/edit`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
  }

  regenerateMessage(
    sessionId: string,
    messageId: string,
    payload?: RegenerateMessageRequest,
  ): Promise<ChatResponse> {
    return this.requestJson<ChatResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/messages/${encodeURIComponent(messageId)}/regenerate`,
      {
        method: "POST",
        body: JSON.stringify(payload ?? {}),
      },
    );
  }

  branchFromMessage(sessionId: string, messageId: string): Promise<SessionResponse> {
    return this.requestJson<SessionResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/messages/${encodeURIComponent(messageId)}/branch`,
      {
        method: "POST",
      },
    );
  }

  listApprovals(status?: "pending" | "approved" | "denied" | "expired"): Promise<ApprovalResponse[]> {
    const query = status ? `?status=${encodeURIComponent(status)}` : "";
    return this.requestJson<ApprovalResponse[]>(`/approvals${query}`);
  }

  resolveApproval(
    approvalId: string,
    payload: ResolveApprovalRequest,
  ): Promise<ResolveApprovalResponse> {
    const body: ResolveApprovalRequest = {
      decision: payload.decision,
      ...(payload.approved_by !== undefined ? { approved_by: payload.approved_by } : {}),
      ...(payload.send_pin !== undefined ? { send_pin: payload.send_pin } : {}),
      ...(payload.payload_sha256 !== undefined ? { payload_sha256: payload.payload_sha256 } : {}),
      ...(payload.feedback !== undefined ? { feedback: payload.feedback } : {}),
    };
    return this.requestJson<ResolveApprovalResponse>(
      `/approvals/${encodeURIComponent(approvalId)}/resolve`,
      {
        method: "POST",
        body: JSON.stringify(body),
      },
    );
  }

  getExternalSendSecurity(): Promise<ExternalSendSecurityStatus> {
    return this.requestJson<ExternalSendSecurityStatus>("/security/external-send");
  }

  toggleExternalSend(enabled: boolean): Promise<ExternalSendSecurityStatus> {
    return this.requestJson<ExternalSendSecurityStatus>("/security/external-send/toggle", {
      method: "PUT",
      body: JSON.stringify({ enabled }),
    });
  }

  updateSendPin(payload: {
    new_pin: string;
    current_pin?: string;
  }): Promise<ExternalSendSecurityStatus> {
    const body: { new_pin: string; current_pin?: string } = {
      new_pin: payload.new_pin,
      ...(payload.current_pin !== undefined ? { current_pin: payload.current_pin } : {}),
    };
    return this.requestJson<ExternalSendSecurityStatus>("/security/send-pin", {
      method: "POST",
      body: JSON.stringify(body),
    });
  }

  resetSendPinPolkit(payload?: { new_pin?: string }): Promise<ExternalSendSecurityStatus> {
    const body = payload?.new_pin ? { new_pin: payload.new_pin } : {};
    return this.requestJson<ExternalSendSecurityStatus>("/security/send-pin/reset-polkit", {
      method: "POST",
      body: JSON.stringify(body),
    });
  }

  listAudit(params?: { sessionId?: string; limit?: number }): Promise<AuditEventResponse[]> {
    const search = new URLSearchParams();
    if (params?.sessionId) {
      search.set("session_id", params.sessionId);
    }
    if (params?.limit) {
      search.set("limit", String(params.limit));
    }
    const qs = search.toString();
    return this.requestJson<AuditEventResponse[]>(`/audit${qs ? `?${qs}` : ""}`);
  }

  private buildActivitySearchParams(params?: ActivityQueryParams): URLSearchParams {
    const search = new URLSearchParams();
    if (params?.scope) {
      search.set("scope", params.scope);
    }
    if (params?.action_type) {
      search.set("action_type", params.action_type);
    }
    if (params?.session_id) {
      search.set("session_id", params.session_id);
    }
    if (params?.tool_name) {
      search.set("tool_name", params.tool_name);
    }
    if (params?.status) {
      search.set("status", params.status);
    }
    if (params?.q && params.q.trim()) {
      search.set("q", params.q.trim());
    }
    if (params?.from_date) {
      search.set("from_date", params.from_date);
    }
    if (params?.to_date) {
      search.set("to_date", params.to_date);
    }
    if (params?.sort_by) {
      search.set("sort_by", params.sort_by);
    }
    if (params?.sort_dir) {
      search.set("sort_dir", params.sort_dir);
    }
    if (params?.limit !== undefined) {
      search.set("limit", String(params.limit));
    }
    if (params?.offset !== undefined) {
      search.set("offset", String(params.offset));
    }
    return search;
  }

  getActivity(params?: ActivityQueryParams): Promise<ActivityListResponse> {
    const qs = this.buildActivitySearchParams(params).toString();
    return this.requestJson<ActivityListResponse>(`/activity${qs ? `?${qs}` : ""}`);
  }

  async exportActivity(
    format: "json" | "csv",
    params?: Omit<ActivityQueryParams, "offset">,
  ): Promise<{ blob: Blob; filename: string }> {
    const search = this.buildActivitySearchParams(params);
    search.set("format", format);
    const fetchFn = this.fetchImpl;
    const response = await fetchFn(`${this.baseUrl}/activity/export?${search.toString()}`, {
      method: "GET",
      headers: {
        ...(this.token ? { Authorization: `Bearer ${this.token}` } : {}),
      },
    });
    if (!response.ok) {
      throw await this.parseErrorResponse(response);
    }
    const cd = response.headers.get("Content-Disposition") ?? "";
    const match = /filename="?([^";]+)"?/i.exec(cd);
    const filename = match?.[1]?.trim() || `assistant-activity.${format}`;
    const blob = await response.blob();
    return { blob, filename };
  }

  deleteActivityEntry(entryId: string): Promise<ActivityDeleteResponse> {
    return this.requestJson<ActivityDeleteResponse>(
      `/activity/${encodeURIComponent(entryId)}`,
      {
        method: "DELETE",
      },
    );
  }

  deleteActivityRange(params: {
    from_date?: string;
    to_date?: string;
    scope?: ActivityScope;
  }): Promise<ActivityBulkDeleteResponse> {
    const search = new URLSearchParams();
    if (params.from_date) {
      search.set("from_date", params.from_date);
    }
    if (params.to_date) {
      search.set("to_date", params.to_date);
    }
    if (params.scope) {
      search.set("scope", params.scope);
    }
    const qs = search.toString();
    return this.requestJson<ActivityBulkDeleteResponse>(`/activity${qs ? `?${qs}` : ""}`, {
      method: "DELETE",
    });
  }

  deleteActivityOlderThan(params: {
    older_than_days: number;
    scope?: ActivityScope;
  }): Promise<ActivityBulkDeleteResponse> {
    const search = new URLSearchParams();
    search.set("older_than_days", String(params.older_than_days));
    if (params.scope) {
      search.set("scope", params.scope);
    }
    return this.requestJson<ActivityBulkDeleteResponse>(`/activity?${search.toString()}`, {
      method: "DELETE",
    });
  }

  getProfile(): Promise<UserProfileResponse> {
    return this.requestJson<UserProfileResponse>("/profile");
  }

  updateProfile(patch: UpdateUserProfileRequest): Promise<UserProfileResponse> {
    return this.requestJson<UserProfileResponse>("/profile", {
      method: "PUT",
      body: JSON.stringify(patch),
    });
  }

  getPromptSettings(): Promise<PromptSettingsResponse> {
    return this.requestJson<PromptSettingsResponse>("/settings/prompts");
  }

  updatePromptSettings(sections: Record<string, string>): Promise<PromptSettingsResponse> {
    return this.requestJson<PromptSettingsResponse>("/settings/prompts", {
      method: "PUT",
      body: JSON.stringify({ sections }),
    });
  }

  resetPromptSettings(section?: string | null): Promise<PromptSettingsResponse> {
    return this.requestJson<PromptSettingsResponse>("/settings/prompts/reset", {
      method: "POST",
      body: JSON.stringify({ section: section ?? null }),
    });
  }

  fetchPrompts(): Promise<PromptSettingsResponse> {
    return this.requestJson<PromptSettingsResponse>("/settings/prompts");
  }

  updatePrompts(payload: {
    tier: PromptTier;
    updates: Record<string, string>;
  }): Promise<PromptSettingsResponse> {
    return this.requestJson<PromptSettingsResponse>("/settings/prompts", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  }

  resetPrompts(payload?: {
    section_key?: string | null;
    tier?: PromptTier | "all";
  }): Promise<PromptSettingsResponse> {
    return this.requestJson<PromptSettingsResponse>("/settings/prompts/reset", {
      method: "POST",
      body: JSON.stringify({
        section_key: payload?.section_key ?? null,
        tier: payload?.tier ?? "all",
      }),
    });
  }

  fetchPromptPreview(params: {
    tier: PromptTier;
    family: PromptFamily;
    coding_mode: "ask" | "plan" | "code";
    supports_parallel_tool_calls?: boolean;
  }): Promise<PromptPreviewResponse> {
    const search = new URLSearchParams({
      tier: params.tier,
      family: params.family,
      coding_mode: params.coding_mode,
    });
    if (params.supports_parallel_tool_calls !== undefined) {
      search.set("supports_parallel_tool_calls", String(params.supports_parallel_tool_calls));
    }
    return this.requestJson<PromptPreviewResponse>(`/settings/prompts/preview?${search.toString()}`);
  }

  listMemories(params?: {
    memory_type?: MemoryType | "";
    q?: string;
    limit?: number;
  }): Promise<MemoryListResponse> {
    const search = new URLSearchParams();
    if (params?.memory_type) {
      search.set("memory_type", params.memory_type);
    }
    if (params?.q && params.q.trim()) {
      search.set("q", params.q.trim());
    }
    if (params?.limit) {
      search.set("limit", String(params.limit));
    }
    const qs = search.toString();
    return this.requestJson<MemoryListResponse>(`/memories${qs ? `?${qs}` : ""}`);
  }

  createMemory(payload: CreateMemoryRequest): Promise<MemoryItemResponse> {
    return this.requestJson<MemoryItemResponse>("/memories", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  updateMemory(memoryId: string, patch: UpdateMemoryRequest): Promise<MemoryItemResponse> {
    return this.requestJson<MemoryItemResponse>(`/memories/${encodeURIComponent(memoryId)}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    });
  }

  deleteMemory(memoryId: string): Promise<DeleteMemoryResponse> {
    return this.requestJson<DeleteMemoryResponse>(`/memories/${encodeURIComponent(memoryId)}`, {
      method: "DELETE",
    });
  }

  summarizeSession(sessionId: string): Promise<SummarizeSessionResponse> {
    return this.requestJson<SummarizeSessionResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/summarize`,
      {
        method: "POST",
      },
    );
  }

  getSystemTools(): Promise<SystemToolsResponse> {
    return this.requestJson<SystemToolsResponse>("/system/tools");
  }

  listSkills(options?: {
    workspacePath?: string | null;
    workspaceTrusted?: boolean;
  }): Promise<SkillListResponse> {
    const cleanWs = options?.workspacePath?.trim();
    if (!cleanWs) {
      return this.requestJson<SkillListResponse>("/skills");
    }
    const search = new URLSearchParams();
    search.set("workspace_path", cleanWs);
    if (typeof options?.workspaceTrusted === "boolean") {
      search.set("workspace_trusted", options.workspaceTrusted ? "true" : "false");
    }
    return this.requestJson<SkillListResponse>(`/skills?${search.toString()}`);
  }

  getSkill(
    slug: string,
    options?: {
      workspacePath?: string | null;
      workspaceTrusted?: boolean;
    },
  ): Promise<SkillDetailResponse> {
    const cleanWs = options?.workspacePath?.trim();
    const base = `/skills/${encodeURIComponent(slug)}`;
    if (!cleanWs) {
      return this.requestJson<SkillDetailResponse>(base);
    }
    const search = new URLSearchParams();
    search.set("workspace_path", cleanWs);
    if (typeof options?.workspaceTrusted === "boolean") {
      search.set("workspace_trusted", options.workspaceTrusted ? "true" : "false");
    }
    return this.requestJson<SkillDetailResponse>(`${base}?${search.toString()}`);
  }

  createSkill(payload: CreateSkillRequest): Promise<SkillDetailResponse> {
    return this.requestJson<SkillDetailResponse>("/skills", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  updateSkill(slug: string, payload: UpdateSkillRequest): Promise<SkillDetailResponse> {
    return this.requestJson<SkillDetailResponse>(`/skills/${encodeURIComponent(slug)}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  }

  toggleSkill(slug: string, enabled: boolean): Promise<SkillDetailResponse> {
    return this.requestJson<SkillDetailResponse>(`/skills/${encodeURIComponent(slug)}/toggle`, {
      method: "PATCH",
      body: JSON.stringify({ enabled }),
    });
  }

  deleteSkill(slug: string): Promise<DeleteSkillResponse> {
    return this.requestJson<DeleteSkillResponse>(`/skills/${encodeURIComponent(slug)}`, {
      method: "DELETE",
    });
  }

  reloadSkills(): Promise<SkillListResponse> {
    return this.requestJson<SkillListResponse>("/skills/reload", {
      method: "POST",
    });
  }

  listDataFiles(params?: { category?: string; q?: string }): Promise<DataFilesListResponse> {
    const search = new URLSearchParams();
    if (params?.category) {
      search.set("category", params.category);
    }
    if (params?.q && params.q.trim()) {
      search.set("q", params.q.trim());
    }
    const qs = search.toString();
    return this.requestJson<DataFilesListResponse>(`/data/files${qs ? `?${qs}` : ""}`);
  }

  searchDataVault(
    q: string,
    params?: { category?: string; limit?: number },
  ): Promise<DataSearchResponse> {
    const search = new URLSearchParams({ q });
    if (params?.category) {
      search.set("category", params.category);
    }
    if (params?.limit) {
      search.set("limit", String(params.limit));
    }
    return this.requestJson<DataSearchResponse>(`/data/search?${search.toString()}`);
  }

  reindexDataVault(): Promise<DataReindexResponse> {
    return this.requestJson<DataReindexResponse>("/data/reindex", {
      method: "POST",
    });
  }

  uploadDataFile(file: File, folder = "files"): Promise<DataFileItemResponse> {
    const formData = new FormData();
    formData.append("file", file);
    formData.append("folder", folder);
    return this.requestMultipart<DataFileItemResponse>("/data/upload", formData);
  }

  deleteDataFile(relPath: string): Promise<DataDeleteResponse> {
    const encodedPath = relPath
      .split("/")
      .filter((seg) => seg.length > 0)
      .map((seg) => encodeURIComponent(seg))
      .join("/");
    return this.requestJson<DataDeleteResponse>(`/data/files/${encodedPath}`, {
      method: "DELETE",
    });
  }

  getSessionWorkspace(sessionId: string): Promise<SessionWorkspaceResponse> {
    return this.requestJson<SessionWorkspaceResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/workspace`,
    );
  }

  uploadSessionFile(sessionId: string, file: File): Promise<WorkspaceAttachmentResponse> {
    const formData = new FormData();
    formData.append("file", file);
    return this.requestMultipart<WorkspaceAttachmentResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/attachments/file`,
      formData,
    );
  }

  deleteSessionAttachment(
    sessionId: string,
    attachmentId: string,
  ): Promise<DeleteWorkspaceAttachmentResponse> {
    return this.requestJson<DeleteWorkspaceAttachmentResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/attachments/${encodeURIComponent(attachmentId)}`,
      {
        method: "DELETE",
      },
    );
  }

  listWorkspaceAttachments(): Promise<WorkspaceAttachmentsListResponse> {
    return this.requestJson<WorkspaceAttachmentsListResponse>("/workspace/attachments");
  }

  deleteWorkspaceAttachment(attachmentId: string): Promise<DeleteWorkspaceAttachmentResponse> {
    return this.requestJson<DeleteWorkspaceAttachmentResponse>(
      `/workspace/attachments/${encodeURIComponent(attachmentId)}`,
      {
        method: "DELETE",
      },
    );
  }

  listWorkspaceRepos(): Promise<WorkspaceReposListResponse> {
    return this.requestJson<WorkspaceReposListResponse>("/workspace/repos");
  }

  cloneWorkspaceRepo(payload: CloneWorkspaceRepoRequest): Promise<WorkspaceRepoResponse> {
    return this.requestJson<WorkspaceRepoResponse>("/workspace/repos/clone", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  unshallowWorkspaceRepo(repoId: string): Promise<WorkspaceRepoResponse> {
    return this.requestJson<WorkspaceRepoResponse>(
      `/workspace/repos/${encodeURIComponent(repoId)}/unshallow`,
      {
        method: "POST",
      },
    );
  }

  detachSessionRepo(sessionId: string, repoId: string): Promise<DetachSessionRepoResponse> {
    return this.requestJson<DetachSessionRepoResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/repos/${encodeURIComponent(repoId)}`,
      {
        method: "DELETE",
      },
    );
  }

  deleteWorkspaceRepo(repoId: string): Promise<DeleteWorkspaceRepoResponse> {
    return this.requestJson<DeleteWorkspaceRepoResponse>(
      `/workspace/repos/${encodeURIComponent(repoId)}`,
      {
        method: "DELETE",
      },
    );
  }

  getConnectors(): Promise<ConnectorsResponse> {
    return this.requestJson<ConnectorsResponse>("/connectors");
  }

  listCustomMcps(): Promise<CustomMcpListResponse> {
    return this.requestJson<CustomMcpListResponse>("/mcps/custom");
  }

  createCustomMcp(payload: CustomMcpCreatePayload): Promise<CustomMcpServerItem> {
    return this.requestJson<CustomMcpServerItem>("/mcps/custom", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  updateCustomMcp(
    serverId: string,
    payload: CustomMcpUpdatePayload,
  ): Promise<CustomMcpServerItem> {
    return this.requestJson<CustomMcpServerItem>(
      `/mcps/custom/${encodeURIComponent(serverId)}`,
      {
        method: "PUT",
        body: JSON.stringify(payload),
      },
    );
  }

  reloadCustomMcp(serverId: string): Promise<CustomMcpServerItem> {
    return this.requestJson<CustomMcpServerItem>(
      `/mcps/custom/${encodeURIComponent(serverId)}/reload`,
      {
        method: "POST",
      },
    );
  }

  deleteCustomMcp(serverId: string): Promise<CustomMcpDeleteResponse> {
    return this.requestJson<CustomMcpDeleteResponse>(
      `/mcps/custom/${encodeURIComponent(serverId)}`,
      {
        method: "DELETE",
      },
    );
  }

  getGoogleMcpStatus(): Promise<GoogleMcpStatusResponse> {
    return this.requestJson<GoogleMcpStatusResponse>("/mcps/google");
  }

  uploadGoogleClientSecret(
    payload: GoogleClientSecretUploadPayload,
  ): Promise<GoogleMcpStatusResponse> {
    if (typeof File !== "undefined" && payload instanceof File) {
      const formData = new FormData();
      formData.append("file", payload);
      return this.requestMultipart<GoogleMcpStatusResponse>("/mcps/google/client-secret", formData);
    }
    return this.requestJson<GoogleMcpStatusResponse>("/mcps/google/client-secret", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  deleteGoogleClientSecret(): Promise<GoogleClientSecretStatusResponse> {
    return this.requestJson<GoogleClientSecretStatusResponse>("/mcps/google/client-secret", {
      method: "DELETE",
    });
  }

  startGoogleOAuth(payload: StartGoogleOAuthPayload): Promise<StartGoogleOAuthResponse> {
    return this.requestJson<StartGoogleOAuthResponse>("/mcps/google/oauth/start", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  getGoogleOAuthStatus(sessionId: string): Promise<GoogleOAuthStatusResponse> {
    return this.requestJson<GoogleOAuthStatusResponse>(
      `/mcps/google/oauth/status/${encodeURIComponent(sessionId)}`,
    );
  }

  updateGoogleAccount(
    accountId: string,
    payload: UpdateGoogleAccountPayload,
  ): Promise<GoogleAccountItem> {
    return this.requestJson<GoogleAccountItem>(
      `/mcps/google/accounts/${encodeURIComponent(accountId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
      },
    );
  }

  testGoogleAccount(accountId: string): Promise<TestGoogleAccountResponse> {
    return this.requestJson<TestGoogleAccountResponse>(
      `/mcps/google/accounts/${encodeURIComponent(accountId)}/test`,
      {
        method: "POST",
      },
    );
  }

  deleteGoogleAccount(
    accountId: string,
    revoke = true,
  ): Promise<DeleteGoogleAccountResponse> {
    return this.requestJson<DeleteGoogleAccountResponse>(
      `/mcps/google/accounts/${encodeURIComponent(accountId)}?revoke=${revoke ? "true" : "false"}`,
      {
        method: "DELETE",
      },
    );
  }

  getGitHubMcpStatus(): Promise<GitHubMcpStatusResponse> {
    return this.requestJson<GitHubMcpStatusResponse>("/mcps/github");
  }

  connectGitHubPat(payload: ConnectGitHubPatPayload): Promise<GitHubAccountItem> {
    return this.requestJson<GitHubAccountItem>("/mcps/github/accounts", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  importGitHubFromGh(payload: ImportGitHubGhPayload = {}): Promise<GitHubAccountItem> {
    return this.requestJson<GitHubAccountItem>("/mcps/github/accounts/import-gh", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  updateGitHubAccount(
    accountId: string,
    payload: UpdateGitHubAccountPayload,
  ): Promise<GitHubAccountItem> {
    return this.requestJson<GitHubAccountItem>(
      `/mcps/github/accounts/${encodeURIComponent(accountId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
      },
    );
  }

  swapGitHubToken(
    accountId: string,
    payload: SwapGitHubTokenPayload,
  ): Promise<GitHubAccountItem> {
    return this.requestJson<GitHubAccountItem>(
      `/mcps/github/accounts/${encodeURIComponent(accountId)}/token`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
  }

  testGitHubAccount(accountId: string): Promise<TestGitHubAccountResponse> {
    return this.requestJson<TestGitHubAccountResponse>(
      `/mcps/github/accounts/${encodeURIComponent(accountId)}/test`,
      {
        method: "POST",
      },
    );
  }

  deleteGitHubAccount(accountId: string): Promise<DeleteGitHubAccountResponse> {
    return this.requestJson<DeleteGitHubAccountResponse>(
      `/mcps/github/accounts/${encodeURIComponent(accountId)}`,
      {
        method: "DELETE",
      },
    );
  }

  updateSessionPinnedSkills(
    sessionId: string,
    pinnedSkills: string[],
  ): Promise<SessionSkillsResponse> {
    return this.requestJson<SessionSkillsResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/skills`,
      {
        method: "PATCH",
        body: JSON.stringify({ pinned_skills: pinnedSkills }),
      },
    );
  }

  getOpsStatus(): Promise<OpsStatusResponse> {
    return this.requestJson<OpsStatusResponse>("/ops/status");
  }

  runDoctor(): Promise<OpsDoctorResponse> {
    return this.requestJson<OpsDoctorResponse>("/ops/doctor", {
      method: "POST",
    });
  }

  listBackups(): Promise<BackupListResponse> {
    return this.requestJson<BackupListResponse>("/ops/backups");
  }

  createBackup(keep = 7): Promise<CreateBackupResponse> {
    return this.requestJson<CreateBackupResponse>("/ops/backups", {
      method: "POST",
      body: JSON.stringify({ keep }),
    });
  }

  verifyBackup(backupName: string): Promise<VerifyBackupResponse> {
    return this.requestJson<VerifyBackupResponse>(
      `/ops/backups/${encodeURIComponent(backupName)}/verify`,
      {
        method: "POST",
      },
    );
  }

  deleteBackup(backupName: string): Promise<DeleteBackupResponse> {
    return this.requestJson<DeleteBackupResponse>(
      `/ops/backups/${encodeURIComponent(backupName)}`,
      {
        method: "DELETE",
      },
    );
  }

  previewCleanup(days = 7): Promise<CleanupResponse> {
    return this.requestJson<CleanupResponse>(
      `/ops/cleanup/preview?days=${encodeURIComponent(String(days))}`,
    );
  }

  applyCleanup(days = 7): Promise<CleanupResponse> {
    return this.requestJson<CleanupResponse>("/ops/cleanup/apply", {
      method: "POST",
      body: JSON.stringify({ days }),
    });
  }

  checkpointSqlite(): Promise<SqliteCheckpointResponse> {
    return this.requestJson<SqliteCheckpointResponse>("/ops/sqlite/checkpoint", {
      method: "POST",
    });
  }

  getServiceLogs(service: OpsServiceName, lines = 80): Promise<ServiceLogsResponse> {
    return this.requestJson<ServiceLogsResponse>(
      `/ops/logs/${encodeURIComponent(service)}?lines=${encodeURIComponent(String(lines))}`,
    );
  }

  runFullStackAudit(): Promise<AuditJobResponse> {
    return this.requestJson<AuditJobResponse>("/ops/audit/run", {
      method: "POST",
    });
  }

  getFullStackAuditStatus(): Promise<AuditJobResponse> {
    return this.requestJson<AuditJobResponse>("/ops/audit/status");
  }

  getCloudPresets(): Promise<CloudPresetsResponse> {
    return this.requestJson<CloudPresetsResponse>("/cloud/presets");
  }

  getCloudOverview(): Promise<CloudOverviewResponse> {
    return this.requestJson<CloudOverviewResponse>("/cloud/overview");
  }

  createCloudProvider(payload: CreateCloudProviderRequest): Promise<CloudProviderResponse> {
    return this.requestJson<CloudProviderResponse>("/cloud/providers", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  updateCloudProvider(
    providerId: string,
    payload: UpdateCloudProviderRequest,
  ): Promise<CloudProviderResponse> {
    return this.requestJson<CloudProviderResponse>(
      `/cloud/providers/${encodeURIComponent(providerId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
      },
    );
  }

  deleteCloudProvider(providerId: string): Promise<DeleteCloudProviderResponse> {
    return this.requestJson<DeleteCloudProviderResponse>(
      `/cloud/providers/${encodeURIComponent(providerId)}`,
      {
        method: "DELETE",
      },
    );
  }

  addCloudProviderKey(
    providerId: string,
    payload: CreateCloudApiKeyRequest,
  ): Promise<CloudApiKeySummary> {
    return this.requestJson<CloudApiKeySummary>(
      `/cloud/providers/${encodeURIComponent(providerId)}/keys`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
  }

  updateCloudProviderKey(
    providerId: string,
    keyId: string,
    payload: UpdateCloudApiKeyRequest,
  ): Promise<CloudApiKeySummary> {
    return this.requestJson<CloudApiKeySummary>(
      `/cloud/providers/${encodeURIComponent(providerId)}/keys/${encodeURIComponent(keyId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
      },
    );
  }

  deleteCloudProviderKey(
    providerId: string,
    keyId: string,
  ): Promise<DeleteCloudApiKeyResponse> {
    return this.requestJson<DeleteCloudApiKeyResponse>(
      `/cloud/providers/${encodeURIComponent(providerId)}/keys/${encodeURIComponent(keyId)}`,
      {
        method: "DELETE",
      },
    );
  }

  resetCloudProviderKey(
    providerId: string,
    keyId: string,
  ): Promise<ResetCloudApiKeyResponse> {
    return this.requestJson<ResetCloudApiKeyResponse>(
      `/cloud/providers/${encodeURIComponent(providerId)}/keys/${encodeURIComponent(keyId)}/reset`,
      {
        method: "POST",
      },
    );
  }

  syncCloudProvider(providerId: string): Promise<CloudProviderSyncResult> {
    return this.requestJson<CloudProviderSyncResult>(
      `/cloud/providers/${encodeURIComponent(providerId)}/sync`,
      {
        method: "POST",
      },
    );
  }

  syncAllCloudProviders(): Promise<CloudSyncAllResponse> {
    return this.requestJson<CloudSyncAllResponse>("/cloud/sync", {
      method: "POST",
    });
  }

  updateCloudSyncSettings(
    payload: UpdateCloudSyncSettingsRequest,
  ): Promise<CloudSyncSettings> {
    return this.requestJson<CloudSyncSettings>("/cloud/sync-settings", {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  }

  pruneDeprecatedCloudModels(): Promise<CloudPruneDeprecatedResponse> {
    return this.requestJson<CloudPruneDeprecatedResponse>("/cloud/models/prune-deprecated", {
      method: "POST",
    });
  }

  createCloudModel(payload: CreateCloudModelRequest): Promise<CloudModelResponse> {
    return this.requestJson<CloudModelResponse>("/cloud/models", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  updateCloudModel(
    modelSlug: string,
    payload: UpdateCloudModelRequest,
  ): Promise<CloudModelResponse> {
    return this.requestJson<CloudModelResponse>(
      `/cloud/models/${encodeURIComponent(modelSlug)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
      },
    );
  }

  deleteCloudModel(modelSlug: string): Promise<DeleteCloudModelResponse> {
    return this.requestJson<DeleteCloudModelResponse>(
      `/cloud/models/${encodeURIComponent(modelSlug)}`,
      {
        method: "DELETE",
      },
    );
  }

  testCloudModel(modelSlug: string): Promise<TestCloudModelResponse> {
    return this.requestJson<TestCloudModelResponse>(
      `/cloud/models/${encodeURIComponent(modelSlug)}/test`,
      {
        method: "POST",
      },
    );
  }

  resetCloudModel(modelSlug: string): Promise<ResetCloudModelResponse> {
    return this.requestJson<ResetCloudModelResponse>(
      `/cloud/models/${encodeURIComponent(modelSlug)}/reset`,
      {
        method: "POST",
      },
    );
  }

  updateCloudBudgets(payload: UpdateCloudBudgetRequest): Promise<CloudBudgetResponse> {
    return this.requestJson<CloudBudgetResponse>("/cloud/budgets", {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  }

  getCloudUsage(days = 7): Promise<CloudUsageResponse> {
    return this.requestJson<CloudUsageResponse>(
      `/cloud/usage?days=${encodeURIComponent(String(days))}`,
    );
  }

  getWebLlmStatus(): Promise<WebLlmStatusResponse> {
    return this.requestJson<WebLlmStatusResponse>("/web-llm/status");
  }

  updateWebLlmSettings(payload: UpdateWebLlmSettingsRequest): Promise<WebLlmStatusResponse> {
    return this.requestJson<WebLlmStatusResponse>("/web-llm/settings", {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  }

  openWebLlmSignIn(site?: WebLlmSiteId): Promise<WebLlmSignInResponse> {
    return this.requestJson<WebLlmSignInResponse>("/web-llm/open-signin", {
      method: "POST",
      body: JSON.stringify(site ? { site } : {}),
    });
  }

  focusWebLlmBrowser(): Promise<WebLlmFocusResponse> {
    return this.requestJson<WebLlmFocusResponse>("/web-llm/focus", {
      method: "POST",
    });
  }

  closeWebLlmBrowser(): Promise<WebLlmCloseBrowserResponse> {
    return this.requestJson<WebLlmCloseBrowserResponse>("/web-llm/close-browser", {
      method: "POST",
    });
  }

  testWebLlm(opts?: WebLlmTestRequest): Promise<WebLlmTestResponse> {
    return this.requestJson<WebLlmTestResponse>("/web-llm/test", {
      method: "POST",
      body: JSON.stringify(opts ?? {}),
    });
  }

  getBrowserStatus(): Promise<BrowserStatusResponse> {
    return this.requestJson<BrowserStatusResponse>("/browser/status");
  }

  updateBrowserSettings(payload: UpdateBrowserSettingsRequest): Promise<BrowserStatusResponse> {
    return this.requestJson<BrowserStatusResponse>("/browser/settings", {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  }

  getBrowserPolicy(): Promise<BrowserPolicyResponse> {
    return this.requestJson<BrowserPolicyResponse>("/browser/policy");
  }

  addBrowserAllowlist(domain: string): Promise<BrowserPolicyResponse> {
    return this.requestJson<BrowserPolicyResponse>("/browser/policy/allowlist", {
      method: "POST",
      body: JSON.stringify({ domain }),
    });
  }

  removeBrowserAllowlist(domain: string): Promise<BrowserPolicyResponse> {
    return this.requestJson<BrowserPolicyResponse>(
      `/browser/policy/allowlist/${encodeURIComponent(domain)}`,
      {
        method: "DELETE",
      },
    );
  }

  addBrowserBlocklist(domain: string): Promise<BrowserPolicyResponse> {
    return this.requestJson<BrowserPolicyResponse>("/browser/policy/blocklist", {
      method: "POST",
      body: JSON.stringify({ domain }),
    });
  }

  removeBrowserBlocklist(domain: string): Promise<BrowserPolicyResponse> {
    return this.requestJson<BrowserPolicyResponse>(
      `/browser/policy/blocklist/${encodeURIComponent(domain)}`,
      {
        method: "DELETE",
      },
    );
  }

  clearBrowserHistory(): Promise<{
    ok: boolean;
    deleted_count?: number | null;
  }> {
    return this.requestJson<{ ok: boolean; deleted_count?: number | null }>("/browser/history", {
      method: "DELETE",
    });
  }

  deleteBrowserHistoryEntry(domain: string): Promise<{
    ok: boolean;
    deleted?: boolean | null;
    domain?: string | null;
  }> {
    return this.requestJson<{ ok: boolean; deleted?: boolean | null; domain?: string | null }>(
      `/browser/history/${encodeURIComponent(domain)}`,
      {
        method: "DELETE",
      },
    );
  }

  closeBrowser(): Promise<BrowserCloseResponse> {
    return this.requestJson<BrowserCloseResponse>("/browser/close", {
      method: "POST",
    });
  }

  runBrowserDoctor(opts?: BrowserDoctorRequest): Promise<BrowserDoctorResponse> {
    return this.requestJson<BrowserDoctorResponse>("/browser/doctor", {
      method: "POST",
      body: JSON.stringify(opts ?? {}),
    });
  }

  continueBrowserRun(
    runId: string,
    opts?: BrowserContinueRunRequest,
  ): Promise<BrowserRunActionResponse> {
    return this.requestJson<BrowserRunActionResponse>(
      `/browser/runs/${encodeURIComponent(runId)}/continue`,
      {
        method: "POST",
        body: JSON.stringify(opts ?? {}),
      },
    );
  }

  takeoverBrowserRun(runId: string): Promise<BrowserRunActionResponse> {
    return this.requestJson<BrowserRunActionResponse>(
      `/browser/runs/${encodeURIComponent(runId)}/takeover`,
      {
        method: "POST",
      },
    );
  }

  resumeWebLlmProvider(site: WebLlmSiteId): Promise<WebLlmResumeResponse> {
    return this.requestJson<WebLlmResumeResponse>(
      `/web-llm/providers/${encodeURIComponent(site)}/resume`,
      {
        method: "POST",
      },
    );
  }

  getBrowserProfiles(): Promise<BrowserProfilesResponse> {
    return this.requestJson<BrowserProfilesResponse>("/profile/browser-profiles");
  }

  clearBrowserProfileCache(profileId: string): Promise<ClearBrowserCacheResponse> {
    return this.requestJson<ClearBrowserCacheResponse>(
      `/profile/browser-profiles/${encodeURIComponent(profileId)}/clear-cache`,
      {
        method: "POST",
      },
    );
  }

  resetBrowserProfileData(profileId: string): Promise<ResetBrowserProfileResponse> {
    return this.requestJson<ResetBrowserProfileResponse>(
      `/profile/browser-profiles/${encodeURIComponent(profileId)}/reset-data`,
      {
        method: "POST",
      },
    );
  }

  // -------------------------------------------------------------------------
  // Phase 14C: Coding Workspace, History, Changes & Orchestrator API
  // -------------------------------------------------------------------------

  getCodingPolicy(): Promise<CodingPolicyResponse> {
    return this.requestJson<CodingPolicyResponse>("/coding/policy");
  }

  updateCodingPolicy(payload: UpdateCodingPolicyRequest): Promise<CodingPolicyResponse> {
    return this.requestJson<CodingPolicyResponse>("/coding/policy", {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  }

  updateProtectedCodingPolicy(
    payload: UpdateProtectedCodingPolicyRequest,
  ): Promise<CodingPolicyResponse> {
    return this.requestJson<CodingPolicyResponse>("/coding/policy/protected", {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  }

  getCodingHistory(limit = 100): Promise<CodingHistoryListResponse> {
    return this.requestJson<CodingHistoryListResponse>(
      `/coding/history?limit=${encodeURIComponent(String(limit))}`,
    );
  }

  clearCodingHistory(): Promise<CodingHistoryDeleteResponse> {
    return this.requestJson<CodingHistoryDeleteResponse>("/coding/history", {
      method: "DELETE",
    });
  }

  getCodingChanges(sessionId?: string | null): Promise<CodingChangesListResponse> {
    const qs = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
    return this.requestJson<CodingChangesListResponse>(`/coding/changes${qs}`);
  }

  acceptCodingChange(changeId: string): Promise<CodingChangeActionResponse> {
    return this.requestJson<CodingChangeActionResponse>(
      `/coding/changes/${encodeURIComponent(changeId)}/accept`,
      { method: "POST" },
    );
  }

  async revertCodingChange(
    changeId: string,
    opts?: { force?: boolean },
  ): Promise<CodingChangeActionResponse> {
    const url = `${this.baseUrl}/coding/changes/${encodeURIComponent(changeId)}/revert`;
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (this.token) {
      headers.Authorization = `Bearer ${this.token}`;
    }
    const resp = await this.fetchImpl(url, {
      method: "POST",
      headers,
      body: JSON.stringify({ force: Boolean(opts?.force) }),
    });
    const text = await resp.text();
    let parsed: CodingChangeActionResponse | null = null;
    try {
      parsed = text ? (JSON.parse(text) as CodingChangeActionResponse) : null;
    } catch {
      parsed = null;
    }
    if (resp.status === 409 && parsed && parsed.conflict) {
      return parsed;
    }
    if (!resp.ok) {
      const detail =
        (parsed as unknown as { detail?: string } | null)?.detail ||
        parsed?.error ||
        parsed?.reason ||
        text ||
        `HTTP ${resp.status}`;
      throw new DaemonApiError(resp.status, detail);
    }
    return parsed ?? { ok: true };
  }

  acceptAllCodingChanges(sessionId?: string | null): Promise<CodingChangeActionResponse> {
    const qs = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
    return this.requestJson<CodingChangeActionResponse>(`/coding/changes/accept-all${qs}`, {
      method: "POST",
    });
  }

  revertAllCodingChanges(opts?: {
    sessionId?: string | null;
    force?: boolean;
  }): Promise<CodingChangeActionResponse> {
    const qs = opts?.sessionId ? `?session_id=${encodeURIComponent(opts.sessionId)}` : "";
    return this.requestJson<CodingChangeActionResponse>(`/coding/changes/revert-all${qs}`, {
      method: "POST",
      body: JSON.stringify({ force: Boolean(opts?.force) }),
    });
  }

  getCodingDoctor(): Promise<CodingDoctorResponse> {
    return this.requestJson<CodingDoctorResponse>("/coding/doctor");
  }

  clearCodingSandboxCache(): Promise<CodingCacheClearResponse> {
    return this.requestJson<CodingCacheClearResponse>("/coding/cache/clear", {
      method: "POST",
    });
  }

  listCheckpoints(sessionId?: string | null): Promise<CheckpointsListResponse> {
    const qs = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
    return this.requestJson<CheckpointsListResponse>(`/coding/checkpoints${qs}`);
  }

  getSessionChanges(sessionId: string): Promise<SessionChangesResponse> {
    return this.requestJson<SessionChangesResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/changes`,
    );
  }

  getSessionChangeDiff(sessionId: string, filePath: string): Promise<SessionChangeDiffResponse> {
    return this.requestJson<SessionChangeDiffResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/changes/diff?path=${encodeURIComponent(filePath)}`,
    );
  }

  keepSessionChanges(sessionId: string, paths?: string[]): Promise<SessionChangesActionResponse> {
    return this.requestJson<SessionChangesActionResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/changes/keep`,
      {
        method: "POST",
        body: JSON.stringify(paths && paths.length > 0 ? { paths } : {}),
      },
    );
  }

  undoSessionChanges(sessionId: string, paths?: string[]): Promise<SessionChangesActionResponse> {
    return this.requestJson<SessionChangesActionResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/changes/undo`,
      {
        method: "POST",
        body: JSON.stringify(paths && paths.length > 0 ? { paths } : {}),
      },
    );
  }

  restoreCheckpoint(
    turnId: string,
    payload: CheckpointRestoreRequest,
  ): Promise<CheckpointRestoreResponse> {
    return this.requestJson<CheckpointRestoreResponse>(
      `/coding/checkpoints/${encodeURIComponent(turnId)}/restore`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
  }

  generateCommitMessage(
    payload: GenerateCommitMessageRequest,
  ): Promise<GenerateCommitMessageResponse> {
    return this.requestJson<GenerateCommitMessageResponse>("/coding/generate-commit-message", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  getOrchestratorSettings(): Promise<OrchestratorSettingsResponse> {
    return this.requestJson<OrchestratorSettingsResponse>("/orchestrator/settings");
  }

  updateOrchestratorSettings(
    payload: UpdateOrchestratorSettingsRequest,
  ): Promise<OrchestratorSettingsResponse> {
    return this.requestJson<OrchestratorSettingsResponse>("/orchestrator/settings", {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  }

  // -------------------------------------------------------------------------
  // Phase 15C: Telegram Outbound Long-Polling Control API
  // -------------------------------------------------------------------------

  getTelegramStatus(): Promise<TelegramStatusResponse> {
    return this.requestJson<TelegramStatusResponse>("/telegram/status");
  }

  updateTelegramConfig(payload: TelegramConfigUpdateRequest): Promise<TelegramStatusResponse> {
    return this.requestJson<TelegramStatusResponse>("/telegram/config", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  }

  deleteTelegramToken(): Promise<TelegramStatusResponse> {
    return this.requestJson<TelegramStatusResponse>("/telegram/token", {
      method: "DELETE",
    });
  }

  startTelegramBot(): Promise<TelegramStatusResponse> {
    return this.requestJson<TelegramStatusResponse>("/telegram/start", {
      method: "POST",
    });
  }

  stopTelegramBot(): Promise<TelegramStatusResponse> {
    return this.requestJson<TelegramStatusResponse>("/telegram/stop", {
      method: "POST",
    });
  }

  sendTelegramTestPing(payload?: TelegramTestPingRequest): Promise<TelegramTestPingResponse> {
    return this.requestJson<TelegramTestPingResponse>("/telegram/test-ping", {
      method: "POST",
      body: JSON.stringify(payload ?? {}),
    });
  }

  connectSessionWebSocket(
    sessionId: string,
    handlers: {
      onEvent: (event: SessionWsEvent) => void;
      onOpen?: () => void;
      onClose?: () => void;
      onError?: () => void;
    },
  ): WebSocket | null {
    if (typeof WebSocket === "undefined") {
      return null;
    }
    const wsUrl = deriveWsUrl(this.baseUrl, sessionId, this.token);
    const socket = new WebSocket(wsUrl);
    socket.onopen = () => handlers.onOpen?.();
    socket.onclose = () => handlers.onClose?.();
    socket.onerror = () => handlers.onError?.();
    socket.onmessage = (message) => {
      try {
        const parsed = JSON.parse(String(message.data)) as SessionWsEvent;
        handlers.onEvent(parsed);
      } catch {
        handlers.onEvent({ type: "error", detail: "Malformed WebSocket event payload" });
      }
    };
    return socket;
  }

  connectGlobalEventsWebSocket(handlers: {
    onEvent: (event: SessionWsEvent) => void;
    onOpen?: () => void;
    onClose?: () => void;
    onError?: () => void;
  }): WebSocket | null {
    if (typeof WebSocket === "undefined") {
      return null;
    }
    const wsUrl = deriveGlobalEventsWsUrl(this.baseUrl, this.token);
    const socket = new WebSocket(wsUrl);
    socket.onopen = () => handlers.onOpen?.();
    socket.onclose = () => handlers.onClose?.();
    socket.onerror = () => handlers.onError?.();
    socket.onmessage = (message) => {
      try {
        const parsed = JSON.parse(String(message.data)) as SessionWsEvent;
        handlers.onEvent(parsed);
      } catch {
        handlers.onEvent({ type: "error", detail: "Malformed WebSocket event payload" });
      }
    };
    return socket;
  }
}
