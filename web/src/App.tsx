import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { AuditLogView } from "./components/AuditLogView";
import { ConsoleView } from "./components/ConsoleView";
import { Sidebar } from "./components/Sidebar";
import { StatusBar, type ActiveView } from "./components/StatusBar";
import { DaemonApiClient, DaemonApiError } from "./lib/api";
import type {
  ApprovalResponse,
  AuditEventResponse,
  HealthResponse,
  MessageResponse,
  ModelProfileSummary,
  SessionResponse,
  SessionWsEvent,
  ToolEventResponse,
} from "./types";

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
  const [sessions, setSessions] = useState<SessionResponse[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<MessageResponse[]>([]);
  const [toolEvents, setToolEvents] = useState<ToolEventResponse[]>([]);
  const [pendingApprovals, setPendingApprovals] = useState<ApprovalResponse[]>([]);
  const [auditEvents, setAuditEvents] = useState<AuditEventResponse[]>([]);
  const [activeView, setActiveView] = useState<ActiveView>("console");
  const [creatingSession, setCreatingSession] = useState(false);
  const [sending, setSending] = useState(false);

  const wsRef = useRef<WebSocket | null>(null);
  const [wsReady, setWsReady] = useState(false);

  const refreshGlobals = useCallback(async () => {
    try {
      const [h, m, s, approvals, audits] = await Promise.all([
        client.getHealth(),
        client.getModels(),
        client.listSessions(),
        client.listApprovals("pending"),
        client.listAudit({ limit: 100 }),
      ]);
      setHealth(h);
      setDaemonError(null);
      setModels(m);
      setSessions(s);
      setPendingApprovals(approvals);
      setAuditEvents(audits);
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

  useEffect(() => {
    void refreshGlobals();
  }, [refreshGlobals]);

  useEffect(() => {
    if (!activeSessionId) {
      setMessages([]);
      return;
    }
    void loadSessionMessages(activeSessionId);

    const socket = client.connectSessionWebSocket(activeSessionId, {
      onOpen: () => setWsReady(true),
      onClose: () => setWsReady(false),
      onError: () => setWsReady(false),
      onEvent: (event: SessionWsEvent) => {
        if (event.type === "tool_event") {
          setToolEvents((prev) => [...prev, event]);
        } else if (event.type === "approval_required") {
          setPendingApprovals((prev) => [
            ...prev,
            {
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
            },
          ]);
          setSending(false);
        } else if (event.type === "assistant_message") {
          setSending(false);
          void loadSessionMessages(activeSessionId);
          void refreshGlobals();
        } else if (event.type === "approval_resolved") {
          setPendingApprovals((prev) => prev.filter((a) => a.id !== event.approval_id));
          void loadSessionMessages(activeSessionId);
          void refreshGlobals();
        } else if (event.type === "error") {
          setSending(false);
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
  }, [activeSessionId, client, loadSessionMessages, refreshGlobals]);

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

  const handleSendMessage = async (content: string) => {
    setDiagnosticError(null);
    setSending(true);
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
            type: "chat",
            content,
            model_profile: selectedProfile,
          }),
        );
        return;
      }

      const resp = await client.chat(sid, { content, model_profile: selectedProfile });
      setToolEvents((prev) => [...prev, ...resp.tool_events]);
      if (resp.pending_approvals.length > 0) {
        setPendingApprovals((prev) => {
          const existingIds = new Set(prev.map((p) => p.id));
          const fresh = resp.pending_approvals.filter((p) => !existingIds.has(p.id));
          return [...prev, ...fresh];
        });
      }
      await loadSessionMessages(sid);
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
  ) => {
    setDiagnosticError(null);
    try {
      await client.resolveApproval(approvalId, {
        decision,
        approved_by: "web-ui",
      });
      setPendingApprovals((prev) => prev.filter((a) => a.id !== approvalId));
      if (activeSessionId) {
        await loadSessionMessages(activeSessionId);
      }
      await refreshGlobals();
    } catch (err) {
      if (err instanceof DaemonApiError && err.isLlmUnavailable) {
        setDiagnosticError(`Local LLM unavailable (HTTP 503): ${err.detail}`);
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
          models={models}
          selectedProfile={selectedProfile}
          onSelectProfile={setSelectedProfile}
          onSelectSession={(sid) => {
            setActiveSessionId(sid);
            setToolEvents([]);
          }}
          onCreateSession={() => void handleCreateSession()}
          onRenameSession={handleRenameSession}
          onDeleteSession={handleDeleteSession}
          creatingSession={creatingSession}
        />

        {activeView === "console" ? (
          <ConsoleView
            activeSessionId={activeSessionId}
            messages={messages}
            toolEvents={toolEvents}
            pendingApprovals={sessionPendingApprovals}
            models={models}
            selectedProfile={selectedProfile}
            onSelectProfile={setSelectedProfile}
            sending={sending}
            diagnosticError={diagnosticError}
            onSendMessage={handleSendMessage}
            onResolveApproval={handleResolveApproval}
            onInspectVision={handleInspectVision}
          />
        ) : (
          <AuditLogView
            events={auditEvents}
            onRefresh={() => void refreshGlobals()}
          />
        )}
      </div>
    </div>
  );
}
