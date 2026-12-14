import { act } from "react";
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
import { apiClient } from "@/api/client";
import {
  FakeWebSocket,
  installFakeApi,
  type FakeApi,
  type FakeRoute,
} from "@/test/fakeApi";
import { CONFIG, apiRoutes, type PROFILES } from "@/test/fixtures";
import { initTestI18n } from "@/test/i18n";
import {
  byRoleName,
  cleanup,
  click,
  flush,
  keyDown,
  render,
} from "@/test/render";
import { resolveUiTimeZone } from "./time";

let api: FakeApi | undefined;

const NOW = Math.floor(Date.now() / 1000);

const SAMPLE_REVIEWS = [
  {
    id: "rev-1",
    camera: "front_door",
    start_time: NOW - 120,
    end_time: NOW - 95,
    severity: "alert",
    thumb_path: "/media/frigate/clips/review/thumb-rev-1.webp",
    has_been_reviewed: false,
    data: {
      detections: ["evt-1"],
      objects: ["person"],
      zones: ["porch"],
      metadata: { title: "Person on porch", scene: "Delivery" },
    },
  },
  {
    id: "rev-2",
    camera: "back_yard",
    start_time: NOW - 240,
    end_time: NOW - 210,
    severity: "alert",
    thumb_path: "/media/frigate/clips/review/thumb-rev-2.webp",
    has_been_reviewed: false,
    data: {
      detections: ["evt-2"],
      objects: ["car"],
      zones: ["driveway"],
      metadata: { title: "Car in driveway" },
    },
  },
];

async function mountReview(
  role: keyof typeof PROFILES = "admin",
  path = "/fv/review",
  overrides: Record<string, FakeRoute> = {},
) {
  api = installFakeApi(
    apiRoutes(role, {
      review: { status: 200, data: SAMPLE_REVIEWS },
      "review/summary": {
        status: 200,
        data: {
          last24Hours: {
            reviewed_alert: 0,
            reviewed_detection: 0,
            total_alert: 2,
            total_detection: 1,
          },
        },
      },
      labels: { status: 200, data: ["person", "car"] },
      timeline: { status: 200, data: [] },
      "POST reviews/viewed": { status: 200, data: { success: true } },
      "POST reviews/delete": { status: 200, data: { success: true } },
      ...overrides,
    }),
  );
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
  localStorage.clear();
  resetAuthRedirectForTest();
});

afterEach(async () => {
  vi.useRealTimers();
  await cleanup();
  api?.restore();
  vi.unstubAllGlobals();
  resetAuthRedirectForTest();
});

