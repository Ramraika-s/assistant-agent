import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Navigate, Route, Routes, useLocation, useNavigate } from "react-router-dom";

import {
  getWebLlmAlertFingerprint,
  normalizeLiveSubagentBatches,
  type CheckpointRestoreResult,
} from "@assistant-agent/ui";
import { AppShell } from "./components/layout/AppShell";
import { getNeedsHumanLoginProviders } from "./components/WebLlmSection";
import { DaemonApiClient, DaemonApiError, LocalModelBusyError } from "./lib/api";
import { ActivityPage } from "./pages/ActivityPage";
import { ChatPage } from "./pages/ChatPage";
import { BrowserSettingsPage } from "./pages/settings/BrowserSettingsPage";
import { ConnectorsSettingsPage } from "./pages/settings/ConnectorsSettingsPage";
import { GeneralSettingsPage } from "./pages/settings/GeneralSettingsPage";
import { ModelsSettingsPage } from "./pages/settings/ModelsSettingsPage";
import { TelegramSettingsPage } from "./pages/settings/TelegramSettingsPage";
import { WorkspaceSettingsPage } from "./pages/settings/WorkspaceSettingsPage";
import { SettingsHubPage } from "./pages/SettingsHubPage";
import { useAppStore } from "./store/useAppStore";
import type {
  ActiveRunResponse,
  ApprovalDecision,
  BrowserSubagentStepEvent,
  ChatResponse,
  CheckpointRecord,
  CloneWorkspaceRepoRequest,
  CodingMode,
  CodingPolicyResponse,
  CompactionRecord,
  ConnectorItem,
  ContextUsage,
  LiveBrowserRunState,
  MessageResponse,
  ModelProfileSummary,
  PermissionMode,
  SessionMode,
  SessionWsEvent,
  SkillSummaryResponse,
  SlashCommandItem,
  SubagentBatchResponse,
  ThinkingLevel,
  ToolEventResponse,
  ToolTraceItem,
  UploadImageRequest,
  WebLlmSiteId,
  WebLlmStatusResponse,
  WorkspaceAttachmentResponse,
  WorkspaceRepoResponse,
} from "./types";

function formatCompactTokens(tokens: number): string {
  if (tokens >= 1000) {
    return `${(tokens / 1000).toFixed(1)}k`;
  }
  return String(tokens);
}

function formatCompactionNotice(res: {
  compacted: boolean;
  reason: string;
  tokens_before: number;
  tokens_after: number;
  messages_compacted: number;
}): string {
  if (!res.compacted) {
    return res.reason || "Not enough older history to compact yet.";
  }
  const saved = Math.max(0, res.tokens_before - res.tokens_after);
  return (
    `Context compacted: ${formatCompactTokens(res.tokens_before)} -> ` +
    `${formatCompactTokens(res.tokens_after)} tokens ` +
    `(saved ${formatCompactTokens(saved)}, ${res.messages_compacted} messages condensed)`
  );
}

function getModelThinkingOptions(model?: ModelProfileSummary): ThinkingLevel[] {
  if (!model) {
    return [];
  }
  if (model.thinking_options && model.thinking_options.length > 0) {
    return model.thinking_options;
  }
  if (model.supports_reasoning_effort) {
    return model.reasoning_efforts && model.reasoning_efforts.length > 0
      ? model.reasoning_efforts
      : ["low", "medium", "high"];
  }
  return [];
}

function reconcileThinkingLevel(
  model: ModelProfileSummary | undefined,
  current: ThinkingLevel,
): ThinkingLevel {
  const options = getModelThinkingOptions(model);
  if (options.length === 0) {
    return current;
  }
  if (options.includes(current)) {
    return current;
  }
  const fallback = model?.default_thinking ?? model?.default_reasoning_effort ?? options[0];
  return fallback && options.includes(fallback) ? fallback : options[0];
}

function isSuccessfulConsultOutput(output: unknown): boolean {
  if (!output) {
    return false;
  }
  if (typeof output === "object" && !Array.isArray(output)) {
    return (output as Record<string, unknown>).ok === true;
  }
  if (typeof output === "string") {
    const trimmed = output.trim();
    if (!trimmed) {
      return false;
    }
    try {
      const parsed = JSON.parse(trimmed) as unknown;
      return Boolean(
        parsed &&
        typeof parsed === "object" &&
        !Array.isArray(parsed) &&
        (parsed as Record<string, unknown>).ok === true,
      );
    } catch {
      return /"ok"\s*:\s*true\b/.test(trimmed);
    }
  }
  return false;
}

function isCloudConsultToolName(rawName: string | undefined): boolean {
  const trimmed = (rawName ?? "").trim();
  return trimmed === "cloud.consult" || trimmed === "cloud__consult";
}

function hasSuccessfulCloudConsult(toolTrace: ToolTraceItem[] | null | undefined): boolean {
  if (!Array.isArray(toolTrace) || toolTrace.length === 0) {
    return false;
  }
  return toolTrace.some(
    (item) =>
      item &&
      isCloudConsultToolName(item.tool_name) &&
      item.status === "completed" &&
      isSuccessfulConsultOutput(item.output),
  );
}

function hasSuccessfulCloudConsultEvents(toolEvents: ToolEventResponse[] | null | undefined): boolean {
  if (!Array.isArray(toolEvents) || toolEvents.length === 0) {
    return false;
  }
  return toolEvents.some(
    (ev) =>
      ev &&
      isCloudConsultToolName(ev.tool_name) &&
      !ev.error_text &&
      isSuccessfulConsultOutput(ev.result_summary),
  );
}

function browserRunStateFromStep(
  event: BrowserSubagentStepEvent,
  prev: LiveBrowserRunState | null,
): LiveBrowserRunState {
  const stepsCompleted =
    typeof event.steps_completed === "number"
      ? event.steps_completed
      : typeof event.step === "number"
        ? event.step
        : (prev?.steps_completed ?? 0);
  const stepLimit =
    typeof event.step_limit === "number" ? event.step_limit : (prev?.step_limit ?? 25);
  return {
    run_id: event.run_id,
    session_id: event.session_id ?? prev?.session_id ?? null,
    step: typeof event.step === "number" ? event.step : stepsCompleted,
    steps_completed: stepsCompleted,
    step_limit: stepLimit,
    action: event.action || prev?.action || "",
    target: event.target ?? prev?.target ?? "",
    status: event.status || prev?.status || "running",
    url: event.url ?? prev?.url ?? "",
    summary: event.summary ?? prev?.summary ?? "",
    error: null,
  };
}

function extractCheckpointFromToolTrace(
  sessionId: string,
  toolTrace: ToolTraceItem[] | null | undefined,
): LiveBrowserRunState | null {
  if (!Array.isArray(toolTrace) || toolTrace.length === 0) {
    return null;
  }
  for (let i = toolTrace.length - 1; i >= 0; i -= 1) {
    const item = toolTrace[i];
    if (!item || typeof item.output !== "string") {
      continue;
    }
    try {
      const parsed = JSON.parse(item.output) as Record<string, unknown>;
      if (
        parsed &&
        typeof parsed === "object" &&
        parsed.status === "checkpoint_reached" &&
        typeof parsed.run_id === "string"
      ) {
        const stepsCompleted =
          typeof parsed.steps_completed === "number" ? parsed.steps_completed : 25;
        const stepLimit = typeof parsed.step_limit === "number" ? parsed.step_limit : stepsCompleted;
        return {
          run_id: parsed.run_id,
          session_id: sessionId,
          step: stepsCompleted,
          steps_completed: stepsCompleted,
          step_limit: stepLimit,
          action: "checkpoint",
          target: typeof parsed.current_url === "string" ? parsed.current_url : "",
          status: "checkpoint_reached",
          url: typeof parsed.current_url === "string" ? parsed.current_url : "",
          summary: typeof parsed.summary === "string" ? parsed.summary : "",
          error: typeof parsed.error === "string" ? parsed.error : null,
        };
      }
    } catch {
      /* ignore non-JSON outputs */
    }
  }
  return null;
}

function extractLatestBrowserStepFromEvents(
  events: Array<Record<string, unknown>> | null | undefined,
): LiveBrowserRunState | null {
  if (!Array.isArray(events) || events.length === 0) {
    return null;
  }
  let state: LiveBrowserRunState | null = null;
  for (const ev of events) {
    if (ev && ev.type === "browser_subagent_step" && typeof ev.run_id === "string") {
      state = browserRunStateFromStep(ev as unknown as BrowserSubagentStepEvent, state);
    }
  }
  return state;
}

interface AppProps {
  client?: DaemonApiClient;
}

