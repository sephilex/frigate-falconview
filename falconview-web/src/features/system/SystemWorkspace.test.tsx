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
import App from "@/App";
import { resetAuthRedirectForTest } from "@/api/authRedirect";
import {
  FakeWebSocket,
  installFakeApi,
  type FakeApi,
  type FakeRoute,
} from "@/test/fakeApi";
import { CONFIG, PROFILES, RESTART_IDLE } from "@/test/fixtures";
import { initTestI18n } from "@/test/i18n";
import {
  byRoleName,
  byTestId,
  cleanup,
  click,
  flush,
  render,
  typeInto,
} from "@/test/render";

let api: FakeApi;

const STATS_SAMPLE = {
  cameras: {
    front_door: {
      camera_fps: 15.0,
      process_fps: 5.0,
      detection_fps: 2.0,
      skipped_fps: 0.0,
      audio_dBFS: -42.5,
      pid: 101,
      capture_pid: 102,
      ffmpeg_pid: 103,
    },
    garage: {
      camera_fps: 0.0,
      process_fps: 0.0,
      detection_fps: 0.0,
      skipped_fps: 0.0,
    },
    back_yard: {
      camera_fps: 12.0,
      process_fps: 5.0,
      detection_fps: 1.0,
      skipped_fps: 0.0,
    },
  },
  detectors: {
    rknn_0: { inference_speed: 14.2, pid: 201, cpu: "24.5", mem: "3.1" },
  },
  cpu_usages: {
    "frigate.full_system": { cpu: "32.4", mem: "14.0", cmdline: "frigate" },
    "301": { cpu: "5.2", mem: "1.4", cmdline: "frigate.embeddings" },
  },
  gpu_usages: {
    rockchip: { vendor: "rockchip", gpu: "22%", mem: "15%", temp: 51 },
  },
  npu_usages: {
    rockchip: { npu: 40, mem: "18%", temp: 51 },
  },
  embeddings: {
    image_embedding_speed: 28.5,
    image_embedding: 4.1,
    text_embedding_speed: 19.2,
    text_embedding: 1.2,
  },
  processes: {
    go2rtc: { pid: 401, cpu: null, mem: null },
    embeddings: { pid: 301, cpu: "5.2", mem: "1.4" },
  },
  service: {
    uptime: 7265,
    version: "0.18.4-90b2272",
    temperatures: null,
    storage: {
      "/media/frigate/recordings": {
        total: 100000,
        used: 25000,
        free: 75000,
        mount_type: "ext4",
      },
    },
  },
  detection_fps: 2.0,
};

const FULL_TELEMETRY = {
  restart_state: RESTART_IDLE,
  database: {
    engine: "postgresql",
    postgresql: {
      max_connections: 12,
      in_use_connections: 3,
      hnsw_ef_search: 40,
      statement_timeout_ms: 30000,
      maintenance_statement_timeout_ms: 300000,
    },
    sqlite: null,
  },
  storage: {
    recordings_bytes: 5 * 1024 * 1024 * 1024,
    total_bytes: 100 * 1024 * 1024 * 1024,
    free_bytes: 70 * 1024 * 1024 * 1024,
    per_camera_daily_bytes: { front_door: 2 * 1024 * 1024 * 1024 },
    estimated_days_remaining: 35.0,
  },
  memory: {
    malloc_arena_max: "2",
    semantic_text_model: {
      enabled: true,
      model: "jinav1",
      model_size: "small",
      idle_unload_seconds: 300,
      supported: true,
      loaded: true,
      idle_seconds: 42,
    },
  },
  detectors: {
    cpu_affinity_env: "4-7",
    configured: {
      rknn_0: { type: "rknn", device: "rk3588", model_type: "yolonas" },
    },
  },
};

function makeRoutes(
  overrides: Record<string, FakeRoute> = {},
): Record<string, FakeRoute> {
  return {
    profile: { status: 200, data: PROFILES.admin },
    config: { status: 200, data: CONFIG },
    "falconview/system/restart-state": { status: 200, data: RESTART_IDLE },
    "falconview/system/telemetry": { status: 200, data: FULL_TELEMETRY },
    profiles: {
      status: 200,
      data: { profiles: [], active_profile: null, last_activated: {} },
    },
    "profile/active": { status: 200, data: { active_profile: null } },
    stats: { status: 200, data: STATS_SAMPLE },
    "stats/history": { status: 200, data: [STATS_SAMPLE, STATS_SAMPLE] },
    "recordings/storage": {
      status: 200,
      data: {
        "Front door": { usage: 4096, bandwidth: 120.5, usage_percent: 4.1 },
      },
    },
    "logs/frigate": {
      status: 200,
      data: {
        totalLines: 2,
        lines: [
          "\u001b[0;93m2026-12-13 10:00:00  [WARNING] frigate.watchdog : minor stall\u001b[0m",
          "2026-12-13 10:01:00  [INFO] frigate.app : ready",
        ],
      },
    },
    "debug_replay/status": { status: 200, data: { active: false } },
    ...overrides,
  };
}

