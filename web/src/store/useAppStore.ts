import { create } from "zustand";

import type { DaemonApiClient } from "../lib/api";
import type {
  ActiveRunResponse,
  ApprovalResponse,
  CodingPolicyResponse,
  CodingStagedChange,
  CreateSessionRequest,
  HealthResponse,
  ModelProfileSummary,
  OrchestratorSettingsResponse,
  SessionResponse,
  SessionWsEvent,
  UpdateSessionRequest,
  UserProfileResponse,
  WebLlmStatusResponse,
} from "../types";

export const SIDEBAR_COLLAPSED_STORAGE_KEY = "assistant-agent.sidebar-collapsed";

function readInitialSidebarCollapsed(): boolean {
  try {
    if (typeof window === "undefined" || !window.localStorage) {
      return false;
    }
    return window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

function writeSidebarCollapsed(collapsed: boolean): void {
  try {
    if (typeof window !== "undefined" && window.localStorage) {
      window.localStorage.setItem(SIDEBAR_COLLAPSED_STORAGE_KEY, collapsed ? "1" : "0");
    }
  } catch {
    /* ignore storage errors */
  }
}

export interface BootstrapResult {
  health: HealthResponse | null;
  models: ModelProfileSummary[];
  sessions: SessionResponse[];
  approvals: ApprovalResponse[];
  profile: UserProfileResponse | null;
  runs: ActiveRunResponse[] | null;
  webLlm: WebLlmStatusResponse | null;
  codingPolicy: CodingPolicyResponse | null;
  orchestratorConfig: OrchestratorSettingsResponse | null;
  pendingChanges: CodingStagedChange[] | null;
  error: string | null;
}

export type StateUpdater<T> = T | ((prev: T) => T);

function resolveUpdater<T>(current: T, updater: StateUpdater<T>): T {
  return typeof updater === "function" ? (updater as (prev: T) => T)(current) : updater;
}

export interface AppStoreState {
  client: DaemonApiClient | null;
  health: HealthResponse | null;
  daemonError: string | null;
  sessions: SessionResponse[];
  models: ModelProfileSummary[];
  pendingApprovals: ApprovalResponse[];
  pendingApprovalsCount: number;
  activeRuns: ActiveRunResponse[];
  userProfile: UserProfileResponse | null;
  codingPolicy: CodingPolicyResponse | null;
  webLlmStatus: WebLlmStatusResponse | null;
  pendingChanges: CodingStagedChange[];
  sidebarCollapsed: boolean;
  sessionSearchQuery: string;
  loading: boolean;
  bootstrapped: boolean;
  error: string | null;

  setClient: (client: DaemonApiClient) => void;
  resetForClient: (client: DaemonApiClient) => void;
  bootstrap: (overrideClient?: DaemonApiClient) => Promise<BootstrapResult>;
  refreshSessions: () => Promise<SessionResponse[]>;
  refreshModels: () => Promise<ModelProfileSummary[]>;
  createSession: (payload: CreateSessionRequest) => Promise<SessionResponse>;
  deleteSession: (sessionId: string) => Promise<SessionResponse[]>;
  renameSession: (sessionId: string, title: string) => Promise<SessionResponse>;
  updateSession: (sessionId: string, payload: UpdateSessionRequest) => Promise<SessionResponse>;
  upsertSession: (session: SessionResponse) => void;
  setSessions: (updater: StateUpdater<SessionResponse[]>) => void;
  setPendingApprovals: (updater: StateUpdater<ApprovalResponse[]>) => void;
  setActiveRuns: (updater: StateUpdater<ActiveRunResponse[]>) => void;
  setUserProfile: (profile: UserProfileResponse | null) => void;
  setCodingPolicy: (policy: CodingPolicyResponse | null) => void;
  setWebLlmStatus: (status: WebLlmStatusResponse | null) => void;
  setPendingChanges: (changes: CodingStagedChange[]) => void;
  setHealth: (health: HealthResponse | null) => void;
  setDaemonError: (err: string | null) => void;
  setError: (err: string | null) => void;
  toggleSidebar: () => void;
  setSidebarCollapsed: (collapsed: boolean) => void;
  setSessionSearchQuery: (query: string) => void;
  handleGlobalWsEvent: (event: SessionWsEvent) => void;
}

const DEFAULT_VOLATILE_STATE = {
  health: null as HealthResponse | null,
  daemonError: null as string | null,
  sessions: [] as SessionResponse[],
  models: [] as ModelProfileSummary[],
  pendingApprovals: [] as ApprovalResponse[],
  pendingApprovalsCount: 0,
  activeRuns: [] as ActiveRunResponse[],
  userProfile: null as UserProfileResponse | null,
  codingPolicy: null as CodingPolicyResponse | null,
  webLlmStatus: null as WebLlmStatusResponse | null,
  pendingChanges: [] as CodingStagedChange[],
  sessionSearchQuery: "",
  loading: false,
  bootstrapped: false,
  error: null as string | null,
};

export const useAppStore = create<AppStoreState>((set, get) => ({
  client: null,
  ...DEFAULT_VOLATILE_STATE,
  sidebarCollapsed: readInitialSidebarCollapsed(),

  setClient: (client) => {
    set({ client });
  },

  resetForClient: (client) => {
    set({
      client,
      ...DEFAULT_VOLATILE_STATE,
      sidebarCollapsed: readInitialSidebarCollapsed(),
    });
  },

  bootstrap: async (overrideClient) => {
    const client = overrideClient ?? get().client;
    if (!client) {
      throw new Error("DaemonApiClient is not configured in useAppStore");
    }
    if (overrideClient && overrideClient !== get().client) {
      set({ client: overrideClient });
    }
    set({ loading: true });
    try {
      const [h, m, s, approvals, prof, runs, webLlm, cPol, orchCfg, cChanges] =
        await Promise.all([
          client.getHealth(),
          client.getModels(),
          client.listSessions(),
          client.listApprovals("pending"),
          client.getProfile().catch(() => null),
          client.getActiveRuns().catch(() => null),
          client.getWebLlmStatus().catch(() => null),
          client.getCodingPolicy().catch(() => null),
          client.getOrchestratorSettings().catch(() => null),
          client.getCodingChanges().catch(() => null),
        ]);

      const errorMsg = !h.llm_reachable
        ? `Local LLM router at ${h.llm_base_url} is unreachable. Verify assistant-agent-llm.service.`
        : null;

      set((state) => ({
        health: h,
        daemonError: null,
        models: m,
        sessions: s,
        pendingApprovals: approvals,
        pendingApprovalsCount: approvals.length,
        activeRuns: Array.isArray(runs) ? runs : state.activeRuns,
        userProfile: prof ?? state.userProfile,
        webLlmStatus: webLlm ?? state.webLlmStatus,
        codingPolicy: cPol ?? state.codingPolicy,
        pendingChanges:
          cChanges && Array.isArray(cChanges.changes) ? cChanges.changes : state.pendingChanges,
        loading: false,
        bootstrapped: true,
        error: errorMsg,
      }));

      return {
        health: h,
        models: m,
        sessions: s,
        approvals,
        profile: prof,
        runs,
        webLlm,
        codingPolicy: cPol,
        orchestratorConfig: orchCfg,
        pendingChanges: cChanges && Array.isArray(cChanges.changes) ? cChanges.changes : null,
        error: errorMsg,
      };
    } catch (err) {
      const detail = err instanceof Error ? err.message : String(err);
      const formatted = `Daemon unreachable at ${client.baseUrl}: ${detail}`;
      set({
        daemonError: detail,
        loading: false,
        bootstrapped: true,
        error: formatted,
      });
      return {
        health: null,
        models: [],
        sessions: [],
        approvals: [],
        profile: null,
        runs: null,
        webLlm: null,
        codingPolicy: null,
        orchestratorConfig: null,
        pendingChanges: null,
        error: formatted,
      };
    }
  },

  refreshSessions: async () => {
    const client = get().client;
    if (!client) {
      return get().sessions;
    }
    try {
      const sessions = await client.listSessions();
      set({ sessions });
      return sessions;
    } catch (err) {
      const detail = err instanceof Error ? err.message : String(err);
      set({ error: detail });
      return get().sessions;
    }
  },

  refreshModels: async () => {
    const client = get().client;
    if (!client) {
      return get().models;
    }
    try {
      const models = await client.getModels();
      set({ models });
      return models;
    } catch {
      return get().models;
    }
  },

  createSession: async (payload) => {
    const client = get().client;
    if (!client) {
      throw new Error("DaemonApiClient is not configured in useAppStore");
    }
    set({ error: null });
    const created = await client.createSession(payload);
    set((state) => ({
      sessions: [created, ...state.sessions.filter((s) => s.id !== created.id)],
    }));
    return created;
  },

  deleteSession: async (sessionId) => {
    const client = get().client;
    if (!client) {
      throw new Error("DaemonApiClient is not configured in useAppStore");
    }
    set({ error: null });
    await client.deleteSession(sessionId);
    let remaining: SessionResponse[] = [];
    set((state) => {
      remaining = state.sessions.filter((s) => s.id !== sessionId);
      const nextApprovals = state.pendingApprovals.filter((a) => a.session_id !== sessionId);
      return {
        sessions: remaining,
        pendingApprovals: nextApprovals,
        pendingApprovalsCount: nextApprovals.length,
      };
    });
    return remaining;
  },

  renameSession: async (sessionId, title) => {
    const client = get().client;
    if (!client) {
      throw new Error("DaemonApiClient is not configured in useAppStore");
    }
    set({ error: null });
    const updated = await client.renameSession(sessionId, title);
    set((state) => ({
      sessions: state.sessions.map((s) => (s.id === sessionId ? updated : s)),
    }));
    return updated;
  },

  updateSession: async (sessionId, payload) => {
    const client = get().client;
    if (!client) {
      throw new Error("DaemonApiClient is not configured in useAppStore");
    }
    set({ error: null });
    const updated = await client.updateSession(sessionId, payload);
    set((state) => ({
      sessions: state.sessions.map((s) => (s.id === sessionId ? updated : s)),
    }));
    return updated;
  },

  upsertSession: (session) => {
    if (!session || typeof session.id !== "string") {
      return;
    }
    set((state) => ({
      sessions: [session, ...state.sessions.filter((s) => s.id !== session.id)],
    }));
  },

  setSessions: (updater) => {
    set((state) => ({
      sessions: resolveUpdater(state.sessions, updater),
    }));
  },

  setPendingApprovals: (updater) => {
    set((state) => {
      const next = resolveUpdater(state.pendingApprovals, updater);
      return {
        pendingApprovals: next,
        pendingApprovalsCount: next.length,
      };
    });
  },

  setActiveRuns: (updater) => {
    set((state) => ({
      activeRuns: resolveUpdater(state.activeRuns, updater),
    }));
  },

  setUserProfile: (userProfile) => set({ userProfile }),
  setCodingPolicy: (codingPolicy) => set({ codingPolicy }),
  setWebLlmStatus: (webLlmStatus) => set({ webLlmStatus }),
  setPendingChanges: (pendingChanges) => set({ pendingChanges }),
  setHealth: (health) => set({ health }),
  setDaemonError: (daemonError) => set({ daemonError }),
  setError: (error) => set({ error }),

  toggleSidebar: () => {
    set((state) => {
      const next = !state.sidebarCollapsed;
      writeSidebarCollapsed(next);
      return { sidebarCollapsed: next };
    });
  },

  setSidebarCollapsed: (collapsed) => {
    writeSidebarCollapsed(collapsed);
    set({ sidebarCollapsed: collapsed });
  },

  setSessionSearchQuery: (sessionSearchQuery) => set({ sessionSearchQuery }),

  handleGlobalWsEvent: (event) => {
    if (event.type === "session_created" || event.type === "session_updated") {
      const incoming = event.session;
      if (incoming && typeof incoming.id === "string") {
        set((state) => ({
          sessions: [incoming, ...state.sessions.filter((s) => s.id !== incoming.id)],
        }));
      }
      return;
    }

    if (event.type === "session_deleted") {
      const deletedId = event.session_id;
      if (typeof deletedId === "string" && deletedId) {
        set((state) => {
          const nextApprovals = state.pendingApprovals.filter((a) => a.session_id !== deletedId);
          return {
            sessions: state.sessions.filter((s) => s.id !== deletedId),
            pendingApprovals: nextApprovals,
            pendingApprovalsCount: nextApprovals.length,
            activeRuns: state.activeRuns.filter((r) => r.session_id !== deletedId),
          };
        });
      }
      return;
    }

    if (event.type === "approval_required") {
      const nextApproval: ApprovalResponse = {
        id: event.approval_id,
        audit_id: event.audit_id,
        session_id: event.session_id,
        tool_name: event.tool_name,
        arguments_json: "{}",
        policy_tier: event.policy_tier,
        dry_run_preview: event.dry_run_preview,
        status: "pending",
        created_at: new Date().toISOString(),
        resolved_at: null,
        payload_sha256: event.payload_sha256,
        payload_preview: event.payload_preview ?? null,
        requires_send_pin: event.requires_send_pin,
        batch_id: event.batch_id ?? null,
        subagent_id: event.subagent_id ?? null,
        subagent_role: event.subagent_role ?? null,
        subagent_model: event.subagent_model ?? null,
      };
      set((state) => {
        const next = state.pendingApprovals.some((a) => a.id === event.approval_id)
          ? state.pendingApprovals.map((a) => (a.id === event.approval_id ? nextApproval : a))
          : [...state.pendingApprovals, nextApproval];
        return {
          pendingApprovals: next,
          pendingApprovalsCount: next.length,
          activeRuns: state.activeRuns.filter((r) => r.session_id !== event.session_id),
        };
      });
      return;
    }

    if (event.type === "run_started") {
      const runEntry: ActiveRunResponse = {
        run_id: event.run_id,
        session_id: event.session_id,
        session_title:
          event.session_title ??
          get().sessions.find((s) => s.id === event.session_id)?.title ??
          null,
        resource_pool: event.resource_pool ?? (event.lane === "cloud" ? "cloud_api" : "local_gpu"),
        lane: event.lane ?? (event.resource_pool === "local_gpu" ? "local" : "cloud"),
        workspace_path: event.workspace_path ?? null,
        status: "running",
        started_at: event.started_at ?? new Date().toISOString(),
        partial_content: "",
        partial_reasoning: "",
        tool_trace: [],
      };
      set((state) => ({
        activeRuns: [
          ...state.activeRuns.filter((r) => r.session_id !== event.session_id),
          runEntry,
        ],
      }));
      return;
    }

    if (event.type === "run_finished") {
      set((state) => ({
        activeRuns: state.activeRuns.filter((r) => r.session_id !== event.session_id),
      }));
      return;
    }

    if (event.type === "approval_resolved") {
      set((state) => {
        const next = state.pendingApprovals.filter((a) => a.id !== event.approval_id);
        return {
          pendingApprovals: next,
          pendingApprovalsCount: next.length,
        };
      });
    }
  },
}));
