import type { HealthResponse } from "../types";

export type ActiveView =
  | "console"
  | "audit"
  | "profile"
  | "system"
  | "operations"
  | "settings";

interface StatusBarProps {
  health: HealthResponse | null;
  daemonError: string | null;
  pendingCount: number;
  activeView: ActiveView;
  onChangeView: (view: ActiveView) => void;
  onRefresh: () => void;
}

export function StatusBar({
  health,
  daemonError,
  pendingCount,
  activeView,
  onChangeView,
  onRefresh,
}: StatusBarProps) {
  const daemonOnline = health !== null && daemonError === null;
  const llmOnline = health?.llm_reachable === true;
  const mcpEntries = Object.entries(health?.mcp_servers ?? {});

  return (
    <header className="status-bar">
      <div className="status-brand">
        <span className="brand-title">assistant-agent</span>
        <span className="brand-subtitle">Local Fedora / Wayland Console</span>
      </div>

      <div className="status-indicators">
        <span className={`pill ${daemonOnline ? "pill-ok" : "pill-err"}`}>
          Daemon {daemonOnline ? `${health.daemon_host}:${health.daemon_port}` : "offline"}
        </span>
        <span className={`pill ${llmOnline ? "pill-ok" : "pill-warn"}`}>
          LLM Router {llmOnline ? "127.0.0.1:8080" : "unreachable"}
        </span>
        {mcpEntries.map(([name, count]) => (
          <span key={name} className="pill pill-mcp">
            {name} ({count})
          </span>
        ))}
      </div>

      <div className="status-actions">
        {activeView === "operations" && (
          <span className="pill pill-mcp" aria-label="Active workspace page">
            Operations
          </span>
        )}
        <span
          className={`pill ${pendingCount > 0 ? "pill-amber" : "pill-neutral"}`}
          aria-label="Pending approvals"
        >
          Approvals: {pendingCount}
        </span>

        <div className="view-toggle" role="tablist" aria-label="Primary view">
          <button
            type="button"
            role="tab"
            aria-selected={activeView === "console"}
            className={activeView === "console" ? "toggle-btn active" : "toggle-btn"}
            onClick={() => onChangeView("console")}
          >
            Console
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeView === "audit"}
            className={activeView === "audit" ? "toggle-btn active" : "toggle-btn"}
            onClick={() => onChangeView("audit")}
          >
            Audit Log
          </button>
        </div>

        <button type="button" className="btn-ghost" onClick={onRefresh} title="Refresh status">
          Refresh
        </button>
      </div>
    </header>
  );
}