export function App({ client: injectedClient }: AppProps) {
  const client = useMemo(() => injectedClient ?? new DaemonApiClient(), [injectedClient]);
  const navigate = useNavigate();
  const location = useLocation();
  const locationPathRef = useRef(location.pathname);
  locationPathRef.current = location.pathname;

  // Bind/reset the centralized Zustand store cleanly whenever a new client is provided.
  const storeInitClientRef = useRef<DaemonApiClient | null>(null);
  if (storeInitClientRef.current !== client) {
    storeInitClientRef.current = client;
    useAppStore.getState().resetForClient(client);
  }

  // Subscribe to global shell slices from the centralized store.
  const health = useAppStore((s) => s.health);
  const sessions = useAppStore((s) => s.sessions);
  const models = useAppStore((s) => s.models);
  const userProfile = useAppStore((s) => s.userProfile);
  const pendingApprovals = useAppStore((s) => s.pendingApprovals);
  const activeRuns = useAppStore((s) => s.activeRuns);
  const codingPolicy = useAppStore((s) => s.codingPolicy);
  const webLlmStatus = useAppStore((s) => s.webLlmStatus);
  const pendingChanges = useAppStore((s) => s.pendingChanges);
  const setUserProfile = useAppStore((s) => s.setUserProfile);

  const setSessions = useAppStore((s) => s.setSessions);
  const setPendingApprovals = useAppStore((s) => s.setPendingApprovals);
  const setActiveRuns = useAppStore((s) => s.setActiveRuns);
  const setCodingPolicy = useAppStore((s) => s.setCodingPolicy);
  const setWebLlmStatus = useAppStore((s) => s.setWebLlmStatus);
  const setPendingChanges = useAppStore((s) => s.setPendingChanges);
  const handleGlobalWsEvent = useAppStore((s) => s.handleGlobalWsEvent);

  const [diagnosticError, setDiagnosticError] = useState<string | null>(null);
  const [selectedProfile, setSelectedProfile] = useState<string>("primary");
  const [reasoningEffort, setReasoningEffort] = useState<ThinkingLevel>("medium");
  const profileInitializedRef = useRef(false);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [draftSessionMode, setDraftSessionMode] = useState<SessionMode>("solo");
  const [updatingMode, setUpdatingMode] = useState(false);
  const [draftCodingMode, setDraftCodingMode] = useState<CodingMode>("ask");
  const [updatingCodingMode, setUpdatingCodingMode] = useState(false);
  const [draftPermissionMode, setDraftPermissionMode] =
    useState<PermissionMode>("request_review");
  const [updatingPermissionMode, setUpdatingPermissionMode] = useState(false);
  const [draftAutoApplyEdits, setDraftAutoApplyEdits] = useState(false);
  const [draftWorkspacePath, setDraftWorkspacePath] = useState<string | null>(null);
  const [checkpoints, setCheckpoints] = useState<CheckpointRecord[]>([]);
  const codingModeInitializedRef = useRef(false);
  const lastDefaultCodingModeRef = useRef<CodingMode | null>(null);
  const [webLlmMainActive, setWebLlmMainActive] = useState(false);
  const [messages, setMessages] = useState<MessageResponse[]>([]);
  const [toolEvents, setToolEvents] = useState<ToolEventResponse[]>([]);
  const [liveContent, setLiveContent] = useState<string>("");
  const [liveReasoning, setLiveReasoning] = useState<string | null>(null);
  const [liveToolTrace, setLiveToolTrace] = useState<ToolTraceItem[]>([]);
  const [liveSubagentBatches, setLiveSubagentBatches] = useState<SubagentBatchResponse[]>([]);
  const [liveBrowserRun, setLiveBrowserRun] = useState<LiveBrowserRunState | null>(null);
  const [browserRunBusy, setBrowserRunBusy] = useState<string | null>(null);
  const [persistedSubagentBatches, setPersistedSubagentBatches] = useState<SubagentBatchResponse[]>(
    [],
  );
  const [inFlightSessions, setInFlightSessions] = useState<Record<string, string>>({});
  const [stoppingRun, setStoppingRun] = useState(false);
  const [busyConflict, setBusyConflict] = useState<{
    activeSessionId: string;
    activeRunId: string;
    resourcePool: string;
  } | null>(null);
  const [compacting, setCompacting] = useState(false);
  const [contextUsage, setContextUsage] = useState<ContextUsage | null>(null);
  const [compactions, setCompactions] = useState<CompactionRecord[]>([]);
  const [compactionNotice, setCompactionNotice] = useState<string | null>(null);
  const [workspaceAttachments, setWorkspaceAttachments] = useState<WorkspaceAttachmentResponse[]>(
    [],
  );
  const [workspaceRepos, setWorkspaceRepos] = useState<WorkspaceRepoResponse[]>([]);
  const [availableSkills, setAvailableSkills] = useState<SkillSummaryResponse[]>([]);
  const [connectors, setConnectors] = useState<ConnectorItem[]>([]);
  const [slashCommands, setSlashCommands] = useState<SlashCommandItem[]>([]);
  const [connectorWarnings, setConnectorWarnings] = useState<string[]>([]);
  const [dismissedWebLlmAlerts, setDismissedWebLlmAlerts] = useState<Set<string>>(() => new Set());

  const wsRef = useRef<WebSocket | null>(null);
  const [wsReady, setWsReady] = useState(false);
  const initialActiveRunAttachedRef = useRef(false);
  const wsEventSeqRef = useRef(0);
  const activeSessionIdRef = useRef<string | null>(null);
  activeSessionIdRef.current = activeSessionId;
  const inFlightSessionsRef = useRef<Record<string, string>>({});
  inFlightSessionsRef.current = inFlightSessions;
  const messagesRef = useRef<MessageResponse[]>(messages);
  messagesRef.current = messages;
  const webLlmStatusRef = useRef<WebLlmStatusResponse | null>(null);
  webLlmStatusRef.current = webLlmStatus;
  const liveToolTraceRef = useRef<ToolTraceItem[]>([]);
  liveToolTraceRef.current = liveToolTrace;
  const selectedProfileRef = useRef<string>(selectedProfile);
  selectedProfileRef.current = selectedProfile;
  const reasoningEffortRef = useRef<ThinkingLevel>(reasoningEffort);
  reasoningEffortRef.current = reasoningEffort;
  const refreshGlobalsRef = useRef<(options?: { autoDismissWebLlm?: boolean }) => Promise<void>>(
    async () => {},
  );
  const optimisticMessagesBySessionRef = useRef<
    Record<string, Array<{ message: MessageResponse; baselineUserIds: Set<string> }>>
  >({});
  const localHttpSendCountRef = useRef<Record<string, number>>({});
  const profileSyncedSessionRef = useRef<string | null>(null);

  const isOnChatRoute = location.pathname === "/" || location.pathname.startsWith("/chat");

  const reconcileMessagesWithOptimistic = useCallback(
    (sessionId: string, serverMsgs: MessageResponse[]): MessageResponse[] => {
      const pending = optimisticMessagesBySessionRef.current[sessionId];
      if (!pending || pending.length === 0) {
        return serverMsgs;
      }
      const matchedServerIds = new Set<string>();
      const remainingPending: Array<{ message: MessageResponse; baselineUserIds: Set<string> }> =
        [];
      for (const entry of pending) {
        const match = serverMsgs.find(
          (m) =>
            m.role === "user" &&
            !matchedServerIds.has(m.id) &&
            !entry.baselineUserIds.has(m.id) &&
            m.content.trim() === entry.message.content.trim(),
        );
        if (match) {
          matchedServerIds.add(match.id);
        } else {
          remainingPending.push(entry);
        }
      }
      if (remainingPending.length > 0) {
        optimisticMessagesBySessionRef.current[sessionId] = remainingPending;
      } else {
        delete optimisticMessagesBySessionRef.current[sessionId];
      }
      return [...serverMsgs, ...remainingPending.map((p) => p.message)];
    },
    [],
  );

  const enqueueOptimisticUserMessage = useCallback(
    (sessionId: string, content: string, attachments: string[]): MessageResponse => {
      const baselineUserIds = new Set(
        messagesRef.current
          .filter(
            (m) =>
              m.session_id === sessionId &&
              m.role === "user" &&
              !m.id.startsWith("optimistic-"),
          )
          .map((m) => m.id),
      );
      const optMsg: MessageResponse = {
        id: `optimistic-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
        session_id: sessionId,
        role: "user",
        content,
        reasoning_content: null,
        tool_calls_json: null,
        ...(attachments.length > 0 ? { attachments } : {}),
        created_at: new Date().toISOString(),
      };
      const existing = optimisticMessagesBySessionRef.current[sessionId] ?? [];
      optimisticMessagesBySessionRef.current[sessionId] = [
        ...existing,
        { message: optMsg, baselineUserIds },
      ];
      return optMsg;
    },
    [],
  );

  const rollbackOptimisticUserMessages = useCallback((sessionId: string, messageId?: string) => {
    if (!sessionId) {
      return;
    }
    const existing = optimisticMessagesBySessionRef.current[sessionId];
    if (!existing || existing.length === 0) {
      return;
    }
    const removedIds = new Set<string>();
    const kept: Array<{ message: MessageResponse; baselineUserIds: Set<string> }> = [];
    for (const entry of existing) {
      if (!messageId || entry.message.id === messageId) {
        removedIds.add(entry.message.id);
      } else {
        kept.push(entry);
      }
    }
    if (kept.length > 0) {
      optimisticMessagesBySessionRef.current[sessionId] = kept;
    } else {
      delete optimisticMessagesBySessionRef.current[sessionId];
    }
    if (removedIds.size > 0 && activeSessionIdRef.current === sessionId) {
      setMessages((prev) => prev.filter((m) => !removedIds.has(m.id)));
    }
  }, []);

  const markSessionInFlight = useCallback((sid: string, pool: string) => {
    setInFlightSessions((prev) => (prev[sid] === pool ? prev : { ...prev, [sid]: pool }));
  }, []);

  const clearSessionInFlight = useCallback((sid: string) => {
    setInFlightSessions((prev) => {
      if (!(sid in prev)) {
        return prev;
      }
      const next = { ...prev };
      delete next[sid];
      return next;
    });
  }, []);

  const applyWebLlmStatus = useCallback(
    (next: WebLlmStatusResponse, options?: { autoDismiss?: boolean }) => {
      setWebLlmStatus(next);
      setDismissedWebLlmAlerts((prev) => {
        const updated = new Set(prev);
        let changed = false;

        for (const [site, prov] of Object.entries(next.providers ?? {})) {
          if (prov && prov.status === "healthy") {
            for (const fp of Array.from(updated)) {
              if (fp.startsWith(`${site}:`)) {
                updated.delete(fp);
                changed = true;
              }
            }
          }
        }

        if (options?.autoDismiss) {
          for (const prov of getNeedsHumanLoginProviders(next)) {
            const fp = getWebLlmAlertFingerprint(prov);
            if (!updated.has(fp)) {
              updated.add(fp);
              changed = true;
            }
          }
        }

        return changed ? updated : prev;
      });
    },
    [setWebLlmStatus],
  );

  const dismissWebLlmAlertsForStatus = useCallback((status: WebLlmStatusResponse | null) => {
    if (!status) {
      return;
    }
    const active = getNeedsHumanLoginProviders(status);
    if (active.length === 0) {
      return;
    }
    setDismissedWebLlmAlerts((prev) => {
      const updated = new Set(prev);
      let changed = false;
      for (const prov of active) {
        const fp = getWebLlmAlertFingerprint(prov);
        if (!updated.has(fp)) {
          updated.add(fp);
          changed = true;
        }
      }
      return changed ? updated : prev;
    });
  }, []);

  const handleDismissWebLlmAlerts = useCallback((fingerprints: string[]) => {
    if (fingerprints.length === 0) {
      return;
    }
    setDismissedWebLlmAlerts((prev) => {
      const updated = new Set(prev);
      let changed = false;
      for (const fp of fingerprints) {
        if (!updated.has(fp)) {
          updated.add(fp);
          changed = true;
        }
      }
      return changed ? updated : prev;
    });
  }, []);

  const refreshWebLlmStatus = useCallback(
    async (options?: { autoDismiss?: boolean }) => {
      try {
        const next = await client.getWebLlmStatus();
        applyWebLlmStatus(next, options);
      } catch {
        /* ignore when /web-llm/status is unavailable */
      }
    },
    [applyWebLlmStatus, client],
  );

  const handleFocusWebLlm = useCallback(async () => {
    try {
      const res = await client.focusWebLlmBrowser();
      applyWebLlmStatus(res.status);
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
    }
  }, [applyWebLlmStatus, client]);

  const handleResumeWebLlm = useCallback(
    async (site: WebLlmSiteId) => {
      try {
        const res = await client.resumeWebLlmProvider(site);
        applyWebLlmStatus(res.status);
      } catch (err) {
        setDiagnosticError(err instanceof Error ? err.message : String(err));
      }
    },
    [applyWebLlmStatus, client],
  );

  const refreshModels = useCallback(async () => {
    await useAppStore.getState().refreshModels();
  }, []);

  const refreshPendingChanges = useCallback(async () => {
    try {
      const res = await client.getCodingChanges();
      setPendingChanges(Array.isArray(res.changes) ? res.changes : []);
    } catch {
      /* ignore when /coding/changes is unavailable in minimal mocks */
    }
  }, [client, setPendingChanges]);

  const syncActiveRuns = useCallback(
    async (clearStaleConflict = true): Promise<ActiveRunResponse[] | null> => {
      try {
        const runs = await client.getActiveRuns();
        setActiveRuns(runs);
        if (clearStaleConflict) {
          setBusyConflict((prev) => {
            if (!prev) {
              return null;
            }
            const stillRunning = runs.some(
              (r) => r.status === "running" && r.session_id === prev.activeSessionId,
            );
            return stillRunning ? prev : null;
          });
        }
        return runs;
      } catch {
        return null;
      }
    },
    [client, setActiveRuns],
  );

  const refreshGlobals = useCallback(
    async (options?: { autoDismissWebLlm?: boolean }) => {
      const result = await useAppStore.getState().bootstrap(client);
      if (result.webLlm) {
        applyWebLlmStatus(result.webLlm, { autoDismiss: Boolean(options?.autoDismissWebLlm) });
      }
      if (result.codingPolicy) {
        lastDefaultCodingModeRef.current = result.codingPolicy.default_coding_mode;
        if (!codingModeInitializedRef.current && activeSessionIdRef.current === null) {
          codingModeInitializedRef.current = true;
          setDraftCodingMode(result.codingPolicy.default_coding_mode);
        }
      }
      if (result.orchestratorConfig && activeSessionIdRef.current === null) {
        setDraftSessionMode(
          result.orchestratorConfig.default_execution_mode === "orchestrator"
            ? "orchestrator"
            : "solo",
        );
      }
      if (Array.isArray(result.runs)) {
        if (!initialActiveRunAttachedRef.current) {
          initialActiveRunAttachedRef.current = true;
          const running = result.runs.find((r) => r.status === "running");
          const onBareChat =
            locationPathRef.current === "/" || locationPathRef.current === "/chat";
          if (running && activeSessionIdRef.current === null && onBareChat) {
            const matchedSess = result.sessions.find((item) => item.id === running.session_id);
            if (matchedSess?.mode) {
              setDraftSessionMode(matchedSess.mode);
            }
            setActiveSessionId(running.session_id);
            profileSyncedSessionRef.current = running.session_id;
            markSessionInFlight(running.session_id, running.resource_pool || "local_gpu");
            setLiveContent(running.partial_content ?? "");
            setLiveReasoning(running.partial_reasoning || null);
            setLiveToolTrace(running.tool_trace ?? []);
            navigate(`/chat/${encodeURIComponent(running.session_id)}`, { replace: true });
          }
        }
      } else {
        initialActiveRunAttachedRef.current = true;
      }
      if (result.profile && !profileInitializedRef.current) {
        profileInitializedRef.current = true;
        if (activeSessionIdRef.current === null) {
          const prefModel = result.models.find(
            (item) => item.name === result.profile?.preferred_model,
          );
          setSelectedProfile(result.profile.preferred_model);
          setReasoningEffort(
            reconcileThinkingLevel(prefModel, result.profile.default_reasoning_effort),
          );
        }
      }
      if (result.error) {
        setDiagnosticError(result.error);
      }
    },
    [applyWebLlmStatus, client, markSessionInFlight, navigate],
  );

  refreshGlobalsRef.current = refreshGlobals;

  const loadSessionContext = useCallback(
    async (sessionId: string, modelProfile?: string, effort?: ThinkingLevel) => {
      try {
        const ctx = await client.getSessionContext(sessionId, {
          modelProfile,
          reasoningEffort: effort,
        });
        setContextUsage(ctx.context_usage);
        setCompactions(ctx.compactions);
      } catch {
        /* ignore context fetch errors when mocked or unavailable */
      }
    },
    [client],
  );

  const loadSessionMessages = useCallback(
    async (sessionId: string) => {
      try {
        const msgs = await client.getMessages(sessionId);
        if (activeSessionIdRef.current !== sessionId) {
          return;
        }
        setMessages(reconcileMessagesWithOptimistic(sessionId, msgs));
      } catch (err) {
        setDiagnosticError(err instanceof Error ? err.message : String(err));
      }
    },
    [client, reconcileMessagesWithOptimistic],
  );

  const loadSessionSubagents = useCallback(
    async (sessionId: string) => {
      try {
        const res = await client.getSessionSubagents(sessionId);
        if (activeSessionIdRef.current === sessionId) {
          setPersistedSubagentBatches(Array.isArray(res.batches) ? res.batches : []);
        }
      } catch {
        /* ignore when /subagents is unavailable in minimal test mocks */
      }
    },
    [client],
  );

  const loadSessionWorkspace = useCallback(
    async (sessionId: string) => {
      try {
        const ws = await client.getSessionWorkspace(sessionId);
        setWorkspaceAttachments(ws.attachments);
        setWorkspaceRepos(ws.repos);
      } catch {
        /* ignore workspace fetch errors when mocked or unavailable */
      }
    },
    [client],
  );

  const refreshComposerCatalog = useCallback(async () => {
    const [connRes, skillsRes] = await Promise.all([
      client.getConnectors().catch(() => null),
      client.listSkills().catch(() => null),
    ]);
    if (connRes) {
      setConnectors(connRes.connectors);
      setSlashCommands(connRes.commands);
    }
    if (skillsRes) {
      setAvailableSkills(skillsRes.skills);
    }
  }, [client]);

  const reattachSessionRun = useCallback(
    async (sessionId: string) => {
      const seqAtStart = wsEventSeqRef.current;
      try {
        const run = await client.getSessionRun(sessionId);
        if (activeSessionIdRef.current !== sessionId || wsEventSeqRef.current !== seqAtStart) {
          return;
        }
        if (run.active) {
          markSessionInFlight(sessionId, run.resource_pool || "local_gpu");
          setLiveContent(run.partial_content ?? "");
          setLiveReasoning(run.partial_reasoning || null);
          setLiveToolTrace(run.tool_trace ?? []);
          if (Array.isArray(run.subagent_batches) && run.subagent_batches.length > 0) {
            setLiveSubagentBatches(normalizeLiveSubagentBatches(sessionId, run.subagent_batches));
          }
          const latestStep = extractLatestBrowserStepFromEvents(run.events);
          if (latestStep) {
            setLiveBrowserRun(latestStep);
          }
        } else if (
          sessionId in inFlightSessionsRef.current &&
          (localHttpSendCountRef.current[sessionId] ?? 0) === 0
        ) {
          clearSessionInFlight(sessionId);
          setLiveContent("");
          setLiveReasoning(null);
          setLiveToolTrace([]);
          setLiveSubagentBatches([]);
          setLiveBrowserRun((prev) => (prev?.status === "checkpoint_reached" ? prev : null));
        }
      } catch {
        /* ignore when /sessions/{id}/run is unavailable in minimal test mocks */
      }
    },
    [clearSessionInFlight, client, markSessionInFlight],
  );

  useEffect(() => {
    void refreshGlobals();
  }, [refreshGlobals]);

  useEffect(() => {
    if (isOnChatRoute) {
      void refreshComposerCatalog();
    }
  }, [isOnChatRoute, refreshComposerCatalog]);

  const syncProfileForSession = useCallback(
    (sessionId: string) => {
      const currentSessions = useAppStore.getState().sessions;
      const currentModels = useAppStore.getState().models;
      const currentPolicy = useAppStore.getState().codingPolicy;
      const sess = currentSessions.find((s) => s.id === sessionId);
      if (sess?.mode) {
        setDraftSessionMode(sess.mode);
      } else {
        setDraftSessionMode("solo");
      }
      if (sess?.coding_mode) {
        setDraftCodingMode(sess.coding_mode);
      } else {
        setDraftCodingMode(currentPolicy?.default_coding_mode ?? "ask");
      }
      const targetProfileId = sess?.last_model_id || sess?.model_profile;
      if (!targetProfileId) {
        return;
      }
      if (targetProfileId.startsWith("web_llm")) {
        setWebLlmMainActive(true);
        return;
      }
      setWebLlmMainActive(false);
      // Always restore the chat's exact saved model ID (never silently swap when unavailable).
      const targetModel = currentModels.find((m) => m.name === targetProfileId);
      setSelectedProfile(targetProfileId);
      if (targetModel) {
        setReasoningEffort((prev) => reconcileThinkingLevel(targetModel, prev));
      }
    },
    [],
  );

  // Sync URL :sessionId param from ChatPage into local active session state.
  const handleSyncRouteSessionId = useCallback(
    (routeSessionId: string | null) => {
      if (routeSessionId === activeSessionIdRef.current) {
        return;
      }
      setActiveSessionId(routeSessionId);
      setToolEvents([]);
      if (routeSessionId) {
        syncProfileForSession(routeSessionId);
        profileSyncedSessionRef.current = routeSessionId;
      } else {
        profileSyncedSessionRef.current = null;
      }
    },
    [syncProfileForSession],
  );

  // When sessions load after a hard-reload directly at /chat/:sessionId, sync profile & context once.
  useEffect(() => {
    if (!activeSessionId || sessions.length === 0) return;
    if (profileSyncedSessionRef.current === activeSessionId) {
      const sess = sessions.find((s) => s.id === activeSessionId);
      if (sess) {
        syncProfileForSession(activeSessionId);
        profileSyncedSessionRef.current = `done:${activeSessionId}`;
        const restoredProfile = sess.last_model_id || sess.model_profile;
        if (restoredProfile && !restoredProfile.startsWith("web_llm")) {
          const targetModel = models.find((m) => m.name === restoredProfile);
          const nextEffort = targetModel
            ? reconcileThinkingLevel(targetModel, reasoningEffortRef.current)
            : reasoningEffortRef.current;
          void loadSessionContext(activeSessionId, restoredProfile, nextEffort);
        }
      }
    }
  }, [activeSessionId, loadSessionContext, models, sessions, syncProfileForSession]);

  useEffect(() => {
    if (!activeSessionId) {
      setMessages([]);
      setPersistedSubagentBatches([]);
      setContextUsage(null);
      setCompactions([]);
      setCompactionNotice(null);
      setWorkspaceAttachments([]);
      setWorkspaceRepos([]);
      setLiveContent("");
      setLiveReasoning(null);
      setLiveToolTrace([]);
      setLiveSubagentBatches([]);
      setLiveBrowserRun(null);
      return;
    }
    setPersistedSubagentBatches([]);
    if (!(activeSessionId in inFlightSessionsRef.current)) {
      setLiveContent("");
      setLiveReasoning(null);
      setLiveToolTrace([]);
      setLiveSubagentBatches([]);
      setLiveBrowserRun(null);
    }
    void loadSessionMessages(activeSessionId);
    void loadSessionSubagents(activeSessionId);
    void loadSessionContext(
      activeSessionId,
      selectedProfileRef.current,
      reasoningEffortRef.current,
    );
    void loadSessionWorkspace(activeSessionId);
    void reattachSessionRun(activeSessionId);
    void syncActiveRuns();

    const socket = client.connectSessionWebSocket(activeSessionId, {
      onOpen: () => {
        setWsReady(true);
        void syncActiveRuns();
        void reattachSessionRun(activeSessionId);
      },
      onClose: () => setWsReady(false),
      onError: () => setWsReady(false),
      onEvent: (event: SessionWsEvent) => {
        wsEventSeqRef.current += 1;

        // Delegate global shell events to the centralized store handler (no duplicate logic).
        if (
          event.type === "session_created" ||
          event.type === "session_updated" ||
          event.type === "approval_required" ||
          event.type === "approval_resolved"
        ) {
          handleGlobalWsEvent(event);
        }

        if (event.type === "run_snapshot") {
          if (event.status === "running") {
            markSessionInFlight(event.session_id, event.resource_pool || "local_gpu");
            setLiveContent(event.partial_content ?? "");
            setLiveReasoning(event.partial_reasoning || null);
            setLiveToolTrace(event.tool_trace ?? []);
            if (Array.isArray(event.subagent_batches)) {
              setLiveSubagentBatches(
                normalizeLiveSubagentBatches(event.session_id, event.subagent_batches),
              );
            }
            const snapBrowserStep = extractLatestBrowserStepFromEvents(event.events);
            if (snapBrowserStep) {
              setLiveBrowserRun(snapBrowserStep);
            }
          } else if ((localHttpSendCountRef.current[event.session_id] ?? 0) === 0) {
            clearSessionInFlight(event.session_id);
            setLiveContent("");
            setLiveReasoning(null);
            setLiveToolTrace([]);
            setLiveSubagentBatches([]);
            const snapStep = extractLatestBrowserStepFromEvents(event.events);
            if (snapStep?.status === "checkpoint_reached") {
              setLiveBrowserRun(snapStep);
            } else {
              setLiveBrowserRun((prev) => (prev?.status === "checkpoint_reached" ? prev : null));
            }
            void loadSessionMessages(activeSessionId);
            void loadSessionSubagents(activeSessionId);
            void syncActiveRuns();
          }
        } else if (event.type === "turn_started") {
          markSessionInFlight(
            event.session_id,
            event.model_profile.startsWith("cloud:") ? "cloud_api" : "local_gpu",
          );
          setLiveContent("");
          setLiveReasoning(null);
          setLiveToolTrace([]);
          setLiveSubagentBatches([]);
          setLiveBrowserRun(null);
          void syncActiveRuns();
        } else if (event.type === "browser_subagent_step") {
          setLiveBrowserRun((prev) => browserRunStateFromStep(event, prev));
        } else if (event.type === "subagent_batch_started") {
          const startedBatch: SubagentBatchResponse = {
            id: event.batch_id,
            session_id: event.session_id,
            parent_turn_user_message_id: null,
            coordinator_tool_call_id: "",
            coordinator_model_profile: "",
            status: "running",
            runs: event.tasks.map((task, idx) => ({
              id: task.subagent_id,
              batch_id: event.batch_id,
              session_id: event.session_id,
              slot_index: typeof task.slot_index === "number" ? task.slot_index : idx,
              role: task.role,
              goal: task.goal ?? "",
              connectors: Array.isArray(task.connectors) ? task.connectors : [],
              model_profile: task.model ?? "",
              provider_id: task.provider_id ?? null,
              key_id: task.key_id ?? null,
              key_label: task.key_label ?? null,
              status: task.status || "queued",
              pending_approval_id: null,
              tool_trace: [],
              summary: null,
              error: null,
              duration_ms: null,
              created_at: "",
              updated_at: "",
            })),
            created_at: "",
            updated_at: "",
          };
          setLiveSubagentBatches((prev) =>
            prev.some((b) => b.id === event.batch_id)
              ? prev.map((b) => (b.id === event.batch_id ? startedBatch : b))
              : [...prev, startedBatch],
          );
        } else if (event.type === "subagent_status") {
          const applyStatusUpdate = (prev: SubagentBatchResponse[]): SubagentBatchResponse[] => {
            const batchIdx = prev.findIndex((b) => b.id === event.batch_id);
            const clearApproval = event.status !== "awaiting_approval";
            const buildNextRun = (existing?: SubagentBatchResponse["runs"][number]) => ({
              id: event.subagent_id,
              batch_id: event.batch_id,
              session_id: event.session_id,
              slot_index:
                typeof event.slot_index === "number"
                  ? event.slot_index
                  : (existing?.slot_index ?? 0),
              role: event.role || existing?.role || "Subagent",
              goal: existing?.goal ?? "",
              connectors: existing?.connectors ?? [],
              model_profile: event.model ?? existing?.model_profile ?? "",
              provider_id:
                event.provider_id !== undefined ? event.provider_id : (existing?.provider_id ?? null),
              key_id: event.key_id !== undefined ? event.key_id : (existing?.key_id ?? null),
              key_label:
                event.key_label !== undefined ? event.key_label : (existing?.key_label ?? null),
              status: event.status,
              pending_approval_id: clearApproval
                ? null
                : (event.pending_approval_id ?? existing?.pending_approval_id ?? null),
              tool_trace: Array.isArray(event.tool_trace)
                ? event.tool_trace
                : (existing?.tool_trace ?? []),
              summary: event.summary !== undefined ? event.summary : (existing?.summary ?? null),
              error: event.error !== undefined ? event.error : (existing?.error ?? null),
              duration_ms:
                event.duration_ms !== undefined ? event.duration_ms : (existing?.duration_ms ?? null),
              created_at: existing?.created_at ?? "",
              updated_at: existing?.updated_at ?? "",
            });

            if (batchIdx === -1) {
              return [
                ...prev,
                {
                  id: event.batch_id,
                  session_id: event.session_id,
                  parent_turn_user_message_id: null,
                  coordinator_tool_call_id: "",
                  coordinator_model_profile: "",
                  status: event.status === "awaiting_approval" ? "awaiting_approval" : "running",
                  runs: [buildNextRun()],
                  created_at: "",
                  updated_at: "",
                },
              ];
            }
            return prev.map((batch) => {
              if (batch.id !== event.batch_id) {
                return batch;
              }
              const exists = batch.runs.some((r) => r.id === event.subagent_id);
              const nextRuns = exists
                ? batch.runs.map((r) => (r.id === event.subagent_id ? buildNextRun(r) : r))
                : [...batch.runs, buildNextRun()];
              return {
                ...batch,
                runs: nextRuns,
              };
            });
          };
          setLiveSubagentBatches(applyStatusUpdate);
          setPersistedSubagentBatches((prev) =>
            prev.some((b) => b.id === event.batch_id) ? applyStatusUpdate(prev) : prev,
          );
        } else if (event.type === "subagent_batch_completed") {
          const markBatchCompleted = (prev: SubagentBatchResponse[]) =>
            prev.map((b) =>
              b.id === event.batch_id ? { ...b, status: event.status || "completed" } : b,
            );
          setLiveSubagentBatches(markBatchCompleted);
          setPersistedSubagentBatches(markBatchCompleted);
          void loadSessionSubagents(activeSessionId);
        } else if (event.type === "content_chunk") {
          setLiveContent((prev) => `${prev}${event.text}`);
        } else if (event.type === "reasoning_chunk") {
          setLiveReasoning((prev) => (prev ? `${prev}\n\n${event.text}` : event.text));
        } else if (event.type === "reasoning_done") {
          setLiveReasoning(event.reasoning_content);
        } else if (event.type === "tool_call_started") {
          setLiveToolTrace((prev) => [
            ...prev,
            {
              call_id: event.call_id,
              tool_name: event.tool_name,
              arguments: event.arguments,
              output: null,
              tier: "pending",
              decision: "pending",
              duration_ms: null,
              status: "running",
            },
          ]);
        } else if (event.type === "tool_call_finished") {
          const updatedItem: ToolTraceItem = {
            call_id: event.call_id,
            tool_name: event.tool_name,
            arguments: event.arguments,
            output: event.output,
            tier: event.tier,
            decision: event.decision,
            duration_ms: event.duration_ms,
            status: event.status,
          };
          setLiveToolTrace((prev) => {
            const idx = prev.findIndex((t) => t.call_id === event.call_id);
            if (idx === -1) {
              return [...prev, updatedItem];
            }
            return prev.map((t) => (t.call_id === event.call_id ? updatedItem : t));
          });
          if (
            isCloudConsultToolName(updatedItem.tool_name) &&
            updatedItem.status === "completed" &&
            isSuccessfulConsultOutput(updatedItem.output)
          ) {
            dismissWebLlmAlertsForStatus(webLlmStatusRef.current);
            void refreshWebLlmStatus({ autoDismiss: true });
          }
        } else if (event.type === "tool_event") {
          setToolEvents((prev) => [...prev, event]);
        } else if (event.type === "approval_required") {
          clearSessionInFlight(event.session_id);
          setLiveContent("");
          void loadSessionSubagents(activeSessionId);
        } else if (event.type === "connectors_resolved") {
          setConnectorWarnings(event.warnings ?? []);
        } else if (event.type === "assistant_message") {
          const consultSucceeded =
            hasSuccessfulCloudConsult(event.tool_trace) ||
            hasSuccessfulCloudConsult(liveToolTraceRef.current);
          if (consultSucceeded) {
            dismissWebLlmAlertsForStatus(webLlmStatusRef.current);
          }
          clearSessionInFlight(event.session_id);
          setLiveContent("");
          setLiveReasoning(null);
          setLiveToolTrace([]);
          setLiveSubagentBatches([]);
          const cpFromTrace =
            extractCheckpointFromToolTrace(event.session_id, event.tool_trace) ??
            extractCheckpointFromToolTrace(event.session_id, liveToolTraceRef.current);
          if (cpFromTrace) {
            setLiveBrowserRun(cpFromTrace);
          } else {
            setLiveBrowserRun((prev) =>
              prev?.status === "checkpoint_reached" || prev?.status === "takeover_requested"
                ? prev
                : null,
            );
          }
          setActiveRuns((prev) => prev.filter((r) => r.session_id !== event.session_id));
          if (event.connector_warnings && event.connector_warnings.length > 0) {
            setConnectorWarnings(event.connector_warnings);
          }
          void loadSessionMessages(activeSessionId);
          void loadSessionSubagents(activeSessionId);
          void loadSessionContext(
            activeSessionId,
            selectedProfileRef.current,
            reasoningEffortRef.current,
          );
          void refreshGlobalsRef.current({ autoDismissWebLlm: consultSucceeded });
        } else if (event.type === "run_stopped") {
          clearSessionInFlight(event.session_id);
          setLiveContent("");
          setLiveReasoning(null);
          setLiveToolTrace([]);
          setLiveSubagentBatches([]);
          const cpFromTrace =
            extractCheckpointFromToolTrace(event.session_id, event.tool_trace) ??
            extractCheckpointFromToolTrace(event.session_id, liveToolTraceRef.current);
          if (cpFromTrace) {
            setLiveBrowserRun(cpFromTrace);
          } else {
            setLiveBrowserRun((prev) =>
              prev?.status === "checkpoint_reached" || prev?.status === "takeover_requested"
                ? prev
                : null,
            );
          }
          setActiveRuns((prev) => prev.filter((r) => r.session_id !== event.session_id));
          void loadSessionMessages(activeSessionId);
          void loadSessionSubagents(activeSessionId);
          void loadSessionContext(
            activeSessionId,
            selectedProfileRef.current,
            reasoningEffortRef.current,
          );
          void refreshGlobalsRef.current();
        } else if (event.type === "context_compacted") {
          clearSessionInFlight(event.session_id);
          setContextUsage(event.context_usage);
          if (event.compaction) {
            const added = event.compaction;
            setCompactions((prev) =>
              prev.some((c) => c.id === added.id) ? prev : [...prev, added],
            );
          }
          setCompactionNotice(formatCompactionNotice(event));
          void refreshGlobalsRef.current();
        } else if (event.type === "approval_resolved") {
          void loadSessionMessages(activeSessionId);
          void loadSessionSubagents(activeSessionId);
          void refreshGlobalsRef.current();
        } else if (event.type === "coding_pending_changes_updated") {
          void refreshPendingChanges();
        } else if (
          event.type === "checkpoint_created" ||
          event.type === "checkpoint_restored"
        ) {
          if (activeSessionIdRef.current) {
            void loadSessionCheckpoints(activeSessionIdRef.current);
          }
        } else if (event.type === "session_created" || event.type === "session_updated") {
          const incoming = event.session;
          if (
            incoming &&
            activeSessionIdRef.current === incoming.id &&
            incoming.model_profile
          ) {
            setSelectedProfile(incoming.model_profile);
          }
        } else if (event.type === "orchestrator_settings_updated") {
          if (activeSessionIdRef.current === null) {
            setDraftSessionMode(
              event.default_execution_mode === "orchestrator" ? "orchestrator" : "solo",
            );
          }
        } else if (event.type === "error") {
          clearSessionInFlight(activeSessionId);
          rollbackOptimisticUserMessages(activeSessionId);
          setLiveContent("");
          setLiveReasoning(null);
          setLiveToolTrace([]);
          setLiveSubagentBatches([]);
          if (event.code === "local_model_busy" && event.active_session_id) {
            setBusyConflict({
              activeSessionId: event.active_session_id,
              activeRunId: event.active_run_id ?? "",
              resourcePool: event.resource_pool ?? "local_gpu",
            });
            void syncActiveRuns(false);
          } else {
            setDiagnosticError(event.detail);
          }
        }
      },
    });
    wsRef.current = socket;

    return () => {
      socket?.close();
      wsRef.current = null;
      setWsReady(false);
    };
  }, [
    activeSessionId,
    clearSessionInFlight,
    client,
    dismissWebLlmAlertsForStatus,
    handleGlobalWsEvent,
    loadSessionContext,
    loadSessionMessages,
    loadSessionSubagents,
    loadSessionWorkspace,
    markSessionInFlight,
    reattachSessionRun,
    refreshPendingChanges,
    refreshWebLlmStatus,
    rollbackOptimisticUserMessages,
    setActiveRuns,
    syncActiveRuns,
  ]);

  const hasAnyActiveRun =
    Object.keys(inFlightSessions).length > 0 || activeRuns.some((r) => r.status === "running");

  useEffect(() => {
    if (!hasAnyActiveRun) {
      return;
    }
    const timer = window.setInterval(() => {
      void (async () => {
        const runs = await syncActiveRuns();
        const sid = activeSessionIdRef.current;
        if (!sid) {
          return;
        }
        const activeForCurrent = Boolean(
          runs?.some((r) => r.status === "running" && r.session_id === sid),
        );
        if (activeForCurrent || sid in inFlightSessionsRef.current) {
          try {
            const run = await client.getSessionRun(sid);
            if (activeSessionIdRef.current !== sid) {
              return;
            }
            if (run.active) {
              markSessionInFlight(sid, run.resource_pool || "local_gpu");
              setLiveContent(run.partial_content ?? "");
              setLiveReasoning(run.partial_reasoning || null);
              setLiveToolTrace(run.tool_trace ?? []);
              if (Array.isArray(run.subagent_batches) && run.subagent_batches.length > 0) {
                setLiveSubagentBatches(normalizeLiveSubagentBatches(sid, run.subagent_batches));
              }
            } else {
              clearSessionInFlight(sid);
              setLiveContent("");
              setLiveReasoning(null);
              setLiveToolTrace([]);
              setLiveSubagentBatches([]);
              await Promise.all([
                loadSessionMessages(sid),
                loadSessionSubagents(sid),
                loadSessionContext(sid, selectedProfile, reasoningEffort),
                refreshGlobals(),
              ]);
            }
          } catch {
            /* ignore */
          }
        }
      })();
    }, 900);

    return () => window.clearInterval(timer);
  }, [
    hasAnyActiveRun,
    clearSessionInFlight,
    client,
    loadSessionContext,
    loadSessionMessages,
    loadSessionSubagents,
    markSessionInFlight,
    reasoningEffort,
    refreshGlobals,
    selectedProfile,
    syncActiveRuns,
  ]);

  const activeSession = useMemo(
    () => sessions.find((s) => s.id === activeSessionId) ?? null,
    [activeSessionId, sessions],
  );
  const activeSessionMode: SessionMode = activeSession?.mode ?? draftSessionMode;
  const activeCodingMode: CodingMode = activeSession?.coding_mode ?? draftCodingMode;
  const activePermissionMode: PermissionMode =
    activeSession?.permission_mode ?? draftPermissionMode;
  const activeAutoApplyEdits: boolean =
    activeSession?.auto_apply_edits ?? draftAutoApplyEdits;
  const activeWorkspacePath: string | null =
    activeSession?.workspace_path ?? draftWorkspacePath;

  const loadSessionCheckpoints = useCallback(
    async (sessionId: string) => {
      try {
        const res = await client.listCheckpoints(sessionId);
        if (activeSessionIdRef.current === sessionId) {
          setCheckpoints(res.checkpoints ?? []);
        }
      } catch {
        /* ignore when /coding/checkpoints is unavailable in minimal mocks */
      }
    },
    [client],
  );

  useEffect(() => {
    if (!activeSessionId) {
      setCheckpoints([]);
      return;
    }
    void loadSessionCheckpoints(activeSessionId);
  }, [activeSessionId, loadSessionCheckpoints]);

  const handleCodingPolicyChanged = useCallback(
    (next: CodingPolicyResponse) => {
      const prevDefault = lastDefaultCodingModeRef.current;
      lastDefaultCodingModeRef.current = next.default_coding_mode;
      setCodingPolicy(next);
      if (
        activeSessionIdRef.current === null &&
        (!codingModeInitializedRef.current ||
          (prevDefault !== null && prevDefault !== next.default_coding_mode))
      ) {
        codingModeInitializedRef.current = true;
        setDraftCodingMode(next.default_coding_mode);
        if (next.default_permission_mode) {
          setDraftPermissionMode(next.default_permission_mode);
        }
        if (typeof next.default_auto_apply_edits === "boolean") {
          setDraftAutoApplyEdits(next.default_auto_apply_edits);
        }
      }
    },
    [setCodingPolicy],
  );

  const handleOrchestratorSettingsChanged = useCallback(
    (next: { default_execution_mode: "individual" | "orchestrator" }) => {
      if (activeSessionIdRef.current === null) {
        setDraftSessionMode(
          next.default_execution_mode === "orchestrator" ? "orchestrator" : "solo",
        );
      }
    },
    [],
  );

  const isCurrentSessionRunning = Boolean(
    activeSessionId &&
    (activeSessionId in inFlightSessions ||
      activeRuns.some((r) => r.status === "running" && r.session_id === activeSessionId)),
  );

  const handleChangeCodingMode = async (nextMode: CodingMode) => {
    if (isCurrentSessionRunning || updatingCodingMode || nextMode === activeCodingMode) {
      return;
    }
    setDiagnosticError(null);
    if (!activeSessionId) {
      setDraftCodingMode(nextMode);
      return;
    }
    setUpdatingCodingMode(true);
    try {
      const updated = await useAppStore
        .getState()
        .updateSession(activeSessionId, { coding_mode: nextMode });
      setDraftCodingMode(updated.coding_mode ?? nextMode);
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
    } finally {
      setUpdatingCodingMode(false);
    }
  };

  const handleChangePermissionMode = async (nextMode: PermissionMode) => {
    if (isCurrentSessionRunning || updatingPermissionMode || nextMode === activePermissionMode) {
      return;
    }
    setDiagnosticError(null);
    if (!activeSessionId) {
      setDraftPermissionMode(nextMode);
      return;
    }
    setUpdatingPermissionMode(true);
    try {
      const updated = await useAppStore
        .getState()
        .updateSession(activeSessionId, { permission_mode: nextMode });
      setDraftPermissionMode(updated.permission_mode ?? nextMode);
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
    } finally {
      setUpdatingPermissionMode(false);
    }
  };

  const handleChangeAutoApplyEdits = async (enabled: boolean) => {
    if (isCurrentSessionRunning || updatingPermissionMode || enabled === activeAutoApplyEdits) {
      return;
    }
    setDiagnosticError(null);
    if (!activeSessionId) {
      setDraftAutoApplyEdits(enabled);
      return;
    }
    setUpdatingPermissionMode(true);
    try {
      const updated = await useAppStore
        .getState()
        .updateSession(activeSessionId, { auto_apply_edits: enabled });
      setDraftAutoApplyEdits(Boolean(updated.auto_apply_edits ?? enabled));
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
    } finally {
      setUpdatingPermissionMode(false);
    }
  };

  const handleAttachWorkspaceFolder = async () => {
    const raw = window.prompt(
      "Enter an allowed local workspace folder path to pin to this chat:",
      activeWorkspacePath ?? codingPolicy?.active_workspace ?? "",
    );
    if (raw === null) {
      return;
    }
    const cleaned = raw.trim();
    if (!cleaned) {
      return;
    }
    setDiagnosticError(null);
    if (!activeSessionId) {
      setDraftWorkspacePath(cleaned);
      return;
    }
    try {
      await useAppStore
        .getState()
        .updateSession(activeSessionId, { workspace_path: cleaned });
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleClearWorkspaceFolder = async () => {
    setDiagnosticError(null);
    if (!activeSessionId) {
      setDraftWorkspacePath(null);
      return;
    }
    try {
      await useAppStore
        .getState()
        .updateSession(activeSessionId, { workspace_path: null });
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleRestoreCheckpoint = async (
    turnId: string,
    opts?: { force?: boolean },
  ): Promise<CheckpointRestoreResult> => {
    if (!activeSessionId) {
      throw new Error("No active session.");
    }
    try {
      const res = await client.restoreCheckpoint(turnId, {
        session_id: activeSessionId,
        force: Boolean(opts?.force),
      });
      await loadSessionCheckpoints(activeSessionId);
      return res;
    } catch (err) {
      if (err instanceof DaemonApiError && err.status === 409) {
        return {
          conflict: true,
          detail: {
            message: err.detail,
            drifted_files: err.drifted_files,
          },
        };
      }
      throw err;
    }
  };

  const handleAcceptChange = async (changeId: string) => {
    const res = await client.acceptCodingChange(changeId);
    await refreshPendingChanges();
    return res;
  };

  const handleRevertChange = async (changeId: string, opts?: { force?: boolean }) => {
    const res = await client.revertCodingChange(changeId, opts);
    if (!res.conflict) {
      await refreshPendingChanges();
    }
    return res;
  };

  const handleAcceptAllChanges = async () => {
    const res = await client.acceptAllCodingChanges();
    await refreshPendingChanges();
    return res;
  };

  const handleRevertAllChanges = async (opts?: { force?: boolean }) => {
    const res = await client.revertAllCodingChanges(opts);
    await refreshPendingChanges();
    return res;
  };

  const handleNewChat = useCallback(() => {
    setDiagnosticError(null);
    setActiveSessionId(null);
    profileSyncedSessionRef.current = null;
    setMessages([]);
    setToolEvents([]);
    setLiveContent("");
    setLiveReasoning(null);
    setLiveToolTrace([]);
    setLiveSubagentBatches([]);
    setLiveBrowserRun(null);
    navigate("/chat");
  }, [navigate]);

  const handleRenameSession = async (sessionId: string, title: string) => {
    setDiagnosticError(null);
    try {
      await useAppStore.getState().renameSession(sessionId, title);
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
      throw err;
    }
  };

  const handleDeleteSession = async (sessionId: string) => {
    setDiagnosticError(null);
    try {
      const remaining = await useAppStore.getState().deleteSession(sessionId);
      if (activeSessionId === sessionId) {
        const nextSession = remaining[0] ?? null;
        setActiveSessionId(nextSession?.id ?? null);
        setDraftSessionMode(nextSession?.mode ?? "solo");
        if (nextSession?.model_profile) {
          const targetModel = models.find((m) => m.name === nextSession.model_profile);
          if (targetModel || nextSession.model_profile.startsWith("cloud:")) {
            setSelectedProfile(nextSession.model_profile);
            setReasoningEffort((prev) => reconcileThinkingLevel(targetModel, prev));
          }
        }
        setMessages([]);
        setToolEvents([]);
        navigate(nextSession ? `/chat/${encodeURIComponent(nextSession.id)}` : "/chat", {
          replace: true,
        });
      }
      void refreshGlobals();
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
      throw err;
    }
  };

  const handleInspectVision = async (path: string, prompt?: string) => {
    const resp = await client.inspectVision(path, prompt);
    void refreshGlobals();
    return resp;
  };

  const handleUploadImage = async (payload: UploadImageRequest) => {
    return client.uploadImage(payload);
  };

  const ensureActiveSession = async (defaultTitle: string): Promise<string> => {
    if (activeSessionId) {
      return activeSessionId;
    }
    const created = await useAppStore.getState().createSession({
      title: defaultTitle,
      model_profile: selectedProfile,
      mode: activeSessionMode,
    });
    setActiveSessionId(created.id);
    setDraftSessionMode(created.mode ?? activeSessionMode);
    navigate(`/chat/${encodeURIComponent(created.id)}`, { replace: true });
    return created.id;
  };

  const handleUploadWorkspaceFile = async (file: File) => {
    setDiagnosticError(null);
    const sid = await ensureActiveSession(file.name.slice(0, 48) || "Workspace Session");
    await client.uploadSessionFile(sid, file);
    await loadSessionWorkspace(sid);
    void refreshGlobals();
  };

  const handleDeleteWorkspaceAttachment = async (attachmentId: string) => {
    if (!activeSessionId) {
      return;
    }
    setDiagnosticError(null);
    await client.deleteSessionAttachment(activeSessionId, attachmentId);
    await loadSessionWorkspace(activeSessionId);
  };

  const handleCloneWorkspaceRepo = async (
    payload: Omit<CloneWorkspaceRepoRequest, "session_id">,
  ): Promise<WorkspaceRepoResponse> => {
    setDiagnosticError(null);
    const sid = await ensureActiveSession("GitHub Workspace Session");
    const cloned = await client.cloneWorkspaceRepo({
      ...payload,
      session_id: sid,
    });
    await loadSessionWorkspace(sid);
    void refreshGlobals();
    return cloned;
  };

  const handleUnshallowWorkspaceRepo = async (repoId: string) => {
    setDiagnosticError(null);
    await client.unshallowWorkspaceRepo(repoId);
    if (activeSessionId) {
      await loadSessionWorkspace(activeSessionId);
    }
  };

  const handleDetachWorkspaceRepo = async (repoId: string) => {
    if (!activeSessionId) {
      return;
    }
    setDiagnosticError(null);
    await client.detachSessionRepo(activeSessionId, repoId);
    await loadSessionWorkspace(activeSessionId);
  };

  const handleDeleteWorkspaceRepo = async (repoId: string) => {
    setDiagnosticError(null);
    await client.deleteWorkspaceRepo(repoId);
    if (activeSessionId) {
      await loadSessionWorkspace(activeSessionId);
    }
  };

  const handleUpdatePinnedSkills = async (nextSlugs: string[]) => {
    setDiagnosticError(null);
    const sid = await ensureActiveSession("Skills Session");
    const updated = await client.updateSessionPinnedSkills(sid, nextSlugs);
    setSessions((prev) =>
      prev.map((s) => (s.id === sid ? { ...s, pinned_skills: updated.pinned_skills } : s)),
    );
  };

  const handleFetchAttachmentPreview = useCallback(
    (urlOrPath: string) => client.fetchUploadedImageBlobUrl(urlOrPath),
    [client],
  );

  const handleSelectProfile = useCallback(
    (profileName: string) => {
      setSelectedProfile(profileName);
      const nextModel = models.find((m) => m.name === profileName);
      const nextEffort = reconcileThinkingLevel(nextModel, reasoningEffortRef.current);
      setReasoningEffort(nextEffort);
      const sid = activeSessionIdRef.current;
      if (sid && !profileName.startsWith("web_llm")) {
        void loadSessionContext(sid, profileName, nextEffort);
        // Optimistically sync store so switching away/back restores the user's explicit pick immediately.
        setSessions((prev) =>
          prev.map((s) =>
            s.id === sid
              ? {
                  ...s,
                  last_model_id: profileName,
                  last_model_available: true,
                }
              : s,
          ),
        );
        void useAppStore
          .getState()
          .updateSession(sid, { last_model_id: profileName })
          .catch(() => {
            /* ignore when PATCH /sessions/{id} is unavailable in minimal mocks */
          });
      }
    },
    [loadSessionContext, models, setSessions],
  );

  const resolvePoolForProfile = useCallback(
    (profileName: string): string => {
      const activeModel = models.find((m) => m.name === profileName);
      if (activeModel) {
        if (activeModel.is_cloud) {
          return activeModel.resource_pool ?? `cloud:${activeModel.provider_id ?? "api"}`;
        }
        return activeModel.resource_pool ?? "local_gpu";
      }
      if (profileName.startsWith("cloud:")) {
        return "cloud_api";
      }
      return "local_gpu";
    },
    [models],
  );

  const handleChangeSessionMode = async (nextMode: SessionMode) => {
    if (isCurrentSessionRunning || updatingMode || nextMode === activeSessionMode) {
      return;
    }
    setDiagnosticError(null);
    if (!activeSessionId) {
      setDraftSessionMode(nextMode);
      return;
    }
    setUpdatingMode(true);
    try {
      const updated = await useAppStore
        .getState()
        .updateSession(activeSessionId, { mode: nextMode });
      setDraftSessionMode(updated.mode ?? nextMode);
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
    } finally {
      setUpdatingMode(false);
    }
  };

  const handleCompactSession = async () => {
    if (!activeSessionId || compacting || isCurrentSessionRunning) {
      return;
    }
    setCompacting(true);
    setDiagnosticError(null);
    setCompactionNotice(null);
    try {
      const res = await client.compactSession(activeSessionId, {
        model_profile: selectedProfile,
      });
      setContextUsage(res.context_usage);
      if (res.compaction) {
        const added = res.compaction;
        setCompactions((prev) =>
          prev.some((c) => c.id === added.id) ? prev : [...prev, added],
        );
      }
      setCompactionNotice(formatCompactionNotice(res));
      await refreshGlobals();
    } catch (err) {
      if (err instanceof DaemonApiError && err.isLlmUnavailable) {
        setDiagnosticError(`Local LLM unavailable (HTTP 503): ${err.detail}`);
      } else {
        setDiagnosticError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setCompacting(false);
    }
  };

  const resolveEffectiveEffort = useCallback((): ThinkingLevel | undefined => {
    const activeModel = models.find((m) => m.name === selectedProfile);
    const thinkingOptions = getModelThinkingOptions(activeModel);
    return thinkingOptions.length > 0
      ? reconcileThinkingLevel(activeModel, reasoningEffort)
      : undefined;
  }, [models, reasoningEffort, selectedProfile]);

  const applyCompletedChatResponse = useCallback(
    async (sid: string, resp: ChatResponse) => {
      if (resp.connector_warnings && resp.connector_warnings.length > 0) {
        setConnectorWarnings(resp.connector_warnings);
      }
      setToolEvents((prev) => [...prev, ...resp.tool_events]);
      if (resp.compaction) {
        setContextUsage(resp.compaction.context_usage);
        if (resp.compaction.compaction) {
          const added = resp.compaction.compaction;
          setCompactions((prev) =>
            prev.some((c) => c.id === added.id) ? prev : [...prev, added],
          );
        }
        setCompactionNotice(formatCompactionNotice(resp.compaction));
      }
      if (resp.pending_approvals.length > 0) {
        setPendingApprovals((prev) => {
          const existingIds = new Set(prev.map((p) => p.id));
          const fresh = resp.pending_approvals.filter((p) => !existingIds.has(p.id));
          return [...prev, ...fresh];
        });
      }
      if (Array.isArray(resp.subagent_batches) && resp.subagent_batches.length > 0) {
        setPersistedSubagentBatches((prev) => {
          const byId = new Map(prev.map((b) => [b.id, b]));
          for (const b of resp.subagent_batches ?? []) {
            byId.set(b.id, b);
          }
          return Array.from(byId.values());
        });
      }
      const consultSucceeded =
        hasSuccessfulCloudConsult(resp.tool_trace) ||
        hasSuccessfulCloudConsult(resp.assistant_message?.tool_trace) ||
        hasSuccessfulCloudConsultEvents(resp.tool_events);
      if (consultSucceeded) {
        dismissWebLlmAlertsForStatus(webLlmStatusRef.current);
      }
      clearSessionInFlight(sid);
      setLiveContent("");
      setLiveReasoning(null);
      setLiveToolTrace([]);
      setLiveSubagentBatches([]);
      const cpFromResp =
        extractCheckpointFromToolTrace(sid, resp.tool_trace) ??
        extractCheckpointFromToolTrace(sid, resp.assistant_message?.tool_trace);
      if (cpFromResp) {
        setLiveBrowserRun(cpFromResp);
      } else {
        setLiveBrowserRun((prev) =>
          prev?.status === "checkpoint_reached" || prev?.status === "takeover_requested"
            ? prev
            : null,
        );
      }
      setActiveRuns((prev) => prev.filter((r) => r.session_id !== sid));
      if (activeSessionIdRef.current === sid) {
        await loadSessionMessages(sid);
        await loadSessionSubagents(sid);
        await loadSessionContext(sid, selectedProfile, reasoningEffort);
      }
      await refreshGlobals({ autoDismissWebLlm: consultSucceeded });
    },
    [
      clearSessionInFlight,
      dismissWebLlmAlertsForStatus,
      loadSessionContext,
      loadSessionMessages,
      loadSessionSubagents,
      reasoningEffort,
      refreshGlobals,
      selectedProfile,
      setActiveRuns,
      setPendingApprovals,
    ],
  );

  const handleRunError = useCallback(
    (err: unknown, sid: string, optimisticMessageId?: string) => {
      clearSessionInFlight(sid);
      rollbackOptimisticUserMessages(sid, optimisticMessageId);
      setLiveContent("");
      setLiveReasoning(null);
      setLiveToolTrace([]);
      setActiveRuns((prev) => prev.filter((r) => r.session_id !== sid));
      if (
        err instanceof LocalModelBusyError ||
        (err instanceof DaemonApiError && err.isLocalModelBusy)
      ) {
        if (err.active_session_id) {
          setBusyConflict({
            activeSessionId: err.active_session_id,
            activeRunId: err.active_run_id ?? "",
            resourcePool: err.resource_pool ?? "local_gpu",
          });
          void syncActiveRuns(false);
        } else {
          setDiagnosticError(err.detail);
        }
      } else if (err instanceof DaemonApiError && err.isLlmUnavailable) {
        setDiagnosticError(`Local LLM unavailable (HTTP 503): ${err.detail}`);
      } else {
        setDiagnosticError(err instanceof Error ? err.message : String(err));
      }
    },
    [clearSessionInFlight, rollbackOptimisticUserMessages, setActiveRuns, syncActiveRuns],
  );

  const handleSendMessage = async (
    content: string,
    attachments: string[] = [],
    options?: { activeSkills?: string[]; connectors?: string[] },
  ) => {
    const currentSess = activeSessionId
      ? sessions.find((s) => s.id === activeSessionId)
      : undefined;
    if (
      currentSess?.last_model_id &&
      currentSess.last_model_available === false &&
      currentSess.last_model_id === selectedProfile &&
      !webLlmMainActive
    ) {
      setDiagnosticError(
        `Model "${currentSess.last_model_id}" is currently unavailable or disabled. Select an active model to continue.`,
      );
      return;
    }
    setDiagnosticError(null);
    setConnectorWarnings([]);
    setLiveContent("");
    setLiveReasoning(null);
    setLiveToolTrace([]);
    setLiveBrowserRun(null);
    const activeSkills = options?.activeSkills ?? [];
    const activeConnectors = options?.connectors ?? [];
    const effectiveEffort = resolveEffectiveEffort();
    const targetPool = resolvePoolForProfile(selectedProfile);
    let sid = activeSessionId;
    let optimisticId: string | undefined;
    let trackingHttpSend = false;
    try {
      let createdNewSession = false;
      if (!sid) {
        const created = await useAppStore.getState().createSession({
          title: content.slice(0, 48),
          model_profile: selectedProfile,
          last_model_id: selectedProfile,
          mode: activeSessionMode,
          coding_mode: activeCodingMode,
          permission_mode: activePermissionMode,
          auto_apply_edits: activeAutoApplyEdits,
          ...(activeWorkspacePath ? { workspace_path: activeWorkspacePath } : {}),
        });
        sid = created.id;
        createdNewSession = true;
        setDraftSessionMode(created.mode ?? activeSessionMode);
      }

      const optMsg = enqueueOptimisticUserMessage(sid, content, attachments);
      optimisticId = optMsg.id;
      if (createdNewSession) {
        setMessages([optMsg]);
        setActiveSessionId(sid);
        navigate(`/chat/${encodeURIComponent(sid)}`, { replace: true });
      } else if (activeSessionIdRef.current === sid) {
        setMessages((prev) => [...prev, optMsg]);
      }

      markSessionInFlight(sid, targetPool);

      if (wsReady && wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
        wsRef.current.send(
          JSON.stringify({
            type: "user_message",
            content,
            model_profile: selectedProfile,
            mode: activeSessionMode,
            ...(effectiveEffort ? { reasoning_effort: effectiveEffort } : {}),
            ...(attachments.length > 0 ? { attachments } : {}),
            ...(activeSkills.length > 0 ? { active_skills: activeSkills } : {}),
            ...(activeConnectors.length > 0 ? { connectors: activeConnectors } : {}),
          }),
        );
        return;
      }

      localHttpSendCountRef.current[sid] = (localHttpSendCountRef.current[sid] ?? 0) + 1;
      trackingHttpSend = true;
      try {
        const resp = await client.chat(sid, {
          content,
          model_profile: selectedProfile,
          mode: activeSessionMode,
          ...(effectiveEffort ? { reasoning_effort: effectiveEffort } : {}),
          ...(attachments.length > 0 ? { attachments } : {}),
          ...(activeSkills.length > 0 ? { active_skills: activeSkills } : {}),
          ...(activeConnectors.length > 0 ? { connectors: activeConnectors } : {}),
        });
        await applyCompletedChatResponse(sid, resp);
      } finally {
        if (trackingHttpSend && sid) {
          const nextCount = Math.max(0, (localHttpSendCountRef.current[sid] ?? 1) - 1);
          if (nextCount > 0) {
            localHttpSendCountRef.current[sid] = nextCount;
          } else {
            delete localHttpSendCountRef.current[sid];
          }
        }
      }
    } catch (err) {
      handleRunError(err, sid ?? "", optimisticId);
    }
  };

  const handleContinueBrowserRun = async (runId: string) => {
    setBrowserRunBusy("continue");
    setDiagnosticError(null);
    try {
      const res = await client.continueBrowserRun(runId, { extra_steps: 15 });
      setLiveBrowserRun({
        run_id: res.run_id,
        session_id: activeSessionIdRef.current,
        step: res.steps_completed,
        steps_completed: res.steps_completed,
        step_limit: res.step_limit,
        action: res.status === "checkpoint_reached" ? "checkpoint" : "finish",
        target: res.current_url,
        status: res.status,
        url: res.current_url,
        summary: res.summary,
        error: res.error,
      });
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
    } finally {
      setBrowserRunBusy(null);
    }
  };

  const handleTakeoverBrowserRun = async (runId: string) => {
    setBrowserRunBusy("takeover");
    setDiagnosticError(null);
    try {
      const res = await client.takeoverBrowserRun(runId);
      setLiveBrowserRun({
        run_id: res.run_id,
        session_id: activeSessionIdRef.current,
        step: res.steps_completed,
        steps_completed: res.steps_completed,
        step_limit: res.step_limit,
        action: "takeover",
        target: res.current_url,
        status: res.status,
        url: res.current_url,
        summary: res.summary,
        error: res.error,
      });
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
    } finally {
      setBrowserRunBusy(null);
    }
  };

  const handleStopRun = async (targetSessionId?: string) => {
    const sid = targetSessionId ?? activeSessionId;
    if (!sid || stoppingRun) {
      return;
    }
    setStoppingRun(true);
    setDiagnosticError(null);
    try {
      await client.stopSessionRun(sid);
      clearSessionInFlight(sid);
      setLiveContent("");
      setLiveReasoning(null);
      setLiveToolTrace([]);
      setLiveSubagentBatches([]);
      setLiveBrowserRun((prev) =>
        prev?.status === "checkpoint_reached" || prev?.status === "takeover_requested"
          ? prev
          : null,
      );
      setActiveRuns((prev) => prev.filter((r) => r.session_id !== sid));
      setBusyConflict((prev) => (prev?.activeSessionId === sid ? null : prev));
      if (activeSessionIdRef.current === sid) {
        await loadSessionMessages(sid);
        await loadSessionSubagents(sid);
        await loadSessionContext(sid, selectedProfile, reasoningEffort);
      }
      await refreshGlobals();
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
    } finally {
      setStoppingRun(false);
    }
  };

  const handleFetchEditImpact = useCallback(
    async (messageId: string) => {
      if (!activeSessionId) {
        throw new Error("No active session selected");
      }
      return client.getMessageEditImpact(activeSessionId, messageId);
    },
    [activeSessionId, client],
  );

  const handleEditMessage = async (messageId: string, content: string) => {
    const sid = activeSessionId;
    if (!sid) {
      return;
    }
    setDiagnosticError(null);
    setConnectorWarnings([]);
    markSessionInFlight(sid, resolvePoolForProfile(selectedProfile));
    setLiveContent("");
    setLiveReasoning(null);
    setLiveToolTrace([]);
    const effectiveEffort = resolveEffectiveEffort();
    let settled = false;
    const syncTimer = window.setTimeout(() => {
      if (!settled && activeSessionIdRef.current === sid) {
        void syncActiveRuns(false);
        void loadSessionMessages(sid);
        void client
          .listApprovals("pending")
          .then((approvals) => setPendingApprovals(approvals))
          .catch(() => { });
      }
    }, 150);
    try {
      const resp = await client.editMessage(sid, messageId, {
        content,
        model_profile: selectedProfile,
        mode: activeSessionMode,
        ...(effectiveEffort ? { reasoning_effort: effectiveEffort } : {}),
      });
      settled = true;
      await applyCompletedChatResponse(sid, resp);
    } catch (err) {
      settled = true;
      handleRunError(err, sid);
      throw err;
    } finally {
      window.clearTimeout(syncTimer);
    }
  };

  const handleRegenerateMessage = async (messageId: string) => {
    const sid = activeSessionId;
    if (!sid) {
      return;
    }
    setDiagnosticError(null);
    setConnectorWarnings([]);
    markSessionInFlight(sid, resolvePoolForProfile(selectedProfile));
    setLiveContent("");
    setLiveReasoning(null);
    setLiveToolTrace([]);
    const effectiveEffort = resolveEffectiveEffort();
    let settled = false;
    const syncTimer = window.setTimeout(() => {
      if (!settled && activeSessionIdRef.current === sid) {
        void syncActiveRuns(false);
        void loadSessionMessages(sid);
        void client
          .listApprovals("pending")
          .then((approvals) => setPendingApprovals(approvals))
          .catch(() => { });
      }
    }, 150);
    try {
      const resp = await client.regenerateMessage(sid, messageId, {
        model_profile: selectedProfile,
        mode: activeSessionMode,
        ...(effectiveEffort ? { reasoning_effort: effectiveEffort } : {}),
      });
      settled = true;
      await applyCompletedChatResponse(sid, resp);
    } catch (err) {
      settled = true;
      handleRunError(err, sid);
    } finally {
      window.clearTimeout(syncTimer);
    }
  };

  const handleBranchMessage = async (messageId: string) => {
    if (!activeSessionId) {
      return;
    }
    setDiagnosticError(null);
    try {
      const branched = await client.branchFromMessage(activeSessionId, messageId);
      useAppStore.getState().upsertSession(branched);
      setActiveSessionId(branched.id);
      setToolEvents([]);
      navigate(`/chat/${encodeURIComponent(branched.id)}`);
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleJumpToSession = useCallback(
    (sessionId: string) => {
      setActiveSessionId(sessionId);
      syncProfileForSession(sessionId);
      setToolEvents([]);
      navigate(`/chat/${encodeURIComponent(sessionId)}`);
    },
    [navigate, syncProfileForSession],
  );

  const handleResolveApproval = async (
    approvalId: string,
    decision: ApprovalDecision,
    options?: {
      send_pin?: string;
      payload_sha256?: string;
      approved_by?: string;
      feedback?: string;
    },
  ) => {
    setDiagnosticError(null);
    try {
      const res = await client.resolveApproval(approvalId, {
        decision,
        approved_by: options?.approved_by ?? "web-ui",
        ...(options?.send_pin !== undefined ? { send_pin: options.send_pin } : {}),
        ...(options?.payload_sha256 !== undefined
          ? { payload_sha256: options.payload_sha256 }
          : {}),
        ...(options?.feedback !== undefined ? { feedback: options.feedback } : {}),
      });
      setPendingApprovals((prev) => {
        const withoutResolved = prev.filter((a) => a.id !== approvalId);
        if (Array.isArray(res.pending_approvals) && res.pending_approvals.length > 0) {
          const nonBatch = res.batch_id
            ? withoutResolved.filter((a) => a.batch_id !== res.batch_id)
            : withoutResolved;
          const existingIds = new Set(nonBatch.map((a) => a.id));
          const fresh = res.pending_approvals.filter((a) => !existingIds.has(a.id));
          return [...nonBatch, ...fresh];
        }
        return withoutResolved;
      });
      if (Array.isArray(res.subagent_batches) && res.subagent_batches.length > 0) {
        setPersistedSubagentBatches((prev) => {
          const byId = new Map(prev.map((b) => [b.id, b]));
          for (const b of res.subagent_batches ?? []) {
            byId.set(b.id, b);
          }
          return Array.from(byId.values());
        });
      }
      if (res.batch_remaining_approvals === 0 || res.assistant_message !== null) {
        setLiveSubagentBatches([]);
      }
      const consultSucceeded =
        hasSuccessfulCloudConsult(res.tool_trace) ||
        hasSuccessfulCloudConsult(res.assistant_message?.tool_trace);
      if (consultSucceeded) {
        dismissWebLlmAlertsForStatus(webLlmStatusRef.current);
      }
      if (activeSessionId) {
        await loadSessionMessages(activeSessionId);
        await loadSessionSubagents(activeSessionId);
      }
      await refreshGlobals({ autoDismissWebLlm: consultSucceeded });
    } catch (err) {
      if (err instanceof DaemonApiError && err.isLlmUnavailable) {
        setDiagnosticError(`Local LLM unavailable (HTTP 503): ${err.detail}`);
      } else if (options !== undefined) {
        throw err;
      } else {
        setDiagnosticError(err instanceof Error ? err.message : String(err));
      }
    }
  };

  const sessionPendingApprovals = useMemo(
    () =>
      activeSessionId
        ? pendingApprovals.filter(
          (a) => a.session_id === null || a.session_id === activeSessionId,
        )
        : pendingApprovals,
    [activeSessionId, pendingApprovals],
  );

  const activeSessionPinnedSkills = useMemo(() => {
    if (!activeSessionId) {
      return [];
    }
    return sessions.find((s) => s.id === activeSessionId)?.pinned_skills ?? [];
  }, [activeSessionId, sessions]);

  const activeRunSessionIds = useMemo(() => {
    const ids = new Set<string>();
    for (const r of activeRuns) {
      if (r.status === "running") {
        ids.add(r.session_id);
      }
    }
    for (const sid of Object.keys(inFlightSessions)) {
      ids.add(sid);
    }
    return ids;
  }, [activeRuns, inFlightSessions]);

  const currentModelPool = useMemo(
    () => resolvePoolForProfile(selectedProfile),
    [resolvePoolForProfile, selectedProfile],
  );

  const localGpuBusyNotice = useMemo(() => {
    if (currentModelPool !== "local_gpu") {
      return null;
    }
    const otherActive = activeRuns.find(
      (r) =>
        r.status === "running" &&
        r.resource_pool === "local_gpu" &&
        r.session_id !== activeSessionId,
    );
    const otherInFlight = Object.entries(inFlightSessions).find(
      ([sid, pool]) => pool === "local_gpu" && sid !== activeSessionId,
    );
    const activeId =
      otherActive?.session_id ??
      otherInFlight?.[0] ??
      (busyConflict &&
        busyConflict.resourcePool === "local_gpu" &&
        busyConflict.activeSessionId !== activeSessionId
        ? busyConflict.activeSessionId
        : null);
    if (!activeId) {
      return null;
    }
    const activeRunId = otherActive?.run_id ?? busyConflict?.activeRunId ?? null;
    const activeSessionTitle = sessions.find((s) => s.id === activeId)?.title ?? null;
    return {
      activeSessionId: activeId,
      activeSessionTitle,
      activeRunId,
    };
  }, [activeRuns, activeSessionId, busyConflict, currentModelPool, inFlightSessions, sessions]);

  const unavailableModelId = useMemo(() => {
    if (
      activeSession?.last_model_id &&
      activeSession.last_model_available === false &&
      !webLlmMainActive
    ) {
      return activeSession.last_model_id;
    }
    return null;
  }, [activeSession, webLlmMainActive]);

  const chatPageElement = (
    <ChatPage
      onSyncRouteSessionId={handleSyncRouteSessionId}
      activeSessionId={activeSessionId}
      activeSessionTitle={activeSession?.title ?? null}
      activeSessionClientSource={activeSession?.client_source}
      onRenameSession={handleRenameSession}
      unavailableModelId={unavailableModelId}
      sessionMode={activeSessionMode}
      updatingMode={updatingMode}
      onChangeSessionMode={handleChangeSessionMode}
      codingMode={activeCodingMode}
      updatingCodingMode={updatingCodingMode}
      onChangeCodingMode={handleChangeCodingMode}
      permissionMode={activePermissionMode}
      updatingPermissionMode={updatingPermissionMode}
      onChangePermissionMode={handleChangePermissionMode}
      autoApplyEdits={activeAutoApplyEdits}
      onChangeAutoApplyEdits={handleChangeAutoApplyEdits}
      workspacePath={activeWorkspacePath}
      onAttachFolder={() => void handleAttachWorkspaceFolder()}
      onClearWorkspaceFolder={() => void handleClearWorkspaceFolder()}
      onNewChat={handleNewChat}
      checkpoints={checkpoints}
      onRestoreCheckpoint={handleRestoreCheckpoint}
      activeWorkspace={codingPolicy?.active_workspace ?? null}
      onOpenWorkspace={() => navigate("/settings/workspace")}
      webLlmMainActive={webLlmMainActive}
      onSelectWebLlmMain={setWebLlmMainActive}
      pendingChanges={pendingChanges}
      onAcceptChange={handleAcceptChange}
      onRevertChange={handleRevertChange}
      onAcceptAllChanges={handleAcceptAllChanges}
      onRevertAllChanges={handleRevertAllChanges}
      messages={messages}
      toolEvents={toolEvents}
      pendingApprovals={sessionPendingApprovals}
      models={models}
      selectedProfile={selectedProfile}
      onSelectProfile={handleSelectProfile}
      reasoningEffort={reasoningEffort}
      onChangeReasoningEffort={setReasoningEffort}
      sending={isCurrentSessionRunning}
      stopping={stoppingRun}
      onStopRun={handleStopRun}
      localGpuBusyNotice={localGpuBusyNotice}
      onJumpToSession={handleJumpToSession}
      onFetchEditImpact={handleFetchEditImpact}
      onEditMessage={handleEditMessage}
      onRegenerateMessage={handleRegenerateMessage}
      onBranchMessage={handleBranchMessage}
      compacting={compacting}
      contextUsage={contextUsage}
      compactions={compactions}
      compactionNotice={compactionNotice}
      onDismissCompactionNotice={() => setCompactionNotice(null)}
      onCompactSession={handleCompactSession}
      liveContent={liveContent}
      liveBrowserRun={liveBrowserRun}
      browserRunBusy={browserRunBusy}
      onContinueBrowserRun={handleContinueBrowserRun}
      onTakeoverBrowserRun={handleTakeoverBrowserRun}
      onDismissBrowserRun={() => setLiveBrowserRun(null)}
      liveReasoning={liveReasoning}
      liveToolTrace={liveToolTrace}
      liveSubagentBatches={liveSubagentBatches}
      persistedSubagentBatches={persistedSubagentBatches}
      diagnosticError={diagnosticError}
      onSendMessage={handleSendMessage}
      onResolveApproval={handleResolveApproval}
      onInspectVision={handleInspectVision}
      onUploadImage={handleUploadImage}
      onFetchAttachmentPreview={handleFetchAttachmentPreview}
      workspaceAttachments={workspaceAttachments}
      workspaceRepos={workspaceRepos}
      onUploadWorkspaceFile={handleUploadWorkspaceFile}
      onDeleteWorkspaceAttachment={handleDeleteWorkspaceAttachment}
      onCloneWorkspaceRepo={handleCloneWorkspaceRepo}
      onUnshallowWorkspaceRepo={handleUnshallowWorkspaceRepo}
      onDetachWorkspaceRepo={handleDetachWorkspaceRepo}
      onDeleteWorkspaceRepo={handleDeleteWorkspaceRepo}
      availableSkills={availableSkills}
      connectors={connectors}
      slashCommands={slashCommands}
      pinnedSkills={activeSessionPinnedSkills}
      onUpdatePinnedSkills={handleUpdatePinnedSkills}
      connectorWarnings={connectorWarnings}
      onDismissConnectorWarnings={() => setConnectorWarnings([])}
      webLlmStatus={webLlmStatus}
      dismissedWebLlmAlerts={dismissedWebLlmAlerts}
      onDismissWebLlmAlerts={handleDismissWebLlmAlerts}
      onFocusWebLlm={handleFocusWebLlm}
      onResumeWebLlm={handleResumeWebLlm}
      onOpenBrowser={() => navigate("/settings/browser")}
    />
  );

  return (
    <Routes>
      <Route path="/" element={<Navigate to="/chat" replace />} />
      <Route
        element={
          <AppShell
            onNewChat={handleNewChat}
            onSelectSession={(sid) => {
              setActiveSessionId(sid);
              syncProfileForSession(sid);
              setToolEvents([]);
            }}
            onRenameSession={handleRenameSession}
            onDeleteSession={handleDeleteSession}
            onRefresh={() => void refreshGlobals()}
            activeRunSessionIds={activeRunSessionIds}
          />
        }
      >
        <Route path="/chat" element={chatPageElement} />
        <Route path="/chat/:sessionId" element={chatPageElement} />
        <Route
          path="/activity"
          element={
            <ActivityPage
              client={client}
              onOpenSession={(sid) => {
                setActiveSessionId(sid);
                syncProfileForSession(sid);
                setToolEvents([]);
                navigate(`/chat/${encodeURIComponent(sid)}`);
              }}
            />
          }
        />
        <Route path="/settings" element={<SettingsHubPage client={client} />} />
        <Route
          path="/settings/models"
          element={
            <ModelsSettingsPage
              client={client}
              models={models}
              health={health}
              userProfile={userProfile}
              webLlmStatus={webLlmStatus}
              onCloudChanged={() => void refreshModels()}
              onOpenBrowser={() => navigate("/settings/browser")}
              onRefreshHealth={() => void refreshGlobals()}
              onWebLlmChanged={applyWebLlmStatus}
              onProfileUpdated={(updated) => {
                setUserProfile(updated);
                const prefModel = models.find((item) => item.name === updated.preferred_model);
                setSelectedProfile(updated.preferred_model);
                setReasoningEffort(
                  reconcileThinkingLevel(prefModel, updated.default_reasoning_effort),
                );
              }}
              onOrchestratorSettingsChanged={handleOrchestratorSettingsChanged}
            />
          }
        />
        <Route
          path="/settings/workspace"
          element={
            <WorkspaceSettingsPage
              client={client}
              models={models}
              onCodingPolicyChanged={handleCodingPolicyChanged}
              onOpenModels={() => navigate("/settings/models")}
            />
          }
        />
        <Route
          path="/settings/connectors"
          element={
            <ConnectorsSettingsPage
              client={client}
              health={health}
              onMcpsChanged={() => {
                void refreshComposerCatalog();
                void refreshGlobals();
              }}
            />
          }
        />
        <Route
          path="/settings/browser"
          element={
            <BrowserSettingsPage
              client={client}
              webLlmStatus={webLlmStatus}
              onWebLlmChanged={applyWebLlmStatus}
              onOpenModels={() => navigate("/settings/models")}
            />
          }
        />
        <Route
          path="/settings/telegram"
          element={
            <TelegramSettingsPage
              client={client}
              models={models}
              webLlmStatus={webLlmStatus}
            />
          }
        />
        <Route
          path="/settings/general"
          element={
            <GeneralSettingsPage
              client={client}
              models={models}
              health={health}
              userProfile={userProfile}
              activeSessionId={activeSessionId}
              onProfileUpdated={(updated) => {
                setUserProfile(updated);
                const prefModel = models.find((item) => item.name === updated.preferred_model);
                setSelectedProfile(updated.preferred_model);
                setReasoningEffort(
                  reconcileThinkingLevel(prefModel, updated.default_reasoning_effort),
                );
              }}
              onLocalProfileUpdated={(updated) => setUserProfile(updated)}
              onWebLlmReset={() => void refreshWebLlmStatus()}
              onOpenConnectors={() => navigate("/settings/connectors")}
              onRefreshHealth={() => void refreshGlobals()}
            />
          }
        />
        <Route path="/settings/*" element={<Navigate to="/settings" replace />} />
      </Route>
      <Route path="*" element={<Navigate to="/chat" replace />} />
    </Routes>
  );
}
