/**
 * Shared-clock Zustand store + rAF ticker for synchronized multi-camera and
 * single-camera playback (DESIGN.md section 6.5 / decision D12).
 */
import { useEffect, useRef } from "react";
import { create } from "zustand";
import type { PlaybackRate, ReviewSegment, TimelineLayerKey } from "./types";

export const ALL_PLAYBACK_RATES: readonly PlaybackRate[] = [
  0.5, 1, 2, 4, 8, 16,
] as const;

export const SAFARI_PLAYBACK_RATES: readonly PlaybackRate[] = [
  0.5, 1, 2,
] as const;

export const ZOOM_SPANS_SECONDS = [
  86400, 43200, 21600, 3600, 900, 300, 60,
] as const;

export const DEFAULT_ZOOM_LEVEL = 3; // 1 hour (3600s)
export const EVENT_LEAD_SECONDS = 3;

export function isSafariBrowser(
  userAgent: string = typeof navigator !== "undefined"
    ? navigator.userAgent
    : "",
): boolean {
  return /^((?!chrome|android|crios|fxios).)*safari/i.test(userAgent);
}

export function getSupportedPlaybackRates(
  userAgent?: string,
): readonly PlaybackRate[] {
  return isSafariBrowser(userAgent)
    ? SAFARI_PLAYBACK_RATES
    : ALL_PLAYBACK_RATES;
}

export function stepPlaybackRate(
  current: PlaybackRate,
  delta: -1 | 1,
  rates: readonly PlaybackRate[],
): PlaybackRate {
  const index = rates.indexOf(current);
  const start = index < 0 ? rates.indexOf(1) : index;
  const clamped = Math.min(Math.max(0, start + delta), rates.length - 1);
  return rates[clamped];
}

export function clampPlaybackTimestamp(
  timestamp: number,
  nowSeconds: number = Date.now() / 1000,
): number {
  return Math.min(timestamp, nowSeconds - 1);
}

export function localDayStartEpoch(epochSeconds: number): number {
  const d = new Date(epochSeconds * 1000);
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime() / 1000;
}

export function findAdjacentEvent(
  events: readonly ReviewSegment[],
  currentTime: number,
  direction: -1 | 1,
  layers: { alert: boolean; detection: boolean },
): ReviewSegment | null {
  const filtered = events
    .filter((ev) =>
      ev.severity === "alert"
        ? layers.alert
        : ev.severity === "detection"
          ? layers.detection
          : false,
    )
    .sort((a, b) => a.start_time - b.start_time);

  if (direction > 0) {
    return (
      filtered.find(
        (ev) => ev.start_time - EVENT_LEAD_SECONDS > currentTime + 1,
      ) ?? null
    );
  }
  for (let i = filtered.length - 1; i >= 0; i--) {
    if (filtered[i].start_time - EVENT_LEAD_SECONDS < currentTime - 2) {
      return filtered[i];
    }
  }
  return null;
}

export type WallClockState = {
  mode: "live" | "rec";
  t: number;
  playing: boolean;
  rate: PlaybackRate;
  scrubbing: boolean;
  anchorCamera: string | null;
  layers: Record<TimelineLayerKey, boolean>;
  splitTracks: boolean;
  zoomLevel: number;
  selection: {
    active: boolean;
    start: number | null;
    end: number | null;
  };
  motionSearchMarks: number[];
  /** cameras still loading transcoded video; the clock waits for them */
  holds: readonly string[];

  setHold: (camera: string, held: boolean) => void;
  enterRecorded: (timestamp?: number, autoPlay?: boolean) => void;
  enterLive: () => void;
  seek: (timestamp: number, scrubbing?: boolean) => void;
  tickAdvance: (nextTimestamp: number) => void;
  setPlaying: (playing: boolean) => void;
  togglePlaying: () => void;
  setRate: (rate: PlaybackRate) => void;
  stepRate: (delta: -1 | 1, rates?: readonly PlaybackRate[]) => PlaybackRate;
  setAnchorCamera: (camera: string | null) => void;
  toggleLayer: (layer: TimelineLayerKey) => void;
  setSplitTracks: (split: boolean) => void;
  setZoomLevel: (level: number) => void;
  stepZoom: (delta: -1 | 1) => void;
  setSelectionActive: (active: boolean) => void;
  setSelectionRange: (start: number | null, end: number | null) => void;
  markInPoint: (nowSeconds?: number) => void;
  markOutPoint: (nowSeconds?: number) => void;
  setMotionSearchMarks: (marks: number[]) => void;
};

