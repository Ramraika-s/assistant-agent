import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ChevronDown,
  FolderGit2,
  Plus,
  RefreshCw,
  ShieldAlert,
  Trash2,
} from "lucide-react";

import {
  buildTimelineEntries,
  ChatComposer,
  mergeBatchLists,
  MessageList,
  type ApprovalDecision,
  type ApprovalResponse,
  type CheckpointRecord,
  type CheckpointRestoreResult,
  type CodingChangeActionResponse,
  type CodingMode,
  type CodingPolicyResponse,
  type CodingStagedChange,
  type CompactionRecord,
  type ExtraSlashCommand,
  type HealthResponse,
  type MessageResponse,
  type ModelProfileSummary,
  type PermissionMode,
  type SessionMode,
  type SessionResponse,
  type SessionWsEvent,
  type SubagentBatchResponse,
  type ThinkingLevel,
  type ToolEventResponse,
  type ToolTraceItem,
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

export function AgentPanelApp({ bridge: propBridge }: AgentPanelAppProps) {
  const bridge = useMemo(() => propBridge ?? createVsCodeHostBridge(), [propBridge]);

  const [bootstrapping, setBootstrapping] = useState(true);
  const [socketPath, setSocketPath] = useState("");
  const [workspaceFolder, setWorkspaceFolder] = useState<string | null>(null);
  const [workspaceBranch, setWorkspaceBranch] = useState<string | null>(null);
  const [workspaceTrusted, setWorkspaceTrusted] = useState(true);
  const [workspaceWarning, setWorkspaceWarning] = useState<string | null>(null);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [daemonError, setDaemonError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [wsState, setWsState] = useState<"connected" | "reconnecting" | "disconnected">(
    "disconnected",
  );

  const [models, setModels] = useState<ModelProfileSummary[]>([]);
  const [sessions, setSessions] = useState<SessionResponse[]>([]);
  const [codingPolicy, setCodingPolicy] = useState<CodingPolicyResponse | null>(null);
  const [pendingApprovals, setPendingApprovals] = useState<ApprovalResponse[]>([]);
  const [pendingChanges, setPendingChanges] = useState<CodingStagedChange[]>([]);

  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<MessageResponse[]>([]);
  const [subagentBatches, setSubagentBatches] = useState<SubagentBatchResponse[]>([]);
  const [compactions] = useState<CompactionRecord[]>([]);

  const [selectedProfile, setSelectedProfile] = useState<string>("primary");
  const [sessionMode, setSessionMode] = useState<SessionMode>("solo");
  const [codingMode, setCodingMode] = useState<CodingMode>("plan");
  const [permissionMode, setPermissionMode] = useState<PermissionMode>("request_review");
  const [autoApplyEdits, setAutoApplyEdits] = useState(false);
  const [reasoningEffort, setReasoningEffort] = useState<ThinkingLevel>("medium");
  const [updatingMode, setUpdatingMode] = useState(false);
  const [updatingCodingMode, setUpdatingCodingMode] = useState(false);
  const [updatingPermissionMode, setUpdatingPermissionMode] = useState(false);
  const [webLlmMainActive, setWebLlmMainActive] = useState(false);
  const [checkpoints, setCheckpoints] = useState<CheckpointRecord[]>([]);

  const [draft, setDraft] = useState("");
  const [selections, setSelections] = useState<EditorSelectionContext[]>([]);
  const [promptContexts, setPromptContexts] = useState<PromptContextPayload[]>([]);
  const [sending, setSending] = useState(false);
  const [stopping, setStopping] = useState(false);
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

  const refreshSessionMessages = useCallback(
    async (sessionId: string) => {
      try {
        const [msgs, subagentsResp, cps] = await Promise.all([
          bridge.rpc("getMessages", { sessionId }),
          bridge.rpc("getSessionSubagents", { sessionId }).catch(() => ({
            session_id: sessionId,
            batches: [],
          })),
          bridge.rpc("listCheckpoints", { sessionId }).catch(() => [] as CheckpointRecord[]),
        ]);
        if (activeSessionIdRef.current !== sessionId) {
          return;
        }
        setMessages(msgs);
        setSubagentBatches(subagentsResp.batches ?? []);
        setCheckpoints(Array.isArray(cps) ? cps : []);
      } catch (err) {
        if (activeSessionIdRef.current === sessionId) {
          setActionError(err instanceof Error ? err.message : String(err));
        }
      }
    },
    [bridge],
  );

  const applySessionSelection = useCallback(
    (session: SessionResponse | null) => {
      setLiveContent("");
      setLiveReasoning(null);
      setLiveToolTrace([]);
      setToolEvents([]);
      setSending(false);
      setActionError(null);
      setEditingMessageId(null);

      if (!session) {
        setActiveSessionId(null);
        setMessages([]);
        setSubagentBatches([]);
        setCheckpoints([]);
        return;
      }

      setActiveSessionId(session.id);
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
      setSocketPath(data.socketPath);
      setWorkspaceFolder(data.workspaceFolder);
      setWorkspaceBranch(data.workspaceBranch ?? null);
      setWorkspaceTrusted(trusted);
      setWorkspaceWarning(data.workspaceWarning ?? null);
      setHealth(data.health);
      setDaemonError(data.healthError);
      setModels(data.models);
      setSessions(data.sessions);
      setCodingPolicy(data.codingPolicy);
      if (data.codingPolicy?.default_coding_mode) {
        setCodingMode(
          !trusted && data.codingPolicy.default_coding_mode === "code"
            ? "plan"
            : data.codingPolicy.default_coding_mode,
        );
      }
      if (data.codingPolicy?.default_permission_mode) {
        setPermissionMode(data.codingPolicy.default_permission_mode);
      }
      if (typeof data.codingPolicy?.default_auto_apply_edits === "boolean") {
        setAutoApplyEdits(trusted ? data.codingPolicy.default_auto_apply_edits : false);
      }
      setPendingApprovals(data.pendingApprovals);
      setPendingChanges(data.pendingChanges);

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

  // Subscribe to active session WS via extension host.
  useEffect(() => {
    void bridge.rpc("subscribeSession", { sessionId: activeSessionId }).catch(() => {
      /* ignore */
    });
    if (activeSessionId) {
      void refreshSessionMessages(activeSessionId);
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
        running: sending,
        stagedCount: pendingChanges.length,
        approvalCount: pendingApprovals.length,
      })
      .catch(() => {});
  }, [bridge, bootstrapping, daemonError, sending, pendingChanges.length, pendingApprovals.length]);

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
      .catch(() => {});
  }, [bridge, bootstrapping, activeSessionId, selectedProfile, selectedModelUnavailable]);

  // Handle host push messages (WS events, workspace changes, sendSelection, prompt context, newChat).
  useEffect(() => {
    return bridge.onHostMessage((msg: HostToWebviewMessage) => {
      if (msg.type === "workspace_folder") {
        setWorkspaceFolder(msg.path);
        if (msg.branch !== undefined) {
          setWorkspaceBranch(msg.branch ?? null);
        }
        return;
      }
      if (msg.type === "workspace_branch") {
        setWorkspaceBranch(msg.branch);
        return;
      }
      if (msg.type === "workspace_trust") {
        setWorkspaceTrusted(msg.trusted);
        if (!msg.trusted) {
          setCodingMode((prev) => (prev === "code" ? "plan" : prev));
          setAutoApplyEdits(false);
        }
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
        return;
      }
      if (msg.type === "ws_event") {
        const ev = msg.event as SessionWsEvent & { type: string; [key: string]: unknown };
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
            }
            break;
          }
          case "approval_required": {
            const approval = ev.approval as ApprovalResponse | undefined;
            if (approval?.id) {
              setPendingApprovals((prev) =>
                prev.some((a) => a.id === approval.id) ? prev : [...prev, approval],
              );
            } else {
              void refreshPendingState();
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
              .catch(() => {});
            break;
          }
          case "checkpoint_created":
          case "checkpoint_restored": {
            if (activeSessionIdRef.current) {
              void bridge
                .rpc("listCheckpoints", { sessionId: activeSessionIdRef.current })
                .then((cps) => setCheckpoints(Array.isArray(cps) ? cps : []))
                .catch(() => {});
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
            setSending(true);
            setLiveContent("");
            setLiveReasoning(null);
            setLiveToolTrace([]);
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
              setLiveReasoning((prev) => (prev ?? "") + text);
            }
            break;
          }
          case "reasoning_done": {
            if (msg.sessionId !== activeSessionIdRef.current) {
              break;
            }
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
          case "assistant_message":
          case "run_stopped": {
            if (msg.sessionId !== activeSessionIdRef.current) {
              break;
            }
            setSending(false);
            setStopping(false);
            setLiveContent("");
            setLiveReasoning(null);
            setLiveToolTrace([]);
            void refreshSessionMessages(msg.sessionId);
            void refreshPendingState();
            break;
          }
          case "error": {
            if (msg.sessionId !== activeSessionIdRef.current) {
              break;
            }
            const detail =
              typeof ev.detail === "string"
                ? ev.detail
                : typeof ev.message === "string"
                  ? ev.message
                  : "Agent error";
            setActionError(detail);
            setSending(false);
            setStopping(false);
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

  const handleRestoreCheckpoint = async (
    turnId: string,
    opts?: { force?: boolean },
  ): Promise<CheckpointRestoreResult> => {
    if (!activeSessionId) {
      throw new Error("No active session.");
    }
    try {
      const res = await bridge.rpc("restoreCheckpoint", {
        turnId,
        sessionId: activeSessionId,
        force: Boolean(opts?.force),
      });
      const updatedCps = await bridge
        .rpc("listCheckpoints", { sessionId: activeSessionId })
        .catch(() => [] as CheckpointRecord[]);
      setCheckpoints(Array.isArray(updatedCps) ? updatedCps : []);
      return res;
    } catch (err) {
      const rpcErr = err as RpcClientError;
      if (rpcErr?.status === 409) {
        return {
          conflict: true,
          detail: {
            message: rpcErr.message,
            drifted_files: rpcErr.drifted_files ?? [],
          },
        };
      }
      throw err;
    }
  };

  const handleSyncWorkspace = async () => {
    if (!workspaceFolder || syncingWorkspace || !workspaceTrusted) {
      return;
    }
    setSyncingWorkspace(true);
    setActionError(null);
    try {
      const updated = await bridge.rpc("patchCodingPolicy", {
        body: { active_workspace: workspaceFolder },
      });
      setCodingPolicy(updated);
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
  ) => {
    if (selectedModelUnavailable) {
      setActionError(
        `Saved model "${unavailableSavedModelId}" is unavailable. Pick another model before sending.`,
      );
      return;
    }
    setActionError(null);
    const activeSelections = [...selections];
    const activePrompts = [...promptContexts];
    setSelections([]);
    setPromptContexts([]);

    let targetSessionId = activeSessionId;
    if (!targetSessionId) {
      const titleSource = content.trim().split("\n")[0].slice(0, 60) || "IDE Chat";
      try {
        const created = await bridge.rpc("createSession", {
          title: titleSource,
          model_profile: webLlmMainActive ? undefined : selectedProfile,
          last_model_id: webLlmMainActive ? "web_llm" : selectedProfile,
          mode: sessionMode,
          coding_mode: !workspaceTrusted && codingMode === "code" ? "plan" : codingMode,
          permission_mode: permissionMode,
          auto_apply_edits: workspaceTrusted ? autoApplyEdits : false,
          client_source: "ide",
          cwd: workspaceFolder ?? undefined,
          workspace_path: workspaceFolder ?? undefined,
        });
        setSessions((prev) =>
          prev.some((s) => s.id === created.id) ? prev : [created, ...prev],
        );
        targetSessionId = created.id;
        setActiveSessionId(created.id);
        activeSessionIdRef.current = created.id;
        await bridge.rpc("subscribeSession", { sessionId: created.id }).catch(() => {});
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
    setSending(true);
    setLiveContent("");
    setLiveReasoning(null);
    setLiveToolTrace([]);

    try {
      const res = await bridge.rpc("sendMessage", {
        sessionId: targetSessionId,
        body: {
          content: outgoingContent,
          model_profile: webLlmMainActive ? undefined : selectedProfile,
          reasoning_effort: reasoningEffort,
          mode: sessionMode,
          coding_mode: codingMode,
          attachments,
          active_skills: options?.activeSkills ?? [],
          connectors: options?.connectors ?? [],
        },
      });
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
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setSending(false);
      setStopping(false);
      setLiveContent("");
      setLiveReasoning(null);
      setLiveToolTrace([]);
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
      await refreshPendingState();
    } catch (err) {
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

  const handleDeleteSession = async (sessionId: string) => {
    try {
      await bridge.rpc("deleteSession", { sessionId });
      setSessions((prev) => prev.filter((s) => s.id !== sessionId));
      if (activeSessionId === sessionId) {
        applySessionSelection(null);
      }
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    }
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

  const handleViewCheckpointDiff = useCallback(
    (filePath: string) => {
      void bridge.rpc("openCheckpointDiff", { filePath }).catch((err) => {
        setActionError(err instanceof Error ? err.message : String(err));
      });
    },
    [bridge],
  );

  const workspaceSynced = Boolean(
    workspaceFolder &&
      codingPolicy?.active_workspace &&
      codingPolicy.active_workspace === workspaceFolder,
  );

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
            onClick={() => setSessionMenuOpen((prev) => !prev)}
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
          {workspaceFolder && (
            <button
              type="button"
              className={`ide-ws-chip ${workspaceSynced ? "is-synced" : ""}`}
              disabled={syncingWorkspace || Boolean(daemonError)}
              title={
                workspaceSynced
                  ? `Active daemon workspace: ${workspaceFolder}`
                  : `Click to set daemon active workspace to ${workspaceFolder}`
              }
              onClick={() => void handleSyncWorkspace()}
            >
              <FolderGit2 size={11} aria-hidden="true" />
              <span>{basename(workspaceFolder)}</span>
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
          <button
            type="button"
            className="ide-icon-btn"
            aria-label="New agent chat"
            title="New Agent Chat"
            onClick={() => {
              applySessionSelection(null);
              setSessionMenuOpen(false);
            }}
          >
            <Plus size={14} aria-hidden="true" />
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
        {(!workspaceTrusted || workspaceWarning || daemonError || unavailableSavedModelId || actionError) && (
          <div className="chat-banners-stack">
            <div className="chat-banners-inner">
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
          liveBrowserRun={null}
          browserRunBusy={null}
          unattachedBatches={unattachedBatches}
          hasStructuredToolTrace={hasStructuredToolTrace}
          toolEvents={toolEvents}
          pendingChanges={pendingChanges}
          onAcceptChange={handleAcceptChange}
          onRevertChange={handleRevertChange}
          onAcceptAllChanges={handleAcceptAllChanges}
          onRevertAllChanges={handleRevertAllChanges}
          onViewDiffChange={handleViewDiff}
          checkpoints={checkpoints}
          onRestoreCheckpoint={handleRestoreCheckpoint}
          onViewCheckpointDiff={handleViewCheckpointDiff}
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
          workspacePath={workspaceFolder}
          workspaceBranch={workspaceBranch}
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
          onChangeReasoningEffort={setReasoningEffort}
          sending={sending}
          stopping={stopping}
          localGpuLocked={Boolean(daemonError)}
          currentModelPool={currentModelPool}
          onStopRun={handleStopRun}
          onSendMessage={handleSendMessage}
          onUploadImage={(payload) => bridge.rpc("uploadImage", { body: payload })}
          workspaceAttachments={[]}
          workspaceRepos={[]}
          onOpenCloneModal={() => {}}
          availableSkills={[]}
          connectors={[]}
          slashCommands={[]}
          extraSlashCommands={extraSlashCommands}
          pinnedSkills={[]}
          webLlmStatus={null}
          visionOpen={false}
          onToggleVision={() => {}}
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
        />
      </main>
    </div>
  );
}
