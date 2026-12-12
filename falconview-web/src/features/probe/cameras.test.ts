import { describe, expect, it } from "vitest";
import { fillTiles, selectProbeStreams } from "./cameras";

describe("probe streams", () => {
  it("keeps enabled cameras in dashboard order with their live stream", () => {
    const streams = selectProbeStreams({
      cameras: {
        yard: {
          ui: { order: 2 },
          live: { streams: { Main: "yard_main", Sub: "yard_sub" } },
        },
        door: { ui: { order: 1 } },
        attic: { enabled: false },
        garage: { ui: { order: 2 } },
      },
      go2rtc: { streams: { yard_main: ["rtsp://x"], door: ["rtsp://y"] } },
    });
    expect(streams).toEqual([
      { camera: "door", stream: "door", restreamed: true },
      { camera: "garage", stream: "garage", restreamed: false },
      { camera: "yard", stream: "yard_main", restreamed: true },
    ]);
  });

  it("handles a config without cameras or go2rtc", () => {
    expect(selectProbeStreams({})).toEqual([]);
    expect(
      selectProbeStreams({ cameras: { a: {} }, go2rtc: { streams: null } }),
    ).toEqual([{ camera: "a", stream: "a", restreamed: false }]);
  });

  it("repeats cameras to fill nine tiles", () => {
    expect(fillTiles(["a", "b"]).join("")).toBe("ababababa");
    expect(fillTiles(Array.from({ length: 12 }, (_, i) => i))).toHaveLength(9);
    expect(fillTiles([])).toEqual([]);
  });
});