export function createWallClockStore() {
  const initialNow = Math.floor(Date.now() / 1000) - 60;

  return create<WallClockState>()((set, get) => ({
    mode: "live",
    t: initialNow,
    playing: false,
    rate: 1,
    scrubbing: false,
    anchorCamera: null,
    layers: { alert: true, detection: true, motion: true },
    splitTracks: false,
    zoomLevel: DEFAULT_ZOOM_LEVEL,
    selection: { active: false, start: null, end: null },
    motionSearchMarks: [],
    holds: [],

    enterRecorded: (timestamp, autoPlay = false) => {
      const now = Date.now() / 1000;
      const target = clampPlaybackTimestamp(
        timestamp ?? Math.floor(now) - 60,
        now,
      );
      set({
        mode: "rec",
        t: target,
        playing: autoPlay,
        scrubbing: false,
      });
    },

    enterLive: () => {
      set({
        mode: "live",
        playing: false,
        scrubbing: false,
        selection: { active: false, start: null, end: null },
        motionSearchMarks: [],
      });
    },

    seek: (timestamp, scrubbing = false) => {
      const clamped = clampPlaybackTimestamp(timestamp);
      set({ t: clamped, scrubbing });
    },

    tickAdvance: (nextTimestamp) => {
      set({ t: nextTimestamp });
    },

    setPlaying: (playing) => {
      const now = Date.now() / 1000;
      const state = get();
      if (playing && state.t > now - 3) {
        set({ playing: true, t: clampPlaybackTimestamp(now - 60, now) });
      } else {
        set({ playing });
      }
    },

    togglePlaying: () => {
      get().setPlaying(!get().playing);
    },

    setRate: (rate) => set({ rate }),

    stepRate: (delta, rates = getSupportedPlaybackRates()) => {
      const next = stepPlaybackRate(get().rate, delta, rates);
      set({ rate: next });
      return next;
    },

    setAnchorCamera: (camera) => set({ anchorCamera: camera || null }),

    toggleLayer: (layer) =>
      set((state) => ({
        layers: { ...state.layers, [layer]: !state.layers[layer] },
      })),

    setSplitTracks: (split) => set({ splitTracks: split }),

    setZoomLevel: (level) => {
      const clamped = Math.min(
        Math.max(0, Math.round(level)),
        ZOOM_SPANS_SECONDS.length - 1,
      );
      set({ zoomLevel: clamped });
    },

    stepZoom: (delta) => {
      get().setZoomLevel(get().zoomLevel + delta);
    },

    setSelectionActive: (active) => {
      set((state) => ({
        playing: active ? false : state.playing,
        selection: active
          ? {
              active: true,
              start: state.selection.start,
              end: state.selection.end,
            }
          : { active: false, start: null, end: null },
      }));
    },

    setSelectionRange: (start, end) => {
      if (start === null || end === null) {
        set((state) => ({
          selection: { ...state.selection, start, end },
        }));
        return;
      }
      const lo = Math.min(start, end);
      const hi = Math.min(Math.max(start, end), Date.now() / 1000);
      set((state) => ({
        selection: {
          ...state.selection,
          active: true,
          start: lo,
          end: Math.max(lo + 1, hi),
        },
      }));
    },

    markInPoint: (nowSeconds = Date.now() / 1000) => {
      const { t, selection } = get();
      const end =
        selection.end !== null
          ? Math.max(selection.end, t + 1)
          : Math.min(t + 30, nowSeconds);
      set({
        playing: false,
        selection: { active: true, start: t, end },
      });
    },

    markOutPoint: () => {
      const { t, selection } = get();
      const start =
        selection.start !== null ? Math.min(selection.start, t - 1) : t - 30;
      set({
        playing: false,
        selection: { active: true, start, end: t },
      });
    },

    setHold: (camera, held) => {
      const { holds } = get();
      if (holds.includes(camera) === held) return;
      set({
        holds: held
          ? [...holds, camera]
          : holds.filter((item) => item !== camera),
      });
    },

    setMotionSearchMarks: (marks) => set({ motionSearchMarks: marks }),
  }));
}

export const useWallClockStore = createWallClockStore();

/**
 * Advances the shared WallClock via requestAnimationFrame while in recorded
 * playing mode and pauses automatically when hidden or scrubbing.
 */
export function useWallClockTicker(
  cameraCount: number,
  onReachedLatest?: () => void,
): void {
  const mode = useWallClockStore((s) => s.mode);
  const playing = useWallClockStore((s) => s.playing);
  const scrubbing = useWallClockStore((s) => s.scrubbing);
  const onReachedRef = useRef(onReachedLatest);
  onReachedRef.current = onReachedLatest;

  useEffect(() => {
    if (mode !== "rec" || !playing || scrubbing) return;

    let rafId = 0;
    let prevMs = performance.now();

    const step = (nowMs: number) => {
      rafId = requestAnimationFrame(step);
      const dtSec = Math.min(2, (nowMs - prevMs) / 1000);
      const minStep = 1 / (cameraCount > 4 ? 12 : 24);
      if (dtSec < minStep) return;
      prevMs = nowMs;

      if (typeof document !== "undefined" && document.hidden) return;

      const state = useWallClockStore.getState();
      if (state.mode !== "rec" || !state.playing || state.scrubbing) return;
      if (state.holds.length > 0) return;

      const nowEpoch = Date.now() / 1000;
      const nextT = state.t + dtSec * state.rate;
      if (nextT >= nowEpoch - 1) {
        state.setPlaying(false);
        onReachedRef.current?.();
        return;
      }
      state.tickAdvance(nextT);
    };

    rafId = requestAnimationFrame(step);
    return () => cancelAnimationFrame(rafId);
  }, [mode, playing, scrubbing, cameraCount]);
}
