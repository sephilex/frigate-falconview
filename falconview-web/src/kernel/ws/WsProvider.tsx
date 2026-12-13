/**
 * Kernel copy, taken over from the classic web UI.
 * @upstream web/src/api/WsProvider.tsx@6d19ca21fae234e3e564707b24dd5158e3c99716
 *
 * Owns the single /ws connection. Kept from upstream: exponential reconnect
 * (1 s doubling to 30 s), the per-topic send queue that is flushed on open,
 * the onConnect snapshot request and the camera_activity cache invalidation
 * after a reconnect. The URL is built from window.baseUrl.
 *
 * FalconView addition: the connection state is published to the store
 * (connecting, open, disconnected) and reconnectWsNow() skips the backoff.
 */
import { useCallback, useEffect, useRef, type ReactNode } from "react";
import { getWsBaseUrl } from "@/api/baseUrl";
import type { Update } from "../types/ws";
import { WsSendContext } from "./context";
import { reconnectDelay } from "./reconnect";
import {
  invalidateCameraActivityCache,
  processWsMessage,
  registerWsReconnect,
  resetWsStore,
  setWsConnectionStatus,
} from "./store";

type WsProviderProps = {
  children: ReactNode;
  /** Overrides the endpoint; defaults to `${window.baseUrl}ws`. */
  url?: string;
};

export function WsProvider({ children, url }: WsProviderProps) {
  const wsUrl = url ?? `${getWsBaseUrl()}ws`;
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const reconnectAttempt = useRef(0);
  const unmounted = useRef(false);
  const pendingSends = useRef<Map<string, unknown>>(new Map());

  const sendJsonMessage = useCallback((msg: unknown) => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify(msg));
    } else if (msg && typeof msg === "object" && "topic" in msg) {
      // Sends issued before the socket is OPEN (or during a reconnect window)
      // are buffered per topic and flushed in onopen
      pendingSends.current.set(String((msg as { topic: unknown }).topic), msg);
    }
  }, []);

  useEffect(() => {
    unmounted.current = false;
    const queue = pendingSends.current;

    function connect() {
      if (unmounted.current) return;

      const ws = new WebSocket(wsUrl);
      wsRef.current = ws;

      ws.onopen = () => {
        reconnectAttempt.current = 0;
        setWsConnectionStatus("open");
        // Events may have been missed while disconnected, so the snapshot
        // requested below must fully apply even if byte identical
        invalidateCameraActivityCache();
        ws.send(
          JSON.stringify({ topic: "onConnect", message: "", retain: false }),
        );
        for (const queued of queue.values()) {
          ws.send(JSON.stringify(queued));
        }
        queue.clear();
      };

      ws.onmessage = (event: MessageEvent) => {
        processWsMessage(event.data as string);
      };

      ws.onclose = () => {
        if (unmounted.current) return;
        setWsConnectionStatus("disconnected");
        const delay = reconnectDelay(reconnectAttempt.current);
        reconnectAttempt.current++;
        reconnectTimer.current = setTimeout(connect, delay);
      };

      ws.onerror = () => {
        ws.close();
      };
    }

    function reconnectNow() {
      if (unmounted.current) return;
      if (reconnectTimer.current) {
        clearTimeout(reconnectTimer.current);
        reconnectTimer.current = null;
      }
      const current = wsRef.current;
      if (
        current &&
        (current.readyState === WebSocket.OPEN ||
          current.readyState === WebSocket.CONNECTING)
      ) {
        return;
      }
      reconnectAttempt.current = 0;
      connect();
    }

    setWsConnectionStatus("connecting");
    const unregisterReconnect = registerWsReconnect(reconnectNow);
    connect();

    return () => {
      unmounted.current = true;
      unregisterReconnect();
      if (reconnectTimer.current) {
        clearTimeout(reconnectTimer.current);
      }
      const ws = wsRef.current;
      if (ws) {
        ws.onopen = null;
        ws.onmessage = null;
        ws.onclose = null;
        ws.onerror = null;
        ws.close();
      }
      queue.clear();
      resetWsStore();
    };
  }, [wsUrl]);

  const send = useCallback(
    (message: Update) => {
      sendJsonMessage({
        topic: message.topic,
        payload: message.payload,
        retain: message.retain,
      });
    },
    [sendJsonMessage],
  );

  return (
    <WsSendContext.Provider value={send}>{children}</WsSendContext.Provider>
  );
}
