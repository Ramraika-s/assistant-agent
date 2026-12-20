import { useEffect, type ComponentProps } from "react";
import { useParams } from "react-router-dom";

import { ChatWorkspace } from "../components/chat/ChatWorkspace";

export interface ChatPageProps extends ComponentProps<typeof ChatWorkspace> {
  onSyncRouteSessionId: (sessionId: string | null) => void;
}

export function ChatPage({ onSyncRouteSessionId, ...chatProps }: ChatPageProps) {
  const { sessionId } = useParams<{ sessionId?: string }>();
  const normalizedId = sessionId ? decodeURIComponent(sessionId) : null;

  useEffect(() => {
    onSyncRouteSessionId(normalizedId);
  }, [normalizedId, onSyncRouteSessionId]);

  return (
    <div className="chat-page-frame">
      <ChatWorkspace {...chatProps} />
    </div>
  );
}
