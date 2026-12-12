/**
 * Probe metric aggregation and the pass or fail rule for decision D8
 * (docs/falconview-ui/07-engineering-roadmap.md): with 9 live streams under
 * glass blur, dropped frames must stay below 1% and main-thread long tasks
 * below 2 per second. Everything here is pure so it can be unit tested; the
 * browser measurements are collected in useProbeMetrics.ts.
 */

export const PROBE_THRESHOLDS = {
  /** Fraction of frames, exclusive upper bound. */
  maxDroppedFrameRate: 0.01,
  /** Long tasks per second, exclusive upper bound. */
  maxLongTasksPerSecond: 2,
} as const;

/** Seconds of data required before a verdict is given. */
export const MIN_SAMPLE_SECONDS = 10;

export type PlaybackCounters = {
  totalVideoFrames: number;
  droppedVideoFrames: number;
};

export type TileSample = {
  current: PlaybackCounters | null;
  baseline: PlaybackCounters | null;
};

export type PlaybackAggregate = {
  totalFrames: number;
  droppedFrames: number;
  /** Fraction in [0, 1], or null when no frames were decoded. */
  droppedRate: number | null;
};

/**
 * Frames decoded and dropped since the baseline. Counters restart when a
 * player reloads its source, so a value below the baseline counts from zero.
 */
export function counterDelta(
  current: PlaybackCounters,
  baseline: PlaybackCounters | null,
): PlaybackCounters {
  if (
    !baseline ||
    current.totalVideoFrames < baseline.totalVideoFrames ||
    current.droppedVideoFrames < baseline.droppedVideoFrames
  ) {
    return { ...current };
  }
  return {
    totalVideoFrames: current.totalVideoFrames - baseline.totalVideoFrames,
    droppedVideoFrames:
      current.droppedVideoFrames - baseline.droppedVideoFrames,
  };
}

/** Sums per-tile deltas into one dropped frame rate for the whole wall. */
export function aggregatePlayback(tiles: TileSample[]): PlaybackAggregate {
  let totalFrames = 0;
  let droppedFrames = 0;
  for (const tile of tiles) {
    if (!tile.current) continue;
    const delta = counterDelta(tile.current, tile.baseline);
    totalFrames += delta.totalVideoFrames;
    droppedFrames += delta.droppedVideoFrames;
  }
  return {
    totalFrames,
    droppedFrames,
    droppedRate: totalFrames > 0 ? droppedFrames / totalFrames : null,
  };
}

/** Nearest-rank percentile; returns null for an empty list. */
export function percentile(
  values: readonly number[],
  p: number,
): number | null {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const rank = Math.ceil((Math.min(Math.max(p, 0), 100) / 100) * sorted.length);
  return sorted[Math.max(rank - 1, 0)];
}

export type FrameSummary = {
  frames: number;
  fps: number | null;
  p95FrameMs: number | null;
};

/** Summarizes requestAnimationFrame deltas (milliseconds between frames). */
export function summarizeFrames(deltasMs: readonly number[]): FrameSummary {
  const total = deltasMs.reduce((sum, d) => sum + d, 0);
  return {
    frames: deltasMs.length,
    fps: total > 0 ? (deltasMs.length * 1000) / total : null,
    p95FrameMs: percentile(deltasMs, 95),
  };
}

/** Long tasks per second over the window, or null before any time passed. */
export function longTaskRate(count: number, elapsedMs: number): number | null {
  if (elapsedMs <= 0) return null;
  return count / (elapsedMs / 1000);
}

export type ProbeVerdict = "pending" | "pass" | "fail" | "incomplete";

export type VerdictReason =
  | "warmup"
  | "noFrames"
  | "droppedFrames"
  | "longTasks"
  | "longTaskUnsupported"
  | "mockSource";

export type VerdictInput = {
  elapsedMs: number;
  playback: PlaybackAggregate;
  longTasksPerSecond: number | null;
  longTaskSupported: boolean;
  mockSource: boolean;
};

export type VerdictResult = {
  verdict: ProbeVerdict;
  reasons: VerdictReason[];
};

/**
 * Applies the D8 thresholds. A threshold that is exceeded fails at once;
 * passing needs MIN_SAMPLE_SECONDS of data, decoded frames and a long task
 * measurement. A mock source can never pass, since it says nothing about
 * live decoding.
 */
export function evaluateVerdict(input: VerdictInput): VerdictResult {
  const reasons: VerdictReason[] = [];
  const { playback } = input;

  const droppedFail =
    playback.droppedRate !== null &&
    playback.droppedRate >= PROBE_THRESHOLDS.maxDroppedFrameRate;
  const longTaskFail =
    input.longTaskSupported &&
    input.longTasksPerSecond !== null &&
    input.elapsedMs >= 1000 &&
    input.longTasksPerSecond >= PROBE_THRESHOLDS.maxLongTasksPerSecond;

  if (droppedFail) reasons.push("droppedFrames");
  if (longTaskFail) reasons.push("longTasks");

  const warm = input.elapsedMs >= MIN_SAMPLE_SECONDS * 1000;

  // Failures are reported only after warm-up, since startup (decoder init,
  // first keyframe) is expected to be noisy.
  if (warm && reasons.length > 0) {
    if (input.mockSource) reasons.push("mockSource");
    return { verdict: "fail", reasons };
  }

  if (!warm) {
    return { verdict: "pending", reasons: ["warmup"] };
  }

  if (playback.totalFrames === 0) {
    return { verdict: "pending", reasons: ["noFrames"] };
  }

  const missing: VerdictReason[] = [];
  if (!input.longTaskSupported) missing.push("longTaskUnsupported");
  if (input.mockSource) missing.push("mockSource");
  if (missing.length > 0) {
    return { verdict: "incomplete", reasons: missing };
  }

  return { verdict: "pass", reasons: [] };
}

