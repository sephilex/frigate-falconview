import { describe, expect, it } from "vitest";
import {
  getProtocolCandidates,
  isLiveProtocol,
  isLiveProtocolSetting,
  isStreamRestreamed,
  LIVE_PROTOCOLS,
  nextFallbackProtocol,
  resolveCameraStream,
  resolveInitialProtocol,
} from "./liveProtocol";

describe("live protocol policy and fallback", () => {
  it("never includes or accepts HLS in live protocols", () => {
    expect(LIVE_PROTOCOLS).toEqual(["webrtc", "mse", "jsmpeg"]);
    expect(LIVE_PROTOCOLS as readonly string[]).not.toContain("hls");
    expect(isLiveProtocol("hls")).toBe(false);
    expect(isLiveProtocolSetting("hls")).toBe(false);
    expect(
      getProtocolCandidates(true, { webrtc: true, mse: true }),
    ).not.toContain("hls");
  });

  it("falls back webrtc -> mse -> jsmpeg for restreamed cameras", () => {
    const candidates = getProtocolCandidates(true, { webrtc: true, mse: true });
    expect(candidates).toEqual(["webrtc", "mse", "jsmpeg"]);
    expect(nextFallbackProtocol("webrtc", candidates)).toBe("mse");
    expect(nextFallbackProtocol("mse", candidates)).toBe("jsmpeg");
    expect(nextFallbackProtocol("jsmpeg", candidates)).toBeNull();
  });

  it("uses jsmpeg directly when stream is not restreamed through go2rtc", () => {
    const config = { go2rtc: { streams: { front_door: "rtsp://..." } } };
    expect(isStreamRestreamed("front_door", config)).toBe(true);
    expect(isStreamRestreamed("back_yard", config)).toBe(false);
    expect(getProtocolCandidates(false, { webrtc: true, mse: true })).toEqual([
      "jsmpeg",
    ]);
    expect(
      resolveInitialProtocol("webrtc", false, { webrtc: true, mse: true }),
    ).toBe("jsmpeg");
  });

  it("skips unsupported browser protocols in auto mode", () => {
    expect(
      resolveInitialProtocol("auto", true, { webrtc: false, mse: true }),
    ).toBe("mse");
    expect(
      resolveInitialProtocol("auto", true, { webrtc: false, mse: false }),
    ).toBe("jsmpeg");
  });

  it("resolves main and sub stream names from camera live.streams", () => {
    const cam = {
      live: {
        streams: {
          "Main stream": "front_main",
          "Sub stream": "front_sub",
        },
      },
    };
    expect(resolveCameraStream("front", cam, "auto", "main")).toEqual({
      streamName: "front_main",
      resolvedQuality: "main",
      hasMultipleStreams: true,
    });
    expect(resolveCameraStream("front", cam, "auto", "sub")).toEqual({
      streamName: "front_sub",
      resolvedQuality: "sub",
      hasMultipleStreams: true,
    });
    expect(resolveCameraStream("front", cam, "main", "sub")).toEqual({
      streamName: "front_main",
      resolvedQuality: "main",
      hasMultipleStreams: true,
    });
  });
});
