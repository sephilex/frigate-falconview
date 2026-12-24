import { act, useState } from "react";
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
import type { ShellCameraConfig, ShellConfig } from "@/auth/types";
import { ToastProvider } from "@/components/Toast";
import { WsProvider } from "@/kernel/ws/WsProvider";
import {
  FakeWebSocket,
  installFakeApi,
  type FakeApi,
  type FakeRoute,
} from "@/test/fakeApi";
import { initTestI18n } from "@/test/i18n";
import { byRoleName, cleanup, click, flush, render } from "@/test/render";
import { getTranscodeProtocols } from "./liveProtocol";
import { LiveTile } from "./LiveTile";
import {
  readStreamPrefs,
  safeLocalStorage,
  writeStreamPrefs,
} from "./persistence";
import {
  TRANSCODE_RETRY_DELAY_MS,
  MAX_TRANSCODE_ATTEMPTS,
} from "./TranscodedLivePlayer";
import type { StreamQualitySetting } from "./types";

type PlayerProps = {
  camera: string;
  onStatusChange?: (status: string) => void;
  onError?: (error: string, description: string) => void;
};

const players = vi.hoisted(() => ({
  mounts: [] as { kind: string; camera: string }[],
  current: null as unknown,
}));

vi.mock("@/kernel/players/WebRTCPlayer", async () => {
  const { useEffect } = await import("react");
  return {
    WebRtcPlayer: (props: PlayerProps) => {
      players.current = props;
      useEffect(() => {
        players.mounts.push({ kind: "webrtc", camera: props.camera });
      }, [props.camera]);
      return null;
    },
  };
});

vi.mock("@/kernel/players/MsePlayer", async () => {
  const { useEffect } = await import("react");
  return {
    MsePlayer: (props: PlayerProps) => {
      players.current = props;
      useEffect(() => {
        players.mounts.push({ kind: "mse", camera: props.camera });
      }, [props.camera]);
      return null;
    },
  };
});

const player = () => players.current as PlayerProps;

const CAMERA: ShellCameraConfig = {
  name: "front_door",
  live: {
    streams: { 高清主码流: "front_main", 低带宽子码流: "front_sub" },
  },
};
const CONFIG = {
  go2rtc: { streams: { front_main: [], front_sub: [] } },
} as unknown as ShellConfig;

const DISCOVERY = {
  status: 200,
  data: {
    enabled: true,
    live: true,
    qualities: [{ id: "480p", height: 480, bitrate: 400 }],
  },
};
const POST = "falconview/transcode/front_door/live";
const STREAM = "fv_transcode_480p_front_door";

let api: FakeApi | undefined;

function install(
  discovery: FakeRoute = DISCOVERY,
  post: FakeRoute = { status: 200, data: { stream: STREAM } },
) {
  api = installFakeApi({
    "falconview/transcode": discovery,
    [`POST ${POST}`]: post,
  });
}

function Tile({
  initial,
  solo,
}: {
  initial: StreamQualitySetting;
  solo: boolean;
}) {
  const [quality, setQuality] = useState(initial);
  return (
    <LiveTile
      camera="front_door"
      cameraConfig={CAMERA}
      config={CONFIG}
      label="Front door"
      solo={solo}
      forceVisible
      isAdmin={false}
      reducedBlur={false}
      canApplyBlur
      protocolSetting="auto"
      qualitySetting={quality}
      onProtocolSettingChange={() => {}}
      onQualitySettingChange={setQuality}
    />
  );
}

async function mount(initial: StreamQualitySetting = "480p", solo = true) {
  const view = await render(
    <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
      <MemoryRouter>
        <ToastProvider>
          <WsProvider>
            <Tile initial={initial} solo={solo} />
          </WsProvider>
        </ToastProvider>
      </MemoryRouter>
    </SWRConfig>,
  );
  await flush(10);
  return view;
}

const posts = () => api!.calls("POST", POST).length;
const report = async (action: () => void) => {
  await act(async () => action());
  await flush(3);
};

