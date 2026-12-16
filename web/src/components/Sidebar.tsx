import type { ModelProfileSummary, SessionResponse } from "../types";

interface SidebarProps {
  sessions: SessionResponse[];
  activeSessionId: string | null;
  models: ModelProfileSummary[];
  selectedProfile: string;
  onSelectProfile: (profile: string) => void;
  onSelectSession: (sessionId: string) => void;
  onCreateSession: () => void;
  creatingSession: boolean;
}

export function Sidebar({
  sessions,
  activeSessionId,
  models,
  selectedProfile,
  onSelectProfile,
  onSelectSession,
  onCreateSession,
  creatingSession,
}: SidebarProps) {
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
          className="select-input"
          value={selectedProfile}
          onChange={(e) => onSelectProfile(e.target.value)}
        >
          {models.length === 0 ? (
            <option value={selectedProfile}>{selectedProfile}</option>
          ) : (
            models.map((m) => (
              <option key={m.name} value={m.name}>
                {m.name} ({m.model}
                {m.reasoning_effort ? `, ${m.reasoning_effort}` : ""})
              </option>
            ))
          )}
        </select>
      </div>

      <div className="sidebar-section sidebar-sessions">
        <div className="field-label">Sessions</div>
        {sessions.length === 0 ? (
          <p className="muted-note">No sessions yet.</p>
        ) : (
          <ul className="session-list">
            {sessions.map((session) => (
              <li key={session.id}>
                <button
                  type="button"
                  className={
                    session.id === activeSessionId ? "session-item active" : "session-item"
                  }
                  onClick={() => onSelectSession(session.id)}
                >
                  <span className="session-title">{session.title}</span>
                  <span className="session-meta">{session.model_profile}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </aside>
  );
}
