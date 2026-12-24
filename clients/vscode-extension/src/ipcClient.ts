import * as http from "node:http";
import * as path from "node:path";
import WebSocket from "ws";

import type {
  ActiveRunResponse,
  ApprovalDecision,
  ApprovalResponse,
  ChatRequest,
  ChatResponse,
  CheckpointRestoreRequest,
  CheckpointRestoreResponse,
  CheckpointsListResponse,
  CodingChangeActionResponse,
  CodingChangesListResponse,
  CodingPolicyResponse,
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
  SlashCommandItem,
  StopRunResponse,
  ThinkingLevel,
  UpdateCodingPolicyRequest,
  UpdateSessionRequest,
  UploadImageRequest,
  UploadImageResponse,
  WebLlmStatusResponse,
} from "@assistant-agent/ui/types";

export class DaemonIpcError extends Error {
  readonly status: number;
  readonly detail: string;
  readonly code: string | null;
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
      active_session_id?: string | null;
      active_session_title?: string | null;
      active_run_id?: string | null;
      resource_pool?: string | null;
      drifted_files?: string[];
    },
  ) {
    super(detail);
    this.name = "DaemonIpcError";
    this.status = status;
    this.detail = detail;
    this.code = code;
    this.active_session_id = options?.active_session_id ?? null;
    this.active_session_title = options?.active_session_title ?? null;
    this.active_run_id = options?.active_run_id ?? null;
    this.resource_pool = options?.resource_pool ?? null;
    this.drifted_files = options?.drifted_files ?? [];
  }
}

export interface SessionWsHandle {
  send(payload: Record<string, unknown>): void;
  close(): void;
}

export interface SessionWsOptions {
  onStatus?: (state: "connected" | "reconnecting" | "disconnected", attempt?: number) => void;
  onError?: (err: Error) => void;
  maxRetries?: number;
  baseDelayMs?: number;
  maxDelayMs?: number;
}

export interface CreateIdeSessionRequest extends Omit<CreateSessionRequest, "client_source"> {
  client_source?: "ide";
  cwd?: string | null;
}

export interface ResolveApprovalParams {
  decision: ApprovalDecision;
  approved_by?: string;
  send_pin?: string;
  payload_sha256?: string;
  feedback?: string;
}

export interface SendMessageParams extends ChatRequest {
  model_profile?: string;
  reasoning_effort?: ThinkingLevel;
  mode?: SessionMode;
}

/**
 * Local-only Unix Domain Socket IPC client authenticated strictly by kernel SO_PEERCRED.
 * Never reads runtime/credentials/ or any bearer token file on disk.
 */
export class DaemonIpcClient {
  readonly socketPath: string;
  private readonly requestTimeoutMs: number;
  private readonly openSockets = new Set<SessionWsHandle>();

  constructor(socketPath: string, options?: { requestTimeoutMs?: number }) {
    const trimmed = socketPath.trim();
    if (!trimmed) {
      throw new Error("IPC socketPath must be non-empty");
    }
    this.socketPath = path.resolve(trimmed);
    this.requestTimeoutMs = options?.requestTimeoutMs ?? 30_000;
  }

