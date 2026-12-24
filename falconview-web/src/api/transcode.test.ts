import { afterEach, describe, expect, it } from "vitest";
import { installFakeApi, type FakeApi } from "@/test/fakeApi";
import {
  parseViewTranscodeInfo,
  requestLiveTranscode,
  transcodePlaylistUrl,
} from "./transcode";

let api: FakeApi | undefined;

afterEach(() => {
  api?.restore();
  window.baseUrl = undefined;
});

const QUALITIES = [{ id: "480p", height: 480, bitrate: 400 }];

describe("view transcode API", () => {
  it("builds the playlist URL under the API base path", () => {
    window.baseUrl = "/frigate/";
    expect(transcodePlaylistUrl("front door", "480p", 3600.6, 7199.2)).toBe(
      "/frigate/api/falconview/transcode/front%20door/480p/start/3600/end/7200/index.m3u8",
    );
  });

  it("treats a missing live flag as recordings only", () => {
    const info = parseViewTranscodeInfo({
      enabled: true,
      qualities: QUALITIES,
    });
    expect(info.recording).toEqual(QUALITIES);
    expect(info.live).toEqual([]);
    expect(
      parseViewTranscodeInfo({
        enabled: true,
        qualities: QUALITIES,
        live: true,
      }).live,
    ).toEqual(QUALITIES);
  });

  it("offers nothing when disabled or unrecognized", () => {
    for (const data of [
      { enabled: false, qualities: [], live: true },
      "<html></html>",
      null,
    ]) {
      expect(parseViewTranscodeInfo(data)).toEqual({ recording: [], live: [] });
    }
  });

  it("asks for a live stream with a POST", async () => {
    api = installFakeApi({
      "POST falconview/transcode/front_door/live": {
        status: 200,
        data: { stream: "fv_transcode_480p_front_door" },
      },
    });
    await expect(requestLiveTranscode("front_door", "480p")).resolves.toBe(
      "fv_transcode_480p_front_door",
    );
    expect(api.requests[0].data).toEqual({ quality: "480p" });
  });
});
