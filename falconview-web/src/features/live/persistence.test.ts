import { beforeEach, describe, expect, it } from "vitest";
import {
  buildWallSearchParams,
  parseWallSearchParams,
  readStoredOrder,
  readStoredPresets,
  readStreamPrefs,
  writeStoredOrder,
  writeStoredPresets,
  writeStreamPrefs,
} from "./persistence";

describe("live persistence and URL search state", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it("round-trips order, presets, and stream preferences in localStorage", () => {
    writeStoredOrder(localStorage, ["garage", "front_door"]);
    expect(readStoredOrder(localStorage)).toEqual(["garage", "front_door"]);

    const presets = [
      {
        id: "p1",
        name: "Entry",
        group: "outdoor",
        layout: "1+5" as const,
        big: ["front_door"],
      },
    ];
    writeStoredPresets(localStorage, presets);
    expect(readStoredPresets(localStorage)).toEqual(presets);

    writeStreamPrefs(localStorage, {
      front_door: { protocol: "mse", quality: "main" },
    });
    expect(readStreamPrefs(localStorage)).toEqual({
      front_door: { protocol: "mse", quality: "main" },
    });
  });

  it("parses shareable URL query parameters and strips unauthorized cameras/groups", () => {
    const params = new URLSearchParams(
      "group=outdoor&layout=1%2B5&big=front_door,secret_cam&mode=rec&t=1765500123&anchor=front_door&play=1&ms=1",
    );
    const parsed = parseWallSearchParams(params, {
      allowedCameras: ["front_door", "garage"],
      availableGroups: ["all", "outdoor"],
    });
    expect(parsed).toEqual({
      group: "outdoor",
      layout: "1+5",
      big: ["front_door"],
      mode: "rec",
      t: 1765500123,
      anchor: "front_door",
      play: true,
      motionSearch: true,
    });
  });

  it("ignores unknown groups, invalid layouts, and forces rec mode when t is set", () => {
    const params = new URLSearchParams(
      "group=hidden&layout=bogus&t=1765500500&anchor=secret",
    );
    const parsed = parseWallSearchParams(params, {
      allowedCameras: ["front_door"],
      availableGroups: ["all"],
    });
    expect(parsed).toEqual({
      t: 1765500500,
      mode: "rec",
    });
  });

  it("serializes shareable wall search parameters", () => {
    const qs = buildWallSearchParams({
      group: "outdoor",
      layout: "2x2",
      big: new Set(["front_door"]),
      mode: "rec",
      t: 1765500500.7,
      anchor: "front_door",
    });
    expect(qs.get("group")).toBe("outdoor");
    expect(qs.get("layout")).toBe("2x2");
    expect(qs.get("big")).toBe("front_door");
    expect(qs.get("mode")).toBe("rec");
    expect(qs.get("t")).toBe("1765500500");
    expect(qs.get("anchor")).toBe("front_door");
  });
});
