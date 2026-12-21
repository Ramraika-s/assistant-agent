import { useCallback, useEffect, useRef, useState } from "react";

import type { DaemonApiClient } from "../lib/api";
import type { SessionWsEvent } from "../types";

const MAX_RECONNECT_ATTEMPTS = 5;
const BASE_RECONNECT_DELAY_MS = 1000;
const MAX_RECONNECT_DELAY_MS = 16000;

export interface UseSessionSocketOptions {
  client: DaemonApiClient;
  sessionId: string | null;
  onOpen?: (sessionId: string) => void;
  onEvent: (sessionId: string, event: SessionWsEvent) => void;
}

export interface UseSessionSocketResult {
  wsReady: boolean;
  sendJson: (payload: Record<string, unknown>) => boolean;
}

/**
 * Owns the single active session WebSocket (`/ws/sessions/{sessionId}`).
 * Callbacks are ref-stabilized so parent state updates never bounce/reconnect
 * the socket (preserving the Phase 15B.1 anti-reconnect fix). Unexpected drops
 * after an established connection use bounded exponential backoff.
 */
export function useSessionSocket({
  client,
  sessionId,
  onOpen,
  onEvent,
}: UseSessionSocketOptions): UseSessionSocketResult {
  const wsRef = useRef<WebSocket | null>(null);
  const [wsReady, setWsReady] = useState(false);

  const onOpenRef = useRef(onOpen);
  onOpenRef.current = onOpen;
  const onEventRef = useRef(onEvent);
  onEventRef.current = onEvent;

  useEffect(() => {
    if (!sessionId) {
      wsRef.current = null;
      setWsReady(false);
      return;
    }

    let cleanedUp = false;
    let reconnectAttempt = 0;
    let reconnectTimer: number | null = null;
    let hadOpened = false;

    const clearTimer = () => {
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
    };

    const connect = () => {
      if (cleanedUp) {
        return;
      }
      const socket = client.connectSessionWebSocket(sessionId, {
        onOpen: () => {
          if (cleanedUp) {
            return;
          }
          hadOpened = true;
          reconnectAttempt = 0;
          setWsReady(true);
          onOpenRef.current?.(sessionId);
        },
        onClose: () => {
          if (cleanedUp) {
            return;
          }
          setWsReady(false);
          if (hadOpened && reconnectAttempt < MAX_RECONNECT_ATTEMPTS) {
            const delay = Math.min(
              BASE_RECONNECT_DELAY_MS * 2 ** reconnectAttempt,
              MAX_RECONNECT_DELAY_MS,
            );
            reconnectAttempt += 1;
            clearTimer();
            reconnectTimer = window.setTimeout(connect, delay);
          }
        },
        onError: () => {
          if (!cleanedUp) {
            setWsReady(false);
          }
        },
        onEvent: (event) => {
          if (!cleanedUp) {
            onEventRef.current(sessionId, event);
          }
        },
      });
      wsRef.current = socket;
    };

    connect();

    return () => {
      cleanedUp = true;
      clearTimer();
      wsRef.current?.close();
      wsRef.current = null;
      setWsReady(false);
    };
  }, [client, sessionId]);

  const sendJson = useCallback((payload: Record<string, unknown>): boolean => {
    const socket = wsRef.current;
    if (!socket || socket.readyState !== WebSocket.OPEN) {
      return false;
    }
    socket.send(JSON.stringify(payload));
    return true;
  }, []);

  return { wsReady, sendJson };
}
