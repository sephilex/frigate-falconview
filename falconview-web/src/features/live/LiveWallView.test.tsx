import {
  afterEach,
  beforeAll,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";
import { SWRConfig } from "swr";
import App from "@/App";
import { resetAuthRedirectForTest } from "@/api/authRedirect";
import { pageNavigation } from "@/api/navigation";
import { useWallClockStore } from "@/features/playback/wallClockStore";
import { useUiStore } from "@/state/uiStore";
import {
  FakeWebSocket,
  installFakeApi,
  type FakeApi,
  type FakeRoute,
} from "@/test/fakeApi";
import { CONFIG, PROFILES, apiRoutes } from "@/test/fixtures";
import { initTestI18n } from "@/test/i18n";
import {
  byRoleName,
  byTestId,
  cleanup,
  click,
  flush,
  keyDown,
  render,
  typeInto,
} from "@/test/render";
import { act } from "react";

let api: FakeApi | undefined;

const LIVE_CONFIG = {
  ...CONFIG,
  camera_groups: {
    outdoor: {
      name: "outdoor",
      order: 1,
      cameras: ["front_door", "back_yard"],
    },
    inside: {
      name: "inside",
      order: 2,
      cameras: ["garage", "attic"],
    },
  },
  go2rtc: {
    streams: {
      front_door: ["rtsp://127.0.0.1/front_door"],
      back_yard: ["rtsp://127.0.0.1/back_yard"],
    },
  },
};

function makeRoutes(
  role: keyof typeof PROFILES,
  overrides: Record<string, FakeRoute> = {},
): Record<string, FakeRoute> {
  return apiRoutes(role, {
    config: { status: 200, data: LIVE_CONFIG },
    review: { status: 200, data: [] },
    "review/activity/motion": { status: 200, data: [] },
    "front_door/recordings": { status: 200, data: [] },
    "back_yard/recordings": { status: 200, data: [] },
    "garage/recordings": { status: 200, data: [] },
    ...overrides,
  });
}

async function mountLiveApp(
  role: keyof typeof PROFILES,
  path = "/fv/",
  overrides: Record<string, FakeRoute> = {},
) {
  api = installFakeApi(makeRoutes(role, overrides));
  window.history.pushState({}, "", path);
  const view = await render(
    <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
      <App />
    </SWRConfig>,
  );
  await flush(10);
  return view;
}

function getWallTileCameras(container: HTMLElement): string[] {
  return Array.from(container.querySelectorAll("[data-tile-camera]")).map(
    (el) => el.getAttribute("data-tile-camera") ?? "",
  );
}

function switchByLabel(
  root: ParentNode,
  name: RegExp,
): HTMLButtonElement | null {
  for (const el of Array.from(
    root.querySelectorAll<HTMLButtonElement>('[role="switch"]'),
  )) {
    const labelledBy = el.getAttribute("aria-labelledby");
    const labelText =
      (labelledBy ? document.getElementById(labelledBy)?.textContent : null) ??
      el.getAttribute("aria-label") ??
      el.textContent ??
      "";
    if (name.test(labelText.trim())) {
      return el;
    }
  }
  return null;
}

beforeAll(async () => {
  await initTestI18n("en");
});

beforeEach(() => {
  FakeWebSocket.reset();
  vi.stubGlobal("WebSocket", FakeWebSocket);
  localStorage.clear();
  resetAuthRedirectForTest();
  useUiStore.setState({ navCollapsed: false, reducedVideoBlur: false });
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
  vi.spyOn(pageNavigation, "assign").mockImplementation(() => {});
  vi.spyOn(pageNavigation, "replace").mockImplementation(() => {});
});

afterEach(async () => {
  await cleanup();
  api?.restore();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  resetAuthRedirectForTest();
});

describe("LiveWallView integration", () => {
  it("scopes camera groups by authorization, supports presets in localStorage, and hides restricted groups", async () => {
    const { container } = await mountLiveApp("viewer");

    const groupSelect = container.querySelector("select") as HTMLSelectElement;
    expect(groupSelect).not.toBeNull();
    const optionTexts = Array.from(groupSelect.options).map((o) => o.value);
    expect(optionTexts).toContain("outdoor");
    expect(optionTexts).not.toContain("inside");

    expect(getWallTileCameras(container)).toEqual(["front_door", "back_yard"]);

    // Save current layout preset and persist in localStorage
    await click(byRoleName(container, "button", /^Layout$/i));
    await click(
      byRoleName(document.body, '[role="menuitem"]', /Save as preset/i),
    );
    await flush(3);

    const dialog = document.querySelector("dialog");
    expect(dialog).not.toBeNull();
    const input = dialog!.querySelector("input");
    expect(input).not.toBeNull();
    await typeInto(input!, "Entry wall");
    await click(byRoleName(dialog!, "button", /^Save as preset$/i));
    await flush(3);

    expect(localStorage.getItem("fv-live-presets")).toContain("Entry wall");
  });

  it("supports drag-and-drop swap (only on drop) and keyboard Move earlier/later", async () => {
    const { container } = await mountLiveApp("viewer");
    expect(getWallTileCameras(container)).toEqual(["front_door", "back_yard"]);

    const frontTile = container.querySelector(
      '[data-tile-camera="front_door"]',
    )!;
    const backTile = container.querySelector('[data-tile-camera="back_yard"]')!;

    const origElementsFromPoint = document.elementsFromPoint;
    const origPointerEvent = window.PointerEvent;
    vi.stubGlobal("PointerEvent", MouseEvent);
    document.elementsFromPoint = vi.fn(() => [backTile]);

    try {
      await act(async () => {
        frontTile.dispatchEvent(
          new MouseEvent("pointerdown", {
            bubbles: true,
            button: 0,
            clientX: 10,
            clientY: 10,
          }),
        );
      });

      await act(async () => {
        window.dispatchEvent(
          new MouseEvent("pointermove", {
            bubbles: true,
            clientX: 40,
            clientY: 10,
          }),
        );
      });

      // Mid-drag must NOT reorder tiles before pointerup
      expect(getWallTileCameras(container)).toEqual([
        "front_door",
        "back_yard",
      ]);

      await act(async () => {
        window.dispatchEvent(
          new MouseEvent("pointerup", {
            bubbles: true,
            clientX: 40,
            clientY: 10,
          }),
        );
      });
      await flush(3);
    } finally {
      document.elementsFromPoint = origElementsFromPoint;
      if (origPointerEvent) {
        vi.stubGlobal("PointerEvent", origPointerEvent);
      }
    }

    expect(getWallTileCameras(container)).toEqual(["back_yard", "front_door"]);
    expect(JSON.parse(localStorage.getItem("fv-live-order") ?? "[]")).toEqual([
      "back_yard",
      "front_door",
    ]);

    // Move front_door earlier via More menu
    const moreBtn = byRoleName(
      container,
      "button",
      /More actions for Front door/i,
    );
    await click(moreBtn);
    await click(byRoleName(container, '[role="menuitem"]', /Move earlier/i));
    await flush(3);

    expect(getWallTileCameras(container)).toEqual(["front_door", "back_yard"]);
  });

  it("organizes cameras locally for viewers and syncs ui.order + friendly_name via PUT /api/config/set for admins", async () => {
    const viewerView = await mountLiveApp("viewer");
    await click(
      byRoleName(viewerView.container, "button", /Organize cameras/i),
    );
    await flush(3);

    let dialog = document.querySelector("dialog")!;
    expect(dialog.textContent).not.toContain("Also save to server");
    await click(byRoleName(dialog, "button", /Cancel/i));
    await cleanup();
    api?.restore();

    const adminView = await mountLiveApp("admin", "/fv/", {
      "PUT config/set": { status: 200, data: { success: true } },
    });

    await click(byRoleName(adminView.container, "button", /Organize cameras/i));
    await flush(3);
    dialog = document.querySelector("dialog")!;

    expect(
      byRoleName(dialog, "button", /Move Front Door to top/i)?.hasAttribute(
        "disabled",
      ),
    ).toBe(true);
    await click(byRoleName(dialog, "button", /Move Garage up/i));
    const garageInput = byRoleName(
      dialog,
      "input",
      /Display name for garage/i,
    ) as HTMLInputElement;
    await typeInto(garageInput, "Main Garage");

    const syncCheck = dialog.querySelector(
      'input[type="checkbox"]',
    ) as HTMLInputElement;
    await click(syncCheck);
    await click(byRoleName(dialog, "button", /^Save$/i));
    await flush(5);

    const putCalls = api!.calls("PUT", "config/set");
    expect(putCalls).toHaveLength(1);
    const payload = putCalls[0].data as {
      requires_restart: number;
      config_data: {
        cameras: Record<
          string,
          { ui?: { order?: number }; friendly_name?: string }
        >;
      };
    };
    expect(payload.requires_restart).toBe(0);
    expect(payload.config_data.cameras.garage.ui?.order).toBe(0);
    expect(payload.config_data.cameras.garage.friendly_name).toBe(
      "Main Garage",
    );
  });

  it("never offers HLS in live protocol selector and honors D8 reduced-blur fallback", async () => {
    const { container } = await mountLiveApp("viewer");

    // Toggle reduced blur in Layout menu
    await click(byRoleName(container, "button", /^Layout$/i));
    await click(
      byRoleName(
        document.body,
        '[role="menuitemcheckbox"]',
        /Solid translucent overlays/i,
      ),
    );
    await flush(2);
    expect(useUiStore.getState().reducedVideoBlur).toBe(true);

    const protoBtn = byRoleName(container, "button", /^Live protocol:/i);
    await click(protoBtn);

    const menuItems = Array.from(
      container.querySelectorAll('[role="menuitemradio"]'),
    ).map((el) => el.textContent ?? "");
    expect(menuItems.join(" ")).not.toMatch(/HLS/i);
    expect(menuItems.join(" ")).toContain("WebRTC");
    expect(menuItems.join(" ")).toContain("MSE");
    expect(menuItems.join(" ")).toContain("JSMpeg");

    expect(
      container.querySelector(
        '[data-tile-camera="front_door"] [data-reduced-blur="true"]',
      ),
    ).not.toBeNull();
  });

  it("supports fullscreen fill-window fallback hiding/restoring EventInspector, inspector jump, and input-safe shortcuts", async () => {
    const evStart = Math.floor(Date.now() / 1000) - 180;
    const { container } = await mountLiveApp("viewer", "/fv/", {
      review: {
        status: 200,
        data: [
          {
            id: "rev-99",
            camera: "front_door",
            severity: "alert",
            start_time: evStart,
            end_time: evStart + 10,
            thumb_path: "/media/frigate/clips/front_door-rev99.webp",
            data: { objects: ["person"] },
          },
        ],
      },
    });

    // Reject native Fullscreen API to exercise fill-window fallback
    const wallBox = container.querySelector("[data-fullscreen]") as HTMLElement;
    wallBox.requestFullscreen = vi
      .fn()
      .mockRejectedValue(new Error("Fullscreen denied"));

    // Open inspector (E) and verify event thumbnail resolves from thumb_path (not ev.id)
    await keyDown(window, { key: "e" });
    await flush(5);
    expect(byTestId(container, "event-inspector")).not.toBeNull();
    const thumbImg = container.querySelector(
      '[data-event-id="rev-99"] img',
    ) as HTMLImageElement | null;
    expect(thumbImg?.getAttribute("src")).toContain(
      "clips/front_door-rev99.webp",
    );

    // Enter fullscreen (F): hides inspector and enters fill-window fallback
    await keyDown(window, { key: "f" });
    await flush(4);
    expect(wallBox.getAttribute("data-fullscreen")).toBe("true");
    expect(byTestId(container, "event-inspector")).toBeNull();

    // Pressing Escape while a tile menu is open closes ONLY the menu (does NOT exit fullscreen)
    await click(
      byRoleName(container, "button", /More actions for Front door/i),
    );
    expect(container.querySelector('[role="menu"]')).not.toBeNull();
    await keyDown(document, { key: "Escape" });
    await flush(3);
    expect(container.querySelector('[role="menu"]')).toBeNull();
    expect(wallBox.getAttribute("data-fullscreen")).toBe("true");

    // Exit fullscreen (Escape): restores inspector!
    await keyDown(window, { key: "Escape" });
    await flush(4);
    expect(wallBox.getAttribute("data-fullscreen")).toBe("false");
    expect(byTestId(container, "event-inspector")).not.toBeNull();

    // Click event in inspector -> jumps whole wall to recorded mode AND keeps inspector open
    const evRow = container.querySelector('[data-event-id="rev-99"]');
    await click(evRow);
    await flush(5);

    expect(useWallClockStore.getState().mode).toBe("rec");
    expect(useWallClockStore.getState().t).toBeCloseTo(evStart - 3, 1);
    expect(byTestId(container, "event-inspector")).not.toBeNull();
    expect(byTestId(container, "timeline-dock-rec")).not.toBeNull();

    // Shortcuts must be suppressed while typing inside an editable element
    const input = document.createElement("input");
    document.body.appendChild(input);
    input.focus();
    await keyDown(input, { key: "v" });
    await flush(2);
    expect(useWallClockStore.getState().mode).toBe("rec");
    input.remove();

    // Pressing V outside editable input switches back to Live
    await keyDown(window, { key: "v" });
    await flush(2);
    expect(useWallClockStore.getState().mode).toBe("live");
  });

  it("enforces RBAC on single-camera Controls tab and renders PTZ pad when supported", async () => {
    const ptzRoute: FakeRoute = {
      status: 200,
      data: {
        name: "front_door",
        features: ["pt", "pt-r", "zoom"],
        presets: ["Gate"],
      },
    };

    const viewerView = await mountLiveApp("viewer", "/fv/live/front_door", {
      "front_door/ptz/info": ptzRoute,
    });
    const viewerWs = FakeWebSocket.latest()!;
    await act(async () => {
      viewerWs.open();
    });
    await flush(4);

    await click(byRoleName(viewerView.container, "label", /^Controls$/i));
    await flush(4);

    const tiltUpBtn = byRoleName(viewerView.container, "button", /^Tilt up$/i);
    expect(tiltUpBtn).not.toBeNull();
    expect(
      byRoleName(viewerView.container, "button", /^Gate$/i),
    ).not.toBeNull();
    expect(switchByLabel(viewerView.container, /^Detection$/i)).toBeNull();

    // Tapping PTZ control sends [MOVE_UP, STOP] and NEVER sends extra MOVE_UP on synthetic click
    await act(async () => {
      tiltUpBtn!.dispatchEvent(
        new MouseEvent("pointerdown", { bubbles: true, button: 0 }),
      );
      tiltUpBtn!.dispatchEvent(
        new MouseEvent("pointerup", { bubbles: true, button: 0 }),
      );
      tiltUpBtn!.click();
    });
    await flush(2);
    const ptzPayloads = viewerWs.sent
      .map((raw) => JSON.parse(raw) as { topic: string; payload: unknown })
      .filter((msg) => msg.topic === "front_door/ptz")
      .map((msg) => msg.payload);
    expect(ptzPayloads).toEqual(["MOVE_UP", "STOP"]);

    // Keyboard Enter hold sends MOVE_UP on keydown and STOP on keyup
    await act(async () => {
      tiltUpBtn!.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Enter", bubbles: true }),
      );
      tiltUpBtn!.dispatchEvent(
        new KeyboardEvent("keyup", { key: "Enter", bubbles: true }),
      );
    });
    const ptzPayloadsAfterKey = viewerWs.sent
      .map((raw) => JSON.parse(raw) as { topic: string; payload: unknown })
      .filter((msg) => msg.topic === "front_door/ptz")
      .map((msg) => msg.payload);
    expect(ptzPayloadsAfterKey).toEqual(["MOVE_UP", "STOP", "MOVE_UP", "STOP"]);

    await cleanup();
    api?.restore();

    FakeWebSocket.reset();
    const adminView = await mountLiveApp("admin", "/fv/live/front_door", {
      "front_door/ptz/info": ptzRoute,
    });
    const adminWs = FakeWebSocket.latest()!;
    await act(async () => {
      adminWs.open();
    });
    await flush(4);

    await click(byRoleName(adminView.container, "label", /^Controls$/i));
    await flush(4);

    const detectSwitch = switchByLabel(adminView.container, /^Detection$/i);
    expect(detectSwitch).not.toBeNull();
    await click(detectSwitch);
    await flush(3);

    const sentTopics = adminWs.sent.map((raw) => JSON.parse(raw).topic);
    expect(sentTopics).toContain("front_door/detect/set");

    // Switch must remain Applying (disabled) until WS /state echo confirms the change
    expect(detectSwitch!.getAttribute("aria-disabled")).toBe("true");
    expect(adminView.container.textContent).toContain("Applying");
    await act(async () => {
      adminWs.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            topic: "front_door/detect/state",
            payload: "OFF",
          }),
        }),
      );
    });
    await flush(2);
    expect(detectSwitch!.getAttribute("aria-disabled")).toBeNull();
    expect(adminView.container.textContent).toContain("Applied immediately");
  });

  it("initializes recorded mode and group from URL query state and pauses tour rotation in playback", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "Date"] });
    const targetEpoch = Math.floor(Date.now() / 1000) - 600;
    const { container } = await mountLiveApp(
      "admin",
      `/fv/?group=outdoor&layout=1&mode=rec&t=${targetEpoch}`,
    );

    expect(useWallClockStore.getState().mode).toBe("rec");
    expect(useWallClockStore.getState().t).toBe(targetEpoch);
    expect(byTestId(container, "timeline-dock-rec")).not.toBeNull();
    expect(getWallTileCameras(container)).toEqual(["front_door"]);

    // Switch to live mode, enable 10s tour, verify page advances, then pause in rec/hidden
    await keyDown(window, { key: "v" });
    await flush(3);
    expect(useWallClockStore.getState().mode).toBe("live");

    await click(byRoleName(container, "button", /^Layout$/i));
    await click(
      byRoleName(document.body, '[role="menuitemradio"]', /Every 10s/i),
    );
    await flush(2);
    expect(getWallTileCameras(container)).toEqual(["front_door"]);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(10100);
    });
    await flush(2);
    expect(getWallTileCameras(container)).toEqual(["back_yard"]);

    // Entering playback pauses tour rotation
    await keyDown(window, { key: "v" });
    await flush(2);
    expect(container.textContent).toContain("Tour paused");

    vi.useRealTimers();
  });

  it("denies Birdseye composite when viewer lacks access to all enabled cameras", async () => {
    const { container } = await mountLiveApp("viewer", "/fv/?layout=birdseye");
    expect(byTestId(container, "birdseye-restricted")).not.toBeNull();
    expect(byTestId(container, "birdseye-tile")).toBeNull();
  });
});