  private requestJson<T>(
    path: string,
    options?: { method?: string; body?: unknown; timeoutMs?: number },
  ): Promise<T> {
    const method = options?.method ?? "GET";
    const hasBody = options?.body !== undefined;
    const payload = hasBody ? JSON.stringify(options!.body) : undefined;
    const timeoutMs = options?.timeoutMs ?? this.requestTimeoutMs;

    const headers: http.OutgoingHttpHeaders = {
      Accept: "application/json",
    };
    if (payload !== undefined) {
      headers["Content-Type"] = "application/json";
      headers["Content-Length"] = Buffer.byteLength(payload, "utf8");
    }

    return new Promise<T>((resolve, reject) => {
      const req = http.request(
        {
          socketPath: this.socketPath,
          path,
          method,
          headers,
          timeout: timeoutMs,
        },
        (res) => {
          const chunks: Buffer[] = [];
          res.on("data", (chunk: Buffer | string) => {
            chunks.push(typeof chunk === "string" ? Buffer.from(chunk) : chunk);
          });
          res.on("end", () => {
            const raw = Buffer.concat(chunks).toString("utf8");
            const status = res.statusCode ?? 0;

            if (status < 200 || status >= 300) {
              reject(this.parseError(status, raw, res.statusMessage ?? "IPC request failed"));
              return;
            }
            if (status === 204 || !raw.trim()) {
              resolve(undefined as T);
              return;
            }
            try {
              resolve(JSON.parse(raw) as T);
            } catch (err) {
              reject(
                new DaemonIpcError(
                  status,
                  `Invalid JSON response from ${path}: ${err instanceof Error ? err.message : String(err)}`,
                ),
              );
            }
          });
        },
      );

      req.on("timeout", () => {
        req.destroy(new DaemonIpcError(504, `IPC request timed out after ${timeoutMs}ms: ${path}`));
      });

      req.on("error", (err) => {
        if (err instanceof DaemonIpcError) {
          reject(err);
          return;
        }
        reject(
          new DaemonIpcError(
            0,
            `Failed to reach daemon IPC socket (${this.socketPath}): ${err.message}`,
            "ipc_unreachable",
          ),
        );
      });

      if (payload !== undefined) {
        req.write(payload);
      }
      req.end();
    });
  }

  private parseError(status: number, raw: string, fallback: string): DaemonIpcError {
    if (!raw.trim()) {
      return new DaemonIpcError(status, fallback);
    }
    try {
      const parsed = JSON.parse(raw) as Record<string, unknown>;
      const detailObj =
        parsed.detail && typeof parsed.detail === "object" && !Array.isArray(parsed.detail)
          ? (parsed.detail as Record<string, unknown>)
          : null;
      const formatValidationArray = (items: unknown[]): string =>
        items
          .map((item) => {
            if (item && typeof item === "object") {
              const obj = item as Record<string, unknown>;
              const loc = Array.isArray(obj.loc) ? obj.loc.map(String).join(".") : "";
              const msg = typeof obj.msg === "string" ? obj.msg : JSON.stringify(obj);
              return loc ? `${loc}: ${msg}` : msg;
            }
            return String(item);
          })
          .filter(Boolean)
          .join("; ");
      const formattedArray = Array.isArray(parsed.detail)
        ? formatValidationArray(parsed.detail)
        : "";
      const message =
        typeof parsed.detail === "string"
          ? parsed.detail
          : formattedArray
            ? formattedArray
            : typeof detailObj?.message === "string"
              ? detailObj.message
              : typeof parsed.error === "string"
                ? parsed.error
                : typeof parsed.reason === "string"
                  ? parsed.reason
                  : raw;
      const code =
        typeof parsed.code === "string"
          ? parsed.code
          : typeof detailObj?.code === "string"
            ? detailObj.code
            : null;
      return new DaemonIpcError(status, message, code, {
        active_session_id:
          typeof detailObj?.active_session_id === "string" ? detailObj.active_session_id : null,
        active_session_title:
          typeof detailObj?.active_session_title === "string"
            ? detailObj.active_session_title
            : null,
        active_run_id:
          typeof detailObj?.active_run_id === "string" ? detailObj.active_run_id : null,
        resource_pool:
          typeof detailObj?.resource_pool === "string" ? detailObj.resource_pool : null,
        drifted_files: Array.isArray(detailObj?.drifted_files)
          ? detailObj.drifted_files.filter((f): f is string => typeof f === "string")
          : [],
      });
    } catch {
      return new DaemonIpcError(status, raw || fallback);
    }
  }

  getHealth(): Promise<HealthResponse> {
    return this.requestJson<HealthResponse>("/health");
  }

  listModels(): Promise<ModelProfileSummary[]> {
    return this.requestJson<ModelProfileSummary[]>("/models");
  }

