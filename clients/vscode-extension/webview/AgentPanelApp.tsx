import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ChevronDown,
  FolderGit2,
  RefreshCw,
  ShieldAlert,
  Trash2,
} from "lucide-react";

import {
  appendReasoningDelta,
  buildTimelineEntries,
  ChangedFilesTray,
  ChatComposer,
  findConcurrentWorkspaceRun,
  getModelThinkingOptions,
  LocalLaneBusyBanner,
  mergeBatchLists,
  MessageList,
  normalizeLiveSubagentBatches,
  normalizeSessionReasoningEffort,
  reconcileThinkingLevel,
  SameWorkspaceWarningBanner,
  type ActiveRunResponse,
  type AgentsMdSummary,
  type ApprovalDecision,
  type ApprovalResponse,
  type CodingChangeActionResponse,
  type CodingMode,
  type CodingPolicyResponse,
  type CodingStagedChange,
  type CompactionRecord,
  type ConnectorItem,
  type ExtraSlashCommand,
  type HealthResponse,
  type LiveBrowserRunState,
  type MessageResponse,
  type ModelProfileSummary,
  type PermissionMode,
  type SessionMode,
  type SessionResponse,
  type SessionWsEvent,
  type SkillSummaryResponse,
  type SkillWarning,
  type SlashCommandItem,
  type SubagentBatchResponse,
  type ThinkingLevel,
  type ToolEventResponse,
  type ToolTraceItem,
  type TrayFileItem,
  type TurnDiffFileItem,
  type TurnDiffSummary,
  type UnreviewedFileChange,
  type WebLlmStatusResponse,
} from "@assistant-agent/ui";

import type {
  EditorSelectionContext,
  HostToWebviewMessage,
  PromptContextPayload,
} from "../src/protocol";
import {
  createVsCodeHostBridge,
  type AgentHostBridge,
  type RpcClientError,
} from "./vscodeApi";

export interface AgentPanelAppProps {
  bridge?: AgentHostBridge;
}

function basename(fullPath: string): string {
  const parts = fullPath.split(/[\\/]/).filter(Boolean);
  return parts[parts.length - 1] ?? fullPath;
}

function resolveDefaultIdeCodingMode(
  folder: string | null,
  exists: boolean,
  trusted: boolean,
  detached: boolean,
): CodingMode {
  if (folder && exists && !detached) {
    return trusted ? "code" : "plan";
  }
  return "ask";
}

function formatPromptContexts(contexts: PromptContextPayload[], userPrompt: string): string {
  if (contexts.length === 0) {
    return userPrompt;
  }
  const blocks = contexts.map((ctx) => ctx.text);
  return userPrompt.trim() ? `${blocks.join("\n\n")}\n\n${userPrompt}` : blocks.join("\n\n");
}

function formatSelectionBlock(
  selections: EditorSelectionContext[],
  promptContexts: PromptContextPayload[],
  userPrompt: string,
): string {
  const parts: string[] = [];
  if (selections.length > 0) {
    for (const sel of selections) {
      const lang = sel.languageId || "";
      const rangeLabel =
        sel.startLine === sel.endLine ? `L${sel.startLine}` : `L${sel.startLine}-L${sel.endLine}`;
      parts.push(
        `Context from \`${sel.displayPath}:${rangeLabel}\`:\n\`\`\`${lang}\n${sel.text}\n\`\`\``,
      );
    }
  }
  const withContexts = formatPromptContexts(promptContexts, userPrompt);
  if (parts.length === 0) {
    return withContexts;
  }
  return `${parts.join("\n\n")}\n\n${withContexts}`;
}

