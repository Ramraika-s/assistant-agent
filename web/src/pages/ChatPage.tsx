import { useEffect, type ComponentProps } from "react";
import { useParams } from "react-router-dom";

import { ConsoleView } from "../components/ConsoleView";

export interface ChatPageProps extends ComponentProps<typeof ConsoleView> {
  onSyncRouteSessionId: (sessionId: string | null) => void;
}

export function ChatPage({ onSyncRouteSessionId, ...consoleProps }: ChatPageProps) {
  const { sessionId } = useParams<{ sessionId?: string }>();
  const normalizedId = sessionId ? decodeURIComponent(sessionId) : null;

  useEffect(() => {
    onSyncRouteSessionId(normalizedId);
  }, [normalizedId, onSyncRouteSessionId]);

  return (
    <div className="chat-page-frame">
      <ConsoleView {...consoleProps} />
    </div>
  );
}
