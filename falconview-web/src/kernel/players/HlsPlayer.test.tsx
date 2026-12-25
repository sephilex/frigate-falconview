import { act } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render } from "@/test/render";
import { HlsPlayer } from "./HlsPlayer";

vi.mock("hls.js", () => ({ default: { isSupported: () => false } }));

afterEach(async () => {
  await cleanup();
  vi.restoreAllMocks();
});

it("starts native playback at the position and keeps the rate", async () => {
  vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(function (
    this: HTMLMediaElement,
  ) {
    this.playbackRate = 1;
  });
  const first = { playlist: "/a.m3u8" };
  const second = { playlist: "/b.m3u8", startPosition: 600 };
  const { container, rerender } = await render(<HlsPlayer source={first} />);
  const video = container.querySelector("video")!;
  video.playbackRate = 2;

  await rerender(<HlsPlayer source={second} />);
  expect(video.src).toContain("/b.m3u8");
  expect(video.playbackRate).toBe(2);

  await act(async () => {
    video.dispatchEvent(new Event("loadedmetadata"));
  });
  expect(video.currentTime).toBe(600);
});
