import type {
  ApprovalResponse,
  AuditEventResponse,
  ChatRequest,
  ChatResponse,
  CreateSessionRequest,
  DeleteSessionResponse,
  HealthResponse,
  MessageResponse,
  ModelProfileSummary,
  ResolveApprovalRequest,
  ResolveApprovalResponse,
  SessionResponse,
  SessionWsEvent,
  UploadImageRequest,
  UploadImageResponse,
  VisionInspectResponse,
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

export class DaemonApiError extends Error {
  readonly status: number;
  readonly detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = "DaemonApiError";
    this.status = status;
    this.detail = detail;
  }

  get isLlmUnavailable(): boolean {
    return this.status === 503;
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
      let detail = `HTTP ${response.status}`;
      try {
        const body = (await response.json()) as { detail?: unknown };
        if (typeof body.detail === "string" && body.detail.trim()) {
          detail = body.detail;
        }
      } catch {
        const text = await response.text().catch(() => "");
        if (text.trim()) {
          detail = text.slice(0, 300);
        }
      }
      throw new DaemonApiError(response.status, detail);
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

  renameSession(sessionId: string, title: string): Promise<SessionResponse> {
    return this.requestJson<SessionResponse>(`/sessions/${encodeURIComponent(sessionId)}`, {
      method: "PATCH",
      body: JSON.stringify({ title }),
    });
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

  chat(sessionId: string, payload: ChatRequest): Promise<ChatResponse> {
    return this.requestJson<ChatResponse>(`/sessions/${encodeURIComponent(sessionId)}/chat`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  listApprovals(status?: "pending" | "approved" | "denied" | "expired"): Promise<ApprovalResponse[]> {
    const query = status ? `?status=${encodeURIComponent(status)}` : "";
    return this.requestJson<ApprovalResponse[]>(`/approvals${query}`);
  }

  resolveApproval(
    approvalId: string,
    payload: ResolveApprovalRequest,
  ): Promise<ResolveApprovalResponse> {
    return this.requestJson<ResolveApprovalResponse>(
      `/approvals/${encodeURIComponent(approvalId)}/resolve`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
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
}
