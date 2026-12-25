import { act } from "react";
import { MemoryRouter } from "react-router-dom";
import { SWRConfig } from "swr";
import {
  afterEach,
  beforeAll,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";
import { ToastProvider } from "@/components/Toast";
import { buildHlsConfig } from "@/kernel/players/hlsConfig";
import { installFakeApi, type FakeApi, type FakeRoute } from "@/test/fakeApi";
import { initTestI18n } from "@/test/i18n";
import { cleanup, flush, render } from "@/test/render";
import { PlaybackTile } from "./PlaybackTile";
import {
  PLAYBACK_QUALITY_STORAGE_KEY,
  readPlaybackQuality,
  usePlaybackQualityStore,
} from "./playbackQuality";
import { useWallClockStore } from "./wallClockStore";

type FakeInstance = {
  url: string;
  config: { startPosition?: number; fragLoadPolicy?: unknown };
  emit: (event: string, data: unknown) => void;
};

const instances = vi.hoisted(() => [] as FakeInstance[]);

vi.mock("hls.js", () => {
  class FakeHls {
    static isSupported() {
      return true;
    }
    static Events = { ERROR: "hlsError", FRAG_BUFFERED: "hlsFragBuffered" };
    static ErrorTypes = {
      NETWORK_ERROR: "networkError",
      MEDIA_ERROR: "mediaError",
    };
    url = "";
    private handlers: Record<string, (e: string, d: unknown) => void> = {};
    config: FakeInstance["config"];
    constructor(config: FakeInstance["config"]) {
      this.config = config;
      instances.push(this);
    }
    emit(event: string, data: unknown) {
      this.handlers[event]?.(event, data);
    }
    loadSource(url: string) {
      this.url = url;
    }
    on(event: string, handler: (e: string, d: unknown) => void) {
      this.handlers[event] = handler;
    }
    attachMedia() {}
    startLoad() {}
    recoverMediaError() {}
    resumeBuffering() {}
    destroy() {}
  }
  return { default: FakeHls };
});

const HOUR = 1765497600;
const DISCOVERY = {
  status: 200,
  data: {
    enabled: true,
    qualities: [{ id: "480p", height: 480, bitrate: 400 }],
  },
};

let api: FakeApi | undefined;

function install(discovery: FakeRoute, recordingStart = HOUR) {
  api = installFakeApi({
    "falconview/transcode": discovery,
    "front_door/recordings": {
      status: 200,
      data: [
        {
          id: "rec-1",
          camera: "front_door",
          start_time: recordingStart,
          end_time: HOUR + 3600,
          duration: HOUR + 3600 - recordingStart,
        },
      ],
    },
  });
}

async function mount(playing = false, clock = HOUR + 600) {
  const view = await render(
    <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
      <MemoryRouter>
        <ToastProvider>
          <PlaybackTile
            camera="front_door"
            label="Front door"
            t={clock}
            playing={playing}
            rate={1}
            scrubbing={false}
            forceVisible
            reducedBlur={false}
            canApplyBlur
          />
        </ToastProvider>
      </MemoryRouter>
    </SWRConfig>,
  );
  await flush(10);
  return view;
}

const latest = () => instances[instances.length - 1];

beforeAll(async () => {
  await initTestI18n("en");
});

beforeEach(() => {
  instances.length = 0;
  localStorage.clear();
  usePlaybackQualityStore.setState({ quality: "original", selection: 0 });
  useWallClockStore.setState({ holds: [] });
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => {});
});

afterEach(async () => {
  await cleanup();
  api?.restore();
  vi.useRealTimers();
});