function formatLiveStatusLabel(
  activity: { phase: string; detail: string; elapsedMs: number } | null,
): string | null {
  if (!activity) {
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
  const base = labels[activity.phase] ?? "Working";
  const detail = activity.detail ? ` · ${activity.detail}` : "";
  return `${base}${detail}`;
}

export function AgentPanelApp({ bridge: propBridge }: AgentPanelAppProps) {
  const bridge = useMemo(() => propBridge ?? createVsCodeHostBridge(), [propBridge]);

  const [bootstrapping, setBootstrapping] = useState(true);
  const [socketPath, setSocketPath] = useState("");
  const [workspaceFolder, setWorkspaceFolder] = useState<string | null>(null);
  const [workspaceExists, setWorkspaceExists] = useState(true);
  const [workspaceDetached, setWorkspaceDetached] = useState(false);
  const [dismissedMissingWsPath, setDismissedMissingWsPath] = useState<string | null>(null);
  const [recreatingWorkspace, setRecreatingWorkspace] = useState(false);
  const [workspaceBranch, setWorkspaceBranch] = useState<string | null>(null);
  const [workspaceTrusted, setWorkspaceTrusted] = useState(true);
  const [workspaceWarning, setWorkspaceWarning] = useState<string | null>(null);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [daemonError, setDaemonError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [sessionNotice, setSessionNotice] = useState<string | null>(null);
  const [wsState, setWsState] = useState<"connected" | "reconnecting" | "disconnected">(
    "disconnected",
  );

  const [models, setModels] = useState<ModelProfileSummary[]>([]);
  const [sessions, setSessions] = useState<SessionResponse[]>([]);
  const [codingPolicy, setCodingPolicy] = useState<CodingPolicyResponse | null>(null);
  const [pendingApprovals, setPendingApprovals] = useState<ApprovalResponse[]>([]);
  const [pendingChanges, setPendingChanges] = useState<CodingStagedChange[]>([]);
  const [connectors, setConnectors] = useState<ConnectorItem[]>([]);
  const [slashCommands, setSlashCommands] = useState<SlashCommandItem[]>([]);
  const [availableSkills, setAvailableSkills] = useState<SkillSummaryResponse[]>([]);
  const [agentsMd, setAgentsMd] = useState<AgentsMdSummary | null>(null);
  const [workspaceSkillWarnings, setWorkspaceSkillWarnings] = useState<SkillWarning[]>([]);
  const [webLlmStatus, setWebLlmStatus] = useState<WebLlmStatusResponse | null>(null);
  const [connectorWarnings, setConnectorWarnings] = useState<string[]>([]);
  const [liveBrowserRun, setLiveBrowserRun] = useState<LiveBrowserRunState | null>(null);
  const [activeRuns, setActiveRuns] = useState<ActiveRunResponse[]>([]);
  const [busyConflict, setBusyConflict] = useState<{
    activeSessionId: string;
    activeSessionTitle?: string | null;
    activeRunId: string;
    resourcePool: string;
  } | null>(null);
  const [dismissedLocalBusyKey, setDismissedLocalBusyKey] = useState<string | null>(null);
  const [dismissedWsRunId, setDismissedWsRunId] = useState<string | null>(null);
  const lastSubmittedDraftRef = useRef<string>("");

  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<MessageResponse[]>([]);
  const [subagentBatches, setSubagentBatches] = useState<SubagentBatchResponse[]>([]);
  const [compactions] = useState<CompactionRecord[]>([]);

  const [selectedProfile, setSelectedProfile] = useState<string>("primary");
  const [sessionMode, setSessionMode] = useState<SessionMode>("solo");
  const [codingMode, setCodingMode] = useState<CodingMode>("code");
  const [permissionMode, setPermissionMode] = useState<PermissionMode>("request_review");
  const [autoApplyEdits, setAutoApplyEdits] = useState(false);
  const [reasoningEffort, setReasoningEffort] = useState<ThinkingLevel>("high");
  const [updatingMode, setUpdatingMode] = useState(false);
  const [updatingCodingMode, setUpdatingCodingMode] = useState(false);
  const [updatingPermissionMode, setUpdatingPermissionMode] = useState(false);
  const [webLlmMainActive, setWebLlmMainActive] = useState(false);
  const [unreviewedFiles, setUnreviewedFiles] = useState<UnreviewedFileChange[]>([]);
  const [sessionStagedChanges, setSessionStagedChanges] = useState<CodingStagedChange[]>([]);
  const [turnDiffSummaries, setTurnDiffSummaries] = useState<TurnDiffSummary[]>([]);
  const [changesBusy, setChangesBusy] = useState(false);
  const [liveRunStartedAtMs, setLiveRunStartedAtMs] = useState<number | null>(null);

  const [draft, setDraft] = useState("");
  const [selections, setSelections] = useState<EditorSelectionContext[]>([]);
  const [promptContexts, setPromptContexts] = useState<PromptContextPayload[]>([]);
  const [sending, setSending] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [liveActivity, setLiveActivity] = useState<{
    phase: string;
    detail: string;
    elapsedMs: number;
  } | null>(null);
  const [pauseHint, setPauseHint] = useState<string | null>(null);
  const [composerFocusNonce, setComposerFocusNonce] = useState(0);
  const [liveContent, setLiveContent] = useState("");
  const [liveReasoning, setLiveReasoning] = useState<string | null>(null);
  const [liveToolTrace, setLiveToolTrace] = useState<ToolTraceItem[]>([]);
  const [toolEvents, setToolEvents] = useState<ToolEventResponse[]>([]);
  const [focusedApprovalId, setFocusedApprovalId] = useState<string | null>(null);
  const [focusRequestNonce, setFocusRequestNonce] = useState(0);
  const [editingMessageId, setEditingMessageId] = useState<string | null>(null);
  const [sessionMenuOpen, setSessionMenuOpen] = useState(false);
  const [sessionQuery, setSessionQuery] = useState("");
  const [syncingWorkspace, setSyncingWorkspace] = useState(false);

  const approvalDeckRef = useRef<HTMLDivElement | null>(null);
  const sessionMenuRef = useRef<HTMLDivElement | null>(null);
  const activeSessionIdRef = useRef<string | null>(null);
  activeSessionIdRef.current = activeSessionId;
  const modelsRef = useRef<ModelProfileSummary[]>(models);
  modelsRef.current = models;
  const reasoningEffortRef = useRef<ThinkingLevel>(reasoningEffort);
  reasoningEffortRef.current = reasoningEffort;
  const workspaceFolderRef = useRef<string | null>(workspaceFolder);
  workspaceFolderRef.current = workspaceFolder;
  const workspaceExistsRef = useRef<boolean>(workspaceExists);
  workspaceExistsRef.current = workspaceExists;
  const workspaceDetachedRef = useRef<boolean>(workspaceDetached);
  workspaceDetachedRef.current = workspaceDetached;
  const workspaceTrustedRef = useRef<boolean>(workspaceTrusted);
  workspaceTrustedRef.current = workspaceTrusted;
  const locallyDeletedSessionIdsRef = useRef<Set<string>>(new Set());
  const lastReasoningStepRef = useRef<number | null>(null);
  const reasoningStepClosedRef = useRef<boolean>(false);
  const sessionModeRef = useRef<SessionMode>(sessionMode);
  sessionModeRef.current = sessionMode;
  const sendingRef = useRef<boolean>(sending);
  sendingRef.current = sending;
  const wsHadConnectedRef = useRef<boolean>(false);
  const wsWasReconnectingRef = useRef<boolean>(false);

  const activeSession = useMemo(
    () => sessions.find((s) => s.id === activeSessionId) ?? null,
    [sessions, activeSessionId],
  );

  // Exact per-chat model restore & unavailable-model guardrail (never silently swap providers).
  const unavailableSavedModelId = useMemo(() => {
    if (!activeSession) {
      return null;
    }
    if (activeSession.last_model_id && activeSession.last_model_available === false) {
      return activeSession.last_model_id;
    }
    return null;
  }, [activeSession]);

  const selectedModelUnavailable = Boolean(
    unavailableSavedModelId && selectedProfile === unavailableSavedModelId,
  );

  const activeModelSummary = useMemo(
    () => models.find((m) => m.name === selectedProfile),
    [models, selectedProfile],
  );

  const currentModelPool = activeModelSummary?.is_cloud
    ? activeModelSummary.pool === "paid"
      ? "cloud_paid"
      : "cloud_free"
    : "local";

  const refreshPendingState = useCallback(async () => {
    try {
      const [approvals, changes] = await Promise.all([
        bridge.rpc("listApprovals", { status: "pending" }),
        bridge.rpc("getPendingChanges", {}),
      ]);
      setPendingApprovals(approvals);
      setPendingChanges(changes);
    } catch {
      /* ignore transient background refresh errors */
    }
  }, [bridge]);

  const refreshSessionChanges = useCallback(
    async (sessionId: string) => {
      try {
        const res = await bridge.rpc("getSessionChanges", { sessionId });
        if (activeSessionIdRef.current !== sessionId) {
          return;
        }
        setUnreviewedFiles(Array.isArray(res?.unreviewed_files) ? res.unreviewed_files : []);
        setSessionStagedChanges(Array.isArray(res?.staged_changes) ? res.staged_changes : []);
        setTurnDiffSummaries(Array.isArray(res?.turn_summaries) ? res.turn_summaries : []);
      } catch {
        /* ignore when /sessions/{id}/changes is unavailable in minimal mocks */
      }
    },
    [bridge],
  );

  const refreshSessionMessages = useCallback(
    async (sessionId: string) => {
      try {
        const [msgs, subagentsResp, changesResp] = await Promise.all([
          bridge.rpc("getMessages", { sessionId }),
          bridge.rpc("getSessionSubagents", { sessionId }).catch(() => ({
            session_id: sessionId,
            batches: [],
          })),
          bridge.rpc("getSessionChanges", { sessionId }).catch(() => null),
        ]);
        if (activeSessionIdRef.current !== sessionId) {
          return;
        }
        setMessages(msgs);
        setSubagentBatches(subagentsResp.batches ?? []);
        if (changesResp) {
          setUnreviewedFiles(
            Array.isArray(changesResp.unreviewed_files) ? changesResp.unreviewed_files : [],
          );
          setSessionStagedChanges(
            Array.isArray(changesResp.staged_changes) ? changesResp.staged_changes : [],
          );
          setTurnDiffSummaries(
            Array.isArray(changesResp.turn_summaries) ? changesResp.turn_summaries : [],
          );
        }
      } catch (err) {
        if (activeSessionIdRef.current === sessionId) {
          const rpcErr = err as RpcClientError;
          if (rpcErr?.status === 404) {
            setSessions((prev) => prev.filter((s) => s.id !== sessionId));
            setActiveSessionId(null);
            activeSessionIdRef.current = null;
            setMessages([]);
            setSubagentBatches([]);
            setUnreviewedFiles([]);
            setSessionStagedChanges([]);
            setTurnDiffSummaries([]);
            setSending(false);
            setActionError(null);
            setSessionNotice("That chat was already deleted");
            return;
          }
          setActionError(err instanceof Error ? err.message : String(err));
        }
      }
    },
    [bridge],
  );

  const applySessionSelection = useCallback(
    (session: SessionResponse | null) => {
      lastReasoningStepRef.current = null;
      reasoningStepClosedRef.current = false;
      setLiveContent("");
      setLiveReasoning(null);
      setLiveToolTrace([]);
      setLiveBrowserRun(null);
      setToolEvents([]);
      setConnectorWarnings([]);
      setBusyConflict(null);
      setSending(false);
      setLiveRunStartedAtMs(null);
      setLiveActivity(null);
      setPauseHint(null);
      setActionError(null);
      setEditingMessageId(null);

      if (!session) {
        setActiveSessionId(null);
        setMessages([]);
        setSubagentBatches([]);
        setUnreviewedFiles([]);
        setSessionStagedChanges([]);
        setTurnDiffSummaries([]);
        setCodingMode(
          resolveDefaultIdeCodingMode(
            workspaceFolderRef.current,
            workspaceExistsRef.current,
            workspaceTrustedRef.current,
            workspaceDetachedRef.current,
          ),
        );
        return;
      }

      setSessionNotice(null);
      setActiveSessionId(session.id);
      setReasoningEffort(normalizeSessionReasoningEffort(session.reasoning_effort));
      const restoredModel = session.last_model_id ?? session.model_profile;
      if (restoredModel) {
        setSelectedProfile(restoredModel);
        setWebLlmMainActive(restoredModel === "web_llm" || restoredModel.startsWith("web_llm:"));
      }
      setSessionMode(session.mode === "orchestrator" ? "orchestrator" : "solo");
      if (session.coding_mode) {
        setCodingMode(
          !workspaceTrusted && session.coding_mode === "code" ? "plan" : session.coding_mode,
        );
      }
      if (session.permission_mode) {
        setPermissionMode(session.permission_mode);
      }
      if (typeof session.auto_apply_edits === "boolean") {
        setAutoApplyEdits(workspaceTrusted ? session.auto_apply_edits : false);
      }
    },
    [workspaceTrusted],
  );

  const loadBootstrap = useCallback(async () => {
    setBootstrapping(true);
    setActionError(null);
    try {
      const data = await bridge.rpc("bootstrap", {});
      const trusted = data.workspaceTrusted !== false;
      const wsExists = data.workspaceFolder ? data.workspaceExists !== false : false;
      setSocketPath(data.socketPath);
      setWorkspaceFolder(data.workspaceFolder);
      setWorkspaceExists(wsExists);
      if (wsExists) {
        setWorkspaceDetached(false);
        setDismissedMissingWsPath(null);
      }
      setWorkspaceBranch(wsExists ? (data.workspaceBranch ?? null) : null);
      setWorkspaceTrusted(trusted);
      setWorkspaceWarning(data.workspaceWarning ?? null);
      setHealth(data.health);
      setDaemonError(data.healthError);
      setModels(data.models);
      setSessions(data.sessions);
      setCodingPolicy(data.codingPolicy);
      setCodingMode(resolveDefaultIdeCodingMode(data.workspaceFolder, wsExists, trusted, false));
      if (data.codingPolicy?.default_permission_mode) {
        setPermissionMode(data.codingPolicy.default_permission_mode);
      }
      if (typeof data.codingPolicy?.default_auto_apply_edits === "boolean") {
        setAutoApplyEdits(trusted ? data.codingPolicy.default_auto_apply_edits : false);
      }
      setPendingApprovals(data.pendingApprovals);
      setPendingChanges(data.pendingChanges);
      setActiveRuns(Array.isArray(data.activeRuns) ? data.activeRuns : []);
      setConnectors(Array.isArray(data.connectors) ? data.connectors : []);
      setSlashCommands(Array.isArray(data.slashCommands) ? data.slashCommands : []);
      setAvailableSkills(Array.isArray(data.availableSkills) ? data.availableSkills : []);
      setAgentsMd(data.agentsMd ?? null);
      setWorkspaceSkillWarnings(Array.isArray(data.skillWarnings) ? data.skillWarnings : []);
      setWebLlmStatus(data.webLlmStatus ?? null);

      if (!activeSessionIdRef.current && data.lastSessionId) {
        const restored = data.sessions.find((s) => s.id === data.lastSessionId) ?? null;
        if (restored) {
          setActiveSessionId(restored.id);
          activeSessionIdRef.current = restored.id;
          const restoredModel = restored.last_model_id ?? restored.model_profile;
          if (restoredModel) {
            setSelectedProfile(restoredModel);
            setWebLlmMainActive(
              restoredModel === "web_llm" || restoredModel.startsWith("web_llm:"),
            );
          }
          setSessionMode(restored.mode === "orchestrator" ? "orchestrator" : "solo");
          setReasoningEffort(normalizeSessionReasoningEffort(restored.reasoning_effort));
          if (restored.coding_mode) {
            setCodingMode(
              !trusted && restored.coding_mode === "code" ? "plan" : restored.coding_mode,
            );
          }
          if (restored.permission_mode) {
            setPermissionMode(restored.permission_mode);
          }
          if (typeof restored.auto_apply_edits === "boolean") {
            setAutoApplyEdits(trusted ? restored.auto_apply_edits : false);
          }
        }
      }

      if (!activeSessionIdRef.current && data.models.length > 0) {
        const defaultModel =
          data.models.find((m) => !m.is_cloud && !m.hidden_in_selector)?.name ??
          data.models[0].name;
        setSelectedProfile(defaultModel);
      }
    } catch (err) {
      setDaemonError(err instanceof Error ? err.message : String(err));
    } finally {
      setBootstrapping(false);
    }
  }, [bridge]);

  useEffect(() => {
    void loadBootstrap();
    bridge.notifyReady();
  }, [bridge, loadBootstrap]);

  // Subscribe to active session WS via extension host and reattach any active run.
  useEffect(() => {
    void bridge.rpc("subscribeSession", { sessionId: activeSessionId }).catch(() => {
      /* ignore */
    });
    if (activeSessionId) {
      void refreshSessionMessages(activeSessionId);
      void bridge
        .rpc("getSessionRun", { sessionId: activeSessionId })
        .then((run) => {
          if (activeSessionIdRef.current !== activeSessionId || !run) {
            return;
          }
          const isRunning = Boolean(run.active || run.status === "running");
          if (isRunning) {
            setSending(true);
            if (typeof run.started_at === "string" && run.started_at) {
              const parsedMs = Date.parse(run.started_at);
              if (Number.isFinite(parsedMs)) {
                setLiveRunStartedAtMs(parsedMs);
              }
            }
            setLiveContent(typeof run.partial_content === "string" ? run.partial_content : "");
            setLiveReasoning(
              typeof run.partial_reasoning === "string" && run.partial_reasoning
                ? run.partial_reasoning
                : null,
            );
            setLiveToolTrace(Array.isArray(run.tool_trace) ? run.tool_trace : []);
            if (Array.isArray(run.subagent_batches) && run.subagent_batches.length > 0) {
              const normalized = normalizeLiveSubagentBatches(
                activeSessionId,
                run.subagent_batches,
              );
              setSubagentBatches((prev) => mergeBatchLists(prev, normalized));
            }
          }
        })
        .catch(() => {
          /* ignore if getSessionRun is unavailable in minimal mocks */
        });
    }
  }, [bridge, activeSessionId, refreshSessionMessages]);

  // Report compact status back to extension host for collapsed-panel Status Bar pill.
  useEffect(() => {
    if (bootstrapping) {
      return;
    }
    void bridge
      .rpc("reportStatus", {
        offline: Boolean(daemonError),
        running: sending || activeRuns.length > 0,
        stagedCount: pendingChanges.length,
        approvalCount: pendingApprovals.length,
      })
      .catch(() => { });
  }, [
    bridge,
    bootstrapping,
    daemonError,
    sending,
    activeRuns.length,
    pendingChanges.length,
    pendingApprovals.length,
  ]);

  // Keep per-window session memory & active model context synchronized with extension host.
  useEffect(() => {
    if (bootstrapping) {
      return;
    }
    void bridge
      .rpc("setActiveSessionMemory", {
        sessionId: activeSessionId,
        modelId: selectedProfile,
        modelAvailable: !selectedModelUnavailable,
      })
      .catch(() => { });
  }, [bridge, bootstrapping, activeSessionId, selectedProfile, selectedModelUnavailable]);

  // Handle host push messages (WS events, workspace changes, sendSelection, prompt context, newChat).
  useEffect(() => {
    return bridge.onHostMessage((msg: HostToWebviewMessage) => {
      if (msg.type === "workspace_folder") {
        const nextExists = msg.path ? msg.exists !== false : false;
        setWorkspaceFolder(msg.path);
        setWorkspaceExists(nextExists);
        if (nextExists) {
          setWorkspaceDetached(false);
          setDismissedMissingWsPath(null);
        }
        if (msg.branch !== undefined) {
          setWorkspaceBranch(nextExists ? (msg.branch ?? null) : null);
        } else if (!nextExists) {
          setWorkspaceBranch(null);
        }
        if (!activeSessionIdRef.current) {
          setCodingMode(
            resolveDefaultIdeCodingMode(
              msg.path,
              nextExists,
              workspaceTrustedRef.current,
              nextExists ? false : workspaceDetachedRef.current,
            ),
          );
        }
        return;
      }
      if (msg.type === "sessions_synced") {
        if (Array.isArray(msg.sessions)) {
          setSessions(msg.sessions);
        }
        return;
      }
      if (msg.type === "workspace_branch") {
        setWorkspaceBranch(msg.branch);
        return;
      }
      if (msg.type === "workspace_skills") {
        setAvailableSkills(Array.isArray(msg.skills) ? msg.skills : []);
        setAgentsMd(msg.agentsMd ?? null);
        setWorkspaceSkillWarnings(Array.isArray(msg.warnings) ? msg.warnings : []);
        return;
      }
      if (msg.type === "workspace_trust") {
        setWorkspaceTrusted(msg.trusted);
        if (!msg.trusted) {
          setCodingMode((prev) => (prev === "code" ? "plan" : prev));
          setAutoApplyEdits(false);
        }
        const currentSid = activeSessionIdRef.current;
        if (currentSid) {
          void bridge
            .rpc("patchSession", {
              sessionId: currentSid,
              body: { workspace_trusted: msg.trusted },
            })
            .catch(() => {
              /* ignore transient patch failure */
            });
        }
        void bridge
          .rpc("listSkills", {
            workspacePath: workspaceExistsRef.current ? workspaceFolderRef.current : null,
            workspaceTrusted: msg.trusted,
          })
          .then((res) => {
            if (res && Array.isArray(res.skills)) {
              setAvailableSkills(res.skills);
              setAgentsMd(res.agents_md ?? null);
              setWorkspaceSkillWarnings(Array.isArray(res.warnings) ? res.warnings : []);
            }
          })
          .catch(() => {
            /* ignore when host pushes workspace_skills separately */
          });
        return;
      }
      if (msg.type === "workspace_warning") {
        setWorkspaceWarning(msg.message);
        return;
      }
      if (msg.type === "selection_context") {
        setSelections((prev) => [...prev, msg.selection]);
        return;
      }
      if (msg.type === "prompt_context") {
        setPromptContexts((prev) => [...prev, msg.context]);
        setDraft((prev) =>
          prev.trim()
            ? prev
            : msg.context.kind === "diagnostics"
              ? "Please fix these diagnostics."
              : "Please diagnose this terminal error and suggest a fix.",
        );
        return;
      }
      if (msg.type === "new_chat_command") {
        applySessionSelection(null);
        setSessionMenuOpen(false);
        return;
      }
      if (msg.type === "ws_status") {
        setWsState(msg.state);
        if (msg.state === "reconnecting") {
          wsWasReconnectingRef.current = true;
          return;
        }
        if (msg.state === "connected") {
          const reconnected = wsWasReconnectingRef.current;
          wsWasReconnectingRef.current = false;
          wsHadConnectedRef.current = true;
          const sid = activeSessionIdRef.current;
          if (reconnected && sid) {
            void refreshSessionMessages(sid);
            void bridge
              .rpc("getSessionRun", { sessionId: sid })
              .then((run) => {
                if (activeSessionIdRef.current !== sid || !run) {
                  return;
                }
                if (run.active || run.status === "running") {
                  setSending(true);
                  setLiveContent(typeof run.partial_content === "string" ? run.partial_content : "");
                  setLiveReasoning(
                    typeof run.partial_reasoning === "string" && run.partial_reasoning
                      ? run.partial_reasoning
                      : null,
                  );
                  setLiveToolTrace(Array.isArray(run.tool_trace) ? run.tool_trace : []);
                  if (run.phase) {
                    setLiveActivity({
                      phase: run.phase,
                      detail: typeof run.phase_detail === "string" ? run.phase_detail : "",
                      elapsedMs: 0,
                    });
                  }
                } else {
                  setSending(false);
                  setStopping(false);
                  setLiveActivity(null);
                }
              })
              .catch(() => {
                /* ignore transient re-attach errors */
              });
          }
        }
        return;
      }
      if (msg.type === "ws_event") {
        const ev = msg.event as SessionWsEvent & { type: string;[key: string]: unknown };
        switch (ev.type) {
          case "session_created": {
            const created = ev.session as SessionResponse | undefined;
            if (created?.id) {
              setSessions((prev) =>
                prev.some((s) => s.id === created.id) ? prev : [created, ...prev],
              );
            }
            break;
          }
          case "session_updated": {
            const updated = ev.session as SessionResponse | undefined;
            if (updated?.id) {
              setSessions((prev) =>
                prev.map((s) => (s.id === updated.id ? updated : s)),
              );
              const nextModelId = updated.last_model_id || updated.model_profile;
              if (activeSessionIdRef.current === updated.id) {
                if (nextModelId) {
                  setSelectedProfile(nextModelId);
                }
                if (updated.reasoning_effort) {
                  setReasoningEffort(normalizeSessionReasoningEffort(updated.reasoning_effort));
                }
                if (updated.permission_mode) {
                  setPermissionMode(updated.permission_mode);
                }
                if (updated.coding_mode) {
                  setCodingMode(
                    !workspaceTrustedRef.current && updated.coding_mode === "code"
                      ? "plan"
                      : updated.coding_mode,
                  );
                }
                if (typeof updated.auto_apply_edits === "boolean") {
                  setAutoApplyEdits(
                    workspaceTrustedRef.current ? updated.auto_apply_edits : false,
                  );
                }
              }
            }
            break;
          }
          case "session_deleted": {
            const deletedId = typeof ev.session_id === "string" ? ev.session_id : "";
            if (!deletedId) {
              break;
            }
            setSessions((prev) => prev.filter((s) => s.id !== deletedId));
            setActiveRuns((prev) => prev.filter((r) => r.session_id !== deletedId));
            const wasLocalDelete = locallyDeletedSessionIdsRef.current.has(deletedId);
            if (wasLocalDelete) {
              locallyDeletedSessionIdsRef.current.delete(deletedId);
            }
            if (activeSessionIdRef.current === deletedId) {
              applySessionSelection(null);
              if (!wasLocalDelete) {
                setSessionNotice("That chat was deleted in another window.");
              }
            }
            break;
          }
          case "run_started": {
            const runSid = typeof ev.session_id === "string" ? ev.session_id : "";
            const runId = typeof ev.run_id === "string" ? ev.run_id : "";
            if (!runSid || !runId) {
              break;
            }
            const nextRun: ActiveRunResponse = {
              run_id: runId,
              session_id: runSid,
              session_title:
                typeof ev.session_title === "string" ? ev.session_title : null,
              resource_pool:
                typeof ev.resource_pool === "string"
                  ? ev.resource_pool
                  : ev.lane === "cloud"
                    ? "cloud_api"
                    : "local_gpu",
              lane: ev.lane === "cloud" ? "cloud" : "local",
              workspace_path:
                typeof ev.workspace_path === "string" ? ev.workspace_path : null,
              status: "running",
              started_at:
                typeof ev.started_at === "string"
                  ? ev.started_at
                  : new Date().toISOString(),
              partial_content: "",
              partial_reasoning: "",
              tool_trace: [],
            };
            setActiveRuns((prev) => [
              ...prev.filter((r) => r.session_id !== runSid),
              nextRun,
            ]);
            break;
          }
          case "run_finished": {
            const runSid = typeof ev.session_id === "string" ? ev.session_id : "";
            const runId = typeof ev.run_id === "string" ? ev.run_id : "";
            if (runSid) {
              setActiveRuns((prev) => prev.filter((r) => r.session_id !== runSid));
              setBusyConflict((prev) => (prev?.activeSessionId === runSid ? null : prev));
            }
            if (runId) {
              setDismissedWsRunId((prev) => (prev === runId ? null : prev));
            }
            break;
          }
          case "orchestrator_settings_updated": {
            if (!activeSessionIdRef.current) {
              setSessionMode(ev.default_execution_mode === "orchestrator" ? "orchestrator" : "solo");
            }
            break;
          }
          case "connectors_resolved": {
            const warnings = Array.isArray(ev.warnings)
              ? ev.warnings.filter((w): w is string => typeof w === "string")
              : [];
            setConnectorWarnings(warnings);
            break;
          }
          case "context_compacted": {
            if (msg.sessionId && msg.sessionId === activeSessionIdRef.current) {
              void refreshSessionMessages(msg.sessionId);
            }
            break;
          }
          case "browser_subagent_step": {
            if (!msg.sessionId || msg.sessionId !== activeSessionIdRef.current) {
              break;
            }
            const stepNum = typeof ev.step === "number" ? ev.step : 0;
            const stepLimit = typeof ev.step_limit === "number" ? ev.step_limit : 25;
            setLiveBrowserRun((prev) => ({
              run_id: typeof ev.run_id === "string" ? ev.run_id : (prev?.run_id ?? ""),
              session_id: msg.sessionId,
              status: typeof ev.status === "string" ? ev.status : (prev?.status ?? "running"),
              step: stepNum,
              steps_completed: stepNum,
              step_limit: stepLimit,
              action: typeof ev.action === "string" ? ev.action : (prev?.action ?? ""),
              target: typeof ev.target === "string" ? ev.target : (prev?.target ?? ""),
              url: typeof ev.url === "string" ? ev.url : (prev?.url ?? ""),
              summary: typeof ev.summary === "string" ? ev.summary : (prev?.summary ?? ""),
              error: typeof ev.error === "string" ? ev.error : (typeof ev.reason === "string" ? ev.reason : (prev?.error ?? null)),
            }));
            break;
          }
          case "subagent_batch_started": {
            if (!msg.sessionId || msg.sessionId !== activeSessionIdRef.current) {
              break;
            }
            const batchId = typeof ev.batch_id === "string" ? ev.batch_id : "";
            if (!batchId) {
              break;
            }
            const agents = Array.isArray(ev.agents) ? (ev.agents as Array<Record<string, unknown>>) : [];
            const nowIso = new Date().toISOString();
            const targetSessionId = msg.sessionId;
            const startedBatch: SubagentBatchResponse = {
              id: batchId,
              session_id: targetSessionId,
              parent_turn_user_message_id: null,
              coordinator_tool_call_id: "",
              coordinator_model_profile: "",
              status: "running",
              created_at: nowIso,
              updated_at: nowIso,
              runs: agents.map((ag, idx) => ({
                id: String(ag.subagent_id ?? `${batchId}-${idx}`),
                batch_id: batchId,
                session_id: targetSessionId,
                slot_index: typeof ag.slot_index === "number" ? ag.slot_index : idx,
                role: String(ag.role ?? ag.role_label ?? ag.agent_name ?? "Subagent"),
                goal: String(ag.goal ?? ""),
                connectors: Array.isArray(ag.connectors)
                  ? ag.connectors.map((c) => String(c))
                  : [],
                model_profile: String(ag.model_profile ?? ag.model ?? ""),
                provider_id: typeof ag.provider_id === "string" ? ag.provider_id : null,
                key_id: typeof ag.key_id === "string" ? ag.key_id : null,
                key_label: typeof ag.key_label === "string" ? ag.key_label : null,
                status: "running",
                pending_approval_id:
                  typeof ag.pending_approval_id === "string" ? ag.pending_approval_id : null,
                summary: null,
                error: null,
                duration_ms: null,
                tool_trace: [],
                created_at: nowIso,
                updated_at: nowIso,
              })),
            };
            setSubagentBatches((prev) => mergeBatchLists(prev, [startedBatch]));
            break;
          }
          case "subagent_status": {
            if (msg.sessionId !== activeSessionIdRef.current) {
              break;
            }
            const batchId = typeof ev.batch_id === "string" ? ev.batch_id : "";
            const subId = typeof ev.subagent_id === "string" ? ev.subagent_id : "";
            if (!batchId || !subId) {
              break;
            }
            setSubagentBatches((prev) =>
              prev.map((batch) => {
                if (batch.id !== batchId) {
                  return batch;
                }
                const nextRuns = batch.runs.map((r) =>
                  r.id === subId
                    ? {
                      ...r,
                      status: typeof ev.status === "string" ? ev.status : r.status,
                      summary: typeof ev.summary === "string" ? ev.summary : r.summary,
                      error:
                        typeof ev.error === "string"
                          ? ev.error
                          : typeof ev.error_text === "string"
                            ? ev.error_text
                            : r.error,
                      duration_ms:
                        typeof ev.duration_ms === "number" ? ev.duration_ms : r.duration_ms,
                      updated_at: new Date().toISOString(),
                    }
                    : r,
                );
                return { ...batch, runs: nextRuns };
              }),
            );
            break;
          }
          case "subagent_batch_completed": {
            if (!msg.sessionId || msg.sessionId !== activeSessionIdRef.current) {
              break;
            }
            const batchId = typeof ev.batch_id === "string" ? ev.batch_id : "";
            const status = typeof ev.status === "string" ? ev.status : "completed";
            if (batchId) {
              setSubagentBatches((prev) =>
                prev.map((b) => (b.id === batchId ? { ...b, status } : b)),
              );
            }
            void refreshSessionMessages(msg.sessionId);
            break;
          }
          case "approval_required": {
            const approval = ev.approval as ApprovalResponse | undefined;
            const flatApprovalId = typeof ev.approval_id === "string" ? ev.approval_id : "";
            if (approval?.id) {
              setPendingApprovals((prev) =>
                prev.some((a) => a.id === approval.id) ? prev : [...prev, approval],
              );
            } else if (flatApprovalId) {
              const built: ApprovalResponse = {
                id: flatApprovalId,
                audit_id: typeof ev.audit_id === "string" ? ev.audit_id : "",
                session_id: typeof ev.session_id === "string" ? ev.session_id : null,
                tool_name: typeof ev.tool_name === "string" ? ev.tool_name : "",
                arguments_json: "{}",
                policy_tier: typeof ev.policy_tier === "string" ? ev.policy_tier : "tier_1_local_write",
                dry_run_preview: typeof ev.dry_run_preview === "string" ? ev.dry_run_preview : "",
                status: "pending",
                created_at: new Date().toISOString(),
                resolved_at: null,
                payload_sha256: typeof ev.payload_sha256 === "string" ? ev.payload_sha256 : "",
                payload_preview:
                  ev.payload_preview && typeof ev.payload_preview === "object"
                    ? (ev.payload_preview as Record<string, unknown>)
                    : null,
                requires_send_pin: Boolean(ev.requires_send_pin),
                batch_id: typeof ev.batch_id === "string" ? ev.batch_id : null,
                subagent_id: typeof ev.subagent_id === "string" ? ev.subagent_id : null,
                subagent_role: typeof ev.subagent_role === "string" ? ev.subagent_role : null,
                subagent_model: typeof ev.subagent_model === "string" ? ev.subagent_model : null,
              };
              setPendingApprovals((prev) =>
                prev.some((a) => a.id === built.id) ? prev : [...prev, built],
              );
            } else {
              void refreshPendingState();
            }
            const evSessionId = typeof ev.session_id === "string" ? ev.session_id : msg.sessionId;
            if (evSessionId && evSessionId === activeSessionIdRef.current) {
              setSending(false);
              setLiveContent("");
              void refreshSessionMessages(evSessionId);
            }
            break;
          }
          case "approval_resolved": {
            const approvalId =
              typeof ev.approval_id === "string"
                ? ev.approval_id
                : (ev.approval as ApprovalResponse | undefined)?.id;
            if (approvalId) {
              setPendingApprovals((prev) => prev.filter((a) => a.id !== approvalId));
            } else {
              void refreshPendingState();
            }
            break;
          }
          case "coding_pending_changes_updated": {
            void bridge
              .rpc("getPendingChanges", {})
              .then((changes) => setPendingChanges(changes))
              .catch(() => { });
            if (activeSessionIdRef.current) {
              void refreshSessionChanges(activeSessionIdRef.current);
            }
            break;
          }
          case "session_changes_updated": {
            const evSid = typeof ev.session_id === "string" ? ev.session_id : msg.sessionId;
            if (evSid && evSid === activeSessionIdRef.current) {
              void refreshSessionChanges(evSid);
            }
            break;
          }
          case "checkpoint_created":
          case "checkpoint_restored": {
            if (activeSessionIdRef.current) {
              void refreshSessionChanges(activeSessionIdRef.current);
            }
            break;
          }
          case "run_snapshot": {
            if (msg.sessionId !== activeSessionIdRef.current) {
              break;
            }
            const status = typeof ev.status === "string" ? ev.status : "";
            const isRunning = status === "running";
            setSending(isRunning);
            setLiveContent(typeof ev.partial_content === "string" ? ev.partial_content : "");
            setLiveReasoning(
              typeof ev.partial_reasoning === "string" && ev.partial_reasoning
                ? ev.partial_reasoning
                : null,
            );
            setLiveToolTrace(Array.isArray(ev.tool_trace) ? (ev.tool_trace as ToolTraceItem[]) : []);
            break;
          }
          case "turn_started": {
            if (msg.sessionId !== activeSessionIdRef.current) {
              break;
            }
            lastReasoningStepRef.current = null;
            reasoningStepClosedRef.current = false;
            setBusyConflict(null);
            setPauseHint(null);
            setSending(true);
            setLiveRunStartedAtMs(Date.now());
            setLiveActivity({ phase: "thinking", detail: "", elapsedMs: 0 });
            setLiveContent("");
            setLiveReasoning(null);
            setLiveToolTrace([]);
            setLiveBrowserRun(null);
            break;
          }
          case "run_heartbeat": {
            if (msg.sessionId && msg.sessionId !== activeSessionIdRef.current) {
              break;
            }
            const hbElapsedMs = typeof ev.elapsed_ms === "number" ? ev.elapsed_ms : 0;
            setSending(true);
            setLiveRunStartedAtMs((prev) => prev ?? Date.now() - hbElapsedMs);
            setLiveActivity({
              phase: typeof ev.phase === "string" ? ev.phase : "thinking",
              detail: typeof ev.detail === "string" ? ev.detail : "",
              elapsedMs: hbElapsedMs,
            });
            break;
          }
          case "content_chunk": {
            if (msg.sessionId !== activeSessionIdRef.current) {
              break;
            }
            const text = typeof ev.text === "string" ? ev.text : "";
            if (text) {
              setLiveContent((prev) => prev + text);
            }
            break;
          }
          case "reasoning_chunk": {
            if (msg.sessionId !== activeSessionIdRef.current) {
              break;
            }
            const text = typeof ev.text === "string" ? ev.text : "";
            if (text) {
              const nextStep = typeof ev.step === "number" ? ev.step : null;
              const prevStep = lastReasoningStepRef.current;
              const afterDone = reasoningStepClosedRef.current;
              lastReasoningStepRef.current = nextStep ?? prevStep;
              reasoningStepClosedRef.current = false;
              setLiveReasoning((prev) =>
                appendReasoningDelta(prev, text, {
                  step: nextStep,
                  lastStep: prevStep,
                  afterDone,
                }),
              );
            }
            break;
          }
          case "reasoning_done": {
            if (msg.sessionId !== activeSessionIdRef.current) {
              break;
            }
            reasoningStepClosedRef.current = true;
            if (typeof ev.reasoning_content === "string") {
              setLiveReasoning(ev.reasoning_content);
            }
            break;
          }
          case "tool_call_started": {
            if (msg.sessionId !== activeSessionIdRef.current) {
              break;
            }
            const callId = String(ev.call_id ?? "");
            const toolName = String(ev.tool_name ?? "");
            setLiveToolTrace((prev) => {
              if (prev.some((t) => t.call_id === callId)) {
                return prev;
              }
              return [
                ...prev,
                {
                  call_id: callId,
                  tool_name: toolName,
                  arguments: ev.arguments ?? {},
                  output: null,
                  tier: "tier_0_read_only",
                  decision: "auto_allow",
                  duration_ms: null,
                  status: "running",
                },
              ];
            });
            break;
          }
          case "tool_call_finished": {
            if (msg.sessionId !== activeSessionIdRef.current) {
              break;
            }
            const callId = String(ev.call_id ?? "");
            const finishedItem: ToolTraceItem = {
              call_id: callId,
              tool_name: String(ev.tool_name ?? ""),
              arguments: ev.arguments ?? {},
              output: typeof ev.output === "string" ? ev.output : null,
              tier: String(ev.tier ?? "tier_0_read_only"),
              decision: String(ev.decision ?? "auto_allow"),
              duration_ms: typeof ev.duration_ms === "number" ? ev.duration_ms : null,
              status: String(ev.status ?? "completed"),
            };
            setLiveToolTrace((prev) => {
              const idx = prev.findIndex((t) => t.call_id === callId);
              if (idx === -1) {
                return [...prev, finishedItem];
              }
              const next = [...prev];
              next[idx] = finishedItem;
              return next;
            });
            break;
          }
          case "tool_event": {
            if (msg.sessionId !== activeSessionIdRef.current) {
              break;
            }
            setToolEvents((prev) => [...prev, ev as unknown as ToolEventResponse]);
            break;
          }
          case "assistant_message": {
            if (!msg.sessionId || msg.sessionId !== activeSessionIdRef.current) {
              break;
            }
            lastReasoningStepRef.current = null;
            reasoningStepClosedRef.current = false;
            setSending(false);
            setStopping(false);
            setLiveRunStartedAtMs(null);
            setLiveActivity(null);
            setLiveContent("");
            setLiveReasoning(null);
            setLiveToolTrace([]);
            void refreshSessionMessages(msg.sessionId);
            void refreshPendingState();
            void refreshSessionChanges(msg.sessionId);
            break;
          }
          case "run_paused":
          case "run_stopped": {
            if (!msg.sessionId || msg.sessionId !== activeSessionIdRef.current) {
              break;
            }
            lastReasoningStepRef.current = null;
            reasoningStepClosedRef.current = false;
            setSending(false);
            setStopping(false);
            setLiveRunStartedAtMs(null);
            setLiveActivity(null);
            setLiveContent("");
            setLiveReasoning(null);
            setLiveToolTrace([]);
            setDraft("");
            setComposerFocusNonce((n) => n + 1);
            const stopReason = typeof ev.reason === "string" ? ev.reason : "user_stop";
            setPauseHint(
              stopReason === "doom_loop" || sessionModeRef.current === "orchestrator"
                ? "Paused — send a message to guide the main agent"
                : "Stopped — send a message to continue",
            );
            void refreshSessionMessages(msg.sessionId);
            void refreshPendingState();
            void refreshSessionChanges(msg.sessionId);
            break;
          }
          case "error": {
            if (msg.sessionId !== activeSessionIdRef.current) {
              break;
            }
            lastReasoningStepRef.current = null;
            reasoningStepClosedRef.current = false;
            if (
              (ev.code === "local_lane_busy" || ev.code === "local_model_busy") &&
              typeof ev.active_session_id === "string"
            ) {
              setDismissedLocalBusyKey(null);
              setBusyConflict({
                activeSessionId: ev.active_session_id,
                activeSessionTitle:
                  typeof ev.active_session_title === "string"
                    ? ev.active_session_title
                    : null,
                activeRunId: typeof ev.active_run_id === "string" ? ev.active_run_id : "",
                resourcePool:
                  typeof ev.resource_pool === "string" ? ev.resource_pool : "local_gpu",
              });
              if (lastSubmittedDraftRef.current) {
                setDraft(lastSubmittedDraftRef.current);
              }
            } else {
              const detail =
                typeof ev.detail === "string"
                  ? ev.detail
                  : typeof ev.message === "string"
                    ? ev.message
                    : "Agent error";
              setActionError(detail);
            }
            setSending(false);
            setStopping(false);
            setLiveContent("");
            setLiveReasoning(null);
            setLiveToolTrace([]);
            break;
          }
          default:
            break;
        }
      }
    });
  }, [bridge, applySessionSelection, refreshPendingState, refreshSessionMessages]);

  // Close session popover on outside click / Escape.
  useEffect(() => {
    if (!sessionMenuOpen) {
      return;
    }
    const onDown = (event: MouseEvent) => {
      if (sessionMenuRef.current && !sessionMenuRef.current.contains(event.target as Node)) {
        setSessionMenuOpen(false);
      }
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setSessionMenuOpen(false);
      }
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [sessionMenuOpen]);

  const handleSelectProfile = async (nextProfile: string) => {
    setSelectedProfile(nextProfile);
    if (!activeSessionId) {
      return;
    }
    try {
      const updated = await bridge.rpc("patchSession", {
        sessionId: activeSessionId,
        body: { last_model_id: nextProfile },
      });
      setSessions((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleChangeReasoningEffort = async (nextEffort: ThinkingLevel) => {
    setReasoningEffort(nextEffort);
    if (
      !activeSessionId ||
      (nextEffort !== "low" &&
        nextEffort !== "medium" &&
        nextEffort !== "high" &&
        nextEffort !== "xhigh")
    ) {
      return;
    }
    setSessions((prev) =>
      prev.map((s) => (s.id === activeSessionId ? { ...s, reasoning_effort: nextEffort } : s)),
    );
    try {
      const updated = await bridge.rpc("patchSession", {
        sessionId: activeSessionId,
        body: { reasoning_effort: nextEffort },
      });
      setSessions((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleChangeSessionMode = async (nextMode: SessionMode) => {
    setSessionMode(nextMode);
    if (!activeSessionId) {
      return;
    }
    setUpdatingMode(true);
    try {
      const updated = await bridge.rpc("patchSession", {
        sessionId: activeSessionId,
        body: { mode: nextMode },
      });
      setSessions((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setUpdatingMode(false);
    }
  };

  const handleChangeCodingMode = async (nextMode: CodingMode) => {
    if (!workspaceTrusted && nextMode === "code") {
      setActionError("Code mode is locked in Restricted Mode. Trust this workspace to enable edits.");
      return;
    }
    setCodingMode(nextMode);
    if (!activeSessionId) {
      return;
    }
    setUpdatingCodingMode(true);
    try {
      const updated = await bridge.rpc("patchSession", {
        sessionId: activeSessionId,
        body: { coding_mode: nextMode },
      });
      setSessions((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setUpdatingCodingMode(false);
    }
  };

  const handleChangePermissionMode = async (nextMode: PermissionMode) => {
    setPermissionMode(nextMode);
    if (!activeSessionId) {
      return;
    }
    setUpdatingPermissionMode(true);
    try {
      const updated = await bridge.rpc("patchSession", {
        sessionId: activeSessionId,
        body: { permission_mode: nextMode },
      });
      setSessions((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setUpdatingPermissionMode(false);
    }
  };

  const handleChangeAutoApplyEdits = async (enabled: boolean) => {
    if (!workspaceTrusted && enabled) {
      setActionError("Auto-apply edits are locked in Restricted Mode. Trust this workspace first.");
      return;
    }
    setAutoApplyEdits(enabled);
    if (!activeSessionId) {
      return;
    }
    setUpdatingPermissionMode(true);
    try {
      const updated = await bridge.rpc("patchSession", {
        sessionId: activeSessionId,
        body: { auto_apply_edits: enabled },
      });
      setSessions((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setUpdatingPermissionMode(false);
    }
  };


  const handleSyncWorkspace = async () => {
    if (!workspaceFolder || !workspaceExists || syncingWorkspace || !workspaceTrusted) {
      return;
    }
    setSyncingWorkspace(true);
    setActionError(null);
    try {
      const allowed = codingPolicy?.allowed_directories ?? [];
      if (!allowed.includes(workspaceFolder)) {
        const updated = await bridge.rpc("patchCodingPolicy", {
          body: { allowed_directories: [...allowed, workspaceFolder] },
        });
        setCodingPolicy(updated);
      }
      if (activeSessionId) {
        const patched = await bridge.rpc("patchSession", {
          sessionId: activeSessionId,
          body: { workspace_path: workspaceFolder },
        });
        setSessions((prev) => prev.map((s) => (s.id === patched.id ? patched : s)));
      }
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setSyncingWorkspace(false);
    }
  };

  const handleSendMessage = async (
    content: string,
    attachments: string[] = [],
    options?: { activeSkills?: string[]; connectors?: string[] },
  ): Promise<boolean | void> => {
    if (selectedModelUnavailable) {
      setActionError(
        `Saved model "${unavailableSavedModelId}" is unavailable. Pick another model before sending.`,
      );
      return false;
    }
    lastSubmittedDraftRef.current = content;
    setActionError(null);
    const activeSelections = [...selections];
    const activePrompts = [...promptContexts];
    setSelections([]);
    setPromptContexts([]);

    let targetSessionId = activeSessionId;
    if (!targetSessionId) {
      const titleSource = content.trim().split("\n")[0].slice(0, 60) || "IDE Chat";
      const bindWorkspace =
        !workspaceDetached && workspaceFolder && workspaceExists ? workspaceFolder : undefined;
      try {
        const created = await bridge.rpc("createSession", {
          title: titleSource,
          model_profile: webLlmMainActive ? undefined : selectedProfile,
          last_model_id: webLlmMainActive ? "web_llm" : selectedProfile,
          mode: sessionMode,
          coding_mode: !workspaceTrusted && codingMode === "code" ? "plan" : codingMode,
          permission_mode: permissionMode,
          auto_apply_edits: workspaceTrusted ? autoApplyEdits : false,
          reasoning_effort: normalizeSessionReasoningEffort(reasoningEffortRef.current),
          client_source: "ide",
          cwd: bindWorkspace,
          workspace_path: bindWorkspace,
          workspace_trusted: workspaceTrusted,
        });
        setSessions((prev) =>
          prev.some((s) => s.id === created.id) ? prev : [created, ...prev],
        );
        targetSessionId = created.id;
        setActiveSessionId(created.id);
        activeSessionIdRef.current = created.id;
        await bridge.rpc("subscribeSession", { sessionId: created.id }).catch(() => { });
      } catch (err) {
        setSelections(activeSelections);
        setPromptContexts(activePrompts);
        setActionError(err instanceof Error ? err.message : String(err));
        return;
      }
    }

    const outgoingContent = formatSelectionBlock(activeSelections, activePrompts, content);
    const optimisticMsg: MessageResponse = {
      id: `temp_${Date.now()}`,
      session_id: targetSessionId,
      role: "user",
      content: outgoingContent,
      reasoning_content: null,
      tool_calls_json: null,
      attachments,
      created_at: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, optimisticMsg]);
    lastReasoningStepRef.current = null;
    reasoningStepClosedRef.current = false;
    setBusyConflict(null);
    setPauseHint(null);
    setLiveActivity({ phase: "thinking", detail: "", elapsedMs: 0 });
    setSending(true);
    setLiveContent("");
    setLiveReasoning(null);
    setLiveToolTrace([]);

    const thinkingOpts = getModelThinkingOptions(activeModelSummary);
    const currentEff = reasoningEffortRef.current;
    const effectiveEffort =
      currentEff === "low" ||
        currentEff === "medium" ||
        currentEff === "high" ||
        currentEff === "xhigh"
        ? currentEff
        : thinkingOpts.length > 0
          ? reconcileThinkingLevel(activeModelSummary, currentEff)
          : undefined;

    try {
      const res = await bridge.rpc("sendMessage", {
        sessionId: targetSessionId,
        body: {
          content: outgoingContent,
          model_profile: webLlmMainActive ? undefined : selectedProfile,
          ...(effectiveEffort ? { reasoning_effort: effectiveEffort } : {}),
          mode: sessionMode,
          attachments,
          active_skills: options?.activeSkills ?? [],
          connectors: options?.connectors ?? [],
          workspace_trusted: workspaceTrusted,
        },
      });
      if (res.status === "running") {
        // Fire-and-stream: keep live session state open; WS events drive completion.
        return;
      }
      if (res.pending_approvals?.length) {
        const nextPending = res.pending_approvals;
        setPendingApprovals((prev) => {
          const map = new Map(prev.map((a) => [a.id, a]));
          for (const ap of nextPending) {
            map.set(ap.id, ap);
          }
          return [...map.values()];
        });
      }
      await refreshSessionMessages(targetSessionId);
      await refreshPendingState();
      if (
        activeSessionIdRef.current === targetSessionId &&
        (res.status === "completed" ||
          res.status === "awaiting_approval" ||
          res.status === "stopped" ||
          res.status === "paused")
      ) {
        setSending(false);
        setStopping(false);
        setLiveActivity(null);
        setLiveContent("");
        setLiveReasoning(null);
        setLiveToolTrace([]);
      }
    } catch (err) {
      const rpcErr = err as RpcClientError;
      const isBusyErr =
        (rpcErr?.code === "local_lane_busy" || rpcErr?.code === "local_model_busy") &&
        Boolean(rpcErr.active_session_id);
      if (isBusyErr && rpcErr.active_session_id) {
        setMessages((prev) => prev.filter((m) => m.id !== optimisticMsg.id));
        setSelections(activeSelections);
        setPromptContexts(activePrompts);
        setDismissedLocalBusyKey(null);
        setBusyConflict({
          activeSessionId: rpcErr.active_session_id,
          activeSessionTitle: rpcErr.active_session_title ?? null,
          activeRunId: rpcErr.active_run_id ?? "",
          resourcePool: rpcErr.resource_pool ?? "local_gpu",
        });
      } else {
        setActionError(err instanceof Error ? err.message : String(err));
      }
      if (activeSessionIdRef.current === targetSessionId) {
        setSending(false);
        setStopping(false);
        setLiveContent("");
        setLiveReasoning(null);
        setLiveToolTrace([]);
      }
      if (isBusyErr) {
        return false;
      }
    }
  };

  const handleStopRun = async (sessionId?: string) => {
    const target = sessionId ?? activeSessionId;
    if (!target) {
      return;
    }
    setStopping(true);
    try {
      await bridge.rpc("cancelRun", { sessionId: target });
      if (activeSessionIdRef.current === target) {
        setSending(false);
        setStopping(false);
        setLiveActivity(null);
        setLiveContent("");
        setLiveReasoning(null);
        setLiveToolTrace([]);
        setDraft("");
        setComposerFocusNonce((n) => n + 1);
        setPauseHint(
          sessionModeRef.current === "orchestrator"
            ? "Paused — send a message to guide the main agent"
            : "Stopped — send a message to continue",
        );
        void refreshSessionMessages(target);
      }
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
      setStopping(false);
    }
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
    setActionError(null);
    try {
      const res = await bridge.rpc("resolveApproval", {
        approvalId,
        decision,
        approved_by: options?.approved_by ?? "ide_user",
        send_pin: options?.send_pin,
        payload_sha256: options?.payload_sha256,
        feedback: options?.feedback,
      });
      setPendingApprovals((prev) => prev.filter((a) => a.id !== approvalId));
      if (res.status === "running") {
        setSending(true);
        setPauseHint(null);
        setLiveActivity({ phase: "thinking", detail: "", elapsedMs: 0 });
        return;
      }
      if (res.pending_approvals?.length) {
        const nextPending = res.pending_approvals;
        setPendingApprovals((prev) => {
          const map = new Map(prev.map((a) => [a.id, a]));
          for (const ap of nextPending) {
            map.set(ap.id, ap);
          }
          return [...map.values()];
        });
      }
      if (activeSessionIdRef.current) {
        await refreshSessionMessages(activeSessionIdRef.current);
      }
      if (
        res.status === "completed" ||
        res.status === "awaiting_approval" ||
        res.status === "stopped" ||
        res.status === "paused"
      ) {
        setSending(false);
        setStopping(false);
        setLiveActivity(null);
        setLiveContent("");
        setLiveReasoning(null);
        setLiveToolTrace([]);
      }
      await refreshPendingState();
    } catch (err) {
      setSending(false);
      setStopping(false);
      setLiveContent("");
      setLiveReasoning(null);
      setLiveToolTrace([]);
      setActionError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleAcceptChange = async (changeId: string): Promise<CodingChangeActionResponse> => {
    const res = await bridge.rpc("acceptStagedChange", { changeId });
    await refreshPendingState();
    return res;
  };

  const handleRevertChange = async (
    changeId: string,
    opts?: { force?: boolean },
  ): Promise<CodingChangeActionResponse> => {
    const res = await bridge.rpc("revertStagedChange", { changeId, force: opts?.force });
    await refreshPendingState();
    return res;
  };

  const handleAcceptAllChanges = async (): Promise<CodingChangeActionResponse> => {
    const res = await bridge.rpc("acceptAllStagedChanges", { sessionId: activeSessionId });
    await refreshPendingState();
    return res;
  };

  const handleRevertAllChanges = async (opts?: {
    force?: boolean;
  }): Promise<CodingChangeActionResponse> => {
    const res = await bridge.rpc("revertAllStagedChanges", {
      sessionId: activeSessionId,
      force: opts?.force,
    });
    await refreshPendingState();
    return res;
  };

  const handleViewDiff = (change: CodingStagedChange) => {
    void bridge.rpc("openStagedDiff", { change }).catch((err) => {
      setActionError(err instanceof Error ? err.message : String(err));
    });
  };

  const handleOpenChangeDiff = useCallback(
    (filePath: string) => {
      const sid = activeSessionIdRef.current;
      if (!sid) {
        return;
      }
      void bridge.rpc("openChangeDiff", { sessionId: sid, path: filePath }).catch((err) => {
        setActionError(err instanceof Error ? err.message : String(err));
      });
    },
    [bridge],
  );

  const handleKeepChanges = useCallback(
    async (paths?: string[]) => {
      const sid = activeSessionIdRef.current;
      if (!sid) {
        return;
      }
      setChangesBusy(true);
      try {
        await bridge.rpc("keepChanges", { sessionId: sid, paths });
        await refreshSessionChanges(sid);
      } catch (err) {
        setActionError(err instanceof Error ? err.message : String(err));
      } finally {
        setChangesBusy(false);
      }
    },
    [bridge, refreshSessionChanges],
  );

  const handleUndoChanges = useCallback(
    async (paths?: string[]) => {
      const sid = activeSessionIdRef.current;
      if (!sid) {
        return;
      }
      setChangesBusy(true);
      try {
        await bridge.rpc("undoChanges", { sessionId: sid, paths });
        await refreshSessionChanges(sid);
      } catch (err) {
        setActionError(err instanceof Error ? err.message : String(err));
      } finally {
        setChangesBusy(false);
      }
    },
    [bridge, refreshSessionChanges],
  );

  const turnSummariesByMessageId = useMemo(() => {
    const map = new Map<string, TurnDiffSummary>();
    for (const s of turnDiffSummaries) {
      if (s.message_id) {
        map.set(s.message_id, s);
      }
    }
    return map;
  }, [turnDiffSummaries]);

  const effectiveStagedChanges =
    sessionStagedChanges.length > 0 ? sessionStagedChanges : pendingChanges;
  const trayMode: "staged" | "unreviewed" =
    effectiveStagedChanges.length > 0 ? "staged" : "unreviewed";
  const showChangedFilesTray =
    effectiveStagedChanges.length > 0 || unreviewedFiles.length > 0;

  const handleDeleteSession = async (sessionId: string) => {
    locallyDeletedSessionIdsRef.current.add(sessionId);
    try {
      await bridge.rpc("deleteSession", { sessionId });
      setSessions((prev) => prev.filter((s) => s.id !== sessionId));
      if (activeSessionId === sessionId) {
        applySessionSelection(null);
      }
    } catch (err) {
      locallyDeletedSessionIdsRef.current.delete(sessionId);
      const rpcErr = err as RpcClientError;
      if (rpcErr?.status === 404) {
        setSessions((prev) => prev.filter((s) => s.id !== sessionId));
        if (activeSessionId === sessionId) {
          applySessionSelection(null);
        }
        setSessionNotice("That chat was already deleted");
        return;
      }
      setActionError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleOpenFolder = async () => {
    setActionError(null);
    try {
      await bridge.rpc("openFolder", { currentPath: missingWorkspacePath ?? workspaceFolder });
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleRecreateWorkspace = async (targetPath: string) => {
    setActionError(null);
    setRecreatingWorkspace(true);
    try {
      const res = await bridge.rpc("recreateWorkspaceFolder", { path: targetPath });
      setWorkspaceFolder(res.path);
      setWorkspaceExists(true);
      setWorkspaceDetached(false);
      setWorkspaceBranch(res.branch ?? null);
      setDismissedMissingWsPath(null);
      if (activeSessionId) {
        setSessions((prev) =>
          prev.map((s) =>
            s.id === activeSessionId
              ? { ...s, workspace_path: res.path, workspace_exists: true }
              : s,
          ),
        );
      } else {
        setCodingMode(workspaceTrustedRef.current ? "code" : "plan");
      }
      setSessionNotice(`Recreated workspace folder ${basename(res.path)}.`);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setRecreatingWorkspace(false);
    }
  };

  const handleDetachWorkspace = async () => {
    setActionError(null);
    setWorkspaceDetached(true);
    setDismissedMissingWsPath(null);
    setCodingMode("ask");
    if (!activeSessionId) {
      return;
    }
    try {
      const updated = await bridge.rpc("patchSession", {
        sessionId: activeSessionId,
        body: { workspace_path: null, coding_mode: "ask" },
      });
      setSessions((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleToggleSessionMenu = () => {
    setSessionMenuOpen((prev) => {
      const next = !prev;
      if (next) {
        void bridge
          .rpc("listSessions", { limit: 100 })
          .then((fresh) => {
            if (Array.isArray(fresh)) {
              setSessions(fresh);
            }
          })
          .catch(() => {
            /* ignore transient refresh failure */
          });
      }
      return next;
    });
  };

  const timelineEntries = useMemo(() => buildTimelineEntries(messages), [messages]);
  const compactionsByMessageId = useMemo(() => {
    const map = new Map<string, CompactionRecord[]>();
    for (const c of compactions) {
      const existing = map.get(c.compacted_through_message_id) ?? [];
      existing.push(c);
      map.set(c.compacted_through_message_id, existing);
    }
    return map;
  }, [compactions]);

  const unattachedBatches = useMemo(() => {
    const attachedIds = new Set<string>();
    for (const entry of timelineEntries) {
      for (const b of entry.subagentBatches) {
        attachedIds.add(b.id);
      }
    }
    return mergeBatchLists(
      subagentBatches.filter((b) => !attachedIds.has(b.id)),
      [],
    );
  }, [timelineEntries, subagentBatches]);

  const sessionApprovals = useMemo(
    () =>
      activeSessionId
        ? pendingApprovals.filter((a) => !a.session_id || a.session_id === activeSessionId)
        : pendingApprovals,
    [pendingApprovals, activeSessionId],
  );

  const pendingApprovalIdSet = useMemo(
    () => new Set(pendingApprovals.map((a) => a.id)),
    [pendingApprovals],
  );

  const hasStructuredToolTrace = useMemo(
    () => timelineEntries.some((entry) => entry.toolTrace.length > 0),
    [timelineEntries],
  );

  const filteredSessions = useMemo(() => {
    const q = sessionQuery.trim().toLowerCase();
    if (!q) {
      return sessions;
    }
    return sessions.filter((s) => s.title.toLowerCase().includes(q));
  }, [sessions, sessionQuery]);

  const contextChips = useMemo(
    () => [
      ...selections.map((sel) => ({
        id: `sel:${sel.id}`,
        label: `@${sel.displayPath}:${sel.startLine === sel.endLine ? `L${sel.startLine}` : `L${sel.startLine}-L${sel.endLine}`}`,
        title: sel.filePath,
      })),
      ...promptContexts.map((ctx) => ({
        id: `ctx:${ctx.id}`,
        label: ctx.label,
        title: ctx.title,
      })),
    ],
    [selections, promptContexts],
  );

  const extraSlashCommands = useMemo<ExtraSlashCommand[]>(
    () => [
      {
        name: "fix",
        command: "/fix",
        argument_hint: "[instructions]",
        description: "Collect active editor errors/warnings and ask the agent to fix them",
        onExecute: async (args: string) => {
          try {
            const diagCtx = await bridge.rpc("getActiveDiagnostics", {});
            if (!diagCtx) {
              setActionError("No errors or warnings found in the active file.");
              return;
            }
            setPromptContexts((prev) => [...prev, diagCtx]);
            setDraft(args.trim() ? args.trim() : "Please fix these diagnostics.");
          } catch (err) {
            setActionError(err instanceof Error ? err.message : String(err));
          }
        },
      },
    ],
    [bridge],
  );

  const missingWorkspacePath = useMemo(() => {
    if (activeSession?.workspace_path && activeSession.workspace_exists === false) {
      return activeSession.workspace_path;
    }
    if (!workspaceDetached && workspaceFolder && !workspaceExists) {
      return workspaceFolder;
    }
    return null;
  }, [activeSession, workspaceDetached, workspaceFolder, workspaceExists]);

  const effectiveComposerWorkspacePath = useMemo(() => {
    if (missingWorkspacePath || workspaceDetached) {
      return null;
    }
    if (activeSession?.workspace_path) {
      return activeSession.workspace_path;
    }
    return workspaceExists ? workspaceFolder : null;
  }, [activeSession, missingWorkspacePath, workspaceDetached, workspaceExists, workspaceFolder]);

  const showMissingWorkspaceBanner = Boolean(
    missingWorkspacePath && dismissedMissingWsPath !== missingWorkspacePath,
  );

  const workspaceSynced = Boolean(
    !missingWorkspacePath &&
    workspaceFolder &&
    workspaceExists &&
    activeSession?.workspace_path &&
    activeSession.workspace_path === workspaceFolder,
  );

  const activeRunSessionIds = useMemo(() => {
    const ids = new Set<string>();
    for (const run of activeRuns) {
      if (run.status === "running") {
        ids.add(run.session_id);
      }
    }
    if (sending && activeSessionId) {
      ids.add(activeSessionId);
    }
    return ids;
  }, [activeRuns, activeSessionId, sending]);

  const effectiveLocalBusyNotice = useMemo(() => {
    if (currentModelPool !== "local") {
      return null;
    }
    const otherLocal = activeRuns.find(
      (r) =>
        r.status === "running" &&
        r.resource_pool === "local_gpu" &&
        r.session_id !== activeSessionId,
    );
    const activeId =
      otherLocal?.session_id ??
      (busyConflict &&
      busyConflict.resourcePool === "local_gpu" &&
      busyConflict.activeSessionId !== activeSessionId
        ? busyConflict.activeSessionId
        : null);
    if (!activeId) {
      return null;
    }
    const runId = otherLocal?.run_id ?? busyConflict?.activeRunId ?? null;
    const key = runId || activeId;
    if (dismissedLocalBusyKey && dismissedLocalBusyKey === key) {
      return null;
    }
    const title =
      otherLocal?.session_title ??
      busyConflict?.activeSessionTitle ??
      sessions.find((s) => s.id === activeId)?.title ??
      null;
    return { activeSessionId: activeId, activeSessionTitle: title, activeRunId: runId };
  }, [activeRuns, activeSessionId, busyConflict, currentModelPool, dismissedLocalBusyKey, sessions]);

  const sameWorkspaceWarning = useMemo(() => {
    const match = findConcurrentWorkspaceRun(
      activeRuns,
      activeSessionId,
      effectiveComposerWorkspacePath,
    );
    if (!match || (dismissedWsRunId && dismissedWsRunId === match.run_id)) {
      return null;
    }
    return {
      activeSessionId: match.session_id,
      activeSessionTitle:
        match.session_title ?? sessions.find((s) => s.id === match.session_id)?.title ?? null,
      activeRunId: match.run_id,
    };
  }, [activeRuns, activeSessionId, dismissedWsRunId, effectiveComposerWorkspacePath, sessions]);

  const statusDotClass = daemonError
    ? "ide-status-dot is-err"
    : health?.llm_reachable
      ? "ide-status-dot is-ok"
      : "ide-status-dot is-warn";

  const statusTitle = daemonError
    ? `IPC unreachable (${socketPath}): ${daemonError}`
    : health?.llm_reachable
      ? `Connected via SO_PEERCRED · LLM OK · WS ${wsState}`
      : `Connected via SO_PEERCRED · LLM unreachable · WS ${wsState}`;

  return (
    <div className="ide-agent-shell">
      <header className="ide-topbar" ref={sessionMenuRef}>
        <div className="ide-topbar-left">
          <button
            type="button"
            className="ide-session-trigger"
            aria-haspopup="listbox"
            aria-expanded={sessionMenuOpen}
            onClick={handleToggleSessionMenu}
          >
            <span className="ide-session-trigger-title">
              {activeSession ? activeSession.title : "New Chat"}
            </span>
            <ChevronDown size={13} aria-hidden="true" />
          </button>
          {activeSession?.client_source === "ide" && (
            <span className="pill pill-client-source">IDE</span>
          )}
        </div>

        <div className="ide-topbar-right">
          {(missingWorkspacePath || workspaceFolder) && (
            <button
              type="button"
              className={`ide-ws-chip ${missingWorkspacePath ? "is-missing" : workspaceSynced ? "is-synced" : ""}`}
              disabled={syncingWorkspace || Boolean(daemonError)}
              title={
                missingWorkspacePath
                  ? `Workspace missing on disk: ${missingWorkspacePath}`
                  : workspaceSynced
                    ? `Session workspace bound: ${workspaceFolder} (click to open another folder)`
                    : `Click to bind this session and allow ${workspaceFolder}`
              }
              onClick={() => {
                if (missingWorkspacePath) {
                  setDismissedMissingWsPath(null);
                  return;
                }
                if (workspaceSynced) {
                  void handleOpenFolder();
                  return;
                }
                void handleSyncWorkspace();
              }}
            >
              <FolderGit2 size={11} aria-hidden="true" />
              <span>
                {missingWorkspacePath
                  ? `${basename(missingWorkspacePath)} (missing)`
                  : basename(workspaceFolder!)}
              </span>
            </button>
          )}
          <span className={statusDotClass} title={statusTitle} aria-label={statusTitle} />
          <button
            type="button"
            className="ide-icon-btn"
            aria-label="Refresh daemon state"
            title="Refresh"
            onClick={() => void loadBootstrap()}
          >
            <RefreshCw size={13} aria-hidden="true" />
          </button>
        </div>

        {sessionMenuOpen && (
          <div className="ide-session-popover" role="dialog" aria-label="Switch agent session">
            <div className="ide-session-popover-search">
              <input
                type="search"
                aria-label="Search sessions"
                placeholder="Search chats..."
                value={sessionQuery}
                onChange={(e) => setSessionQuery(e.target.value)}
              />
            </div>
            <div className="ide-session-popover-list" role="listbox">
              {filteredSessions.length === 0 ? (
                <div className="ide-session-empty">
                  {bootstrapping ? "Loading sessions..." : "No chats found."}
                </div>
              ) : (
                filteredSessions.map((session) => {
                  const isActive = session.id === activeSessionId;
                  const isRunning = activeRunSessionIds.has(session.id);
                  return (
                    <div
                      key={session.id}
                      className={`ide-session-row ${isActive ? "is-active" : ""}`}
                    >
                      <button
                        type="button"
                        role="option"
                        aria-selected={isActive}
                        className="ide-session-row-main"
                        onClick={() => {
                          applySessionSelection(session);
                          setSessionMenuOpen(false);
                        }}
                      >
                        <span className="ide-session-row-title">{session.title}</span>
                        {isRunning && (
                          <span
                            className="session-run-dot"
                            role="status"
                            aria-label="Running"
                            title="Running"
                          />
                        )}
                        {session.client_source === "ide" && (
                          <span className="pill pill-client-source">IDE</span>
                        )}
                        {session.client_source === "telegram" && (
                          <span className="pill pill-client-source">TG</span>
                        )}
                      </button>
                      <button
                        type="button"
                        className="ide-icon-btn"
                        aria-label={`Delete chat ${session.title}`}
                        title="Delete chat"
                        onClick={() => void handleDeleteSession(session.id)}
                      >
                        <Trash2 size={12} aria-hidden="true" />
                      </button>
                    </div>
                  );
                })
              )}
            </div>
          </div>
        )}
      </header>

      <main className="chat-workspace">
        {(!workspaceTrusted ||
          wsState === "reconnecting" ||
          showMissingWorkspaceBanner ||
          sameWorkspaceWarning ||
          workspaceWarning ||
          sessionNotice ||
          daemonError ||
          unavailableSavedModelId ||
          effectiveLocalBusyNotice ||
          connectorWarnings.length > 0 ||
          actionError) && (
            <div className="chat-banners-stack">
              <div className="chat-banners-inner">
                {sameWorkspaceWarning && (
                  <SameWorkspaceWarningBanner
                    activeSessionId={sameWorkspaceWarning.activeSessionId}
                    activeSessionTitle={sameWorkspaceWarning.activeSessionTitle}
                    onOpenChat={(targetId) => {
                      const target = sessions.find((s) => s.id === targetId);
                      if (target) {
                        applySessionSelection(target);
                      }
                    }}
                    onDismiss={() => setDismissedWsRunId(sameWorkspaceWarning.activeRunId)}
                  />
                )}
                {wsState === "reconnecting" && (
                  <div className="ws-reconnecting-banner" role="status" aria-live="polite">
                    <span className="composer-live-dot" aria-hidden="true" />
                    <span>Connection interrupted — Reconnecting…</span>
                  </div>
                )}
                {showMissingWorkspaceBanner && missingWorkspacePath && (
                  <div
                    className="ide-missing-ws-banner"
                    role="region"
                    aria-label="Missing workspace folder"
                  >
                    <div className="ide-missing-ws-copy">
                      <AlertTriangle size={14} aria-hidden="true" />
                      <span>
                        Workspace folder <code>{missingWorkspacePath}</code> no longer exists on disk.
                      </span>
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        aria-label="Dismiss missing workspace banner"
                        onClick={() => setDismissedMissingWsPath(missingWorkspacePath)}
                      >
                        ×
                      </button>
                    </div>
                    <div className="ide-missing-ws-actions">
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        onClick={() => void handleOpenFolder()}
                      >
                        Open Folder…
                      </button>
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        disabled={recreatingWorkspace}
                        onClick={() => void handleRecreateWorkspace(missingWorkspacePath)}
                      >
                        {recreatingWorkspace ? "Recreating…" : "Recreate Folder"}
                      </button>
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        onClick={() => void handleDetachWorkspace()}
                      >
                        Detach Workspace
                      </button>
                    </div>
                  </div>
                )}
                {sessionNotice && (
                  <div className="ide-notice-banner" role="status">
                    <span>{sessionNotice}</span>
                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      aria-label="Dismiss notice"
                      onClick={() => setSessionNotice(null)}
                    >
                      ×
                    </button>
                  </div>
                )}
                {!workspaceTrusted && (
                  <div className="ide-trust-banner" role="region" aria-label="Workspace Restricted Mode">
                    <div className="ide-trust-banner-copy">
                      <ShieldAlert size={14} aria-hidden="true" />
                      <span>
                        Restricted Mode: read-only <strong>Ask</strong> / <strong>Plan</strong> active.
                      </span>
                    </div>
                    <button
                      type="button"
                      className="ide-trust-banner-btn"
                      onClick={() => void bridge.rpc("manageWorkspaceTrust", {})}
                    >
                      Manage Trust
                    </button>
                  </div>
                )}
                {workspaceWarning && (
                  <div className="ide-warn-banner" role="status">
                    <span>{workspaceWarning}</span>
                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      aria-label="Dismiss workspace warning"
                      onClick={() => setWorkspaceWarning(null)}
                    >
                      ×
                    </button>
                  </div>
                )}
                {daemonError && (
                  <div className="chat-unavailable-banner" role="alert">
                    <AlertTriangle size={14} aria-hidden="true" />
                    <span>
                      Daemon IPC unreachable{socketPath ? ` (${socketPath})` : ""}: {daemonError}
                    </span>
                  </div>
                )}
                {unavailableSavedModelId && (
                  <div className="chat-unavailable-banner" role="alert">
                    <AlertTriangle size={14} aria-hidden="true" />
                    <span>
                      Saved model <code>{unavailableSavedModelId}</code> is unavailable. Select
                      another model below to continue.
                    </span>
                  </div>
                )}
                {effectiveLocalBusyNotice && (
                  <LocalLaneBusyBanner
                    activeSessionId={effectiveLocalBusyNotice.activeSessionId}
                    activeSessionTitle={effectiveLocalBusyNotice.activeSessionTitle}
                    onOpenRunningChat={(targetId) => {
                      const target = sessions.find((s) => s.id === targetId);
                      if (target) {
                        applySessionSelection(target);
                      }
                      setBusyConflict(null);
                    }}
                    onDismiss={() =>
                      setDismissedLocalBusyKey(
                        effectiveLocalBusyNotice.activeRunId ||
                          effectiveLocalBusyNotice.activeSessionId,
                      )
                    }
                  />
                )}
                {connectorWarnings.length > 0 && (
                  <div className="ide-warn-banner" role="status">
                    <span>{connectorWarnings.join(" · ")}</span>
                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      aria-label="Dismiss connector warning"
                      onClick={() => setConnectorWarnings([])}
                    >
                      ×
                    </button>
                  </div>
                )}
                {actionError && (
                  <div className="ide-error-banner" role="alert">
                    <span>{actionError}</span>
                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      aria-label="Dismiss error"
                      onClick={() => setActionError(null)}
                    >
                      ×
                    </button>
                  </div>
                )}
              </div>
            </div>
          )}

        <MessageList
          activeSessionId={activeSessionId}
          timelineEntries={timelineEntries}
          compactionsByMessageId={compactionsByMessageId}
          editingMessageId={editingMessageId}
          onStartEditMessage={setEditingMessageId}
          onCancelEditMessage={() => setEditingMessageId(null)}
          actionLocked={sending || Boolean(daemonError)}
          sending={sending}
          liveContent={liveContent}
          liveReasoning={liveReasoning}
          liveToolTrace={liveToolTrace}
          liveBrowserRun={liveBrowserRun}
          browserRunBusy={null}
          unattachedBatches={unattachedBatches}
          hasStructuredToolTrace={hasStructuredToolTrace}
          toolEvents={toolEvents}
          pendingChanges={[]}
          checkpoints={[]}
          turnSummariesByMessageId={turnSummariesByMessageId}
          onReviewTurnDiff={(_summary: TurnDiffSummary, file?: TurnDiffFileItem) => {
            const target = file?.path ?? file?.rel_path ?? _summary.files[0]?.path;
            if (target) {
              handleOpenChangeDiff(target);
            }
          }}
          liveRunStartedAtMs={liveRunStartedAtMs}
          liveActivityLabel={formatLiveStatusLabel(liveActivity)}
          pendingApprovals={sessionApprovals}
          pendingApprovalIdSet={pendingApprovalIdSet}
          onResolveApproval={handleResolveApproval}
          onReviewApproval={(id) => {
            setFocusedApprovalId(id);
            setFocusRequestNonce((n) => n + 1);
            approvalDeckRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
          }}
          focusedApprovalId={focusedApprovalId}
          focusRequestNonce={focusRequestNonce}
          approvalDeckRef={approvalDeckRef}
          onFetchAttachmentPreview={async () => ""}
          welcomeTitle="Where should we pick up?"
          welcomeSubtitle=""
          welcomeCompact={true}
        />

        {showChangedFilesTray && (
          <div className="ide-changes-tray-dock">
            <ChangedFilesTray
              mode={trayMode}
              unreviewedFiles={unreviewedFiles}
              stagedChanges={effectiveStagedChanges}
              busy={changesBusy}
              onOpenFile={(item: TrayFileItem) => {
                if (item.source === "staged" && item.change_id) {
                  const found = effectiveStagedChanges.find((c) => c.change_id === item.change_id);
                  if (found) {
                    handleViewDiff(found);
                    return;
                  }
                }
                handleOpenChangeDiff(item.path);
              }}
              onUndoFile={(item: TrayFileItem) => handleUndoChanges([item.path])}
              onKeepFile={(item: TrayFileItem) => handleKeepChanges([item.path])}
              onUndoAll={() => handleUndoChanges()}
              onKeepAll={() => handleKeepChanges()}
              onRejectFile={async (changeId: string) => {
                setChangesBusy(true);
                try {
                  await handleRevertChange(changeId);
                  if (activeSessionId) {
                    await refreshSessionChanges(activeSessionId);
                  }
                } finally {
                  setChangesBusy(false);
                }
              }}
              onAcceptFile={async (changeId: string) => {
                setChangesBusy(true);
                try {
                  await handleAcceptChange(changeId);
                  if (activeSessionId) {
                    await refreshSessionChanges(activeSessionId);
                  }
                } finally {
                  setChangesBusy(false);
                }
              }}
              onRejectAll={async () => {
                setChangesBusy(true);
                try {
                  await handleRevertAllChanges();
                  if (activeSessionId) {
                    await refreshSessionChanges(activeSessionId);
                  }
                } finally {
                  setChangesBusy(false);
                }
              }}
              onAcceptAll={async () => {
                setChangesBusy(true);
                try {
                  await handleAcceptAllChanges();
                  if (activeSessionId) {
                    await refreshSessionChanges(activeSessionId);
                  }
                } finally {
                  setChangesBusy(false);
                }
              }}
            />
          </div>
        )}

        <ChatComposer
          draft={draft}
          onChangeDraft={setDraft}
          sessionMode={sessionMode}
          updatingMode={updatingMode}
          onChangeSessionMode={handleChangeSessionMode}
          codingMode={codingMode}
          updatingCodingMode={updatingCodingMode}
          onChangeCodingMode={handleChangeCodingMode}
          permissionMode={permissionMode}
          updatingPermissionMode={updatingPermissionMode}
          onChangePermissionMode={handleChangePermissionMode}
          autoApplyEdits={autoApplyEdits}
          onChangeAutoApplyEdits={handleChangeAutoApplyEdits}
          restrictCodeMode={!workspaceTrusted}
          restrictAutoApply={!workspaceTrusted}
          workspacePath={effectiveComposerWorkspacePath}
          workspaceBranch={effectiveComposerWorkspacePath ? workspaceBranch : null}
          agentsMd={agentsMd}
          workspaceWarnings={workspaceSkillWarnings}
          onNewChat={() => {
            applySessionSelection(null);
            setSessionMenuOpen(false);
          }}
          onCompactSession={async () => {
            if (!activeSessionId) {
              return;
            }
            await bridge.rpc("compactSession", {
              sessionId: activeSessionId,
              modelProfile: selectedProfile,
            });
            await refreshSessionMessages(activeSessionId);
          }}
          models={models}
          selectedProfile={selectedProfile}
          onSelectProfile={(profile) => void handleSelectProfile(profile)}
          selectedModelUnavailable={selectedModelUnavailable}
          webLlmMainActive={webLlmMainActive}
          onSelectWebLlmMain={setWebLlmMainActive}
          reasoningEffort={reasoningEffort}
          onChangeReasoningEffort={(effort) => void handleChangeReasoningEffort(effort)}
          enableDictation={false}
          sending={sending}
          stopping={stopping}
          localGpuLocked={Boolean(daemonError)}
          currentModelPool={currentModelPool}
          onStopRun={handleStopRun}
          onSendMessage={handleSendMessage}
          onUploadImage={(payload) => bridge.rpc("uploadImage", { body: payload })}
          workspaceAttachments={[]}
          workspaceRepos={[]}
          onOpenCloneModal={() => { }}
          availableSkills={availableSkills}
          connectors={connectors}
          slashCommands={slashCommands}
          extraSlashCommands={extraSlashCommands}
          pinnedSkills={activeSession?.pinned_skills ?? []}
          webLlmStatus={webLlmStatus}
          visionOpen={false}
          onToggleVision={() => { }}
          contextChips={contextChips}
          onRemoveContextChip={(id) => {
            if (id.startsWith("sel:")) {
              const rawId = id.slice(4);
              setSelections((prev) => prev.filter((s) => s.id !== rawId));
            } else if (id.startsWith("ctx:")) {
              const rawId = id.slice(4);
              setPromptContexts((prev) => prev.filter((c) => c.id !== rawId));
            }
          }}
          focusNonce={composerFocusNonce}
          pauseHint={pauseHint}
          onDismissPauseHint={() => setPauseHint(null)}
          liveStatusLabel={formatLiveStatusLabel(liveActivity)}
        />
      </main>
    </div>
  );
}
