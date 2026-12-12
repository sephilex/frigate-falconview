import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Recording, TrackingDetailsSequence } from "../types/recording";
import {
  DynamicVideoController,
  SEEK_PLAY_FALLBACK_MS,
} from "./DynamicVideoController";
import { PreviewController } from "./PreviewController";
import { calculateInpointOffset, calculateSeekPosition } from "./videoUtil";

function recording(start: number, end: number): Recording {
  return {
    id: `${start}`,
    camera: "front",
    start_time: start,
    end_time: end,
    path: "",
    segment_size: 1,
    duration: end - start,
    motion: 0,
    objects: 0,
    dBFS: 0,
  };
}

class FakePreview extends PreviewController {
  ready = true;
  scrubbed: number[] = [];
  pendingStart: number | null = null;
  scrubToTimestamp(time: number): boolean {
    this.scrubbed.push(time);
    return this.ready;
  }
  finishedSeeking(): void {}
  setNewPreviewStartTime(time: number): void {
    this.pendingStart = time;
  }
}

function makeVideo() {
  const video = document.createElement("video");
  const play = vi.fn(() => Promise.resolve());
  const pause = vi.fn();
  Object.defineProperty(video, "play", { value: play });
  Object.defineProperty(video, "pause", { value: pause });
  return { video, play, pause };
}

// 100..110 and 120..130: a 10 s gap takes no player time
const RECORDINGS = [recording(100, 110), recording(120, 130)];

describe("videoUtil", () => {
  it("skips gaps between segments", () => {
    expect(calculateSeekPosition(105, RECORDINGS)).toBe(5);
    expect(calculateSeekPosition(125, RECORDINGS)).toBe(15);
    expect(calculateSeekPosition(99, RECORDINGS)).toBeUndefined();
    expect(calculateSeekPosition(131, RECORDINGS)).toBeUndefined();
    expect(calculateSeekPosition(105, [])).toBeUndefined();
  });

  it("subtracts the HLS inpoint offset", () => {
    expect(calculateInpointOffset(104, RECORDINGS[0])).toBe(4);
    expect(calculateInpointOffset(100, RECORDINGS[0])).toBe(0);
    expect(calculateInpointOffset(undefined, RECORDINGS[0])).toBe(0);
    expect(calculateSeekPosition(105, RECORDINGS, 4)).toBe(1);
    expect(calculateSeekPosition(103, RECORDINGS, 4)).toBeUndefined();
  });
});

describe("DynamicVideoController", () => {
  let video: HTMLVideoElement;
  let pause: ReturnType<typeof vi.fn>;
  let play: ReturnType<typeof vi.fn>;
  let preview: FakePreview;
  let setNoRecording: ReturnType<typeof vi.fn>;
  let setFocusedItem: ReturnType<typeof vi.fn>;
  let controller: DynamicVideoController;

  beforeEach(() => {
    ({ video, play, pause } = makeVideo());
    preview = new FakePreview("front");
    setNoRecording = vi.fn();
    setFocusedItem = vi.fn();
    controller = new DynamicVideoController(
      "front",
      video,
      preview,
      2,
      "playback",
      setNoRecording,
      setFocusedItem,
    );
    controller.newPlayback({
      recordings: RECORDINGS,
      timeRange: { after: 100, before: 130 },
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    delete (window as Window & { ManagedMediaSource?: unknown })
      .ManagedMediaSource;
  });

  it("seeks to the concatenated player time and pauses", () => {
    controller.seekToTimestamp(125);
    expect(video.currentTime).toBe(15);
    expect(pause).toHaveBeenCalled();
  });

  it("applies the inpoint offset from the time range", () => {
    controller.newPlayback({
      recordings: RECORDINGS,
      timeRange: { after: 104, before: 130 },
    });
    controller.seekToTimestamp(108);
    expect(video.currentTime).toBe(4);
  });

  it("defers seeks outside the range until the next playback", () => {
    controller.seekToTimestamp(200);
    expect(video.currentTime).toBe(0);
    controller.newPlayback({
      recordings: [recording(190, 210)],
      timeRange: { after: 190, before: 210 },
    });
    expect(video.currentTime).toBe(10);
  });

  it("reports a gap without recordings", () => {
    controller.newPlayback({
      recordings: [],
      timeRange: { after: 100, before: 130 },
    });
    controller.seekToTimestamp(115);
    expect(setNoRecording).toHaveBeenCalledWith(true);
  });

  it("plays after the seek completes", async () => {
    controller.seekToTimestamp(105, true);
    expect(play).not.toHaveBeenCalled();
    video.dispatchEvent(new Event("seeked"));
    await Promise.resolve();
    expect(play).toHaveBeenCalledTimes(1);
  });

  it("falls back to playing when ManagedMediaSource never fires seeked", async () => {
    vi.useFakeTimers();
    (window as Window & { ManagedMediaSource?: unknown }).ManagedMediaSource =
      class {};
    const done = controller.waitAndPlay();
    vi.advanceTimersByTime(SEEK_PLAY_FALLBACK_MS);
    await done;
    expect(play).toHaveBeenCalledTimes(1);
  });

  it("seeks to timeline items with the annotation offset", () => {
    const item = { timestamp: 103, camera: "front" } as TrackingDetailsSequence;
    controller.seekToTimelineItem(item);
    expect(video.currentTime).toBe(5);
    expect(setFocusedItem).toHaveBeenCalledWith(item);
  });

  it("maps player time back to timeline time", () => {
    expect(controller.getProgress(5)).toBe(105);
    expect(controller.getProgress(15)).toBe(125);
  });

  it("knows where recordings exist", () => {
    expect(controller.hasRecordingAtTime(105)).toBe(true);
    expect(controller.hasRecordingAtTime(115)).toBe(false);
  });

  it("switches to scrubbing when the preview can scrub", () => {
    controller.scrubToTimestamp(110);
    expect(controller.mode).toBe("scrubbing");
    expect(pause).toHaveBeenCalled();
    controller.seekToTimestamp(105);
    expect(controller.mode).toBe("playback");
  });

  it("stores the preview start when the preview is not ready", () => {
    preview.ready = false;
    controller.scrubToTimestamp(112, true);
    expect(preview.pendingStart).toBe(112);
    expect(controller.mode).toBe("playback");
  });

  it("reports play state from the element", () => {
    expect(controller.isPlaying()).toBe(false);
  });
});