describe("recording playback quality", () => {
  it("keeps the moment when switching to a transcode and back", async () => {
    install(DISCOVERY);
    await mount();
    expect(latest().url).toContain("/vod/front_door/");
    expect(latest().config.startPosition).toBeUndefined();

    await act(async () => {
      usePlaybackQualityStore.getState().setQuality("480p");
    });
    await flush(4);
    expect(latest().url).toContain(
      `api/falconview/transcode/front_door/480p/start/${HOUR}/end/${HOUR + 3600}/index.m3u8`,
    );
    expect(latest().config.startPosition).toBe(600);
    expect(latest().config.fragLoadPolicy).toBeDefined();
    expect(localStorage.getItem(PLAYBACK_QUALITY_STORAGE_KEY)).toBe("480p");

    await act(async () => {
      usePlaybackQualityStore.getState().setQuality("original");
    });
    await flush(4);
    expect(latest().url).toContain("/vod/front_door/");
    expect(latest().config.startPosition).toBe(600);
    expect(latest().config.fragLoadPolicy).toBeUndefined();
  });

  it("never loads the original first when a transcode is saved", async () => {
    install(DISCOVERY);
    usePlaybackQualityStore.setState({ quality: "480p" });
    await mount();
    expect(instances).toHaveLength(1);
    expect(latest().url).toContain("/480p/");
  });

  it.each([
    ["an older backend", { status: 404 }],
    ["a forbidden endpoint", { status: 403 }],
    [
      "a quality that is no longer offered",
      {
        status: 200,
        data: {
          enabled: true,
          qualities: [{ id: "360p", height: 360, bitrate: 200 }],
        },
      },
    ],
  ])("plays the original with %s", async (_name, discovery) => {
    install(discovery);
    usePlaybackQualityStore.setState({ quality: "480p" });
    const { container } = await mount();
    expect(instances).toHaveLength(1);
    expect(latest().url).toContain("/vod/front_door/");
    expect(container.textContent).not.toContain("transcode");
  });

  it("falls back to the original when the transcode fails, once", async () => {
    install(DISCOVERY);
    usePlaybackQualityStore.setState({ quality: "480p" });
    await mount();
    const transcode = latest();
    const busy = {
      fatal: true,
      type: "networkError",
      details: "fragLoadError",
      response: { code: 503 },
    };
    // the first fatal error is retried, the second one gives up
    await act(async () => {
      transcode.emit("hlsError", busy);
      transcode.emit("hlsError", busy);
    });
    await flush(4);
    expect(latest().url).toContain("/vod/front_door/");
    expect(latest().config.startPosition).toBe(600);
    expect(document.body.textContent).toContain("Playing the original");
    expect(instances).toHaveLength(2);
    // the saved choice is kept for the next visit
    expect(readPlaybackQuality(localStorage)).toBe("original");
    expect(usePlaybackQualityStore.getState().quality).toBe("480p");
  });

  it("makes the shared clock wait while a transcode is loading", async () => {
    vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    install(DISCOVERY);
    usePlaybackQualityStore.setState({ quality: "480p" });
    const { container } = await mount(true);
    expect(useWallClockStore.getState().holds).toEqual(["front_door"]);
    expect(container.textContent).toContain("Transcoding");

    const video = container.querySelector("video")!;
    await act(async () => {
      video.dispatchEvent(new Event("canplay"));
    });
    expect(useWallClockStore.getState().holds).toEqual([]);
  });

  it("does not keep seeking when the hour starts inside a segment", async () => {
    vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    let position = 0;
    const seeks = vi.fn((value: number) => {
      position = value;
    });
    vi.spyOn(
      HTMLMediaElement.prototype,
      "currentTime",
      "get",
    ).mockImplementation(() => position);
    vi.spyOn(
      HTMLMediaElement.prototype,
      "currentTime",
      "set",
    ).mockImplementation(seeks);
    install(DISCOVERY, HOUR - 8);
    usePlaybackQualityStore.setState({ quality: "480p" });
    const { container } = await mount(true);
    position = 600;
    seeks.mockClear();
    await act(async () => {
      container.querySelector("video")!.dispatchEvent(new Event("canplay"));
    });
    await flush(4);
    expect(seeks).not.toHaveBeenCalled();
  });

  it("falls back to the original only after a long stall", async () => {
    vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    vi.spyOn(HTMLMediaElement.prototype, "paused", "get").mockReturnValue(
      false,
    );
    install(DISCOVERY);
    usePlaybackQualityStore.setState({ quality: "480p" });
    const { container } = await mount(true);
    const video = container.querySelector("video")!;
    await act(async () => {
      video.dispatchEvent(new Event("playing"));
    });
    vi.useFakeTimers();
    await act(async () => {
      video.dispatchEvent(new Event("waiting"));
      vi.advanceTimersByTime(20_000);
    });
    expect(latest().url).toContain("/480p/");
    await act(async () => {
      vi.advanceTimersByTime(30_000);
    });
    expect(latest().url).toContain("/vod/front_door/");
    expect(latest().config.startPosition).toBe(600);
    expect(document.body.textContent).toContain("Playing the original");
    expect(video.parentElement!.style.opacity).toBe("1");
  });

  it("does not blame a transcode for a stall of the original", async () => {
    vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    vi.spyOn(HTMLMediaElement.prototype, "paused", "get").mockReturnValue(
      false,
    );
    install(DISCOVERY);
    const { container } = await mount(true);
    const video = container.querySelector("video")!;
    vi.useFakeTimers();
    await act(async () => {
      video.dispatchEvent(new Event("waiting"));
      vi.advanceTimersByTime(1000);
      usePlaybackQualityStore.getState().setQuality("480p");
    });
    expect(latest().url).toContain("/480p/");
    await act(async () => {
      vi.advanceTimersByTime(10_000);
    });
    expect(latest().url).toContain("/480p/");
  });

  it.each([
    ["keeps its playlist while the current hour grows", HOUR + 600, 1],
    ["gets a longer playlist close to the end", HOUR + 1790, 2],
  ])("a transcode %s", async (_name, clock, playlists) => {
    vi.useFakeTimers({
      now: (HOUR + 1795) * 1000,
      toFake: ["Date", "setInterval", "clearInterval"],
    });
    install(DISCOVERY);
    usePlaybackQualityStore.setState({ quality: "480p" });
    const { container } = await mount(false, clock);
    expect(latest().url).toContain(`/end/${HOUR + 1800}/`);
    await act(async () => {
      container.querySelector("video")!.dispatchEvent(new Event("loadeddata"));
    });
    await act(async () => {
      vi.advanceTimersByTime(60_000);
    });
    await flush(10);
    expect(instances).toHaveLength(playlists);
    expect(latest().url).toContain(
      `/end/${HOUR + 1800 + (playlists - 1) * 60}/`,
    );
  });

  it("keeps the original hls.js config untouched", () => {
    expect(buildHlsConfig({ playlist: "a.m3u8" })).toEqual({
      maxBufferLength: 10,
      maxBufferSize: 20 * 1000 * 1000,
      startPosition: undefined,
    });
  });
});
