import { AlertTriangle, Info, X } from "lucide-react";

import type { ActiveRunResponse } from "../../types";

export interface LocalLaneBusyBannerProps {
  activeSessionId: string;
  activeSessionTitle?: string | null;
  onOpenRunningChat?: (sessionId: string) => void;
  onDismiss?: () => void;
}

export interface SameWorkspaceWarningBannerProps {
  activeSessionId: string;
  activeSessionTitle?: string | null;
  onOpenChat?: (sessionId: string) => void;
  onDismiss?: () => void;
}

export function normalizeWorkspacePath(raw?: string | null): string | null {
  if (typeof raw !== "string") {
    return null;
  }
  const trimmed = raw.trim();
  if (!trimmed) {
    return null;
  }
  const slashes = trimmed.replace(/\\/g, "/");
  if (slashes === "/") {
    return "/";
  }
  const stripped = slashes.replace(/\/+$/, "");
  return stripped || "/";
}

export function findConcurrentWorkspaceRun(
  activeRuns: readonly ActiveRunResponse[],
  currentSessionId: string | null,
  currentWorkspacePath?: string | null,
): ActiveRunResponse | null {
  const normCurrent = normalizeWorkspacePath(currentWorkspacePath);
  if (!normCurrent) {
    return null;
  }
  for (const run of activeRuns) {
    if (run.status !== "running") {
      continue;
    }
    if (currentSessionId && run.session_id === currentSessionId) {
      continue;
    }
    if (normalizeWorkspacePath(run.workspace_path) === normCurrent) {
      return run;
    }
  }
  return null;
}

export function LocalLaneBusyBanner({
  activeSessionId,
  activeSessionTitle,
  onOpenRunningChat,
  onDismiss,
}: LocalLaneBusyBannerProps) {
  const label = activeSessionTitle?.trim() || "another chat";
  return (
    <div
      className="agent-local-busy-banner local-gpu-busy-banner"
      role="status"
      aria-live="polite"
    >
      <div className="agent-local-busy-copy">
        <AlertTriangle size={14} aria-hidden="true" />
        <span>
          A local model run is already active in &lsquo;{label}&rsquo;. Please wait before
          starting another local run, or switch this chat to a cloud model.
        </span>
      </div>
      <div className="agent-local-busy-actions">
        {onOpenRunningChat && (
          <button
            type="button"
            className="agent-local-busy-btn"
            onClick={() => onOpenRunningChat(activeSessionId)}
          >
            Open running chat
          </button>
        )}
        {onDismiss && (
          <button
            type="button"
            className="agent-local-busy-dismiss"
            aria-label="Dismiss local model busy notice"
            onClick={onDismiss}
          >
            <X size={13} aria-hidden="true" />
          </button>
        )}
      </div>
    </div>
  );
}

export function SameWorkspaceWarningBanner({
  activeSessionId,
  activeSessionTitle,
  onOpenChat,
  onDismiss,
}: SameWorkspaceWarningBannerProps) {
  const label = activeSessionTitle?.trim() || "another chat";
  return (
    <div
      className="agent-workspace-conflict-banner"
      role="status"
      aria-live="polite"
    >
      <div className="agent-workspace-conflict-copy">
        <Info size={13} aria-hidden="true" />
        <span>
          Another chat (&lsquo;{label}&rsquo;) is actively working in this workspace.
        </span>
      </div>
      <div className="agent-workspace-conflict-actions">
        {onOpenChat && (
          <button
            type="button"
            className="agent-workspace-conflict-btn"
            onClick={() => onOpenChat(activeSessionId)}
          >
            Open chat
          </button>
        )}
        {onDismiss && (
          <button
            type="button"
            className="agent-workspace-conflict-dismiss"
            aria-label="Dismiss same-workspace warning"
            onClick={onDismiss}
          >
            <X size={13} aria-hidden="true" />
          </button>
        )}
      </div>
    </div>
  );
}
