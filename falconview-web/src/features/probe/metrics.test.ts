import { describe, expect, it } from "vitest";
import {
  aggregatePlayback,
  buildMarkdownReport,
  counterDelta,
  evaluateVerdict,
  longTaskRate,
  MIN_SAMPLE_SECONDS,
  percentile,
  summarizeFrames,
  type ProbeReport,
  type VerdictInput,
} from "./metrics";

const counters = (total: number, dropped: number) => ({
  totalVideoFrames: total,
  droppedVideoFrames: dropped,
});

const WARM = MIN_SAMPLE_SECONDS * 1000;

function input(overrides: Partial<VerdictInput> = {}): VerdictInput {
  return {
    elapsedMs: WARM,
    playback: { totalFrames: 1000, droppedFrames: 5, droppedRate: 0.005 },
    longTasksPerSecond: 0.5,
    longTaskSupported: true,
    mockSource: false,
    ...overrides,
  };
}

describe("playback aggregation", () => {
  it("measures frames since the baseline", () => {
    expect(counterDelta(counters(300, 4), counters(100, 1))).toEqual(
      counters(200, 3),
    );
  });

  it("counts from zero when a player reloaded and counters restarted", () => {
    expect(counterDelta(counters(50, 0), counters(400, 2))).toEqual(
      counters(50, 0),
    );
    expect(counterDelta(counters(50, 1), null)).toEqual(counters(50, 1));
  });

  it("sums all tiles into one wall rate and skips missing videos", () => {
    const result = aggregatePlayback([
      { current: counters(600, 6), baseline: counters(100, 1) },
      { current: counters(500, 0), baseline: null },
      { current: null, baseline: counters(10, 0) },
    ]);
    expect(result).toEqual({
      totalFrames: 1000,
      droppedFrames: 5,
      droppedRate: 0.005,
    });
  });

  it("has no rate before frames are decoded", () => {
    expect(aggregatePlayback([]).droppedRate).toBeNull();
    expect(
      aggregatePlayback([{ current: counters(0, 0), baseline: null }])
        .droppedRate,
    ).toBeNull();
  });
});

describe("frame and long task statistics", () => {
  it("uses the nearest-rank percentile", () => {
    const values = Array.from({ length: 100 }, (_, i) => i + 1);
    expect(percentile(values, 95)).toBe(95);
    expect(percentile(values, 100)).toBe(100);
    expect(percentile(values, 0)).toBe(1);
    expect(percentile([7], 95)).toBe(7);
    expect(percentile([], 95)).toBeNull();
    expect(percentile([30, 10, 20], 50)).toBe(20);
  });

  it("derives fps and p95 from rAF deltas", () => {
    const deltas = [...Array(95).fill(16), ...Array(5).fill(50)];
    const summary = summarizeFrames(deltas);
    expect(summary.frames).toBe(100);
    expect(summary.fps).toBeCloseTo((100 * 1000) / (95 * 16 + 5 * 50));
    expect(summary.p95FrameMs).toBe(16);
    expect(summarizeFrames([]).fps).toBeNull();
  });

  it("reports long tasks per second", () => {
    expect(longTaskRate(6, 3000)).toBe(2);
    expect(longTaskRate(0, 0)).toBeNull();
  });
});

describe("verdict", () => {
  it("passes below both thresholds", () => {
    expect(evaluateVerdict(input())).toEqual({ verdict: "pass", reasons: [] });
  });

  it("waits for the warm-up window", () => {
    expect(evaluateVerdict(input({ elapsedMs: WARM - 1 }))).toEqual({
      verdict: "pending",
      reasons: ["warmup"],
    });
  });

  it("fails at exactly 1% dropped frames", () => {
    const result = evaluateVerdict(
      input({
        playback: { totalFrames: 1000, droppedFrames: 10, droppedRate: 0.01 },
      }),
    );
    expect(result).toEqual({ verdict: "fail", reasons: ["droppedFrames"] });
  });

  it("fails at exactly 2 long tasks per second", () => {
    expect(evaluateVerdict(input({ longTasksPerSecond: 2 }))).toEqual({
      verdict: "fail",
      reasons: ["longTasks"],
    });
  });

  it("lists both failures", () => {
    const result = evaluateVerdict(
      input({
        longTasksPerSecond: 3,
        playback: { totalFrames: 100, droppedFrames: 50, droppedRate: 0.5 },
      }),
    );
    expect(result.reasons).toEqual(["droppedFrames", "longTasks"]);
  });

  it("needs decoded frames", () => {
    expect(
      evaluateVerdict(
        input({
          playback: { totalFrames: 0, droppedFrames: 0, droppedRate: null },
        }),
      ),
    ).toEqual({ verdict: "pending", reasons: ["noFrames"] });
  });

  it("is incomplete without long task support", () => {
    expect(
      evaluateVerdict(
        input({ longTaskSupported: false, longTasksPerSecond: null }),
      ),
    ).toEqual({ verdict: "incomplete", reasons: ["longTaskUnsupported"] });
  });

  it("never passes a mock source", () => {
    expect(evaluateVerdict(input({ mockSource: true }))).toEqual({
      verdict: "incomplete",
      reasons: ["mockSource"],
    });
    expect(
      evaluateVerdict(input({ mockSource: true, longTasksPerSecond: 5 })),
    ).toEqual({
      verdict: "fail",
      reasons: ["longTasks", "mockSource"],
    });
  });
});

describe("markdown report", () => {
  const report: ProbeReport = {
    generatedAt: new Date("2026-12-12T05:00:00Z"),
    userAgent: "TestAgent/1.0",
    viewport: { width: 1920, height: 1080, dpr: 2 },
    source: "live",
    protocol: "mse",
    blurBlocks: 3,
    blurSupported: true,
    reducedTransparency: false,
    cameras: ["front", "back"],
    elapsedMs: 30000,
    playback: { totalFrames: 8000, droppedFrames: 40, droppedRate: 0.005 },
    longTaskSupported: true,
    longTaskCount: 9,
    longTasksPerSecond: 0.3,
    frames: { frames: 1800, fps: 60, p95FrameMs: 17.2 },
    verdict: { verdict: "pass", reasons: [] },
    tiles: [
      { index: 0, stream: "front", frames: counters(900, 5), error: null },
      { index: 1, stream: "back|cam", frames: null, error: "stalled: timeout" },
    ],
  };

  it("renders every measured value through the translator", () => {
    const text = buildMarkdownReport(report, (key) => `[${key}]`);
    expect(text).toContain("# [report.title]");
    expect(text).toContain("2026-12-12T05:00:00.000Z");
    expect(text).toContain("1920x1080 @2x");
    expect(text).toContain("## [hud.verdict]: [hud.verdictValue.pass]");
    expect(text).toContain("| [hud.droppedRate] | 0.50% | < 1% |");
    expect(text).toContain("| [hud.longTasks] | 0.30 | < 2 |");
    expect(text).toContain("| [hud.p95] | 17.2 ms | |");
    expect(text).toContain("| 1 | front | 5 / 900 | 0.56% |");
    // pipes in stream names must not break the table
    expect(text).toContain(
      "| 2 | back\\|cam (stalled: timeout) | [hud.notAvailable] |",
    );
  });

  it("marks unsupported long tasks instead of inventing a value", () => {
    const text = buildMarkdownReport(
      { ...report, longTaskSupported: false, longTasksPerSecond: null },
      (key) => key,
    );
    expect(text).toContain("| hud.longTasks | hud.unsupported | < 2 |");
    expect(text).toContain("| hud.longTaskCount | hud.notAvailable | |");
  });
});