describe("ReviewWorkspace", () => {
  it("loads alerts, keeps snapshot order stable on mark-viewed, and allows switching to detections", async () => {
    const { container } = await mountReview("admin");

    const rows = Array.from(container.querySelectorAll("[data-desk-item-id]"));
    expect(rows.map((el) => el.getAttribute("data-desk-item-id"))).toEqual([
      "rev-1",
      "rev-2",
    ]);

    // Press R to mark rev-1 reviewed: item remains in place (snapshot stability)
    await keyDown(window, { key: "r" });
    await flush(6);
    const viewedCall = api!.calls("POST", "reviews/viewed")[0];
    expect(viewedCall.data).toEqual({ ids: ["rev-1"], reviewed: true });
    const rowsAfter = Array.from(
      container.querySelectorAll("[data-desk-item-id]"),
    );
    expect(rowsAfter.map((el) => el.getAttribute("data-desk-item-id"))).toEqual(
      ["rev-1", "rev-2"],
    );

    // Switch to Detections tab
    const getSpy = vi.spyOn(apiClient, "get");
    const detectionsLabel = Array.from(
      container.querySelectorAll("label"),
    ).find((l) => l.textContent?.includes("Detections"));
    const detectionsInput = detectionsLabel?.querySelector("input");
    await click(detectionsInput);
    await flush(8);
    expect(api!.calls("GET", "review").length).toBeGreaterThanOrEqual(2);
    expect(detectionsInput?.checked).toBe(true);
    expect(getSpy).toHaveBeenCalledWith(
      "review",
      expect.objectContaining({
        params: expect.objectContaining({ severity: "detection" }),
      }),
    );
    getSpy.mockRestore();
  });

  it("auto-marks item viewed after 2s of continuous playback, cancels on pause/switch/unmount, and respects manual unread", async () => {
    await mountReview("admin");

    vi.useFakeTimers({ shouldAdvanceTime: true });

    // Start playing rev-1 with Space, pause after 1s -> should NOT mark viewed
    await keyDown(window, { key: " " });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(api!.calls("POST", "reviews/viewed")).toHaveLength(0);

    // Pause before 2s
    await keyDown(window, { key: " " });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2200);
    });
    expect(api!.calls("POST", "reviews/viewed")).toHaveLength(0);

    // Start playing and switch item before 2s -> rev-1 must not be marked
    await keyDown(window, { key: " " });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1100);
    });
    await keyDown(window, { key: "ArrowDown" });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2100);
    });

    // Only rev-2 (played 2.1s) should have been auto-marked
    const viewedCalls = api!.calls("POST", "reviews/viewed");
    expect(viewedCalls).toHaveLength(1);
    expect(viewedCalls[0].data).toEqual({ ids: ["rev-2"], reviewed: true });

    // Manually mark rev-2 unread (R), then continue playing 3s -> must NOT re-mark
    await keyDown(window, { key: "r" });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(100);
    });
    expect(api!.calls("POST", "reviews/viewed")).toHaveLength(2);
    expect(api!.calls("POST", "reviews/viewed")[1].data).toEqual({
      ids: ["rev-2"],
      reviewed: false,
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(api!.calls("POST", "reviews/viewed")).toHaveLength(2);
  });

  it("cancels pending 2s auto-read timer cleanly on unmount", async () => {
    await mountReview("admin");
    vi.useFakeTimers({ shouldAdvanceTime: true });

    await keyDown(window, { key: " " });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    await cleanup();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500);
    });
    expect(api!.calls("POST", "reviews/viewed")).toHaveLength(0);
  });

  it("persists localStorage pins, ignores keyboard shortcuts inside inputs, and hides batch delete from viewers", async () => {
    const { container } = await mountReview("viewer");

    // Viewer can pin via shortcut P, persisted in localStorage
    await keyDown(window, { key: "p" });
    await flush(6);
    const stored = JSON.parse(
      localStorage.getItem("fv-review-pins") ?? "[]",
    ) as string[];
    expect(stored).toContain("rev-1");

    // Shortcuts must be ignored when target is an input element
    const input = document.createElement("input");
    container.appendChild(input);
    input.focus();
    await keyDown(input, { key: "r" });
    await flush(4);
    expect(api!.calls("POST", "reviews/viewed")).toHaveLength(0);

    // Viewer selects batch mode -> Delete button is hidden (admin-only)
    const selectBtn = byRoleName(container, "button", "Select");
    await click(selectBtn!);
    await flush(4);
    expect(byRoleName(container, "button", "Delete")).toBeNull();
  });

  it("supports /review?id= deep link by resolving and selecting the requested item", async () => {
    const { container } = await mountReview(
      "admin",
      "/fv/review?id=rev-deep-9",
      {
        "review/rev-deep-9": {
          status: 200,
          data: {
            id: "rev-deep-9",
            camera: "front_door",
            start_time: NOW - 50,
            end_time: NOW - 20,
            severity: "alert",
            thumb_path: "/media/frigate/clips/review/thumb-deep.webp",
            has_been_reviewed: false,
            data: { detections: ["evt-deep"], objects: ["dog"], zones: [] },
          },
        },
      },
    );

    expect(window.location.search).toBe("?id=rev-deep-9");
    const selectedRow = container.querySelector(
      '[data-desk-item-id="rev-deep-9"][aria-current="true"]',
    );
    expect(selectedRow).not.toBeNull();
  });

  it("keeps in-progress (end_time: null) HLS playlist URL stable across playback ticks", async () => {
    const loadSpy = vi.spyOn(HTMLMediaElement.prototype, "load");
    await mountReview("admin", "/fv/review", {
      review: {
        status: 200,
        data: [
          {
            id: "rev-live-1",
            camera: "front_door",
            start_time: NOW - 20,
            end_time: null,
            severity: "alert",
            thumb_path: "/media/frigate/clips/review/thumb-live.webp",
            has_been_reviewed: false,
            data: { detections: ["evt-live"], objects: ["person"], zones: [] },
          },
        ],
      },
    });

    const initialLoadCount = loadSpy.mock.calls.length;
    expect(initialLoadCount).toBeGreaterThanOrEqual(1);

    vi.useFakeTimers({ shouldAdvanceTime: true });
    await keyDown(window, { key: " " });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500);
    });

    expect(loadSpy.mock.calls.length).toBe(initialLoadCount);
    loadSpy.mockRestore();
  });

  it("resolves browser timezone for review summary when ui.timezone is unset", async () => {
    const getSpy = vi.spyOn(apiClient, "get");
    const expectedTz = resolveUiTimeZone(null);
    await mountReview("admin", "/fv/review", {
      config: {
        status: 200,
        data: {
          ...CONFIG,
          ui: { timezone: undefined, time_format: "browser" },
        },
      },
    });

    const summaryCall = getSpy.mock.calls.find(
      ([url]) => url === "review/summary",
    );
    expect(summaryCall?.[1]).toMatchObject({
      params: { timezone: expectedTz },
    });

    const origDtf = Intl.DateTimeFormat;
    vi.spyOn(Intl, "DateTimeFormat").mockImplementation(
      () =>
        ({
          resolvedOptions: () => ({ timeZone: "Asia/Shanghai" }),
        }) as unknown as Intl.DateTimeFormat,
    );
    expect(resolveUiTimeZone(null)).toBe("Asia/Shanghai");
    expect(resolveUiTimeZone("America/New_York")).toBe("America/New_York");
    vi.spyOn(Intl, "DateTimeFormat").mockImplementation(origDtf);
    getSpy.mockRestore();
  });
});
