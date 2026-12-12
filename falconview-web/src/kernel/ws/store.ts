/**
 * Kernel copy, taken over from the classic web UI.
 * @upstream web/src/api/ws.ts@6d19ca21fae234e3e564707b24dd5158e3c99716
 *
 * Module-level WebSocket state read through useSyncExternalStore. Kept from
 * upstream: per-topic listeners with value bail-out, the raw-string cache that
 * skips re-expanding an unchanged camera_activity snapshot, and the
 * microtask-collapsed onConnect resync. The React hooks live in hooks.ts.
 */
import { isEqual } from "lodash-es";
import type { FrigateCameraState, Update, WsFeedMessage } from "../types/ws";

export type Listener = () => void;

const wsState: Record<string, unknown> = {};
const wsTopicListeners = new Map<string, Set<Listener>>();

// Feed message subscribers
const wsMessageSubscribers = new Set<(msg: WsFeedMessage) => void>();
let wsMessageIdCounter = 0;

// Cache the last raw camera_activity JSON string so an identical snapshot
// skips JSON.parse and the whole expansion. Fresh objects would defeat
// Object.is and force deep isEqual traversals, which is costly with many
// cameras.
let lastCameraActivityPayload: string | null = null;

/**
 * Resets all module-level state. Called on WsProvider unmount so stale data
 * does not leak across mount cycles (HMR, logout).
 */
export function resetWsStore(): void {
  for (const key of Object.keys(wsState)) {
    delete wsState[key];
  }
  wsTopicListeners.clear();
  lastCameraActivityPayload = null;
  wsMessageSubscribers.clear();
  wsMessageIdCounter = 0;
  resyncScheduled = false;
}

/** Parses and applies one raw WS message synchronously. */
export function processWsMessage(raw: string): void {
  let data: Update | null;
  try {
    data = JSON.parse(raw);
  } catch {
    return;
  }
  if (!data || typeof data.topic !== "string") return;

  const { topic, payload } = data;

  if (topic === "camera_activity") {
    applyCameraActivity(payload as string);
  } else {
    applyTopicUpdate(topic, payload);
  }

  if (wsMessageSubscribers.size > 0) {
    const message: WsFeedMessage = {
      topic,
      payload,
      timestamp: Date.now(),
      id: String(wsMessageIdCounter++),
    };
    for (const cb of Array.from(wsMessageSubscribers)) cb(message);
  }
}

/** Stores a topic value and notifies its listeners when it changed. */
export function applyTopicUpdate(topic: string, newVal: unknown): void {
  const oldVal = wsState[topic];
  // camera_activity snapshots always re-notify: consumers reconcile local
  // state that may have diverged from an unchanged snapshot
  const isActivitySnapshot = topic.startsWith("camera_activity/");
  // Fast path: === for primitives ("ON"/"OFF", numbers), isEqual for objects
  const unchanged =
    oldVal === newVal ||
    (typeof newVal === "object" && newVal !== null && isEqual(oldVal, newVal));
  if (unchanged && !isActivitySnapshot) return;

  wsState[topic] = newVal;
  // Snapshot the Set: a listener may trigger an unmount that modifies it
  const listeners = wsTopicListeners.get(topic);
  if (listeners) {
    for (const l of Array.from(listeners)) l();
  }
}

export function subscribeWsTopic(
  topic: string,
  listener: Listener,
): () => void {
  let set = wsTopicListeners.get(topic);
  if (!set) {
    set = new Set();
    wsTopicListeners.set(topic, set);
  }
  const current = set;
  current.add(listener);
  return () => {
    current.delete(listener);
    if (current.size === 0 && wsTopicListeners.get(topic) === current) {
      wsTopicListeners.delete(topic);
    }
  };
}

export function getWsTopicValue(topic: string): unknown {
  return wsState[topic];
}

export function subscribeWsMessages(
  callback: (msg: WsFeedMessage) => void,
): () => void {
  wsMessageSubscribers.add(callback);
  return () => {
    wsMessageSubscribers.delete(callback);
  };
}

/**
 * Makes the next camera_activity snapshot fully apply even when it is byte
 * identical to the previous one, since local state may have diverged while
 * no messages flowed.
 */
export function invalidateCameraActivityCache(): void {
  lastCameraActivityPayload = null;
}

// Collapse same-task resync requests (one hook per camera card) into a
// single onConnect round-trip
let resyncScheduled = false;
export function requestCameraActivityResync(sendOnConnect: () => void): void {
  if (resyncScheduled) return;
  resyncScheduled = true;
  queueMicrotask(() => {
    resyncScheduled = false;
    invalidateCameraActivityCache();
    sendOnConnect();
  });
}

const onOff = (value: unknown) => (value ? "ON" : "OFF");

function applyCameraActivity(payload: string): void {
  // Fast path: an identical raw JSON string means nothing changed
  if (payload === lastCameraActivityPayload) return;
  lastCameraActivityPayload = payload;

  let activity: Record<string, Partial<FrigateCameraState>>;
  try {
    activity = JSON.parse(payload);
  } catch {
    return;
  }

  if (!activity || Object.keys(activity).length === 0) return;

  for (const [name, state] of Object.entries(activity)) {
    applyTopicUpdate(`camera_activity/${name}`, state);

    const cameraConfig = state?.config;
    if (!cameraConfig) continue;

    applyTopicUpdate(`${name}/recordings/state`, onOff(cameraConfig.record));
    applyTopicUpdate(`${name}/enabled/state`, onOff(cameraConfig.enabled));
    applyTopicUpdate(`${name}/detect/state`, onOff(cameraConfig.detect));
    applyTopicUpdate(`${name}/snapshots/state`, onOff(cameraConfig.snapshots));
    applyTopicUpdate(`${name}/audio/state`, onOff(cameraConfig.audio));
    applyTopicUpdate(
      `${name}/audio_transcription/state`,
      onOff(cameraConfig.audio_transcription),
    );
    applyTopicUpdate(
      `${name}/notifications/state`,
      onOff(cameraConfig.notifications),
    );
    applyTopicUpdate(
      `${name}/notifications/suspended`,
      String(cameraConfig.notifications_suspended ?? 0),
    );
    applyTopicUpdate(
      `${name}/ptz_autotracker/state`,
      onOff(cameraConfig.autotracking),
    );
    applyTopicUpdate(`${name}/review_alerts/state`, onOff(cameraConfig.alerts));
    applyTopicUpdate(
      `${name}/review_detections/state`,
      onOff(cameraConfig.detections),
    );
    applyTopicUpdate(
      `${name}/object_descriptions/state`,
      onOff(cameraConfig.object_descriptions),
    );
    applyTopicUpdate(
      `${name}/review_descriptions/state`,
      onOff(cameraConfig.review_descriptions),
    );
  }
}
