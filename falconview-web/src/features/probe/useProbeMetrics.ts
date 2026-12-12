/**
 * Collects the probe measurements from real browser APIs:
 * - HTMLVideoElement.getVideoPlaybackQuality() per tile,
 * - PerformanceObserver with entryTypes ["longtask"],
 * - requestAnimationFrame deltas for frame rate and p95 frame time.
 * Nothing is estimated; unsupported APIs are reported as unsupported.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import {
  aggregatePlayback,
  counterDelta,
  evaluateVerdict,
  longTaskRate,
  summarizeFrames,
  type FrameSummary,
  type PlaybackAggregate,
  type PlaybackCounters,
  type VerdictResult,
} from "./metrics";

const SNAPSHOT_INTERVAL_MS = 1000;
// about 10 minutes at 60 Hz; older frames drop out of the p95 window
const MAX_FRAME_SAMPLES = 36000;

export type ProbeSnapshot = {
  elapsedMs: number;
  playback: PlaybackAggregate;
  /** Frames since the window started, per tile. */
  perTile: (PlaybackCounters | null)[];
  longTaskSupported: boolean;
  longTaskCount: number;
  longTasksPerSecond: number | null;
  frames: FrameSummary;
  fpsLastSecond: number | null;
  verdict: VerdictResult;
};

export function readCounters(
  video: HTMLVideoElement | null,
): PlaybackCounters | null {
  if (!video || typeof video.getVideoPlaybackQuality !== "function") {
    return null;
  }
  const quality = video.getVideoPlaybackQuality();
  return {
    totalVideoFrames: quality.totalVideoFrames,
    droppedVideoFrames: quality.droppedVideoFrames,
  };
}

export function longTasksSupported(): boolean {
  return (
    typeof PerformanceObserver !== "undefined" &&
    (PerformanceObserver.supportedEntryTypes ?? []).includes("longtask")
  );
}

type Options = {
  /** Returns the tile <video> elements in tile order. */
  getVideos: () => (HTMLVideoElement | null)[];
  mockSource: boolean;
  /** Any change restarts the measurement window. */
  resetKey: string;
};

export function useProbeMetrics({ getVideos, mockSource, resetKey }: Options) {
  const longTaskSupported = useRef(longTasksSupported()).current;
  const windowStart = useRef(performance.now());
  const baselines = useRef<(PlaybackCounters | null)[]>([]);
  const longTaskStarts = useRef<number[]>([]);
  const frameDeltas = useRef<number[]>([]);
  const getVideosRef = useRef(getVideos);
  const mockRef = useRef(mockSource);
  const [snapshot, setSnapshot] = useState<ProbeSnapshot | null>(null);

  useEffect(() => {
    getVideosRef.current = getVideos;
    mockRef.current = mockSource;
  }, [getVideos, mockSource]);

  const takeSnapshot = useCallback((): ProbeSnapshot => {
    const now = performance.now();
    const elapsedMs = now - windowStart.current;
    const videos = getVideosRef.current();
    const tiles = videos.map((video, i) => ({
      current: readCounters(video),
      baseline: baselines.current[i] ?? null,
    }));
    const playback = aggregatePlayback(tiles);
    const perTile = tiles.map((tile) =>
      tile.current ? counterDelta(tile.current, tile.baseline) : null,
    );

    const longTaskCount = longTaskStarts.current.length;
    const longTasksPerSecond = longTaskSupported
      ? longTaskRate(longTaskCount, elapsedMs)
      : null;

    const deltas = frameDeltas.current;
    const frames = summarizeFrames(deltas);

    // frames whose end falls within the last second
    let recent = 0;
    let recentMs = 0;
    for (let i = deltas.length - 1; i >= 0 && recentMs < 1000; i--) {
      recentMs += deltas[i];
      recent++;
    }
    const fpsLastSecond = recentMs > 0 ? (recent * 1000) / recentMs : null;

    return {
      elapsedMs,
      playback,
      perTile,
      longTaskSupported,
      longTaskCount,
      longTasksPerSecond,
      frames,
      fpsLastSecond,
      verdict: evaluateVerdict({
        elapsedMs,
        playback,
        longTasksPerSecond,
        longTaskSupported,
        mockSource: mockRef.current,
      }),
    };
  }, [longTaskSupported]);

  const reset = useCallback(() => {
    windowStart.current = performance.now();
    baselines.current = getVideosRef.current().map(readCounters);
    longTaskStarts.current = [];
    frameDeltas.current = [];
    setSnapshot(null);
  }, []);

  // restart the window whenever the probe configuration changes
  useEffect(() => {
    reset();
  }, [reset, resetKey]);

  // requestAnimationFrame cadence
  useEffect(() => {
    let last: number | null = null;
    let handle = 0;
    const tick = (ts: number) => {
      if (last !== null) {
        const deltas = frameDeltas.current;
        deltas.push(ts - last);
        if (deltas.length > MAX_FRAME_SAMPLES) {
          deltas.splice(0, deltas.length - MAX_FRAME_SAMPLES);
        }
      }
      last = ts;
      handle = requestAnimationFrame(tick);
    };
    handle = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(handle);
  }, []);

  // main-thread long tasks (Chromium only at the time of writing)
  useEffect(() => {
    if (!longTaskSupported) return;
    const observer = new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        if (entry.startTime >= windowStart.current) {
          longTaskStarts.current.push(entry.startTime);
        }
      }
    });
    observer.observe({ entryTypes: ["longtask"] });
    return () => observer.disconnect();
  }, [longTaskSupported]);

  // one React update per second keeps the HUD itself cheap
  useEffect(() => {
    const id = setInterval(
      () => setSnapshot(takeSnapshot()),
      SNAPSHOT_INTERVAL_MS,
    );
    return () => clearInterval(id);
  }, [takeSnapshot]);

  return { snapshot, reset, takeSnapshot, longTaskSupported };
}
