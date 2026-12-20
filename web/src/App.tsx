import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { ActivityView } from "./components/ActivityView";
import { ApisView } from "./components/ApisView";
import { BrowserView } from "./components/BrowserView";
import { ConsoleView, getWebLlmAlertFingerprint } from "./components/ConsoleView";
import { McpsView } from "./components/McpsView";
import { OperationsView } from "./components/OperationsView";
import { ProfileView } from "./components/ProfileView";
import { SettingsView } from "./components/SettingsView";
import { Sidebar } from "./components/Sidebar";
import { SkillsView } from "./components/SkillsView";
import { StatusBar, type ActiveView } from "./components/StatusBar";
import { normalizeLiveSubagentBatches } from "./components/SubagentBatchPanel";
import { SystemView } from "./components/SystemView";
import { getNeedsHumanLoginProviders } from "./components/WebLlmSection";
import { WorkspaceView } from "./components/WorkspaceView";
import { DaemonApiClient, DaemonApiError, LocalModelBusyError } from "./lib/api";
import type {
  ActiveRunResponse,
  ApprovalDecision,
  ApprovalResponse,
  BrowserSubagentStepEvent,
  ChatResponse,
  CloneWorkspaceRepoRequest,
  CodingMode,
  CodingPolicyResponse,
  CodingStagedChange,
  CompactionRecord,
  ConnectorItem,
  ContextUsage,
  HealthResponse,
  LiveBrowserRunState,
  MessageResponse,
  ModelProfileSummary,
  SessionMode,
  SessionResponse,
  SessionWsEvent,
  SkillSummaryResponse,
  SlashCommandItem,
  SubagentBatchResponse,
  ThinkingLevel,
  ToolEventResponse,
  ToolTraceItem,
  UploadImageRequest,
  UserProfileResponse,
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

  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [daemonError, setDaemonError] = useState<string | null>(null);
  const [diagnosticError, setDiagnosticError] = useState<string | null>(null);
  const [models, setModels] = useState<ModelProfileSummary[]>([]);
  const [selectedProfile, setSelectedProfile] = useState<string>("primary");
  const [reasoningEffort, setReasoningEffort] = useState<ThinkingLevel>("medium");
  const [userProfile, setUserProfile] = useState<UserProfileResponse | null>(null);
  const profileInitializedRef = useRef(false);
  const [sessions, setSessions] = useState<SessionResponse[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [draftSessionMode, setDraftSessionMode] = useState<SessionMode>("solo");
  const [updatingMode, setUpdatingMode] = useState(false);
  const [draftCodingMode, setDraftCodingMode] = useState<CodingMode>("ask");
  const [updatingCodingMode, setUpdatingCodingMode] = useState(false);
  const codingModeInitializedRef = useRef(false);
  const lastDefaultCodingModeRef = useRef<CodingMode | null>(null);
  const [webLlmMainActive, setWebLlmMainActive] = useState(false);
  const [codingPolicy, setCodingPolicy] = useState<CodingPolicyResponse | null>(null);
  const [pendingChanges, setPendingChanges] = useState<CodingStagedChange[]>([]);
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
  const [activeRuns, setActiveRuns] = useState<ActiveRunResponse[]>([]);
  const [inFlightSessions, setInFlightSessions] = useState<Record<string, string>>({});
  const [stoppingRun, setStoppingRun] = useState(false);
  const [busyConflict, setBusyConflict] = useState<{
    activeSessionId: string;
    activeRunId: string;
    resourcePool: string;
  } | null>(null);
  const [pendingApprovals, setPendingApprovals] = useState<ApprovalResponse[]>([]);
  const [activeView, setActiveView] = useState<ActiveView>("console");
  const [creatingSession, setCreatingSession] = useState(false);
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
  const [webLlmStatus, setWebLlmStatus] = useState<WebLlmStatusResponse | null>(null);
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
  const optimisticMessagesBySessionRef = useRef<
    Record<string, Array<{ message: MessageResponse; baselineUserIds: Set<string> }>>
  >({});
  const localHttpSendCountRef = useRef<Record<string, number>>({});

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

  const rollbackOptimisticUserMessages = useCallback(
    (sessionId: string, messageId?: string) => {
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
    },
    [],
  );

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
    [],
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
    try {
      const m = await client.getModels();
      setModels(m);
    } catch {
      /* ignore transient model refresh error */
    }
  }, [client]);

  const refreshPendingChanges = useCallback(async () => {
    try {
      const res = await client.getCodingChanges();
      setPendingChanges(Array.isArray(res.changes) ? res.changes : []);
    } catch {
      /* ignore when /coding/changes is unavailable in minimal mocks */
    }
  }, [client]);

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
    [client],
  );

  const refreshGlobals = useCallback(
    async (options?: { autoDismissWebLlm?: boolean }) => {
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
        setHealth(h);
        setDaemonError(null);
        setModels(m);
        setSessions(s);
        setPendingApprovals(approvals);
        if (webLlm) {
          applyWebLlmStatus(webLlm, { autoDismiss: Boolean(options?.autoDismissWebLlm) });
        }
        if (cPol) {
          setCodingPolicy(cPol);
          lastDefaultCodingModeRef.current = cPol.default_coding_mode;
          if (!codingModeInitializedRef.current && activeSessionIdRef.current === null) {
            codingModeInitializedRef.current = true;
            setDraftCodingMode(cPol.default_coding_mode);
          }
        }
        if (orchCfg) {
          if (activeSessionIdRef.current === null) {
            setDraftSessionMode(
              orchCfg.default_execution_mode === "orchestrator" ? "orchestrator" : "solo",
            );
          }
        }
        if (cChanges && Array.isArray(cChanges.changes)) {
          setPendingChanges(cChanges.changes);
        }
      if (Array.isArray(runs)) {
        setActiveRuns(runs);
        if (!initialActiveRunAttachedRef.current) {
          initialActiveRunAttachedRef.current = true;
          const running = runs.find((r) => r.status === "running");
          if (running && activeSessionIdRef.current === null) {
            const matchedSess = s.find((item) => item.id === running.session_id);
            if (matchedSess?.mode) {
              setDraftSessionMode(matchedSess.mode);
            }
            setActiveSessionId(running.session_id);
            setActiveView("console");
            markSessionInFlight(running.session_id, running.resource_pool || "local_gpu");
            setLiveContent(running.partial_content ?? "");
            setLiveReasoning(running.partial_reasoning || null);
            setLiveToolTrace(running.tool_trace ?? []);
          }
        }
      } else {
        initialActiveRunAttachedRef.current = true;
      }
      if (prof) {
        setUserProfile(prof);
        if (!profileInitializedRef.current) {
          profileInitializedRef.current = true;
          const prefModel = m.find((item) => item.name === prof.preferred_model);
          setSelectedProfile(prof.preferred_model);
          setReasoningEffort(reconcileThinkingLevel(prefModel, prof.default_reasoning_effort));
        }
      }
      if (!h.llm_reachable) {
        setDiagnosticError(
          `Local LLM router at ${h.llm_base_url} is unreachable. Verify assistant-agent-llm.service.`,
        );
      }
    } catch (err) {
      const detail = err instanceof Error ? err.message : String(err);
      setDaemonError(detail);
      setDiagnosticError(`Daemon unreachable at ${client.baseUrl}: ${detail}`);
    }
  }, [applyWebLlmStatus, client, markSessionInFlight]);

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
    if (activeView === "console") {
      void refreshComposerCatalog();
    }
  }, [activeView, refreshComposerCatalog]);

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
    void loadSessionContext(activeSessionId, selectedProfile, reasoningEffort);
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
          setPendingApprovals((prev) => {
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
            if (prev.some((a) => a.id === event.approval_id)) {
              return prev.map((a) => (a.id === event.approval_id ? nextApproval : a));
            }
            return [...prev, nextApproval];
          });
          clearSessionInFlight(event.session_id);
          setLiveContent("");
          setActiveRuns((prev) => prev.filter((r) => r.session_id !== event.session_id));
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
          void loadSessionContext(activeSessionId, selectedProfile, reasoningEffort);
          void refreshGlobals({ autoDismissWebLlm: consultSucceeded });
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
          void loadSessionContext(activeSessionId, selectedProfile, reasoningEffort);
          void refreshGlobals();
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
          void refreshGlobals();
        } else if (event.type === "approval_resolved") {
          setPendingApprovals((prev) => prev.filter((a) => a.id !== event.approval_id));
          void loadSessionMessages(activeSessionId);
          void loadSessionSubagents(activeSessionId);
          void refreshGlobals();
        } else if (event.type === "coding_pending_changes_updated") {
          void refreshPendingChanges();
        } else if (event.type === "session_created" || event.type === "session_updated") {
          const incoming = event.session;
          if (incoming && typeof incoming.id === "string") {
            setSessions((prev) => {
              const filtered = prev.filter((s) => s.id !== incoming.id);
              return [incoming, ...filtered];
            });
            if (activeSessionIdRef.current === incoming.id && incoming.model_profile) {
              setSelectedProfile(incoming.model_profile);
            }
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
    loadSessionContext,
    loadSessionMessages,
    loadSessionSubagents,
    loadSessionWorkspace,
    markSessionInFlight,
    reattachSessionRun,
    reasoningEffort,
    refreshGlobals,
    refreshPendingChanges,
    refreshWebLlmStatus,
    rollbackOptimisticUserMessages,
    selectedProfile,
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

  const handleCodingPolicyChanged = useCallback((next: CodingPolicyResponse) => {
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
    }
  }, []);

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
      const updated = await client.updateSession(activeSessionId, { coding_mode: nextMode });
      setSessions((prev) => prev.map((s) => (s.id === activeSessionId ? updated : s)));
      setDraftCodingMode(updated.coding_mode ?? nextMode);
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
    } finally {
      setUpdatingCodingMode(false);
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

  const handleOpenInZed = async (opts: { path?: string; diff_change_ids?: string[] }) => {
    return client.openInZed({
      ...opts,
      window_mode: codingPolicy?.zed_window_mode ?? "sidebar",
    });
  };

  const handleCreateSession = async () => {
    setCreatingSession(true);
    setDiagnosticError(null);
    try {
      const created = await client.createSession({
        title: `Session ${sessions.length + 1}`,
        model_profile: selectedProfile,
        mode: activeSessionMode,
        coding_mode: activeCodingMode,
      });
      setSessions((prev) => [created, ...prev]);
      setActiveSessionId(created.id);
      setDraftSessionMode(created.mode ?? activeSessionMode);
      setActiveView("console");
      setMessages([]);
      setToolEvents([]);
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
    } finally {
      setCreatingSession(false);
    }
  };

  const handleRenameSession = async (sessionId: string, title: string) => {
    setDiagnosticError(null);
    try {
      const updated = await client.renameSession(sessionId, title);
      setSessions((prev) => prev.map((s) => (s.id === sessionId ? updated : s)));
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
      throw err;
    }
  };

  const handleDeleteSession = async (sessionId: string) => {
    setDiagnosticError(null);
    try {
      await client.deleteSession(sessionId);
      const remaining = sessions.filter((s) => s.id !== sessionId);
      setSessions(remaining);
      setPendingApprovals((prev) => prev.filter((a) => a.session_id !== sessionId));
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
    const created = await client.createSession({
      title: defaultTitle,
      model_profile: selectedProfile,
      mode: activeSessionMode,
    });
    setSessions((prev) => [created, ...prev]);
    setActiveSessionId(created.id);
    setDraftSessionMode(created.mode ?? activeSessionMode);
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
      setReasoningEffort((prev) => reconcileThinkingLevel(nextModel, prev));
    },
    [models],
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

  const syncProfileForSession = useCallback(
    (sessionId: string) => {
      const sess = sessions.find((s) => s.id === sessionId);
      if (sess?.mode) {
        setDraftSessionMode(sess.mode);
      } else {
        setDraftSessionMode("solo");
      }
      if (sess?.coding_mode) {
        setDraftCodingMode(sess.coding_mode);
      } else {
        setDraftCodingMode(codingPolicy?.default_coding_mode ?? "ask");
      }
      if (!sess?.model_profile) {
        return;
      }
      const targetModel = models.find((m) => m.name === sess.model_profile);
      if (targetModel || sess.model_profile.startsWith("cloud:")) {
        setSelectedProfile(sess.model_profile);
        setReasoningEffort((prev) => reconcileThinkingLevel(targetModel, prev));
      }
    },
    [models, sessions],
  );

  const isCurrentSessionRunning = Boolean(
    activeSessionId &&
      (activeSessionId in inFlightSessions ||
        activeRuns.some((r) => r.status === "running" && r.session_id === activeSessionId)),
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
      const updated = await client.updateSession(activeSessionId, { mode: nextMode });
      setSessions((prev) => prev.map((s) => (s.id === activeSessionId ? updated : s)));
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
    [clearSessionInFlight, rollbackOptimisticUserMessages, syncActiveRuns],
  );

  const handleSendMessage = async (
    content: string,
    attachments: string[] = [],
    options?: { activeSkills?: string[]; connectors?: string[] },
  ) => {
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
        const created = await client.createSession({
          title: content.slice(0, 48),
          model_profile: selectedProfile,
          mode: activeSessionMode,
          coding_mode: activeCodingMode,
        });
        sid = created.id;
        createdNewSession = true;
        setSessions((prev) => [created, ...prev]);
        setDraftSessionMode(created.mode ?? activeSessionMode);
      }

      const optMsg = enqueueOptimisticUserMessage(sid, content, attachments);
      optimisticId = optMsg.id;
      if (createdNewSession) {
        setMessages([optMsg]);
        setActiveSessionId(sid);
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
          .catch(() => {});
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
          .catch(() => {});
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
      setSessions((prev) => [branched, ...prev.filter((s) => s.id !== branched.id)]);
      setActiveSessionId(branched.id);
      setActiveView("console");
      setToolEvents([]);
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleJumpToSession = (sessionId: string) => {
    setActiveSessionId(sessionId);
    syncProfileForSession(sessionId);
    setActiveView("console");
    setToolEvents([]);
  };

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

  return (
    <div className="app-shell">
      <StatusBar
        health={health}
        daemonError={daemonError}
        pendingCount={pendingApprovals.length}
        activeView={activeView}
        onChangeView={setActiveView}
        onRefresh={() => void refreshGlobals()}
      />

      <div className="workspace-grid">
        <Sidebar
          sessions={sessions}
          activeSessionId={activeSessionId}
          activeView={activeView}
          onChangeView={setActiveView}
          userDisplayName={userProfile?.display_name}
          onSelectSession={(sid) => {
            setActiveSessionId(sid);
            syncProfileForSession(sid);
            setActiveView("console");
            setToolEvents([]);
          }}
          onCreateSession={() => void handleCreateSession()}
          onRenameSession={handleRenameSession}
          onDeleteSession={handleDeleteSession}
          creatingSession={creatingSession}
          activeRunSessionIds={activeRunSessionIds}
        />

        {activeView === "console" && (
          <ConsoleView
            activeSessionId={activeSessionId}
            sessionMode={activeSessionMode}
            updatingMode={updatingMode}
            onChangeSessionMode={handleChangeSessionMode}
            codingMode={activeCodingMode}
            updatingCodingMode={updatingCodingMode}
            onChangeCodingMode={handleChangeCodingMode}
            activeWorkspace={codingPolicy?.active_workspace ?? null}
            onOpenWorkspace={() => setActiveView("workspace")}
            webLlmMainActive={webLlmMainActive}
            onSelectWebLlmMain={setWebLlmMainActive}
            pendingChanges={pendingChanges}
            onAcceptChange={handleAcceptChange}
            onRevertChange={handleRevertChange}
            onAcceptAllChanges={handleAcceptAllChanges}
            onRevertAllChanges={handleRevertAllChanges}
            onOpenInZed={handleOpenInZed}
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
            onOpenBrowser={() => setActiveView("browser")}
          />
        )}
        {activeView === "activity" && (
          <ActivityView
            client={client}
            onOpenSession={(sid) => {
              setActiveSessionId(sid);
              setActiveView("console");
              setToolEvents([]);
            }}
          />
        )}
        {activeView === "profile" && (
          <ProfileView
            client={client}
            userProfile={userProfile}
            activeSessionId={activeSessionId}
            onProfileUpdated={(updated) => setUserProfile(updated)}
            onOpenSettings={() => setActiveView("settings")}
            onWebLlmReset={() => void refreshWebLlmStatus()}
          />
        )}
        {activeView === "skills" && <SkillsView client={client} />}
        {activeView === "mcps" && (
          <McpsView
            client={client}
            health={health}
            onMcpsChanged={() => {
              void refreshComposerCatalog();
              void refreshGlobals();
            }}
          />
        )}
        {activeView === "apis" && (
          <ApisView
            client={client}
            onCloudChanged={() => void refreshModels()}
            onOpenBrowser={() => setActiveView("browser")}
          />
        )}
        {activeView === "browser" && (
          <BrowserView
            client={client}
            webLlmStatus={webLlmStatus}
            onWebLlmChanged={applyWebLlmStatus}
          />
        )}
        {activeView === "workspace" && (
          <WorkspaceView
            client={client}
            models={models}
            onCodingPolicyChanged={handleCodingPolicyChanged}
            onOrchestratorSettingsChanged={handleOrchestratorSettingsChanged}
          />
        )}
        {activeView === "system" && (
          <SystemView
            client={client}
            models={models}
            health={health}
            onOpenMcps={() => setActiveView("mcps")}
            onRefreshHealth={() => void refreshGlobals()}
          />
        )}
        {activeView === "operations" && <OperationsView client={client} />}
        {activeView === "settings" && (
          <SettingsView
            client={client}
            models={models}
            userProfile={userProfile}
            onProfileUpdated={(updated) => {
              setUserProfile(updated);
              const prefModel = models.find((item) => item.name === updated.preferred_model);
              setSelectedProfile(updated.preferred_model);
              setReasoningEffort(
                reconcileThinkingLevel(prefModel, updated.default_reasoning_effort),
              );
            }}
          />
        )}
      </div>
    </div>
  );
}
