import { afterEach, describe, expect, it, vi } from "vitest";
import { reconnectDelay } from "./reconnect";
import {
  applyTopicUpdate,
  getWsConnectionStatus,
  getWsTopicValue,
  invalidateCameraActivityCache,
  processWsMessage,
  reconnectWsNow,
  registerWsReconnect,
  requestCameraActivityResync,
  resetWsStore,
  setWsConnectionStatus,
  subscribeWsConnection,
  subscribeWsMessages,
  subscribeWsTopic,
} from "./store";

const msg = (topic: string, payload: unknown) =>
  JSON.stringify({ topic, payload, retain: false });

const activity = (enabled: boolean, detect = true) =>
  JSON.stringify({
    front: {
      config: {
        enabled,
        detect,
        snapshots: true,
        record: false,
        audio: false,
        audio_transcription: false,
        notifications: true,
        notifications_suspended: 0,
        autotracking: false,
        alerts: true,
        detections: true,
        object_descriptions: false,
        review_descriptions: false,
      },
      motion: false,
      objects: [],
      audio_detections: [],
    },
  });

describe("ws store", () => {
  afterEach(() => resetWsStore());

  it("stores topic values and notifies only on change", () => {
    const listener = vi.fn();
    subscribeWsTopic("front/detect/state", listener);

    processWsMessage(msg("front/detect/state", "ON"));
    processWsMessage(msg("front/detect/state", "ON"));
    processWsMessage(msg("front/detect/state", "OFF"));

    expect(listener).toHaveBeenCalledTimes(2);
    expect(getWsTopicValue("front/detect/state")).toBe("OFF");
  });

  it("compares objects deeply before notifying", () => {
    const listener = vi.fn();
    subscribeWsTopic("stats", listener);
    applyTopicUpdate("stats", { a: 1, b: [1, 2] });
    applyTopicUpdate("stats", { a: 1, b: [1, 2] });
    applyTopicUpdate("stats", { a: 2, b: [1, 2] });
    expect(listener).toHaveBeenCalledTimes(2);
  });

  it("expands camera_activity into per-camera topics", () => {
    processWsMessage(msg("camera_activity", activity(true)));

    expect(getWsTopicValue("front/enabled/state")).toBe("ON");
    expect(getWsTopicValue("front/detect/state")).toBe("ON");
    expect(getWsTopicValue("front/recordings/state")).toBe("OFF");
    expect(getWsTopicValue("front/notifications/suspended")).toBe("0");
    expect(getWsTopicValue("front/review_alerts/state")).toBe("ON");
    expect(getWsTopicValue("camera_activity/front")).toMatchObject({
      motion: false,
    });
  });

  it("skips an identical raw camera_activity payload", () => {
    const listener = vi.fn();
    subscribeWsTopic("camera_activity/front", listener);
    processWsMessage(msg("camera_activity", activity(true)));
    processWsMessage(msg("camera_activity", activity(true)));
    expect(listener).toHaveBeenCalledTimes(1);
  });

  it("re-applies the snapshot after the cache is invalidated", () => {
    const listener = vi.fn();
    const detect = vi.fn();
    subscribeWsTopic("camera_activity/front", listener);
    subscribeWsTopic("front/detect/state", detect);
    processWsMessage(msg("camera_activity", activity(true)));
    invalidateCameraActivityCache();
    processWsMessage(msg("camera_activity", activity(true)));
    // the activity snapshot always re-notifies, unchanged ON/OFF topics do not
    expect(listener).toHaveBeenCalledTimes(2);
    expect(detect).toHaveBeenCalledTimes(1);

    processWsMessage(msg("camera_activity", activity(true, false)));
    expect(detect).toHaveBeenCalledTimes(2);
    expect(getWsTopicValue("front/detect/state")).toBe("OFF");
  });

  it("ignores malformed messages", () => {
    expect(() => processWsMessage("not json")).not.toThrow();
    expect(() => processWsMessage("null")).not.toThrow();
    expect(() =>
      processWsMessage(msg("camera_activity", "{broken")),
    ).not.toThrow();
    expect(getWsTopicValue("camera_activity/front")).toBeUndefined();
  });

  it("unsubscribes listeners and feed subscribers", () => {
    const listener = vi.fn();
    const feed = vi.fn();
    const stop = subscribeWsTopic("restart", listener);
    const stopFeed = subscribeWsMessages(feed);

    processWsMessage(msg("restart", "1"));
    stop();
    stopFeed();
    processWsMessage(msg("restart", "2"));

    expect(listener).toHaveBeenCalledTimes(1);
    expect(feed).toHaveBeenCalledTimes(1);
    expect(feed.mock.calls[0][0]).toMatchObject({
      topic: "restart",
      payload: "1",
      id: "0",
    });
  });

  it("clears every value on reset", () => {
    processWsMessage(msg("front/detect/state", "ON"));
    resetWsStore();
    expect(getWsTopicValue("front/detect/state")).toBeUndefined();
  });

  it("collapses resync requests issued in the same task", async () => {
    const send = vi.fn();
    requestCameraActivityResync(send);
    requestCameraActivityResync(send);
    requestCameraActivityResync(send);
    await Promise.resolve();
    expect(send).toHaveBeenCalledTimes(1);

    requestCameraActivityResync(send);
    await Promise.resolve();
    expect(send).toHaveBeenCalledTimes(2);
  });

  it("backs off reconnects exponentially up to 30 seconds", () => {
    expect([0, 1, 2, 3, 4, 5, 6].map(reconnectDelay)).toEqual([
      1000, 2000, 4000, 8000, 16000, 30000, 30000,
    ]);
  });
});

describe("ws connection state", () => {
  afterEach(() => resetWsStore());

  it("notifies only on changes and resets to connecting", () => {
    const listener = vi.fn();
    const stop = subscribeWsConnection(listener);
    expect(getWsConnectionStatus()).toBe("connecting");
    setWsConnectionStatus("open");
    setWsConnectionStatus("open");
    setWsConnectionStatus("disconnected");
    expect(listener).toHaveBeenCalledTimes(2);
    resetWsStore();
    expect(getWsConnectionStatus()).toBe("connecting");
    stop();
    setWsConnectionStatus("open");
    expect(listener).toHaveBeenCalledTimes(3);
  });

  it("forwards reconnectWsNow to the registered provider only", () => {
    const first = vi.fn();
    const second = vi.fn();
    const stopFirst = registerWsReconnect(first);
    const stopSecond = registerWsReconnect(second);
    stopFirst(); // a stale unregister must not remove the newer handler
    reconnectWsNow();
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledTimes(1);
    stopSecond();
    reconnectWsNow();
    expect(second).toHaveBeenCalledTimes(1);
  });
});
