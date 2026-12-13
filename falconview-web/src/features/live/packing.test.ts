import { describe, expect, it } from "vitest";
import {
  mergeCameraOrder,
  moveCameraByStep,
  packWall,
  paginateCameras,
  pickAutoStreamQuality,
  placeWallGrid,
  resolveAccessibleGroups,
  resolveBigSetForPage,
  resolveVisibleCameras,
  swapCameraOrder,
} from "./packing";

describe("wall packing and layout engine", () => {
  it("packs 1+5 layout into 3x3 with zero gaps using first-free-spot dense packing", () => {
    const grid = placeWallGrid(
      [
        { id: "a", span: 2 },
        { id: "b", span: 1 },
        { id: "c", span: 1 },
        { id: "d", span: 1 },
        { id: "e", span: 1 },
        { id: "f", span: 1 },
      ],
      3,
    );
    expect(grid.rows).toBe(3);
    expect(grid.placements).toEqual([
      { id: "a", col: 0, row: 0, span: 2 },
      { id: "b", col: 2, row: 0, span: 1 },
      { id: "c", col: 2, row: 1, span: 1 },
      { id: "d", col: 0, row: 2, span: 1 },
      { id: "e", col: 1, row: 2, span: 1 },
      { id: "f", col: 2, row: 2, span: 1 },
    ]);
  });

  it("backfills holes before an enlarged 2x2 tile when a tile cannot fit at row end", () => {
    // Tile 0 (1x1) at (0,0), Tile 1 (1x1) at (1,0), Tile 2 (2x2) needs 2 cols
    // so in a 3-col grid Tile 2 goes to (0,1), leaving (2,0) free for Tile 3!
    const grid = placeWallGrid(
      [
        { id: "cam1", span: 1 },
        { id: "cam2", span: 1 },
        { id: "big", span: 2 },
        { id: "cam4", span: 1 },
      ],
      3,
    );
    expect(grid.rows).toBe(3);
    expect(grid.placements.find((p) => p.id === "big")).toEqual({
      id: "big",
      col: 0,
      row: 1,
      span: 2,
    });
    expect(grid.placements.find((p) => p.id === "cam4")).toEqual({
      id: "cam4",
      col: 2,
      row: 0,
      span: 1,
    });
  });

  it("computes optimal columns and falls back to scrollable when tiles drop under 200px", () => {
    const desktop = packWall(
      Array.from({ length: 4 }, (_, i) => ({ id: `c${i}`, big: false })),
      1440,
      810,
      { gap: 6 },
    );
    expect(desktop.cols).toBe(2);
    expect(desktop.rows).toBe(2);
    expect(desktop.scrollable).toBe(false);
    expect(desktop.tileWidth).toBeGreaterThan(700);

    const cramped = packWall(
      Array.from({ length: 16 }, (_, i) => ({ id: `c${i}`, big: false })),
      500,
      300,
      { gap: 6, minTileWidth: 200 },
    );
    expect(cramped.scrollable).toBe(true);
    expect(cramped.cols).toBe(2);
    expect(cramped.tileWidth).toBeGreaterThanOrEqual(200);
  });

  it("respects fullscreen 2px gap vs normal 6px gap", () => {
    const items = [
      { id: "a", big: false },
      { id: "b", big: false },
    ];
    const normal = packWall(items, 1000, 800, { gap: 6 });
    const full = packWall(items, 1000, 800, { gap: 2 });
    expect(normal.gap).toBe(6);
    expect(full.gap).toBe(2);
    expect(full.tileWidth).toBeGreaterThan(normal.tileWidth);
  });

  it("paginates cameras according to layout capacity and clamps out-of-range page", () => {
    const cams = ["a", "b", "c", "d", "e", "f", "g"];
    expect(paginateCameras(cams, "2x2", 0)).toEqual({
      page: 0,
      totalPages: 2,
      items: ["a", "b", "c", "d"],
    });
    expect(paginateCameras(cams, "2x2", 5)).toEqual({
      page: 1,
      totalPages: 2,
      items: ["e", "f", "g"],
    });
    expect(paginateCameras(cams, "auto", 2)).toEqual({
      page: 0,
      totalPages: 1,
      items: cams,
    });
  });

  it("ignores big flag when only one tile is visible on the page", () => {
    expect(resolveBigSetForPage(["a"], new Set(["a"]))).toEqual(new Set());
    expect(resolveBigSetForPage(["a", "b"], new Set(["a", "z"]))).toEqual(
      new Set(["a"]),
    );
  });

  it("filters camera groups by allowed cameras and hides empty restricted groups", () => {
    const groups = resolveAccessibleGroups(["front", "drive"], {
      outdoor: { cameras: ["front", "drive", "secret"], order: 1 },
      indoor: { cameras: ["secret", "attic"], order: 2 },
    });
    expect(groups.map((g) => g.id)).toEqual(["all", "outdoor"]);
    expect(groups[1].cameras).toEqual(["front", "drive"]);
  });

  it("merges custom camera order with server allowed cameras cleanly", () => {
    expect(
      mergeCameraOrder(["a", "b", "c", "d"], ["c", "removed", "a"]),
    ).toEqual(["c", "a", "b", "d"]);
    const groups = resolveAccessibleGroups(["a", "b", "c"], {
      entry: { cameras: ["a", "c"], order: 0 },
    });
    expect(resolveVisibleCameras(["c", "a", "b"], "entry", groups)).toEqual([
      "c",
      "a",
    ]);
  });

  it("swaps and moves cameras by step without mutating inputs", () => {
    const original = ["a", "b", "c", "d"];
    expect(swapCameraOrder(original, "a", "c")).toEqual(["c", "b", "a", "d"]);
    expect(original).toEqual(["a", "b", "c", "d"]);

    // Visible subset ["b", "d"]: moving "d" earlier swaps "d" and "b"
    expect(moveCameraByStep(original, ["b", "d"], "d", -1)).toEqual([
      "a",
      "d",
      "c",
      "b",
    ]);
    // Boundary: moving first visible item earlier is a no-op
    expect(moveCameraByStep(original, ["b", "d"], "b", -1)).toEqual(original);
  });

  it("picks main vs sub stream from rendered tile pixels and capped DPR", () => {
    expect(pickAutoStreamQuality(480, 1)).toBe("sub");
    expect(pickAutoStreamQuality(600, 2)).toBe("main");
    expect(pickAutoStreamQuality(400, 3)).toBe("sub"); // DPR capped at 2 -> 800 <= 1000
  });
});
