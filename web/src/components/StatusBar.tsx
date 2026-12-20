import type { HealthResponse } from "../types";

export type ActiveView =
  | "console"
  | "profile"
  | "skills"
  | "mcps"
  | "apis"
  | "browser"
  | "workspace"
  | "activity"
  | "system"
  | "operations"
  | "settings";

const PAGE_LABELS: Partial<Record<ActiveView, string>> = {
  profile: "Profile",
  skills: "Skills",
  mcps: "MCPs",
  apis: "APIs",
  browser: "Browser",
  workspace: "Workspace",
  activity: "Activity",
  system: "System",
  operations: "Operations",
  settings: "Settings",
};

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
  const activePageLabel = PAGE_LABELS[activeView];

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
      </div>

      <div className="status-actions">
        {activePageLabel && (
          <span className="pill pill-mcp" aria-label="Active workspace page">
            {activePageLabel}
          </span>
        )}
        <span
          className={`pill ${pendingCount > 0 ? "pill-amber" : "pill-neutral"}`}
          aria-label="Pending approvals"
        >
          Approvals: {pendingCount}
        </span>

        <button
          type="button"
          className={activeView === "console" ? "toggle-btn active" : "toggle-btn"}
          aria-current={activeView === "console" ? "page" : undefined}
          onClick={() => onChangeView("console")}
        >
          Console
        </button>

        <button type="button" className="btn-ghost" onClick={onRefresh} title="Refresh status">
          Refresh
        </button>
      </div>
    </header>
  );
}