  listSessions(limit = 100): Promise<SessionResponse[]> {
    return this.requestJson<SessionResponse[]>(`/sessions?limit=${encodeURIComponent(String(limit))}`);
  }

  getSession(sessionId: string): Promise<SessionResponse> {
    return this.requestJson<SessionResponse>(`/sessions/${encodeURIComponent(sessionId)}`);
  }

  getMessages(sessionId: string): Promise<MessageResponse[]> {
    return this.requestJson<MessageResponse[]>(
      `/sessions/${encodeURIComponent(sessionId)}/messages`,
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
    body?: { focus?: string; keep_recent_turns?: number; model_profile?: string },
  ): Promise<CompactSessionResponse> {
    return this.requestJson<CompactSessionResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/compact`,
      {
        method: "POST",
        body: body ?? {},
        timeoutMs: 120_000,
      },
    );
  }

  getSessionSubagents(sessionId: string): Promise<SessionSubagentsResponse> {
    return this.requestJson<SessionSubagentsResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/subagents`,
    );
  }

  createSession(body: CreateIdeSessionRequest): Promise<SessionResponse> {
    return this.requestJson<SessionResponse>("/sessions", {
      method: "POST",
      body: {
        ...body,
        client_source: body.client_source ?? "ide",
      },
    });
  }

  patchSession(sessionId: string, body: UpdateSessionRequest): Promise<SessionResponse> {
    return this.requestJson<SessionResponse>(`/sessions/${encodeURIComponent(sessionId)}`, {
      method: "PATCH",
      body,
    });
  }

  deleteSession(sessionId: string): Promise<DeleteSessionResponse> {
    return this.requestJson<DeleteSessionResponse>(`/sessions/${encodeURIComponent(sessionId)}`, {
      method: "DELETE",
    });
  }

  getCodingPolicy(): Promise<CodingPolicyResponse> {
    return this.requestJson<CodingPolicyResponse>("/coding/policy");
  }

  patchCodingPolicy(body: UpdateCodingPolicyRequest): Promise<CodingPolicyResponse> {
    return this.requestJson<CodingPolicyResponse>("/coding/policy", {
      method: "PATCH",
      body,
    });
  }

  getPendingChanges(sessionId?: string | null): Promise<CodingChangesListResponse> {
    const qs = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
    return this.requestJson<CodingChangesListResponse>(`/coding/changes${qs}`);
  }

  acceptStagedChange(changeId: string): Promise<CodingChangeActionResponse> {
    return this.requestJson<CodingChangeActionResponse>(
      `/coding/changes/${encodeURIComponent(changeId)}/accept`,
      { method: "POST" },
    );
  }

  revertStagedChange(
    changeId: string,
    opts?: { force?: boolean },
  ): Promise<CodingChangeActionResponse> {
    return this.requestJson<CodingChangeActionResponse>(
      `/coding/changes/${encodeURIComponent(changeId)}/revert`,
      {
        method: "POST",
        body: { force: Boolean(opts?.force) },
      },
    );
  }

  acceptAllStagedChanges(sessionId?: string | null): Promise<CodingChangeActionResponse> {
    const qs = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
    return this.requestJson<CodingChangeActionResponse>(`/coding/changes/accept-all${qs}`, {
      method: "POST",
    });
  }

