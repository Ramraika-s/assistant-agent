import { ActivityView } from "../components/ActivityView";
import type { DaemonApiClient } from "../lib/api";

export interface ActivityPageProps {
  client: DaemonApiClient;
  onOpenSession: (sessionId: string) => void;
}

export function ActivityPage({ client, onOpenSession }: ActivityPageProps) {
  return (
    <div className="page-scroll">
      <div className="page-container page-container-wide">
        <header className="page-header">
          <h1 className="page-title">Activity</h1>
          <p className="page-subtitle">
            Tool calls, policy decisions, approvals, and exportable audit history across all
            sessions.
          </p>
        </header>
        <div className="adapted-view-surface">
          <ActivityView client={client} onOpenSession={onOpenSession} />
        </div>
      </div>
    </div>
  );
}
