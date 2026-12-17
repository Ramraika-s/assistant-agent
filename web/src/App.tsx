import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { ActivityView } from "./components/ActivityView";
import { ConsoleView } from "./components/ConsoleView";
import { McpsView } from "./components/McpsView";
import { OperationsView } from "./components/OperationsView";
import { ProfileView } from "./components/ProfileView";
import { SettingsView } from "./components/SettingsView";
import { Sidebar } from "./components/Sidebar";
import { SkillsView } from "./components/SkillsView";
import { StatusBar, type ActiveView } from "./components/StatusBar";
import { SystemView } from "./components/SystemView";
import { DaemonApiClient, DaemonApiError } from "./lib/api";
import type {
  ApprovalResponse,
  CloneWorkspaceRepoRequest,
  CompactionRecord,
  ConnectorItem,
  ContextUsage,
  HealthResponse,
  MessageResponse,
  ModelProfileSummary,
  SessionResponse,
  SessionWsEvent,
  SkillSummaryResponse,
  SlashCommandItem,
  ThinkingLevel,
  ToolEventResponse,
  ToolTraceItem,
  UploadImageRequest,
  UserProfileResponse,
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
  const [messages, setMessages] = useState<MessageResponse[]>([]);
  const [toolEvents, setToolEvents] = useState<ToolEventResponse[]>([]);
  const [liveReasoning, setLiveReasoning] = useState<string | null>(null);
  const [liveToolTrace, setLiveToolTrace] = useState<ToolTraceItem[]>([]);
  const [pendingApprovals, setPendingApprovals] = useState<ApprovalResponse[]>([]);
  const [activeView, setActiveView] = useState<ActiveView>("console");
  const [creatingSession, setCreatingSession] = useState(false);
  const [sending, setSending] = useState(false);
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

  const wsRef = useRef<WebSocket | null>(null);
  const [wsReady, setWsReady] = useState(false);

  const refreshGlobals = useCallback(async () => {
    try {
      const [h, m, s, approvals, prof] = await Promise.all([
        client.getHealth(),
        client.getModels(),
        client.listSessions(),
        client.listApprovals("pending"),
        client.getProfile().catch(() => null),
      ]);
      setHealth(h);
      setDaemonError(null);
      setModels(m);
      setSessions(s);
      setPendingApprovals(approvals);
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
  }, [client]);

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
        setMessages(msgs);
      } catch (err) {
        setDiagnosticError(err instanceof Error ? err.message : String(err));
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
      setContextUsage(null);
      setCompactions([]);
      setCompactionNotice(null);
      setWorkspaceAttachments([]);
      setWorkspaceRepos([]);
      return;
    }
    void loadSessionMessages(activeSessionId);
    void loadSessionContext(activeSessionId, selectedProfile, reasoningEffort);
    void loadSessionWorkspace(activeSessionId);

    const socket = client.connectSessionWebSocket(activeSessionId, {
      onOpen: () => setWsReady(true),
      onClose: () => setWsReady(false),
      onError: () => setWsReady(false),
      onEvent: (event: SessionWsEvent) => {
        if (event.type === "turn_started") {
          setLiveReasoning(null);
          setLiveToolTrace([]);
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
          setLiveToolTrace((prev) => {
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
            const idx = prev.findIndex((t) => t.call_id === event.call_id);
            if (idx === -1) {
              return [...prev, updatedItem];
            }
            return prev.map((t) => (t.call_id === event.call_id ? updatedItem : t));
          });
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
            };
            if (prev.some((a) => a.id === event.approval_id)) {
              return prev.map((a) => (a.id === event.approval_id ? nextApproval : a));
            }
            return [...prev, nextApproval];
          });
          setSending(false);
        } else if (event.type === "connectors_resolved") {
          setConnectorWarnings(event.warnings ?? []);
        } else if (event.type === "assistant_message") {
          setSending(false);
          setLiveReasoning(null);
          setLiveToolTrace([]);
          if (event.connector_warnings && event.connector_warnings.length > 0) {
            setConnectorWarnings(event.connector_warnings);
          }
          void loadSessionMessages(activeSessionId);
          void loadSessionContext(activeSessionId, selectedProfile, reasoningEffort);
          void refreshGlobals();
        } else if (event.type === "context_compacted") {
          setSending(false);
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
          void refreshGlobals();
        } else if (event.type === "error") {
          setSending(false);
          setLiveReasoning(null);
          setLiveToolTrace([]);
          setDiagnosticError(event.detail);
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
    client,
    loadSessionContext,
    loadSessionMessages,
    loadSessionWorkspace,
    reasoningEffort,
    refreshGlobals,
    selectedProfile,
  ]);

  const handleCreateSession = async () => {
    setCreatingSession(true);
    setDiagnosticError(null);
    try {
      const created = await client.createSession({
        title: `Session ${sessions.length + 1}`,
        model_profile: selectedProfile,
      });
      setSessions((prev) => [created, ...prev]);
      setActiveSessionId(created.id);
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
        setActiveSessionId(remaining[0]?.id ?? null);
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
    });
    setSessions((prev) => [created, ...prev]);
    setActiveSessionId(created.id);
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

  const handleCompactSession = async () => {
    if (!activeSessionId || compacting || sending) {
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

  const handleSendMessage = async (
    content: string,
    attachments: string[] = [],
    options?: { activeSkills?: string[]; connectors?: string[] },
  ) => {
    setDiagnosticError(null);
    setConnectorWarnings([]);
    setSending(true);
    setLiveReasoning(null);
    setLiveToolTrace([]);
    const activeSkills = options?.activeSkills ?? [];
    const activeConnectors = options?.connectors ?? [];
    const activeModel = models.find((m) => m.name === selectedProfile);
    const thinkingOptions = getModelThinkingOptions(activeModel);
    const effectiveEffort =
      thinkingOptions.length > 0
        ? reconcileThinkingLevel(activeModel, reasoningEffort)
        : undefined;
    try {
      let sid = activeSessionId;
      if (!sid) {
        const created = await client.createSession({
          title: content.slice(0, 48),
          model_profile: selectedProfile,
        });
        sid = created.id;
        setSessions((prev) => [created, ...prev]);
        setActiveSessionId(sid);
      }

      if (wsReady && wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
        wsRef.current.send(
          JSON.stringify({
            type: "user_message",
            content,
            model_profile: selectedProfile,
            ...(effectiveEffort ? { reasoning_effort: effectiveEffort } : {}),
            ...(attachments.length > 0 ? { attachments } : {}),
            ...(activeSkills.length > 0 ? { active_skills: activeSkills } : {}),
            ...(activeConnectors.length > 0 ? { connectors: activeConnectors } : {}),
          }),
        );
        return;
      }

      const resp = await client.chat(sid, {
        content,
        model_profile: selectedProfile,
        ...(effectiveEffort ? { reasoning_effort: effectiveEffort } : {}),
        ...(attachments.length > 0 ? { attachments } : {}),
        ...(activeSkills.length > 0 ? { active_skills: activeSkills } : {}),
        ...(activeConnectors.length > 0 ? { connectors: activeConnectors } : {}),
      });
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
      await loadSessionMessages(sid);
      await loadSessionContext(sid, selectedProfile, reasoningEffort);
      await refreshGlobals();
      setSending(false);
    } catch (err) {
      setSending(false);
      if (err instanceof DaemonApiError && err.isLlmUnavailable) {
        setDiagnosticError(`Local LLM unavailable (HTTP 503): ${err.detail}`);
      } else {
        setDiagnosticError(err instanceof Error ? err.message : String(err));
      }
    }
  };

  const handleResolveApproval = async (
    approvalId: string,
    decision: "approved" | "denied",
    options?: { send_pin?: string; payload_sha256?: string; approved_by?: string },
  ) => {
    setDiagnosticError(null);
    try {
      await client.resolveApproval(approvalId, {
        decision,
        approved_by: options?.approved_by ?? "web-ui",
        ...(options?.send_pin !== undefined ? { send_pin: options.send_pin } : {}),
        ...(options?.payload_sha256 !== undefined
          ? { payload_sha256: options.payload_sha256 }
          : {}),
      });
      setPendingApprovals((prev) => prev.filter((a) => a.id !== approvalId));
      if (activeSessionId) {
        await loadSessionMessages(activeSessionId);
      }
      await refreshGlobals();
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
          models={models}
          selectedProfile={selectedProfile}
          onSelectProfile={handleSelectProfile}
          onSelectSession={(sid) => {
            setActiveSessionId(sid);
            setActiveView("console");
            setToolEvents([]);
          }}
          onCreateSession={() => void handleCreateSession()}
          onRenameSession={handleRenameSession}
          onDeleteSession={handleDeleteSession}
          creatingSession={creatingSession}
        />

        {activeView === "console" && (
          <ConsoleView
            activeSessionId={activeSessionId}
            messages={messages}
            toolEvents={toolEvents}
            pendingApprovals={sessionPendingApprovals}
            models={models}
            selectedProfile={selectedProfile}
            onSelectProfile={handleSelectProfile}
            reasoningEffort={reasoningEffort}
            onChangeReasoningEffort={setReasoningEffort}
            sending={sending}
            compacting={compacting}
            contextUsage={contextUsage}
            compactions={compactions}
            compactionNotice={compactionNotice}
            onDismissCompactionNotice={() => setCompactionNotice(null)}
            onCompactSession={handleCompactSession}
            liveReasoning={liveReasoning}
            liveToolTrace={liveToolTrace}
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
