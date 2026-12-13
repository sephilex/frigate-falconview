import { act } from "react";
import {
  afterEach,
  beforeAll,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";
import { MemoryRouter } from "react-router-dom";
import { ToastProvider } from "@/components/Toast";
import { installFakeApi, type FakeApi } from "@/test/fakeApi";
import { initTestI18n } from "@/test/i18n";
import { byRoleName, cleanup, click, flush, render } from "@/test/render";
import { PlaybackTile } from "./PlaybackTile";

const hlsStats = vi.hoisted(() => ({
  constructed: 0,
  destroyed: 0,
  loads: [] as string[],
}));

vi.mock("hls.js", () => {
  class FakeHls {
    static isSupported() {
      return true;
    }
    static Events = {
      MANIFEST_PARSED: "hlsManifestParsed",
      ERROR: "hlsError",
      MEDIA_ATTACHED: "hlsMediaAttached",
    };
    static ErrorTypes = {
      NETWORK_ERROR: "networkError",
      MEDIA_ERROR: "mediaError",
    };
    constructor() {
      hlsStats.constructed += 1;
    }
    loadSource(url: string) {
      hlsStats.loads.push(url);
    }
    attachMedia() {}
    on() {}
    off() {}
    startLoad() {}
    recoverMediaError() {}
    destroy() {
      hlsStats.destroyed += 1;
    }
  }
  return { default: FakeHls };
});

let api: FakeApi | undefined;

beforeAll(async () => {
  await initTestI18n("en");
});

beforeEach(() => {
  hlsStats.constructed = 0;
  hlsStats.destroyed = 0;
  hlsStats.loads = [];
});

afterEach(async () => {
  await cleanup();
  api?.restore();
  vi.restoreAllMocks();
});

describe("PlaybackTile regressions", () => {
  it("instantiates Hls once while wall clock t advances and stabilizes current-hour windowEnd", async () => {
    const nowSec = Math.floor(Date.now() / 1000);
    const currentHourStart = Math.floor(nowSec / 3600) * 3600;
    const t0 = Math.max(currentHourStart + 10, nowSec - 120);

    api = installFakeApi({
      "front_door/recordings": {
        status: 200,
        data: [
          {
            id: "rec-1",
            camera: "front_door",
            path: "/media/rec-1.mp4",
            start_time: currentHourStart,
            end_time: currentHourStart + 3600,
            duration: 3600,
            motion: 10,
            objects: 1,
            segment_size: 1024,
            dBFS: -30,
          },
        ],
      },
      "preview/front_door/start/.*": { status: 404 },
    });

    const tree = (ts: number, reducedBlur = false) => (
      <MemoryRouter>
        <ToastProvider>
          <PlaybackTile
            camera="front_door"
            label="Front door"
            t={ts}
            playing
            rate={1}
            scrubbing={false}
            forceVisible
            reducedBlur={reducedBlur}
            canApplyBlur
          />
        </ToastProvider>
      </MemoryRouter>
    );

    const view = await render(tree(t0));
    await flush(6);

    const constructedAtStart = hlsStats.constructed;
    const recordingsRequestsAtStart = api.calls(
      "GET",
      "front_door/recordings",
    ).length;
    expect(constructedAtStart).toBe(1);
    expect(recordingsRequestsAtStart).toBe(1);

    // Advance t multiple times inside the same hour without recreating Hls or refetching
    for (let i = 1; i <= 5; i++) {
      await view.rerender(tree(t0 + i));
    }

    expect(hlsStats.constructed).toBe(1);
    expect(hlsStats.destroyed).toBe(0);
    expect(api.calls("GET", "front_door/recordings")).toHaveLength(1);
    expect(hlsStats.loads).toHaveLength(1);
  });

  it("downloads recorded snapshot from /recordings/{ts}/snapshot.jpg instead of live latest.jpg", async () => {
    const pastT = 1765500123;
    const hourStart = Math.floor(pastT / 3600) * 3600;
    const anchorClick = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => {});
    vi.stubGlobal("URL", {
      ...URL,
      createObjectURL: vi.fn(() => "blob:recorded-snap"),
      revokeObjectURL: vi.fn(),
    });

    api = installFakeApi({
      "front_door/recordings": {
        status: 200,
        data: [
          {
            id: "rec-past",
            camera: "front_door",
            path: "/media/rec-past.mp4",
            start_time: hourStart,
            end_time: hourStart + 3600,
            duration: 3600,
            motion: 5,
            objects: 1,
            segment_size: 1024,
            dBFS: -30,
          },
        ],
      },
      [`front_door/recordings/${pastT}/snapshot.jpg`]: {
        status: 200,
        data: new Blob(["jpg-bytes"], { type: "image/jpeg" }),
      },
    });

    const { container } = await render(
      <MemoryRouter>
        <ToastProvider>
          <PlaybackTile
            camera="front_door"
            label="Front door"
            t={pastT}
            playing={false}
            rate={1}
            scrubbing={false}
            forceVisible
            reducedBlur={false}
            canApplyBlur
          />
        </ToastProvider>
      </MemoryRouter>,
    );
    await flush(6);

    // Hover sets data-blur="true" on ctlBar cleanly
    const tile = container.querySelector('[data-tile-camera="front_door"]')!;
    await act(async () => {
      tile.dispatchEvent(new MouseEvent("pointerover", { bubbles: true }));
    });
    await flush(2);
    const ctlBar = tile.querySelector('[data-blur="true"]');
    expect(ctlBar).not.toBeNull();

    await click(byRoleName(container, "button", /^Save snapshot$/i));
    await flush(4);

    expect(
      api.calls("GET", `front_door/recordings/${pastT}/snapshot.jpg`),
    ).toHaveLength(1);
    expect(api.calls("GET", "front_door/latest.jpg")).toHaveLength(0);
    expect(anchorClick).toHaveBeenCalledTimes(1);
  });
});