async function renderSystem(
  path = "/fv/system/overview",
  overrides: Record<string, FakeRoute> = {},
) {
  api = installFakeApi(makeRoutes(overrides));
  window.history.pushState({}, "", path);
  const view = await render(
    <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
      <App />
    </SWRConfig>,
  );
  await flush(12);
  return view;
}

beforeAll(async () => {
  await initTestI18n("en");
});

beforeEach(() => {
  FakeWebSocket.reset();
  vi.stubGlobal("WebSocket", FakeWebSocket);
  resetAuthRedirectForTest();
});

afterEach(async () => {
  await cleanup();
  api?.restore();
  vi.unstubAllGlobals();
});

describe("System Observability (F5a)", () => {
  it("renders overview KPIs, Rockchip temp, anomaly priority, and sparklines", async () => {
    const { container } = await renderSystem("/fv/system/overview");
    expect(container.textContent).toContain("32.4 %");
    expect(container.textContent).toContain("Temp 51°C");
    expect(container.textContent).toContain(
      "1 of 3 enabled cameras dropped FPS",
    );
    expect(
      container.querySelectorAll("svg polyline").length,
    ).toBeGreaterThanOrEqual(3);
  });

  it("displays PG16 telemetry when present and graceful unavailable notice on 404", async () => {
    const { container } = await renderSystem("/fv/system/database");
    expect(byTestId(container, "database-telemetry")?.textContent).toContain(
      "3 / 12",
    );
    expect(container.textContent).toContain("40");
    await cleanup();

    const fallback = await renderSystem("/fv/system/database", {
      "falconview/system/telemetry": { status: 404, data: {} },
    });
    expect(
      byTestId(fallback.container, "database-unavailable")?.textContent,
    ).toContain("does not provide");
  });

  it("maps /api/recordings/storage by friendly_name and mounts cleanly", async () => {
    const { container } = await renderSystem("/fv/system/storage");
    expect(container.textContent).toContain("/media/frigate/recordings");
    expect(container.textContent).toContain("Front door");
    expect(container.textContent).toContain("4.00 GB");
    expect(container.textContent).toContain("35.0 days");
  });

  it("handles text model unload POST and null go2rtc process values safely", async () => {
    const { container } = await renderSystem("/fv/system/memory", {
      "POST falconview/embeddings/text-model/unload": {
        status: 200,
        data: {
          success: true,
          unloaded: true,
          loaded: false,
          message: "Text model unloaded",
        },
      },
    });
    expect(container.textContent).toContain("Loaded in memory");
    expect(container.textContent).toContain("go2rtc");
    await click(byTestId(container, "unload-text-model")!);
    expect(
      api.calls("POST", "falconview/embeddings/text-model/unload"),
    ).toHaveLength(1);
    expect(document.body.textContent).toContain("Text model unloaded");
  });

  it("shows CPU affinity env, NPU/GPU cards, and camera health table", async () => {
    const det = await renderSystem("/fv/system/detectors");
    expect(det.container.textContent).toContain("4-7");
    expect(det.container.textContent).toContain("rknn_0");
    await cleanup();

    const cams = await renderSystem("/fv/system/cameras");
    expect(cams.container.textContent).toContain("Front door");
    expect(cams.container.textContent).toContain("-42.5 dBFS");
  });

  it("strips ANSI escapes from logs, filters text, and runs debug replay controls", async () => {
    const logsView = await renderSystem("/fv/system/logs");
    expect(
      byTestId(logsView.container, "logs-viewport")?.textContent,
    ).not.toContain("\u001b");
    expect(logsView.container.textContent).toContain("minor stall");
    const search = logsView.container.querySelector<HTMLInputElement>(
      'input[type="search"]',
    )!;
    await typeInto(search, "ready");
    expect(logsView.container.textContent).not.toContain("minor stall");
    await cleanup();

    const replayView = await renderSystem("/fv/system/debug", {
      "POST debug_replay/start": {
        status: 202,
        data: { success: true, replay_camera: "_replay_1", job_id: "j1" },
      },
    });
    await click(byRoleName(replayView.container, "button", "Start replay")!);
    expect(api.calls("POST", "debug_replay/start")).toHaveLength(1);
  });
});
