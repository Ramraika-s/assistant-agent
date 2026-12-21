import { useMemo, useState, type KeyboardEvent } from "react";
import {
  Activity,
  PanelLeftClose,
  PanelLeftOpen,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Settings,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { Link, NavLink, useLocation, useNavigate } from "react-router-dom";

import { useAppStore } from "../../store/useAppStore";
import type { SessionResponse } from "../../types";

export interface LeftRailProps {
  onNewChat: () => void;
  onSelectSession: (sessionId: string) => void;
  onRenameSession: (sessionId: string, title: string) => Promise<void>;
  onDeleteSession: (sessionId: string) => Promise<void>;
  onRefresh: () => void;
  onOpenCommandPalette?: () => void;
  activeRunSessionIds: Set<string>;
}

interface SessionGroup {
  label: "Today" | "Previous 7 Days" | "Older";
  items: SessionResponse[];
}

function groupSessionsByRecency(sessions: SessionResponse[]): SessionGroup[] {
  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const startOfWeek = startOfToday - 6 * 24 * 60 * 60 * 1000;

  const today: SessionResponse[] = [];
  const week: SessionResponse[] = [];
  const older: SessionResponse[] = [];

  for (const session of sessions) {
    const rawTs = session.updated_at || session.created_at;
    const ts = rawTs ? Date.parse(rawTs) : Number.NaN;
    if (Number.isNaN(ts)) {
      older.push(session);
    } else if (ts >= startOfToday) {
      today.push(session);
    } else if (ts >= startOfWeek) {
      week.push(session);
    } else {
      older.push(session);
    }
  }

  const groups: SessionGroup[] = [];
  if (today.length > 0) groups.push({ label: "Today", items: today });
  if (week.length > 0) groups.push({ label: "Previous 7 Days", items: week });
  if (older.length > 0) groups.push({ label: "Older", items: older });
  return groups;
}

export function LeftRail({
  onNewChat,
  onSelectSession,
  onRenameSession,
  onDeleteSession,
  onRefresh,
  onOpenCommandPalette,
  activeRunSessionIds,
}: LeftRailProps) {
  const location = useLocation();
  const navigate = useNavigate();

  const health = useAppStore((s) => s.health);
  const daemonError = useAppStore((s) => s.daemonError);
  const sessions = useAppStore((s) => s.sessions);
  const pendingApprovalsCount = useAppStore((s) => s.pendingApprovalsCount);
  const sidebarCollapsed = useAppStore((s) => s.sidebarCollapsed);
  const toggleSidebar = useAppStore((s) => s.toggleSidebar);
  const sessionSearchQuery = useAppStore((s) => s.sessionSearchQuery);
  const setSessionSearchQuery = useAppStore((s) => s.setSessionSearchQuery);

  const [editingId, setEditingId] = useState<string | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [busySessionId, setBusySessionId] = useState<string | null>(null);

  const activeSessionIdFromUrl = useMemo(() => {
    const match = /^\/chat\/([^/]+)/.exec(location.pathname);
    return match ? decodeURIComponent(match[1]) : null;
  }, [location.pathname]);

  const filteredSessions = useMemo(() => {
    const query = sessionSearchQuery.trim().toLowerCase();
    if (!query) return sessions;
    return sessions.filter(
      (s) =>
        s.title.toLowerCase().includes(query) ||
        s.model_profile.toLowerCase().includes(query) ||
        (s.client_source ?? "").toLowerCase().includes(query),
    );
  }, [sessions, sessionSearchQuery]);

  const groupedSessions = useMemo(
    () => groupSessionsByRecency(filteredSessions),
    [filteredSessions],
  );

  const daemonOnline = health !== null && daemonError === null;
  const llmOnline = health?.llm_reachable === true;
  const overallDotClass = !daemonOnline ? "err" : llmOnline ? "ok" : "warn";
  const statusTooltip = !daemonOnline
    ? "Daemon offline"
    : llmOnline
      ? `Daemon ${health.daemon_host}:${health.daemon_port} · LLM online`
      : `Daemon ${health.daemon_host}:${health.daemon_port} · LLM unreachable`;

  const startRename = (session: SessionResponse) => {
    setConfirmDeleteId(null);
    setEditingId(session.id);
    setEditTitle(session.title);
  };

  const cancelRename = () => {
    setEditingId(null);
    setEditTitle("");
  };

  const submitRename = async (sessionId: string) => {
    const trimmed = editTitle.trim();
    if (!trimmed || busySessionId) return;
    setBusySessionId(sessionId);
    try {
      await onRenameSession(sessionId, trimmed);
      setEditingId(null);
      setEditTitle("");
    } finally {
      setBusySessionId(null);
    }
  };

  const handleRenameKeyDown = (event: KeyboardEvent<HTMLInputElement>, sessionId: string) => {
    if (event.key === "Escape") {
      event.preventDefault();
      cancelRename();
    } else if (event.key === "Enter") {
      event.preventDefault();
      void submitRename(sessionId);
    }
  };

  const confirmDelete = async (sessionId: string) => {
    if (busySessionId) return;
    setBusySessionId(sessionId);
    try {
      await onDeleteSession(sessionId);
      setConfirmDeleteId(null);
    } finally {
      setBusySessionId(null);
    }
  };

  const isSettingsRoute = location.pathname.startsWith("/settings");

  return (
    <aside
      className={sidebarCollapsed ? "left-rail collapsed" : "left-rail"}
      aria-label="Primary navigation"
    >
      <div className="left-rail-header">
        <Link to="/chat" className="left-rail-brand" title="Assistant Agent">
          <span className="left-rail-brand-mark" aria-hidden="true">
            <Sparkles size={16} strokeWidth={2} />
          </span>
          {!sidebarCollapsed && <span className="left-rail-brand-name">Assistant Agent</span>}
        </Link>
        <button
          type="button"
          className="left-rail-collapse-btn"
          aria-label={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
          aria-expanded={!sidebarCollapsed}
          title={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
          onClick={toggleSidebar}
        >
          {sidebarCollapsed ? <PanelLeftOpen size={17} /> : <PanelLeftClose size={17} />}
        </button>
      </div>

      <div className="left-rail-new-wrap">
        <button
          type="button"
          className="left-rail-new-btn"
          onClick={onNewChat}
          aria-label="New Chat"
          title="New Chat"
        >
          <Plus size={18} strokeWidth={2.2} aria-hidden="true" />
          {!sidebarCollapsed && <span>New Chat</span>}
        </button>
        {onOpenCommandPalette && !sidebarCollapsed && (
          <button
            type="button"
            className="left-rail-cmdk-btn"
            aria-label="Open command palette"
            title="Command palette (Ctrl+K)"
            onClick={onOpenCommandPalette}
          >
            <span className="left-rail-cmdk-left">
              <Search size={13} aria-hidden="true" />
              <span>Commands</span>
            </span>
            <kbd className="left-rail-cmdk-kbd">Ctrl+K</kbd>
          </button>
        )}
      </div>

      {!sidebarCollapsed && (
        <div className="left-rail-search-wrap">
          <div className="left-rail-search">
            <Search size={14} aria-hidden="true" />
            <input
              id="rail-session-search"
              name="session_search"
              type="search"
              className="left-rail-search-input"
              aria-label="Search chats"
              placeholder="Search chats"
              value={sessionSearchQuery}
              onChange={(e) => setSessionSearchQuery(e.target.value)}
            />
            {sessionSearchQuery && (
              <button
                type="button"
                className="left-rail-search-clear"
                aria-label="Clear search"
                onClick={() => setSessionSearchQuery("")}
              >
                <X size={13} />
              </button>
            )}
          </div>
        </div>
      )}

      <div className="left-rail-sessions" aria-label="Recent chats">
        {!sidebarCollapsed && (
          <>
            {groupedSessions.length === 0 ? (
              <p className="rail-empty-note">
                {sessionSearchQuery.trim() ? "No matching chats." : "No chats yet."}
              </p>
            ) : (
              groupedSessions.map((group) => (
                <div key={group.label} className="rail-group">
                  <div className="rail-group-label">{group.label}</div>
                  <ul className="rail-session-list">
                    {group.items.map((session) => {
                      const isActive = activeSessionIdFromUrl === session.id;
                      const isEditing = editingId === session.id;
                      const isConfirmingDelete = confirmDeleteId === session.id;
                      const isBusy = busySessionId === session.id;
                      const isGenerating = activeRunSessionIds.has(session.id);

                      return (
                        <li
                          key={session.id}
                          className={isActive ? "rail-session-row active" : "rail-session-row"}
                        >
                          {isEditing ? (
                            <form
                              className="rail-session-rename-form"
                              onSubmit={(e) => {
                                e.preventDefault();
                                void submitRename(session.id);
                              }}
                            >
                              <label
                                className="sr-only"
                                htmlFor={`rail-rename-input-${session.id}`}
                              >
                                Rename session {session.title}
                              </label>
                              <input
                                id={`rail-rename-input-${session.id}`}
                                name="session_title"
                                type="text"
                                className="rail-session-rename-input"
                                maxLength={120}
                                value={editTitle}
                                onChange={(e) => setEditTitle(e.target.value)}
                                onKeyDown={(e) => handleRenameKeyDown(e, session.id)}
                                disabled={isBusy}
                                autoFocus
                              />
                              <div className="rail-session-inline-row">
                                <button
                                  type="submit"
                                  className="btn-ghost btn-xs"
                                  disabled={isBusy || !editTitle.trim()}
                                >
                                  Save
                                </button>
                                <button
                                  type="button"
                                  className="btn-ghost btn-xs"
                                  onClick={cancelRename}
                                  disabled={isBusy}
                                >
                                  Cancel
                                </button>
                              </div>
                            </form>
                          ) : (
                            <>
                              <button
                                type="button"
                                className="rail-session-link"
                                aria-current={isActive ? "page" : undefined}
                                title={session.title}
                                onClick={() => {
                                  onSelectSession(session.id);
                                  navigate(`/chat/${encodeURIComponent(session.id)}`);
                                }}
                              >
                                <span className="rail-session-title">{session.title}</span>
                                <span className="rail-session-badges">
                                  {session.client_source === "ide" && (
                                    <span className="rail-mini-badge" title="Created in IDE">
                                      IDE
                                    </span>
                                  )}
                                  {session.client_source === "telegram" && (
                                    <span className="rail-mini-badge" title="Created in Telegram">
                                      Telegram
                                    </span>
                                  )}
                                  {session.mode === "orchestrator" && (
                                    <span
                                      className="rail-mini-badge orch"
                                      title="Orchestrator mode"
                                    >
                                      Orch
                                    </span>
                                  )}
                                  {isGenerating && (
                                    <span
                                      className="session-run-dot"
                                      role="status"
                                      aria-label="Generating"
                                      title="Generating response"
                                    />
                                  )}
                                </span>
                              </button>

                              {isConfirmingDelete ? (
                                <div className="rail-session-confirm-row">
                                  <span>Delete?</span>
                                  <div className="rail-session-inline-row">
                                    <button
                                      type="button"
                                      className="btn-deny btn-xs"
                                      disabled={isBusy}
                                      onClick={() => void confirmDelete(session.id)}
                                    >
                                      Confirm
                                    </button>
                                    <button
                                      type="button"
                                      className="btn-ghost btn-xs"
                                      disabled={isBusy}
                                      onClick={() => setConfirmDeleteId(null)}
                                    >
                                      Cancel
                                    </button>
                                  </div>
                                </div>
                              ) : (
                                <div className="rail-session-actions">
                                  <button
                                    type="button"
                                    className="rail-icon-action"
                                    aria-label={`Rename ${session.title}`}
                                    title="Rename"
                                    onClick={() => startRename(session)}
                                  >
                                    <Pencil size={13} />
                                  </button>
                                  <button
                                    type="button"
                                    className="rail-icon-action danger"
                                    aria-label={`Delete ${session.title}`}
                                    title="Delete"
                                    onClick={() => {
                                      setEditingId(null);
                                      setConfirmDeleteId(session.id);
                                    }}
                                  >
                                    <Trash2 size={13} />
                                  </button>
                                </div>
                              )}
                            </>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                </div>
              ))
            )}
          </>
        )}
      </div>

      <nav className="left-rail-footer" aria-label="Workspace navigation">
        <NavLink
          to="/activity"
          className={({ isActive }) => (isActive ? "rail-nav-link active" : "rail-nav-link")}
          title="Activity"
        >
          <Activity size={18} aria-hidden="true" />
          {!sidebarCollapsed && <span className="rail-nav-label">Activity</span>}
          {pendingApprovalsCount > 0 && (
            <span
              className="rail-count-badge"
              aria-label={`${pendingApprovalsCount} pending approvals`}
            >
              {pendingApprovalsCount}
            </span>
          )}
        </NavLink>

        <NavLink
          to="/settings"
          className={isSettingsRoute ? "rail-nav-link active" : "rail-nav-link"}
          title="Settings"
        >
          <Settings size={18} aria-hidden="true" />
          {!sidebarCollapsed && <span className="rail-nav-label">Settings</span>}
        </NavLink>

        <div className="rail-status-row" title={statusTooltip}>
          <span className="status-dot-group">
            <span
              className={`status-dot ${overallDotClass}`}
              role="status"
              aria-label={statusTooltip}
            />
          </span>
          {!sidebarCollapsed && (
            <>
              <span className="rail-status-text">
                <span>{daemonOnline ? "Daemon" : "Offline"}</span>
                <span>·</span>
                <span>{llmOnline ? "LLM ready" : "LLM down"}</span>
              </span>
              <button
                type="button"
                className="rail-refresh-btn"
                aria-label="Refresh status"
                title="Refresh status"
                onClick={onRefresh}
              >
                <RefreshCw size={13} />
              </button>
            </>
          )}
        </div>
      </nav>
    </aside>
  );
}
