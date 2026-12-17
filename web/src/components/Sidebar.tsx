import { useState, type KeyboardEvent } from "react";

import type { ModelProfileSummary, SessionResponse } from "../types";
import type { ActiveView } from "./StatusBar";

interface SidebarProps {
  sessions: SessionResponse[];
  activeSessionId: string | null;
  activeView: ActiveView;
  onChangeView: (view: ActiveView) => void;
  userDisplayName?: string;
  models: ModelProfileSummary[];
  selectedProfile: string;
  onSelectProfile: (profile: string) => void;
  onSelectSession: (sessionId: string) => void;
  onCreateSession: () => void;
  onRenameSession: (sessionId: string, title: string) => Promise<void>;
  onDeleteSession: (sessionId: string) => Promise<void>;
  creatingSession: boolean;
  activeRunSessionIds?: Set<string> | string[];
}

export function Sidebar({
  sessions,
  activeSessionId,
  activeView,
  onChangeView,
  userDisplayName,
  models,
  selectedProfile,
  onSelectProfile,
  onSelectSession,
  onCreateSession,
  onRenameSession,
  onDeleteSession,
  creatingSession,
  activeRunSessionIds,
}: SidebarProps) {
  const activeRunSet =
    activeRunSessionIds instanceof Set
      ? activeRunSessionIds
      : new Set(activeRunSessionIds ?? []);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [busySessionId, setBusySessionId] = useState<string | null>(null);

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
    if (!trimmed || busySessionId) {
      return;
    }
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
    if (busySessionId) {
      return;
    }
    setBusySessionId(sessionId);
    try {
      await onDeleteSession(sessionId);
      setConfirmDeleteId(null);
    } finally {
      setBusySessionId(null);
    }
  };

  return (
    <aside className="sidebar">
      <div className="sidebar-section">
        <button
          type="button"
          className="btn-primary btn-full"
          onClick={onCreateSession}
          disabled={creatingSession}
        >
          {creatingSession ? "Creating..." : "+ New Session"}
        </button>
      </div>

      <div className="sidebar-section">
        <label className="field-label" htmlFor="sidebar-model-select">
          Model Profile
        </label>
        <select
          id="sidebar-model-select"
          name="sidebar_model_profile"
          className="select-input"
          value={selectedProfile}
          onChange={(e) => onSelectProfile(e.target.value)}
        >
          {(() => {
            const visible = models.filter((m) => !m.hidden_in_selector);
            if (visible.length === 0) {
              return <option value={selectedProfile}>{selectedProfile}</option>;
            }
            const localModels = visible.filter((m) => !m.is_cloud);
            const freeCloud = visible.filter((m) => m.is_cloud && m.pool !== "paid");
            const paidCloud = visible.filter((m) => m.is_cloud && m.pool === "paid");
            const hasSelected = visible.some((m) => m.name === selectedProfile);
            return (
              <>
                {!hasSelected && <option value={selectedProfile}>{selectedProfile}</option>}
                {localModels.length > 0 && (
                  <optgroup label="Local Models">
                    {localModels.map((m) => (
                      <option key={m.name} value={m.name}>
                        {m.short_label || m.display_name || m.name}
                      </option>
                    ))}
                  </optgroup>
                )}
                {freeCloud.length > 0 && (
                  <optgroup label="Cloud Models — Free">
                    {freeCloud.map((m) => (
                      <option key={m.name} value={m.name}>
                        {m.short_label || m.display_name || m.name}
                        {m.provider_id ? ` · ${m.provider_id}` : ""}
                      </option>
                    ))}
                  </optgroup>
                )}
                {paidCloud.length > 0 && (
                  <optgroup label="Cloud Models — Paid">
                    {paidCloud.map((m) => (
                      <option key={m.name} value={m.name}>
                        {m.short_label || m.display_name || m.name}
                        {m.provider_id ? ` · ${m.provider_id}` : ""}
                      </option>
                    ))}
                  </optgroup>
                )}
              </>
            );
          })()}
        </select>
      </div>

      <div className="sidebar-section sidebar-sessions">
        <div className="field-label">Sessions</div>
        {sessions.length === 0 ? (
          <p className="muted-note">No sessions yet.</p>
        ) : (
          <ul className="session-list">
            {sessions.map((session) => {
              const isEditing = editingId === session.id;
              const isConfirmingDelete = confirmDeleteId === session.id;
              const isBusy = busySessionId === session.id;
              const isGenerating = activeRunSet.has(session.id);

              return (
                <li
                  key={session.id}
                  className={
                    session.id === activeSessionId ? "session-row active" : "session-row"
                  }
                >
                  {isEditing ? (
                    <form
                      className="session-rename-form"
                      onSubmit={(e) => {
                        e.preventDefault();
                        void submitRename(session.id);
                      }}
                    >
                      <label
                        className="sr-only"
                        htmlFor={`session-rename-input-${session.id}`}
                      >
                        Rename session {session.title}
                      </label>
                      <input
                        id={`session-rename-input-${session.id}`}
                        name="session_title"
                        type="text"
                        className="session-rename-input"
                        maxLength={120}
                        value={editTitle}
                        onChange={(e) => setEditTitle(e.target.value)}
                        onKeyDown={(e) => handleRenameKeyDown(e, session.id)}
                        disabled={isBusy}
                        autoFocus
                      />
                      <div className="session-inline-actions">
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
                        className="session-item"
                        onClick={() => onSelectSession(session.id)}
                      >
                        <span className="session-title-row">
                          <span className="session-title">{session.title}</span>
                          {session.mode === "orchestrator" && (
                            <span
                              className="pill pill-orch"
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
                        <span className="session-meta">{session.model_profile}</span>
                      </button>

                      {isConfirmingDelete ? (
                        <div className="session-confirm-row">
                          <span className="session-confirm-label">Delete?</span>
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
                      ) : (
                        <div className="session-actions">
                          <button
                            type="button"
                            className="btn-ghost btn-xs"
                            aria-label={`Rename ${session.title}`}
                            onClick={() => startRename(session)}
                          >
                            Rename
                          </button>
                          <button
                            type="button"
                            className="btn-ghost btn-xs"
                            aria-label={`Delete ${session.title}`}
                            onClick={() => {
                              setEditingId(null);
                              setConfirmDeleteId(session.id);
                            }}
                          >
                            Delete
                          </button>
                        </div>
                      )}
                    </>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </div>

      <nav className="sidebar-nav" aria-label="Workspace pages">
        <div className="field-label">Workspace</div>
        <button
          type="button"
          className={activeView === "profile" ? "nav-btn active" : "nav-btn"}
          aria-current={activeView === "profile" ? "page" : undefined}
          onClick={() => onChangeView("profile")}
        >
          <span>Profile</span>
          {userDisplayName && userDisplayName.trim() ? (
            <span className="nav-sublabel">{userDisplayName.trim()}</span>
          ) : (
            <span className="nav-sublabel">Memory</span>
          )}
        </button>
        <button
          type="button"
          className={activeView === "skills" ? "nav-btn active" : "nav-btn"}
          aria-current={activeView === "skills" ? "page" : undefined}
          onClick={() => onChangeView("skills")}
        >
          <span>Skills</span>
          <span className="nav-sublabel">Local SKILL.md</span>
        </button>
        <button
          type="button"
          className={activeView === "mcps" ? "nav-btn active" : "nav-btn"}
          aria-current={activeView === "mcps" ? "page" : undefined}
          onClick={() => onChangeView("mcps")}
        >
          <span>MCPs</span>
          <span className="nav-sublabel">Google, GitHub &amp; Local</span>
        </button>
        <button
          type="button"
          className={activeView === "apis" ? "nav-btn active" : "nav-btn"}
          aria-current={activeView === "apis" ? "page" : undefined}
          onClick={() => onChangeView("apis")}
        >
          <span>APIs</span>
          <span className="nav-sublabel">Cloud Providers</span>
        </button>
        <button
          type="button"
          className={activeView === "activity" ? "nav-btn active" : "nav-btn"}
          aria-current={activeView === "activity" ? "page" : undefined}
          onClick={() => onChangeView("activity")}
        >
          <span>Activity</span>
          <span className="nav-sublabel">Ledger &amp; Exports</span>
        </button>
        <button
          type="button"
          className={activeView === "system" ? "nav-btn active" : "nav-btn"}
          aria-current={activeView === "system" ? "page" : undefined}
          onClick={() => onChangeView("system")}
        >
          <span>System</span>
          <span className="nav-sublabel">Tools &amp; Models</span>
        </button>
        <button
          type="button"
          className={activeView === "operations" ? "nav-btn active" : "nav-btn"}
          aria-current={activeView === "operations" ? "page" : undefined}
          onClick={() => onChangeView("operations")}
        >
          <span>Operations</span>
          <span className="nav-sublabel">Backups &amp; Health</span>
        </button>
        <button
          type="button"
          className={activeView === "settings" ? "nav-btn active" : "nav-btn"}
          aria-current={activeView === "settings" ? "page" : undefined}
          onClick={() => onChangeView("settings")}
        >
          <span>Settings</span>
          <span className="nav-sublabel">Prompts &amp; Defaults</span>
        </button>
      </nav>
    </aside>
  );
}