/** Fails the running attempt and lets the retry delay pass. */
async function failAttempt() {
  vi.useFakeTimers();
  await act(async () => player().onError?.("stalled", "test"));
  await act(async () => {
    vi.advanceTimersByTime(TRANSCODE_RETRY_DELAY_MS);
  });
  vi.useRealTimers();
  await flush(6);
}

beforeAll(async () => {
  await initTestI18n("en");
});

beforeEach(() => {
  players.mounts = [];
  players.current = null;
  vi.stubGlobal("RTCPeerConnection", class {});
  vi.stubGlobal("MediaSource", class {});
  vi.stubGlobal("WebSocket", FakeWebSocket);
});

afterEach(async () => {
  vi.useRealTimers();
  await cleanup();
  api?.restore();
  vi.unstubAllGlobals();
});

describe("live view transcoding", () => {
  it("never connects with JSMpeg", () => {
    const both = { webrtc: true, mse: true };
    expect(getTranscodeProtocols("auto", both)).toEqual(["webrtc", "mse"]);
    expect(getTranscodeProtocols("jsmpeg", both)).toEqual(["webrtc", "mse"]);
    expect(getTranscodeProtocols("mse", both)).toEqual(["mse"]);
  });

  it("stores the choice with the existing stream preferences", () => {
    localStorage.clear();
    writeStreamPrefs(safeLocalStorage(), {
      front_door: { protocol: "auto", quality: "480p" },
    });
    expect(readStreamPrefs(safeLocalStorage()).front_door.quality).toBe("480p");
  });

  it("offers the qualities in the single camera view", async () => {
    install();
    const { container } = await mount("auto");
    await report(() => player().onStatusChange?.("playing"));
    await click(byRoleName(container, "button", /^Stream quality:/));
    await click(byRoleName(container, '[role="menuitemradio"]', /480p/));
    await flush(6);
    expect(posts()).toBe(1);
    expect(player().camera).toBe(STREAM);
  });

  it("requests the stream again before every reconnect, a few times", async () => {
    install();
    await mount();
    expect(posts()).toBe(1);
    expect(players.mounts).toEqual([{ kind: "webrtc", camera: STREAM }]);

    await failAttempt();
    expect(posts()).toBe(2);
    expect(players.mounts[1]).toEqual({ kind: "mse", camera: STREAM });

    await failAttempt();
    await failAttempt();
    expect(posts()).toBe(MAX_TRANSCODE_ATTEMPTS);
    expect(player().camera).toBe("front_sub");
    expect(document.body.textContent).toContain("Switched to the sub stream");
  });

  it("falls back to the sub stream on 503 without retrying", async () => {
    install(DISCOVERY, { status: 503 });
    const { container } = await mount();
    expect(posts()).toBe(1);
    expect(player().camera).toBe("front_sub");
    expect(document.body.textContent).toContain("slots are in use");

    // choosing it again is a new try
    await report(() => player().onStatusChange?.("playing"));
    await click(byRoleName(container, "button", /^Stream quality:/));
    await click(byRoleName(container, '[role="menuitemradio"]', /480p/));
    await flush(6);
    expect(posts()).toBe(2);
  });

  it("does not transcode on the wall", async () => {
    install();
    await mount("480p", false);
    expect(posts()).toBe(0);
    expect(player().camera).toBe("front_sub");
  });

  it.each([
    ["an older backend", { status: 404 }],
    [
      "live transcoding off",
      { status: 200, data: { ...DISCOVERY.data, live: undefined } },
    ],
  ])("looks as before with %s", async (_name, discovery) => {
    install(discovery);
    const { container } = await mount();
    await report(() => player().onStatusChange?.("playing"));
    expect(posts()).toBe(0);
    expect(player().camera).toBe("front_sub");
    await click(byRoleName(container, "button", /^Stream quality:/));
    expect(container.textContent).not.toContain("480p");
    expect(document.body.textContent).not.toContain("transcod");
  });
});