  revertAllStagedChanges(
    sessionId?: string | null,
    opts?: { force?: boolean },
  ): Promise<CodingChangeActionResponse> {
    const qs = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
    return this.requestJson<CodingChangeActionResponse>(`/coding/changes/revert-all${qs}`, {
      method: "POST",
      body: { force: Boolean(opts?.force) },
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

  getChangeDiff(sessionId: string, filePath: string): Promise<SessionChangeDiffResponse> {
    return this.requestJson<SessionChangeDiffResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/changes/diff?path=${encodeURIComponent(filePath)}`,
    );
  }

  keepChanges(sessionId: string, paths?: string[]): Promise<SessionChangesActionResponse> {
    return this.requestJson<SessionChangesActionResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/changes/keep`,
      {
        method: "POST",
        body: paths && paths.length > 0 ? { paths } : {},
      },
    );
  }

  undoChanges(sessionId: string, paths?: string[]): Promise<SessionChangesActionResponse> {
    return this.requestJson<SessionChangesActionResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/changes/undo`,
      {
        method: "POST",
        body: paths && paths.length > 0 ? { paths } : {},
      },
    );
  }

  restoreCheckpoint(
    turnId: string,
    body: CheckpointRestoreRequest,
  ): Promise<CheckpointRestoreResponse> {
    return this.requestJson<CheckpointRestoreResponse>(
      `/coding/checkpoints/${encodeURIComponent(turnId)}/restore`,
      {
        method: "POST",
        body,
      },
    );
  }

  generateCommitMessage(
    body: GenerateCommitMessageRequest,
  ): Promise<GenerateCommitMessageResponse> {
    return this.requestJson<GenerateCommitMessageResponse>("/coding/generate-commit-message", {
      method: "POST",
      body,
      timeoutMs: 120_000,
    });
  }

  listApprovals(
    status?: "pending" | "approved" | "denied" | "expired",
    sessionId?: string | null,
  ): Promise<ApprovalResponse[]> {
    const search = new URLSearchParams();
    if (status) {
      search.set("status", status);
    }
    if (sessionId) {
      search.set("session_id", sessionId);
    }
    const qs = search.toString();
    return this.requestJson<ApprovalResponse[]>(`/approvals${qs ? `?${qs}` : ""}`);
  }

  resolveApproval(
    approvalId: string,
    body: ResolveApprovalParams,
    opts?: { wait?: boolean },
  ): Promise<ResolveApprovalResponse> {
    const qs = opts?.wait === false ? "?wait=false" : "";
    return this.requestJson<ResolveApprovalResponse>(
      `/approvals/${encodeURIComponent(approvalId)}/resolve${qs}`,
      {
        method: "POST",
        body,
        timeoutMs: opts?.wait === false ? 30_000 : 180_000,
      },
    );
  }

  sendMessage(
    sessionId: string,
    body: SendMessageParams,
    opts?: { wait?: boolean },
  ): Promise<ChatResponse> {
    const qs = opts?.wait === false ? "?wait=false" : "";
    return this.requestJson<ChatResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/chat${qs}`,
      {
        method: "POST",
        body,
        timeoutMs: opts?.wait === false ? 30_000 : 300_000,
      },
    );
  }

  cancelRun(sessionId: string): Promise<StopRunResponse> {
    return this.requestJson<StopRunResponse>(`/sessions/${encodeURIComponent(sessionId)}/stop`, {
      method: "POST",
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

  getConnectors(): Promise<{ connectors: ConnectorItem[]; commands: SlashCommandItem[] }> {
    return this.requestJson<{ connectors: ConnectorItem[]; commands: SlashCommandItem[] }>(
      "/connectors",
    );
  }

  listSkills(options?: {
    workspacePath?: string | null;
    workspaceTrusted?: boolean;
  }): Promise<SkillListResponse> {
    const cleanWs = options?.workspacePath?.trim();
    if (!cleanWs) {
      return this.requestJson<SkillListResponse>("/skills");
    }
    const qs = new URLSearchParams();
    qs.set("workspace_path", cleanWs);
    if (typeof options?.workspaceTrusted === "boolean") {
      qs.set("workspace_trusted", options.workspaceTrusted ? "true" : "false");
    }
    return this.requestJson<SkillListResponse>(`/skills?${qs.toString()}`);
  }

  getWebLlmStatus(): Promise<WebLlmStatusResponse> {
    return this.requestJson<WebLlmStatusResponse>("/web-llm/status");
  }

  uploadImage(body: UploadImageRequest): Promise<UploadImageResponse> {
    return this.requestJson<UploadImageResponse>("/uploads/image", {
      method: "POST",
      body,
    });
  }

  private connectWsPath(
    wsPath: string,
    onEvent: (event: SessionWsEvent | Record<string, unknown>) => void,
    options?: SessionWsOptions,
  ): SessionWsHandle {
    const maxRetries = options?.maxRetries ?? 12;
    const baseDelayMs = options?.baseDelayMs ?? 300;
    const maxDelayMs = options?.maxDelayMs ?? 5_000;
    const url = `ws+unix://${this.socketPath}:${wsPath}`;

    let closed = false;
    let attempt = 0;
    let currentWs: WebSocket | null = null;
    let reconnectTimer: NodeJS.Timeout | null = null;

    const cleanupTimer = () => {
      if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
    };

    const connect = () => {
      if (closed) {
        return;
      }
      const ws = new WebSocket(url);
      currentWs = ws;

      ws.on("open", () => {
        attempt = 0;
        options?.onStatus?.("connected");
      });

      ws.on("message", (data: WebSocket.RawData) => {
        const text =
          typeof data === "string"
            ? data
            : Array.isArray(data)
              ? Buffer.concat(data).toString("utf8")
              : Buffer.from(data as ArrayBuffer).toString("utf8");
        try {
          const parsed = JSON.parse(text) as SessionWsEvent | Record<string, unknown>;
          onEvent(parsed);
        } catch (err) {
          options?.onError?.(
            err instanceof Error ? err : new Error(`Failed to parse WS event: ${String(err)}`),
          );
        }
      });

      ws.on("error", (err: Error) => {
        options?.onError?.(err);
      });

      ws.on("close", (code: number) => {
        if (currentWs === ws) {
          currentWs = null;
        }
        if (closed || code === 4404 || code === 4401 || code === 4403) {
          options?.onStatus?.("disconnected");
          return;
        }
        if (attempt >= maxRetries) {
          options?.onStatus?.("disconnected", attempt);
          return;
        }
        attempt += 1;
        const delay = Math.min(maxDelayMs, baseDelayMs * 2 ** (attempt - 1));
        options?.onStatus?.("reconnecting", attempt);
        cleanupTimer();
        reconnectTimer = setTimeout(connect, delay);
      });
    };

    const handle: SessionWsHandle = {
      send: (payload: Record<string, unknown>) => {
        if (currentWs && currentWs.readyState === WebSocket.OPEN) {
          currentWs.send(JSON.stringify(payload));
        } else {
          throw new Error("WebSocket is not connected");
        }
      },
      close: () => {
        closed = true;
        cleanupTimer();
        this.openSockets.delete(handle);
        if (currentWs) {
          const ws = currentWs;
          currentWs = null;
          ws.removeAllListeners();
          ws.on("error", () => {
            /* ignore close-phase errors */
          });
          if (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING) {
            ws.close(1000, "Client closing");
          }
        }
        options?.onStatus?.("disconnected");
      },
    };

    this.openSockets.add(handle);
    connect();
    return handle;
  }

  connectSessionWs(
    sessionId: string,
    onEvent: (event: SessionWsEvent | Record<string, unknown>) => void,
    options?: SessionWsOptions,
  ): SessionWsHandle {
    const wsPath = `/ws/sessions/${encodeURIComponent(sessionId)}`;
    return this.connectWsPath(wsPath, onEvent, options);
  }

  connectGlobalEventsWs(
    onEvent: (event: SessionWsEvent | Record<string, unknown>) => void,
    options?: SessionWsOptions,
  ): SessionWsHandle {
    return this.connectWsPath("/ws/events", onEvent, {
      baseDelayMs: 500,
      maxDelayMs: 10_000,
      ...options,
    });
  }

  dispose(): void {
    for (const handle of [...this.openSockets]) {
      handle.close();
    }
    this.openSockets.clear();
  }
}
