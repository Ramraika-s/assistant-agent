import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";

import {
  appendReasoningDelta,
  findConcurrentWorkspaceRun,
  getWebLlmAlertFingerprint,
  normalizeLiveSubagentBatches,
  normalizeSessionReasoningEffort,
  type CheckpointRestoreResult,
} from "@assistant-agent/ui";
import { getNeedsHumanLoginProviders } from "../components/WebLlmSection";
import { DaemonApiError, LocalModelBusyError, type DaemonApiClient } from "../lib/api";
import { useAppStore } from "../store/useAppStore";
import type {
  ActiveRunResponse,
  AgentsMdSummary,
  ChatResponse,
  CheckpointRecord,
  CodingMode,
  CodingPolicyResponse,
  CodingStagedChange,
  CompactionRecord,
  ConnectorItem,
  ContextUsage,
  LiveBrowserRunState,
  MessageResponse,
  PermissionMode,
  SessionMode,
  SessionWsEvent,
  SkillSummaryResponse,
  SkillWarning,
  SlashCommandItem,
  SubagentBatchResponse,
  ThinkingLevel,
  ToolEventResponse,
  ToolTraceItem,
  TurnDiffSummary,
  UnreviewedFileChange,
  WebLlmSiteId,
  WebLlmStatusResponse,
  WorkspaceAttachmentResponse,
  WorkspaceRepoResponse,
} from "../types";
import {
  browserRunStateFromStep,
  extractCheckpointFromToolTrace,
  extractLatestBrowserStepFromEvents,
  formatCompactionNotice,
  getModelThinkingOptions,
  hasSuccessfulCloudConsult,
  hasSuccessfulCloudConsultEvents,
  isCloudConsultToolName,
  isSuccessfulConsultOutput,
  reconcileThinkingLevel,
  resolvePoolForProfile,
} from "./chatHelpers";
import { useSessionSocket } from "./useSessionSocket";
import { useWorkspaceActions } from "./useWorkspaceActions";

interface OptimisticEntry {
  message: MessageResponse;
  baselineUserIds: Set<string>;
}

/**
 * Owns active chat session lifecycle, exact per-chat model restore,
 * streaming WebSocket dispatch (via `useSessionSocket`), context/compaction,
 * Turn Checkpoints, message actions, and workspace actions (via `useWorkspaceActions`).
 */