export type TileReport = {
  index: number;
  stream: string;
  frames: PlaybackCounters | null;
  error: string | null;
};

export type ProbeReport = {
  generatedAt: Date;
  userAgent: string;
  viewport: { width: number; height: number; dpr: number };
  source: string;
  protocol: string;
  blurBlocks: number;
  blurSupported: boolean;
  reducedTransparency: boolean;
  cameras: string[];
  elapsedMs: number;
  playback: PlaybackAggregate;
  longTaskSupported: boolean;
  longTaskCount: number;
  longTasksPerSecond: number | null;
  frames: FrameSummary;
  verdict: VerdictResult;
  tiles: TileReport[];
};

export type Translate = (
  key: string,
  options?: Record<string, unknown>,
) => string;

export function formatPercent(rate: number | null, digits = 2): string | null {
  return rate === null ? null : `${(rate * 100).toFixed(digits)}%`;
}

export function formatNumber(value: number | null, digits = 1): string | null {
  return value === null ? null : value.toFixed(digits);
}

/** Markdown table cells must not contain pipes or newlines. */
function cell(text: string): string {
  return text.replace(/\|/g, "\\|").replace(/\r?\n/g, " ");
}

/** Builds the Markdown report copied from the probe page. */
export function buildMarkdownReport(report: ProbeReport, t: Translate): string {
  const na = t("hud.notAvailable");
  const yesNo = (v: boolean) => (v ? t("report.yes") : t("report.no"));
  const reasons = report.verdict.reasons
    .map((r) => t(`hud.reason.${r}`, { seconds: MIN_SAMPLE_SECONDS }))
    .join("; ");
  const verdictText = t(`hud.verdictValue.${report.verdict.verdict}`);

  const lines: string[] = [
    `# ${t("report.title")}`,
    "",
    `- ${t("report.generated")}: ${report.generatedAt.toISOString()}`,
    `- ${t("report.userAgent")}: ${report.userAgent}`,
    `- ${t("report.viewport")}: ${report.viewport.width}x${report.viewport.height} @${report.viewport.dpr}x`,
    `- ${t("report.source")}: ${report.source}`,
    `- ${t("report.protocol")}: ${report.protocol}`,
    `- ${t("report.blur")}: ${report.blurBlocks}`,
    `- ${t("report.blurSupport")}: ${yesNo(report.blurSupported)}`,
    `- ${t("report.reducedTransparency")}: ${yesNo(report.reducedTransparency)}`,
    `- ${t("report.cameras")}: ${report.cameras.join(", ") || na}`,
    `- ${t("report.tiles")}: ${report.tiles.length}`,
    `- ${t("report.duration")}: ${(report.elapsedMs / 1000).toFixed(1)} s`,
    "",
    `## ${t("hud.verdict")}: ${verdictText}`,
    "",
  ];

  if (reasons) {
    lines.push(reasons, "");
  }

  const lt = report.longTaskSupported
    ? (formatNumber(report.longTasksPerSecond, 2) ?? na)
    : t("hud.unsupported");

  lines.push(
    `| ${t("report.metric")} | ${t("report.value")} | ${t("report.target")} |`,
    "| --- | --- | --- |",
    `| ${t("hud.droppedRate")} | ${formatPercent(report.playback.droppedRate) ?? na} | < 1% |`,
    `| ${t("hud.frames")} | ${report.playback.droppedFrames} / ${report.playback.totalFrames} | |`,
    `| ${t("hud.longTasks")} | ${lt} | < 2 |`,
    `| ${t("hud.longTaskCount")} | ${report.longTaskSupported ? report.longTaskCount : na} | |`,
    `| ${t("hud.fps")} | ${formatNumber(report.frames.fps) ?? na} | |`,
    `| ${t("hud.p95")} | ${formatNumber(report.frames.p95FrameMs) ?? na} ms | |`,
    "",
    `## ${t("report.tileTable")}`,
    "",
    `| ${t("report.tile")} | ${t("report.stream")} | ${t("hud.frames")} | ${t("hud.droppedRate")} |`,
    "| --- | --- | --- | --- |",
  );

  for (const tile of report.tiles) {
    const frames = tile.frames;
    const rate =
      frames && frames.totalVideoFrames > 0
        ? frames.droppedVideoFrames / frames.totalVideoFrames
        : null;
    const status = tile.error ? ` (${tile.error})` : "";
    lines.push(
      `| ${tile.index + 1} | ${cell(tile.stream)}${cell(status)} | ${
        frames
          ? `${frames.droppedVideoFrames} / ${frames.totalVideoFrames}`
          : na
      } | ${formatPercent(rate) ?? na} |`,
    );
  }

  return `${lines.join("\n")}\n`;
}
