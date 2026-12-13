/**
 * Kernel copy, taken over from the classic web UI.
 * @upstream web/src/api/ws.ts@6d19ca21fae234e3e564707b24dd5158e3c99716
 *
 * React bindings for the WebSocket store. useWs subscribes through
 * useSyncExternalStore, so a topic update re-renders only its readers and no
 * effect flags propagate through the fiber tree.
 */
import {
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useSyncExternalStore,
} from "react";
import type {
  FrigateCameraState,
  ToggleableSetting,
  WsFeedMessage,
  WsSend,
} from "../types/ws";
import { WsSendContext } from "./context";
import {
  getWsConnectionStatus,
  getWsTopicValue,
  requestCameraActivityResync,
  subscribeWsConnection,
  subscribeWsMessages,
  subscribeWsTopic,
  type Listener,
  type WsConnectionStatus,
} from "./store";

export function useWsUpdate(): WsSend {
  const send = useContext(WsSendContext);
  if (!send) {
    throw new Error("useWsUpdate must be used within WsProvider");
  }
  return send;
}

/** Subscribes to one topic and returns its value plus a publisher. */
export function useWs(watchTopic: string, publishTopic: string) {
  const payload = useSyncExternalStore(
    useCallback(
      (listener: Listener) => subscribeWsTopic(watchTopic, listener),
      [watchTopic],
    ),
    useCallback(() => getWsTopicValue(watchTopic), [watchTopic]),
  );

  const sendJsonMessage = useWsUpdate();

  const send = useCallback(
    (value: unknown, retain = false) => {
      sendJsonMessage({
        topic: publishTopic || watchTopic,
        payload: value,
        retain,
      });
    },
    [sendJsonMessage, watchTopic, publishTopic],
  );

  return { value: { payload: payload ?? null }, send };
}

export function useEnabledState(camera: string): {
  payload: ToggleableSetting;
  send: (payload: ToggleableSetting, retain?: boolean) => void;
} {
  const {
    value: { payload },
    send,
  } = useWs(`${camera}/enabled/state`, `${camera}/enabled/set`);
  return { payload: payload as ToggleableSetting, send };
}

/** Parsed `stats` topic; typed loosely until the system page lands. */
export function useFrigateStats<T = Record<string, unknown>>(): T | undefined {
  const {
    value: { payload },
  } = useWs("stats", "");
  return useMemo(
    () => (payload ? (JSON.parse(payload as string) as T) : undefined),
    [payload],
  );
}

export function useInitialCameraState(
  camera: string,
  revalidateOnFocus: boolean,
): { payload: FrigateCameraState | undefined } {
  const {
    value: { payload },
    send: sendCommand,
  } = useWs(`camera_activity/${camera}`, "onConnect");

  // The cached snapshot is only written on onConnect and can be stale by the
  // time this hook mounts, so re-request on mount and when the tab is shown.
  useEffect(() => {
    if (!revalidateOnFocus) return;

    requestCameraActivityResync(() => sendCommand("onConnect"));

    const listener = () => {
      if (document.visibilityState === "visible") {
        requestCameraActivityResync(() => sendCommand("onConnect"));
      }
    };
    addEventListener("visibilitychange", listener);

    return () => {
      removeEventListener("visibilitychange", listener);
    };
  }, [revalidateOnFocus, sendCommand]);

  return { payload: (payload ?? undefined) as FrigateCameraState | undefined };
}

export function useWsMessageSubscribe(
  callback: (msg: WsFeedMessage) => void,
): void {
  const callbackRef = useRef(callback);
  useEffect(() => {
    callbackRef.current = callback;
  }, [callback]);

  useEffect(() => subscribeWsMessages((msg) => callbackRef.current(msg)), []);
}

/** Connection state of the shared socket (FalconView addition). */
export function useWsConnectionStatus(): WsConnectionStatus {
  return useSyncExternalStore(subscribeWsConnection, getWsConnectionStatus);
}