export function useChatSession(client: DaemonApiClient) {
  const navigate = useNavigate();
  const navigateRef = useRef(navigate);
  navigateRef.current = navigate;
  const location = useLocation();
  const locationPathRef = useRef(location.pathname);
  locationPathRef.current = location.pathname;

  // Bind/reset the centralized Zustand store whenever a new client instance is provided.
  const storeInitClientRef = useRef<DaemonApiClient | null>(null);
  if (storeInitClientRef.current !== client) {
    storeInitClientRef.current = client;
    useAppStore.getState().resetForClient(client);
  }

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
  const handleGlobalWsEventRef = useRef(handleGlobalWsEvent);
  handleGlobalWsEventRef.current = handleGlobalWsEvent;

  const [diagnosticError, setDiagnosticError] = useState<string | null>(null);
  const [selectedProfile, setSelectedProfile] = useState<string>("primary");
  const [reasoningEffort, setReasoningEffort] = useState<ThinkingLevel>("high");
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
  const [unreviewedFiles, setUnreviewedFiles] = useState<UnreviewedFileChange[]>([]);
  const [sessionStagedChanges, setSessionStagedChanges] = useState<CodingStagedChange[]>([]);
  const [turnDiffSummaries, setTurnDiffSummaries] = useState<TurnDiffSummary[]>([]);
  const [changesBusy, setChangesBusy] = useState(false);
  const [liveRunStartedAtMs, setLiveRunStartedAtMs] = useState<number | null>(null);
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
  const [liveActivity, setLiveActivity] = useState<{
    phase: string;
    detail: string;
    elapsedMs: number;
  } | null>(null);
  const [pauseHint, setPauseHint] = useState<string | null>(null);
  const [composerFocusNonce, setComposerFocusNonce] = useState(0);
  const [busyConflict, setBusyConflict] = useState<{
    activeSessionId: string;
    activeSessionTitle?: string | null;
    activeRunId: string;
    resourcePool: string;
  } | null>(null);
  const [dismissedLocalBusyKey, setDismissedLocalBusyKey] = useState<string | null>(null);
  const [dismissedWsRunId, setDismissedWsRunId] = useState<string | null>(null);
  const [restoredDraft, setRestoredDraft] = useState<{ nonce: number; text: string } | null>(null);
  const lastSubmittedDraftRef = useRef<string>("");
  const [compacting, setCompacting] = useState(false);
  const [contextUsage, setContextUsage] = useState<ContextUsage | null>(null);
  const [compactions, setCompactions] = useState<CompactionRecord[]>([]);
  const [compactionNotice, setCompactionNotice] = useState<string | null>(null);
  const [workspaceAttachments, setWorkspaceAttachments] = useState<WorkspaceAttachmentResponse[]>(
    [],
  );
  const [workspaceRepos, setWorkspaceRepos] = useState<WorkspaceRepoResponse[]>([]);
  const [availableSkills, setAvailableSkills] = useState<SkillSummaryResponse[]>([]);
  const [agentsMd, setAgentsMd] = useState<AgentsMdSummary | null>(null);
  const [workspaceSkillWarnings, setWorkspaceSkillWarnings] = useState<SkillWarning[]>([]);
  const [connectors, setConnectors] = useState<ConnectorItem[]>([]);
  const [slashCommands, setSlashCommands] = useState<SlashCommandItem[]>([]);
  const [connectorWarnings, setConnectorWarnings] = useState<string[]>([]);
  const [dismissedWebLlmAlerts, setDismissedWebLlmAlerts] = useState<Set<string>>(() => new Set());

  const initialActiveRunAttachedRef = useRef(false);
  const wsEventSeqRef = useRef(0);
  const skillsReqSeqRef = useRef(0);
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
  const optimisticMessagesBySessionRef = useRef<Record<string, OptimisticEntry[]>>({});
  const localHttpSendCountRef = useRef<Record<string, number>>({});
  const profileSyncedSessionRef = useRef<string | null>(null);
  const lastReasoningStepRef = useRef<number | null>(null);
  const reasoningStepClosedRef = useRef<boolean>(false);

  const isOnChatRoute = location.pathname === "/" || location.pathname.startsWith("/chat");

  const reconcileMessagesWithOptimistic = useCallback(
    (sessionId: string, serverMsgs: MessageResponse[]): MessageResponse[] => {
      const pending = optimisticMessagesBySessionRef.current[sessionId];
      if (!pending || pending.length === 0) {
        return serverMsgs;
      }
      const matchedServerIds = new Set<string>();
      const remainingPending: OptimisticEntry[] = [];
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
    const kept: OptimisticEntry[] = [];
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
  const markSessionInFlightRef = useRef(markSessionInFlight);
  markSessionInFlightRef.current = markSessionInFlight;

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
  const clearSessionInFlightRef = useRef(clearSessionInFlight);
  clearSessionInFlightRef.current = clearSessionInFlight;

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
  const refreshPendingChangesRef = useRef(refreshPendingChanges);
  refreshPendingChangesRef.current = refreshPendingChanges;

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
          if (result.codingPolicy.default_permission_mode) {
            setDraftPermissionMode(result.codingPolicy.default_permission_mode);
          }
          if (typeof result.codingPolicy.default_auto_apply_edits === "boolean") {
            setDraftAutoApplyEdits(result.codingPolicy.default_auto_apply_edits);
          }
        }
      }
      if (result.orchestratorConfig && activeSessionIdRef.current === null) {
        setDraftSessionMode(
          result.orchestratorConfig.default_execution_mode === "orchestrator"
            ? "orchestrator"
            : "solo",
        );
      }
      // BUG-15: Do not hijack a fresh /chat (or /) navigation into an unrelated
      // running session on mount. Users reattach automatically when opening
      // /chat/:sessionId directly, clicking a running sidebar session, or using
      // the busy-model banner.
      initialActiveRunAttachedRef.current = true;
      if (result.profile && !profileInitializedRef.current) {
        profileInitializedRef.current = true;
        if (activeSessionIdRef.current === null) {
          setSelectedProfile(result.profile.preferred_model);
          setReasoningEffort(
            normalizeSessionReasoningEffort(result.profile.default_reasoning_effort ?? "high"),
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
        if (err instanceof DaemonApiError && err.status === 404) {
          useAppStore.getState().setSessions((prev) => prev.filter((s) => s.id !== sessionId));
          if (activeSessionIdRef.current === sessionId) {
            setActiveSessionId(null);
            setMessages([]);
            setLiveContent("");
            setLiveReasoning(null);
            setLiveToolTrace([]);
            setLiveSubagentBatches([]);
            navigateRef.current("/chat");
          }
          return;
        }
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

  const loadSessionChanges = useCallback(
    async (sessionId: string) => {
      try {
        const res = await client.getSessionChanges(sessionId);
        if (activeSessionIdRef.current === sessionId) {
          setUnreviewedFiles(Array.isArray(res?.unreviewed_files) ? res.unreviewed_files : []);
          setSessionStagedChanges(Array.isArray(res?.staged_changes) ? res.staged_changes : []);
          setTurnDiffSummaries(Array.isArray(res?.turn_summaries) ? res.turn_summaries : []);
        }
      } catch {
        /* ignore when /sessions/{id}/changes is unavailable in minimal mocks */
      }
    },
    [client],
  );
  const loadSessionChangesRef = useRef(loadSessionChanges);
  loadSessionChangesRef.current = loadSessionChanges;

  const refreshComposerCatalog = useCallback(async () => {
    const currentSid = activeSessionIdRef.current;
    const currentSess = currentSid
      ? (useAppStore.getState().sessions.find((s) => s.id === currentSid) ?? null)
      : null;
    const wsPath = currentSess?.workspace_path ?? null;
    const wsTrusted = currentSess?.workspace_trusted ?? true;
    const seq = (skillsReqSeqRef.current += 1);
    const [connRes, skillsRes] = await Promise.all([
      client.getConnectors().catch(() => null),
      client
        .listSkills(
          wsPath ? { workspacePath: wsPath, workspaceTrusted: wsTrusted } : undefined,
        )
        .catch(() => null),
    ]);
    if (connRes) {
      setConnectors(connRes.connectors);
      setSlashCommands(connRes.commands);
    }
    if (skillsRes && seq === skillsReqSeqRef.current) {
      setAvailableSkills(skillsRes.skills);
      setAgentsMd(wsPath ? (skillsRes.agents_md ?? null) : null);
      setWorkspaceSkillWarnings(wsPath ? (skillsRes.warnings ?? []) : []);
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
          if (run.started_at) {
            const parsedMs = Date.parse(run.started_at);
            if (Number.isFinite(parsedMs)) {
              setLiveRunStartedAtMs(parsedMs);
            }
          }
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

  const syncProfileForSession = useCallback((sessionId: string) => {
    const currentSessions = useAppStore.getState().sessions;
    const currentPolicy = useAppStore.getState().codingPolicy;
    const sess = currentSessions.find((s) => s.id === sessionId);
    setDraftSessionMode(sess?.mode ?? "solo");
    setDraftCodingMode(sess?.coding_mode ?? currentPolicy?.default_coding_mode ?? "ask");
    setDraftPermissionMode(
      sess?.permission_mode ?? currentPolicy?.default_permission_mode ?? "request_review",
    );
    setDraftAutoApplyEdits(
      Boolean(sess?.auto_apply_edits ?? currentPolicy?.default_auto_apply_edits ?? false),
    );
    setReasoningEffort(normalizeSessionReasoningEffort(sess?.reasoning_effort));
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
    setSelectedProfile(targetProfileId);
  }, []);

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

  // Hydrate messages/subagents/context/workspace/checkpoints on session switch.
  useEffect(() => {
    if (!activeSessionId) {
      setMessages([]);
      setPersistedSubagentBatches([]);
      setContextUsage(null);
      setCompactions([]);
      setCompactionNotice(null);
      setWorkspaceAttachments([]);
      setWorkspaceRepos([]);
      setCheckpoints([]);
      setUnreviewedFiles([]);
      setSessionStagedChanges([]);
      setTurnDiffSummaries([]);
      setLiveRunStartedAtMs(null);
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
    void loadSessionCheckpoints(activeSessionId);
    void loadSessionChanges(activeSessionId);
    void reattachSessionRun(activeSessionId);
    void syncActiveRuns();
  }, [
    activeSessionId,
    loadSessionChanges,
    loadSessionCheckpoints,
    loadSessionContext,
    loadSessionMessages,
    loadSessionSubagents,
    loadSessionWorkspace,
    reattachSessionRun,
    syncActiveRuns,
  ]);

  const handleWsOpen = useCallback(
    (sessionId: string) => {
      void syncActiveRuns();
      void reattachSessionRun(sessionId);
    },
    [reattachSessionRun, syncActiveRuns],
  );

  const handleWsEvent = useCallback(
    (sessionId: string, event: SessionWsEvent) => {
      wsEventSeqRef.current += 1;

      if (
        event.type === "session_created" ||
        event.type === "session_updated" ||
        event.type === "session_deleted" ||
        event.type === "run_started" ||
        event.type === "run_finished" ||
        event.type === "approval_required" ||
        event.type === "approval_resolved"
      ) {
        handleGlobalWsEvent(event);
      }

      if (event.type === "run_finished") {
        clearSessionInFlight(event.session_id);
        setBusyConflict((prev) => (prev?.activeSessionId === event.session_id ? null : prev));
        setDismissedWsRunId((prev) => (prev === event.run_id ? null : prev));
        return;
      }

      if (event.type === "run_started") {
        markSessionInFlight(
          event.session_id,
          event.resource_pool ?? (event.lane === "cloud" ? "cloud_api" : "local_gpu"),
        );
        return;
      }

      if (event.type === "session_updated" && event.session?.id === activeSessionIdRef.current) {
        if (event.session.reasoning_effort) {
          setReasoningEffort(normalizeSessionReasoningEffort(event.session.reasoning_effort));
        }
      }

      if (event.type === "session_deleted") {
        if (activeSessionIdRef.current === event.session_id) {
          setActiveSessionId(null);
          setMessages([]);
          setLiveContent("");
          setLiveReasoning(null);
          setLiveToolTrace([]);
          setLiveSubagentBatches([]);
          navigateRef.current("/chat");
        }
        return;
      }

      if (event.type === "run_snapshot") {
        if (event.status === "running") {
          markSessionInFlight(event.session_id, event.resource_pool || "local_gpu");
          if (event.started_at) {
            const parsedMs = Date.parse(event.started_at);
            if (Number.isFinite(parsedMs)) {
              setLiveRunStartedAtMs(parsedMs);
            }
          }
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
          void loadSessionMessages(sessionId);
          void loadSessionSubagents(sessionId);
          void syncActiveRuns();
        }
      } else if (event.type === "turn_started") {
        markSessionInFlight(
          event.session_id,
          event.model_profile.startsWith("cloud:") ? "cloud_api" : "local_gpu",
        );
        lastReasoningStepRef.current = null;
        reasoningStepClosedRef.current = false;
        setPauseHint(null);
        setLiveRunStartedAtMs(Date.now());
        setLiveActivity({ phase: "thinking", detail: "", elapsedMs: 0 });
        setLiveContent("");
        setLiveReasoning(null);
        setLiveToolTrace([]);
        setLiveSubagentBatches([]);
        setLiveBrowserRun(null);
        void syncActiveRuns();
      } else if (event.type === "run_heartbeat") {
        markSessionInFlight(event.session_id, inFlightSessionsRef.current[event.session_id] || "local_gpu");
        const hbElapsedMs = typeof event.elapsed_ms === "number" ? event.elapsed_ms : 0;
        setLiveRunStartedAtMs((prev) => prev ?? Date.now() - hbElapsedMs);
        setLiveActivity({
          phase: event.phase || "thinking",
          detail: event.detail || "",
          elapsedMs: hbElapsedMs,
        });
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
            return { ...batch, runs: nextRuns };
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
        void loadSessionSubagents(sessionId);
      } else if (event.type === "content_chunk") {
        setLiveContent((prev) => `${prev}${event.text}`);
      } else if (event.type === "reasoning_chunk") {
        const nextStep = typeof event.step === "number" ? event.step : null;
        const prevStep = lastReasoningStepRef.current;
        const afterDone = reasoningStepClosedRef.current;
        lastReasoningStepRef.current = nextStep ?? prevStep;
        reasoningStepClosedRef.current = false;
        setLiveReasoning((prev) =>
          appendReasoningDelta(prev, event.text, {
            step: nextStep,
            lastStep: prevStep,
            afterDone,
          }),
        );
      } else if (event.type === "reasoning_done") {
        reasoningStepClosedRef.current = true;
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
        void loadSessionMessages(sessionId);
        void loadSessionSubagents(sessionId);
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
        lastReasoningStepRef.current = null;
        reasoningStepClosedRef.current = false;
        setLiveActivity(null);
        setLiveRunStartedAtMs(null);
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
        void loadSessionMessages(sessionId);
        void loadSessionSubagents(sessionId);
        void loadSessionChanges(sessionId);
        void loadSessionContext(
          sessionId,
          selectedProfileRef.current,
          reasoningEffortRef.current,
        );
        void refreshGlobalsRef.current({ autoDismissWebLlm: consultSucceeded });
      } else if (event.type === "run_paused" || event.type === "run_stopped") {
        clearSessionInFlight(event.session_id);
        lastReasoningStepRef.current = null;
        reasoningStepClosedRef.current = false;
        setLiveActivity(null);
        setLiveRunStartedAtMs(null);
        setLiveContent("");
        setLiveReasoning(null);
        setLiveToolTrace([]);
        setLiveSubagentBatches([]);
        const currentSess = useAppStore
          .getState()
          .sessions.find((s) => s.id === event.session_id);
        const stopReason = typeof event.reason === "string" ? event.reason : "user_stop";
        setPauseHint(
          stopReason === "doom_loop" || currentSess?.mode === "orchestrator"
            ? "Paused — send a message to guide the main agent"
            : "Stopped — send a message to continue",
        );
        setComposerFocusNonce((n) => n + 1);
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
        void loadSessionMessages(sessionId);
        void loadSessionSubagents(sessionId);
        void loadSessionContext(
          sessionId,
          selectedProfileRef.current,
          reasoningEffortRef.current,
        );
        void refreshGlobalsRef.current();
      } else if (event.type === "context_compacted") {
        if (!event.mid_turn && event.trigger !== "auto") {
          clearSessionInFlight(event.session_id);
        }
        setContextUsage(event.context_usage);
        if (event.compaction) {
          const added = event.compaction;
          setCompactions((prev) => (prev.some((c) => c.id === added.id) ? prev : [...prev, added]));
        }
        setCompactionNotice(formatCompactionNotice(event));
        void refreshGlobalsRef.current();
      } else if (event.type === "approval_resolved") {
        void loadSessionMessages(sessionId);
        void loadSessionSubagents(sessionId);
        void refreshGlobalsRef.current();
      } else if (event.type === "coding_pending_changes_updated") {
        void refreshPendingChanges();
        if (activeSessionIdRef.current) {
          void loadSessionChanges(activeSessionIdRef.current);
        }
      } else if (event.type === "session_changes_updated") {
        if (event.session_id === activeSessionIdRef.current) {
          void loadSessionChanges(event.session_id);
        }
      } else if (event.type === "checkpoint_created" || event.type === "checkpoint_restored") {
        if (activeSessionIdRef.current) {
          void loadSessionCheckpoints(activeSessionIdRef.current);
        }
      } else if (event.type === "session_created" || event.type === "session_updated") {
        const incoming = event.session;
        const nextModelId = incoming?.last_model_id || incoming?.model_profile;
        if (incoming && activeSessionIdRef.current === incoming.id && nextModelId) {
          setSelectedProfile(nextModelId);
        }
      } else if (event.type === "orchestrator_settings_updated") {
        if (activeSessionIdRef.current === null) {
          setDraftSessionMode(
            event.default_execution_mode === "orchestrator" ? "orchestrator" : "solo",
          );
        }
      } else if (event.type === "error") {
        clearSessionInFlight(sessionId);
        rollbackOptimisticUserMessages(sessionId);
        lastReasoningStepRef.current = null;
        reasoningStepClosedRef.current = false;
        setLiveContent("");
        setLiveReasoning(null);
        setLiveToolTrace([]);
        setLiveSubagentBatches([]);
        if (
          (event.code === "local_lane_busy" || event.code === "local_model_busy") &&
          event.active_session_id
        ) {
          setDismissedLocalBusyKey(null);
          setBusyConflict({
            activeSessionId: event.active_session_id,
            activeSessionTitle: event.active_session_title ?? null,
            activeRunId: event.active_run_id ?? "",
            resourcePool: event.resource_pool ?? "local_gpu",
          });
          if (lastSubmittedDraftRef.current) {
            setRestoredDraft({
              nonce: Date.now() + Math.random(),
              text: lastSubmittedDraftRef.current,
            });
          }
          void syncActiveRuns(false);
        } else {
          setDiagnosticError(event.detail);
        }
      }
    },
    [
      clearSessionInFlight,
      dismissWebLlmAlertsForStatus,
      handleGlobalWsEvent,
      loadSessionCheckpoints,
      loadSessionContext,
      loadSessionMessages,
      loadSessionSubagents,
      loadSessionChanges,
      markSessionInFlight,
      refreshPendingChanges,
      refreshWebLlmStatus,
      rollbackOptimisticUserMessages,
      setActiveRuns,
      syncActiveRuns,
    ],
  );

  const { wsReady, wsState, sendJson } = useSessionSocket({
    client,
    sessionId: activeSessionId,
    onOpen: handleWsOpen,
    onEvent: handleWsEvent,
  });

  // Subscribe to daemon-wide global lifecycle events (/ws/events) for cross-client session sync.
  useEffect(() => {
    if (typeof client.connectGlobalEventsWebSocket !== "function") {
      return;
    }
    let cleanedUp = false;
    let reconnectAttempt = 0;
    let reconnectTimer: number | null = null;
    let hadOpened = false;
    let socket: WebSocket | null = null;

    const clearTimer = () => {
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
    };

    const connect = () => {
      if (cleanedUp) {
        return;
      }
      socket = client.connectGlobalEventsWebSocket({
        onOpen: () => {
          if (cleanedUp) {
            return;
          }
          hadOpened = true;
          reconnectAttempt = 0;
        },
        onClose: () => {
          if (cleanedUp) {
            return;
          }
          if (hadOpened && reconnectAttempt < 5) {
            const delay = Math.min(16000, 1000 * 2 ** reconnectAttempt);
            reconnectAttempt += 1;
            clearTimer();
            reconnectTimer = window.setTimeout(connect, delay);
          }
        },
        onEvent: (event) => {
          if (cleanedUp) {
            return;
          }
          if (
            event.type === "session_created" ||
            event.type === "session_updated" ||
            event.type === "session_deleted" ||
            event.type === "run_started" ||
            event.type === "run_finished" ||
            event.type === "approval_required" ||
            event.type === "approval_resolved"
          ) {
            handleGlobalWsEventRef.current(event);
          }
          if (event.type === "run_finished") {
            clearSessionInFlightRef.current(event.session_id);
            setBusyConflict((prev) => (prev?.activeSessionId === event.session_id ? null : prev));
            setDismissedWsRunId((prev) => (prev === event.run_id ? null : prev));
          } else if (event.type === "run_started") {
            markSessionInFlightRef.current(
              event.session_id,
              event.resource_pool ?? (event.lane === "cloud" ? "cloud_api" : "local_gpu"),
            );
          }
          if (event.type === "session_created" || event.type === "session_updated") {
            const incoming = event.session;
            const nextModelId = incoming?.last_model_id || incoming?.model_profile;
            if (incoming && activeSessionIdRef.current === incoming.id && nextModelId) {
              setSelectedProfile(nextModelId);
            }
          } else if (event.type === "session_deleted") {
            if (activeSessionIdRef.current === event.session_id) {
              setActiveSessionId(null);
              setMessages([]);
              setLiveContent("");
              setLiveReasoning(null);
              setLiveToolTrace([]);
              setLiveSubagentBatches([]);
              navigateRef.current("/chat");
            }
          } else if (event.type === "coding_pending_changes_updated") {
            void refreshPendingChangesRef.current();
            if (activeSessionIdRef.current) {
              void loadSessionChangesRef.current(activeSessionIdRef.current);
            }
          } else if (event.type === "session_changes_updated") {
            if (event.session_id === activeSessionIdRef.current) {
              void loadSessionChangesRef.current(event.session_id);
            }
          } else if (event.type === "orchestrator_settings_updated") {
            if (activeSessionIdRef.current === null) {
              setDraftSessionMode(
                event.default_execution_mode === "orchestrator" ? "orchestrator" : "solo",
              );
            }
          }
        },
      });
    };

    connect();
    return () => {
      cleanedUp = true;
      clearTimer();
      socket?.close();
    };
  }, [client]);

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
  const activeAutoApplyEdits: boolean = activeSession?.auto_apply_edits ?? draftAutoApplyEdits;
  const activeWorkspacePath: string | null = activeSession?.workspace_path ?? draftWorkspacePath;
  const activeWorkspaceTrusted: boolean = activeSession?.workspace_trusted ?? true;

  useEffect(() => {
    if (!isOnChatRoute) {
      return;
    }
    const seq = (skillsReqSeqRef.current += 1);
    let cancelled = false;
    void client
      .listSkills(
        activeWorkspacePath
          ? { workspacePath: activeWorkspacePath, workspaceTrusted: activeWorkspaceTrusted }
          : undefined,
      )
      .then((res) => {
        if (cancelled || seq !== skillsReqSeqRef.current) {
          return;
        }
        setAvailableSkills(res.skills);
        setAgentsMd(activeWorkspacePath ? (res.agents_md ?? null) : null);
        setWorkspaceSkillWarnings(activeWorkspacePath ? (res.warnings ?? []) : []);
      })
      .catch(() => {
        /* ignore transient skills fetch failures */
      });
    return () => {
      cancelled = true;
    };
  }, [activeWorkspacePath, activeWorkspaceTrusted, client, isOnChatRoute]);

  const isCurrentSessionRunning = Boolean(
    activeSessionId &&
    (activeSessionId in inFlightSessions ||
      activeRuns.some((r) => r.status === "running" && r.session_id === activeSessionId)),
  );

  const ensureActiveSession = useCallback(
    async (defaultTitle: string): Promise<string> => {
      if (activeSessionId) {
        return activeSessionId;
      }
      const created = await useAppStore.getState().createSession({
        title: defaultTitle,
        model_profile: selectedProfile,
        mode: activeSessionMode,
        coding_mode: activeCodingMode,
        permission_mode: activePermissionMode,
        auto_apply_edits: activeAutoApplyEdits,
        ...(activeWorkspacePath ? { workspace_path: activeWorkspacePath } : {}),
      });
      setActiveSessionId(created.id);
      setDraftSessionMode(created.mode ?? activeSessionMode);
      navigate(`/chat/${encodeURIComponent(created.id)}`, { replace: true });
      return created.id;
    },
    [
      activeAutoApplyEdits,
      activeCodingMode,
      activePermissionMode,
      activeSessionId,
      activeSessionMode,
      activeWorkspacePath,
      navigate,
      selectedProfile,
    ],
  );

  const workspaceActions = useWorkspaceActions({
    client,
    activeSessionId,
    activeWorkspacePath,
    ensureActiveSession,
    setDraftWorkspacePath,
    setDiagnosticError,
    loadSessionWorkspace,
    loadSessionMessages,
    loadSessionSubagents,
    refreshPendingChanges,
    refreshGlobals,
    dismissWebLlmAlertsForStatus,
    webLlmStatusRef,
    setPersistedSubagentBatches,
    setLiveSubagentBatches,
  });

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

  const handleChangeCodingMode = useCallback(
    async (nextMode: CodingMode) => {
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
    },
    [activeCodingMode, activeSessionId, isCurrentSessionRunning, updatingCodingMode],
  );

  const handleChangePermissionMode = useCallback(
    async (nextMode: PermissionMode) => {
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
    },
    [activePermissionMode, activeSessionId, isCurrentSessionRunning, updatingPermissionMode],
  );

  const handleChangeAutoApplyEdits = useCallback(
    async (enabled: boolean) => {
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
    },
    [activeAutoApplyEdits, activeSessionId, isCurrentSessionRunning, updatingPermissionMode],
  );

  const handleRestoreCheckpoint = useCallback(
    async (turnId: string, opts?: { force?: boolean }): Promise<CheckpointRestoreResult> => {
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
    },
    [activeSessionId, client, loadSessionCheckpoints],
  );

  const handleNewChat = useCallback(() => {
    setDiagnosticError(null);
    setActiveSessionId(null);
    profileSyncedSessionRef.current = null;
    lastReasoningStepRef.current = null;
    reasoningStepClosedRef.current = false;
    setMessages([]);
    setToolEvents([]);
    setLiveContent("");
    setLiveReasoning(null);
    setLiveToolTrace([]);
    setLiveSubagentBatches([]);
    setLiveBrowserRun(null);
    navigate("/chat");
  }, [navigate]);

  const handleRenameSession = useCallback(async (sessionId: string, title: string) => {
    setDiagnosticError(null);
    try {
      await useAppStore.getState().renameSession(sessionId, title);
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
      throw err;
    }
  }, []);

  const handleDeleteSession = useCallback(
    async (sessionId: string) => {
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
    },
    [activeSessionId, models, navigate, refreshGlobals],
  );

  const handleSelectProfile = useCallback(
    (profileName: string) => {
      setSelectedProfile(profileName);
      const nextEffort = reasoningEffortRef.current;
      const sid = activeSessionIdRef.current;
      if (sid && !profileName.startsWith("web_llm")) {
        void loadSessionContext(sid, profileName, nextEffort);
        setSessions((prev) =>
          prev.map((s) =>
            s.id === sid
              ? { ...s, last_model_id: profileName, last_model_available: true }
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
    [loadSessionContext, setSessions],
  );

  const handleChangeReasoningEffort = useCallback(
    async (nextEffort: ThinkingLevel) => {
      setReasoningEffort(nextEffort);
      const sid = activeSessionIdRef.current;
      if (
        sid &&
        (nextEffort === "low" ||
          nextEffort === "medium" ||
          nextEffort === "high" ||
          nextEffort === "xhigh")
      ) {
        setSessions((prev) =>
          prev.map((s) => (s.id === sid ? { ...s, reasoning_effort: nextEffort } : s)),
        );
        void loadSessionContext(sid, selectedProfileRef.current, nextEffort);
        try {
          await useAppStore.getState().updateSession(sid, { reasoning_effort: nextEffort });
        } catch {
          /* ignore when PATCH /sessions/{id} is unavailable in minimal mocks */
        }
      }
    },
    [loadSessionContext, setSessions],
  );

  const handleChangeSessionMode = useCallback(
    async (nextMode: SessionMode) => {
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
    },
    [activeSessionId, activeSessionMode, isCurrentSessionRunning, updatingMode],
  );

  const handleCompactSession = useCallback(async () => {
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
        setCompactions((prev) => (prev.some((c) => c.id === added.id) ? prev : [...prev, added]));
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
  }, [activeSessionId, client, compacting, isCurrentSessionRunning, refreshGlobals, selectedProfile]);

  const resolveEffectiveEffort = useCallback((): ThinkingLevel | undefined => {
    if (
      reasoningEffort === "low" ||
      reasoningEffort === "medium" ||
      reasoningEffort === "high" ||
      reasoningEffort === "xhigh"
    ) {
      return reasoningEffort;
    }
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
          setCompactions((prev) => (prev.some((c) => c.id === added.id) ? prev : [...prev, added]));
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
      setLiveActivity(null);
      setLiveContent("");
      setLiveReasoning(null);
      setLiveToolTrace([]);
      setActiveRuns((prev) => prev.filter((r) => r.session_id !== sid));
      if (
        err instanceof LocalModelBusyError ||
        (err instanceof DaemonApiError && err.isLocalModelBusy)
      ) {
        if (err.active_session_id) {
          setDismissedLocalBusyKey(null);
          setBusyConflict({
            activeSessionId: err.active_session_id,
            activeSessionTitle: err.active_session_title ?? null,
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

  const handleSendMessage = useCallback(
    async (
      content: string,
      attachments: string[] = [],
      options?: { activeSkills?: string[]; connectors?: string[] },
    ): Promise<boolean | void> => {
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
        return false;
      }
      lastSubmittedDraftRef.current = content;
      setDiagnosticError(null);
      setConnectorWarnings([]);
      setPauseHint(null);
      setLiveActivity({ phase: "thinking", detail: "", elapsedMs: 0 });
      setLiveContent("");
      setLiveReasoning(null);
      setLiveToolTrace([]);
      setLiveBrowserRun(null);
      const activeSkills = options?.activeSkills ?? [];
      const activeConnectors = options?.connectors ?? [];
      const effectiveEffort = resolveEffectiveEffort();
      const targetPool = resolvePoolForProfile(models, selectedProfile);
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
            reasoning_effort: normalizeSessionReasoningEffort(reasoningEffortRef.current),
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

        if (
          wsReady &&
          sendJson({
            type: "user_message",
            content,
            model_profile: selectedProfile,
            mode: activeSessionMode,
            ...(effectiveEffort ? { reasoning_effort: effectiveEffort } : {}),
            ...(attachments.length > 0 ? { attachments } : {}),
            ...(activeSkills.length > 0 ? { active_skills: activeSkills } : {}),
            ...(activeConnectors.length > 0 ? { connectors: activeConnectors } : {}),
          })
        ) {
          return true;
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
          return true;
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
        if (
          err instanceof LocalModelBusyError ||
          (err instanceof DaemonApiError && err.isLocalModelBusy)
        ) {
          return false;
        }
      }
    },
    [
      activeAutoApplyEdits,
      activeCodingMode,
      activePermissionMode,
      activeSessionId,
      activeSessionMode,
      activeWorkspacePath,
      applyCompletedChatResponse,
      client,
      enqueueOptimisticUserMessage,
      handleRunError,
      markSessionInFlight,
      models,
      navigate,
      resolveEffectiveEffort,
      selectedProfile,
      sendJson,
      sessions,
      webLlmMainActive,
      wsReady,
    ],
  );

  const handleContinueBrowserRun = useCallback(
    async (runId: string) => {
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
    },
    [client],
  );

  const handleTakeoverBrowserRun = useCallback(
    async (runId: string) => {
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
    },
    [client],
  );

  const handleStopRun = useCallback(
    async (targetSessionId?: string) => {
      const sid = targetSessionId ?? activeSessionId;
      if (!sid || stoppingRun) {
        return;
      }
      setStoppingRun(true);
      setDiagnosticError(null);
      try {
        await client.stopSessionRun(sid);
        clearSessionInFlight(sid);
        setLiveActivity(null);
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
          const stoppedSess = useAppStore.getState().sessions.find((s) => s.id === sid);
          setPauseHint(
            stoppedSess?.mode === "orchestrator"
              ? "Paused — send a message to guide the main agent"
              : "Stopped — send a message to continue",
          );
          setComposerFocusNonce((n) => n + 1);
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
    },
    [
      activeSessionId,
      clearSessionInFlight,
      client,
      loadSessionContext,
      loadSessionMessages,
      loadSessionSubagents,
      reasoningEffort,
      refreshGlobals,
      selectedProfile,
      setActiveRuns,
      stoppingRun,
    ],
  );

  const handleFetchEditImpact = useCallback(
    async (messageId: string) => {
      if (!activeSessionId) {
        throw new Error("No active session selected");
      }
      return client.getMessageEditImpact(activeSessionId, messageId);
    },
    [activeSessionId, client],
  );

  const handleEditMessage = useCallback(
    async (messageId: string, content: string) => {
      const sid = activeSessionId;
      if (!sid) {
        return;
      }
      setDiagnosticError(null);
      setConnectorWarnings([]);
      markSessionInFlight(sid, resolvePoolForProfile(models, selectedProfile));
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
    },
    [
      activeSessionId,
      activeSessionMode,
      applyCompletedChatResponse,
      client,
      handleRunError,
      loadSessionMessages,
      markSessionInFlight,
      models,
      resolveEffectiveEffort,
      selectedProfile,
      setPendingApprovals,
      syncActiveRuns,
    ],
  );

  const handleRegenerateMessage = useCallback(
    async (messageId: string) => {
      const sid = activeSessionId;
      if (!sid) {
        return;
      }
      setDiagnosticError(null);
      setConnectorWarnings([]);
      markSessionInFlight(sid, resolvePoolForProfile(models, selectedProfile));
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
    },
    [
      activeSessionId,
      activeSessionMode,
      applyCompletedChatResponse,
      client,
      handleRunError,
      loadSessionMessages,
      markSessionInFlight,
      models,
      resolveEffectiveEffort,
      selectedProfile,
      setPendingApprovals,
      syncActiveRuns,
    ],
  );

  const handleBranchMessage = useCallback(
    async (messageId: string) => {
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
    },
    [activeSessionId, client, navigate],
  );

  const handleSelectSession = useCallback(
    (sid: string) => {
      setActiveSessionId(sid);
      syncProfileForSession(sid);
      setToolEvents([]);
    },
    [syncProfileForSession],
  );

  const handleJumpToSession = useCallback(
    (sessionId: string) => {
      handleSelectSession(sessionId);
      navigate(`/chat/${encodeURIComponent(sessionId)}`);
    },
    [handleSelectSession, navigate],
  );

  const sessionPendingApprovals = useMemo(
    () =>
      activeSessionId
        ? pendingApprovals.filter((a) => a.session_id === null || a.session_id === activeSessionId)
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
    () => resolvePoolForProfile(models, selectedProfile),
    [models, selectedProfile],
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
    const noticeKey = activeRunId || activeId;
    if (dismissedLocalBusyKey && dismissedLocalBusyKey === noticeKey) {
      return null;
    }
    const activeSessionTitle =
      otherActive?.session_title ??
      busyConflict?.activeSessionTitle ??
      sessions.find((s) => s.id === activeId)?.title ??
      null;
    return { activeSessionId: activeId, activeSessionTitle, activeRunId };
  }, [
    activeRuns,
    activeSessionId,
    busyConflict,
    currentModelPool,
    dismissedLocalBusyKey,
    inFlightSessions,
    sessions,
  ]);

  const dismissLocalBusyNotice = useCallback(() => {
    if (!localGpuBusyNotice) {
      return;
    }
    setDismissedLocalBusyKey(localGpuBusyNotice.activeRunId || localGpuBusyNotice.activeSessionId);
  }, [localGpuBusyNotice]);

  const sameWorkspaceWarning = useMemo(() => {
    const match = findConcurrentWorkspaceRun(activeRuns, activeSessionId, activeWorkspacePath);
    if (!match || (dismissedWsRunId && dismissedWsRunId === match.run_id)) {
      return null;
    }
    return {
      activeSessionId: match.session_id,
      activeSessionTitle:
        match.session_title ?? sessions.find((s) => s.id === match.session_id)?.title ?? null,
      activeRunId: match.run_id,
    };
  }, [activeRuns, activeSessionId, activeWorkspacePath, dismissedWsRunId, sessions]);

  const dismissSameWorkspaceWarning = useCallback(() => {
    if (!sameWorkspaceWarning) {
      return;
    }
    setDismissedWsRunId(sameWorkspaceWarning.activeRunId);
  }, [sameWorkspaceWarning]);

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

  const liveStatusLabel = useMemo(() => {
    if (!liveActivity) {
      return null;
    }
    const labels: Record<string, string> = {
      thinking: "Thinking",
      reading_file: "Reading file",
      editing_file: "Editing file",
      running_command: "Running command",
      running_tool: "Running tool",
      awaiting_approval: "Awaiting approval",
    };
    const base = labels[liveActivity.phase] ?? "Working";
    const detail = liveActivity.detail ? ` · ${liveActivity.detail}` : "";
    return `${base}${detail}`;
  }, [liveActivity]);

  const handleKeepChanges = useCallback(
    async (paths?: string[]) => {
      const sid = activeSessionIdRef.current;
      if (!sid) {
        return;
      }
      setChangesBusy(true);
      try {
        await client.keepSessionChanges(sid, paths);
        await loadSessionChanges(sid);
      } catch (err) {
        setDiagnosticError(err instanceof Error ? err.message : String(err));
      } finally {
        setChangesBusy(false);
      }
    },
    [client, loadSessionChanges],
  );

  const handleUndoChanges = useCallback(
    async (paths?: string[]) => {
      const sid = activeSessionIdRef.current;
      if (!sid) {
        return;
      }
      setChangesBusy(true);
      try {
        await client.undoSessionChanges(sid, paths);
        await loadSessionChanges(sid);
      } catch (err) {
        setDiagnosticError(err instanceof Error ? err.message : String(err));
      } finally {
        setChangesBusy(false);
      }
    },
    [client, loadSessionChanges],
  );

  const handleFetchChangeDiff = useCallback(
    async (filePath: string) => {
      const sid = activeSessionIdRef.current;
      if (!sid) {
        throw new Error("No active session selected");
      }
      return client.getSessionChangeDiff(sid, filePath);
    },
    [client],
  );

  const applyProfileUpdated = useCallback(
    (updated: typeof userProfile) => {
      if (!updated) return;
      setUserProfile(updated);
      const prefModel = models.find((item) => item.name === updated.preferred_model);
      setSelectedProfile(updated.preferred_model);
      setReasoningEffort(reconcileThinkingLevel(prefModel, updated.default_reasoning_effort));
    },
    [models, setUserProfile],
  );

  return {
    // Store slices
    health,
    sessions,
    models,
    userProfile,
    codingPolicy,
    webLlmStatus,
    pendingChanges,
    activeRunSessionIds,
    // Session / chat state
    activeSessionId,
    activeSession,
    activeSessionMode,
    activeCodingMode,
    activePermissionMode,
    activeAutoApplyEdits,
    activeWorkspacePath,
    activeSessionPinnedSkills,
    unavailableModelId,
    selectedProfile,
    reasoningEffort,
    setReasoningEffort,
    handleChangeReasoningEffort,
    webLlmMainActive,
    setWebLlmMainActive,
    updatingMode,
    updatingCodingMode,
    updatingPermissionMode,
    isCurrentSessionRunning,
    stoppingRun,
    wsState,
    liveStatusLabel,
    pauseHint,
    setPauseHint,
    composerFocusNonce,
    compacting,
    contextUsage,
    compactions,
    compactionNotice,
    setCompactionNotice,
    messages,
    toolEvents,
    sessionPendingApprovals,
    liveContent,
    liveReasoning,
    liveToolTrace,
    liveSubagentBatches,
    persistedSubagentBatches,
    liveBrowserRun,
    setLiveBrowserRun,
    browserRunBusy,
    checkpoints,
    unreviewedFiles,
    sessionStagedChanges,
    turnDiffSummaries,
    changesBusy,
    liveRunStartedAtMs,
    localGpuBusyNotice,
    dismissLocalBusyNotice,
    sameWorkspaceWarning,
    dismissSameWorkspaceWarning,
    restoredDraft,
    diagnosticError,
    workspaceAttachments,
    workspaceRepos,
    activeWorkspaceTrusted,
    availableSkills,
    agentsMd,
    workspaceSkillWarnings,
    connectors,
    slashCommands,
    connectorWarnings,
    setConnectorWarnings,
    dismissedWebLlmAlerts,
    // Global actions
    refreshGlobals,
    refreshModels,
    refreshWebLlmStatus,
    refreshComposerCatalog,
    applyWebLlmStatus,
    applyProfileUpdated,
    setUserProfile,
    handleCodingPolicyChanged,
    handleOrchestratorSettingsChanged,
    handleDismissWebLlmAlerts,
    handleFocusWebLlm,
    handleResumeWebLlm,
    // Session & message actions
    handleSyncRouteSessionId,
    handleNewChat,
    handleSelectSession,
    handleJumpToSession,
    handleRenameSession,
    handleDeleteSession,
    handleSelectProfile,
    handleChangeSessionMode,
    handleChangeCodingMode,
    handleChangePermissionMode,
    handleChangeAutoApplyEdits,
    handleCompactSession,
    handleRestoreCheckpoint,
    handleKeepChanges,
    handleUndoChanges,
    handleFetchChangeDiff,
    handleSendMessage,
    handleStopRun,
    handleContinueBrowserRun,
    handleTakeoverBrowserRun,
    handleFetchEditImpact,
    handleEditMessage,
    handleRegenerateMessage,
    handleBranchMessage,
    // Workspace & approval actions
    ...workspaceActions,
  };
}
