import { createElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, cleanup, flush } from "@/test/render";
import { dayStartInTimeZone, formatTimeHms } from "./timeFormat";
import {
  ALL_PLAYBACK_RATES,
  EVENT_LEAD_SECONDS,
  SAFARI_PLAYBACK_RATES,
  ZOOM_SPANS_SECONDS,
  clampPlaybackTimestamp,
  createWallClockStore,
  findAdjacentEvent,
  getSupportedPlaybackRates,
  isSafariBrowser,
  stepPlaybackRate,
  useWallClockStore,
  useWallClockTicker,
} from "./wallClockStore";
import type { ReviewSegment } from "./types";

describe("wallClockStore", () => {
  beforeEach(() => {
    useWallClockStore.setState({
      mode: "live",
      t: Math.floor(Date.now() / 1000) - 60,
      playing: false,
      rate: 1,
      scrubbing: false,
      anchorCamera: null,
      layers: { alert: true, detection: true, motion: true },
      splitTracks: false,
      zoomLevel: 3,
      selection: { active: false, start: null, end: null },
      motionSearchMarks: [],
    });
  });

  afterEach(async () => {
    await cleanup();
    vi.restoreAllMocks();
  });

  it("detects Safari playback rate limits vs desktop rates", () => {
    const safariUa =
      "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15";
    const chromeUa =
      "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36";

    expect(isSafariBrowser(safariUa)).toBe(true);
    expect(isSafariBrowser(chromeUa)).toBe(false);
    expect(getSupportedPlaybackRates(safariUa)).toEqual(SAFARI_PLAYBACK_RATES);
    expect(getSupportedPlaybackRates(chromeUa)).toEqual(ALL_PLAYBACK_RATES);
    expect(stepPlaybackRate(2, 1, SAFARI_PLAYBACK_RATES)).toBe(2);
    expect(stepPlaybackRate(2, 1, ALL_PLAYBACK_RATES)).toBe(4);
    expect(stepPlaybackRate(0.5, -1, ALL_PLAYBACK_RATES)).toBe(0.5);
  });

  it("enters recorded mode, clamps future timestamps, and steps zoom 24h..1m", () => {
    const store = createWallClockStore();
    const futureTs = Date.now() / 1000 + 5000;
    store.getState().enterRecorded(futureTs, false);
    const s1 = store.getState();
    expect(s1.mode).toBe("rec");
    expect(s1.t).toBeLessThanOrEqual(clampPlaybackTimestamp(futureTs) + 1);

    // Step zoom from default 1h (index 3) inward to 1m and outward to 24h
    for (let i = 0; i < 6; i++) store.getState().stepZoom(1);
    expect(store.getState().zoomLevel).toBe(ZOOM_SPANS_SECONDS.length - 1);
    expect(ZOOM_SPANS_SECONDS[store.getState().zoomLevel]).toBe(60);

    for (let i = 0; i < 10; i++) store.getState().stepZoom(-1);
    expect(store.getState().zoomLevel).toBe(0);
    expect(ZOOM_SPANS_SECONDS[store.getState().zoomLevel]).toBe(86400);

    store.getState().enterLive();
    expect(store.getState().mode).toBe("live");
    expect(store.getState().playing).toBe(false);
  });

  it("marks I/O range bounds and restores clean selection on enterLive", () => {
    const store = createWallClockStore();
    const base = 1765500000;
    store.getState().enterRecorded(base, false);
    store.getState().markInPoint(base + 500);
    expect(store.getState().selection.active).toBe(true);
    expect(store.getState().selection.start).toBe(base);

    store.getState().seek(base + 90);
    store.getState().markOutPoint();
    expect(store.getState().selection.end).toBe(base + 90);

    store.getState().enterLive();
    expect(store.getState().selection).toEqual({
      active: false,
      start: null,
      end: null,
    });
  });

  it("finds previous and next review events respecting active alert/detection layers", () => {
    const events: ReviewSegment[] = [
      {
        id: "e1",
        camera: "front_door",
        severity: "detection",
        start_time: 1000,
        thumb_path: "",
      },
      {
        id: "e2",
        camera: "front_door",
        severity: "alert",
        start_time: 1200,
        thumb_path: "",
      },
    ];

    expect(
      findAdjacentEvent(events, 990, 1, { alert: false, detection: true })?.id,
    ).toBe("e1");
    expect(
      findAdjacentEvent(events, 990, 1, { alert: true, detection: false })?.id,
    ).toBe("e2");
    expect(
      findAdjacentEvent(events, 1200 - EVENT_LEAD_SECONDS + 10, -1, {
        alert: true,
        detection: false,
      })?.id,
    ).toBe("e2");
  });

  it("advances wall clock in rAF ticker and pauses when document.hidden is true", async () => {
    let rafQueue: FrameRequestCallback[] = [];
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => {
      rafQueue.push(cb);
      return rafQueue.length;
    });
    vi.spyOn(window, "cancelAnimationFrame").mockImplementation(() => {});

    let nowMs = 10000;
    vi.spyOn(performance, "now").mockImplementation(() => nowMs);
    vi.spyOn(Date, "now").mockImplementation(() => 1765505000000);

    function TickerHarness() {
      useWallClockTicker(2);
      return null;
    }

    const startT = 1765500000;
    useWallClockStore.getState().enterRecorded(startT, true);
    useWallClockStore.getState().setRate(4);
    await render(createElement(TickerHarness));

    nowMs += 500;
    const firstBatch = rafQueue;
    rafQueue = [];
    firstBatch.forEach((cb) => cb(nowMs));
    await flush(1);
    expect(useWallClockStore.getState().t).toBeCloseTo(startT + 2, 1);

    // Pause while tab is hidden
    const hiddenSpy = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    const tBeforeHidden = useWallClockStore.getState().t;
    nowMs += 500;
    const secondBatch = rafQueue;
    rafQueue = [];
    secondBatch.forEach((cb) => cb(nowMs));
    await flush(1);
    expect(useWallClockStore.getState().t).toBe(tBeforeHidden);
    hiddenSpy.mockRestore();
  });

  it("computes local-day boundaries in configured timezone instead of UTC midnight", () => {
    // 2025-11-14T03:00:00Z is Nov 13 22:00 EST in America/New_York, but Nov 14 11:00 in Asia/Shanghai
    const utc3Am = Date.UTC(2025, 10, 14, 3, 0, 0) / 1000;
    const nyMidnight = dayStartInTimeZone(utc3Am, "America/New_York");
    const shanghaiMidnight = dayStartInTimeZone(utc3Am, "Asia/Shanghai");

    expect(nyMidnight).toBe(Date.UTC(2025, 10, 13, 5, 0, 0) / 1000);
    expect(shanghaiMidnight).toBe(Date.UTC(2025, 10, 13, 16, 0, 0) / 1000);
    expect(
      formatTimeHms(utc3Am, {
        timeZone: "Asia/Shanghai",
        timeFormat: "24hour",
      }),
    ).toBe("11:00:00");
    expect(
      formatTimeHms(utc3Am, {
        timeZone: "Asia/Shanghai",
        timeFormat: "12hour",
      }),
    ).toMatch(/11:00:00\s?(AM|上午)/i);
  });
});
