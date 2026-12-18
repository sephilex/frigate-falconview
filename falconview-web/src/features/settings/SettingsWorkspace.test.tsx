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
  keyDown,
  render,
  typeInto,
} from "@/test/render";

let api: FakeApi;

const FULL_CONFIG = {
  ...CONFIG,
  record: { enabled: true, continuous: { days: 7 }, motion: { days: 3 } },
  snapshots: { enabled: true, quality: 75 },
  semantic_search: {
    enabled: true,
    model: "jinav1",
    model_size: "small",
    text_model_idle_unload: 300,
  },
  genai: {
    deepseek: {
      provider: "openai",
      model: "deepseek-v4-pro",
      api_key: "__FRIGATE_SAVED_CREDENTIAL__",
    },
  },
  logger: { default: "info", logs: {} },
  database: {
    engine: "postgresql",
    pool: { hnsw_ef_search: 40, max_connections: 10 },
  },
  cameras: {
    front_door: {
      ...CONFIG.cameras!.front_door,
      ffmpeg: {
        inputs: [
          {
            path: "rtsp://*:*@192.168.1.10:554/main",
            roles: ["detect", "record"],
          },
        ],
      },
      record: { continuous: { days: 14 } },
      zones: { porch: { coordinates: "0.100,0.200,0.500,0.200,0.500,0.600" } },
      motion: {
        mask: {
          street: {
            enabled: true,
            coordinates: "0.100,0.100,0.500,0.100,0.500,0.500",
          },
        },
      },
      objects: {
        mask: {
          roof: {
            enabled: true,
            coordinates: "0.200,0.200,0.600,0.200,0.600,0.600",
          },
        },
      },
    },
    garage: { ...CONFIG.cameras!.garage },
  },
};

function makeRoutes(
  overrides: Record<string, FakeRoute> = {},
): Record<string, FakeRoute> {
  return {
    profile: { status: 200, data: PROFILES.admin },
    config: { status: 200, data: FULL_CONFIG },
    "falconview/system/restart-state": { status: 200, data: RESTART_IDLE },
    "falconview/system/telemetry": {
      status: 200,
      data: { database: { engine: "postgresql" } },
    },
    profiles: {
      status: 200,
      data: { profiles: [], active_profile: null, last_activated: {} },
    },
    "profile/active": { status: 200, data: { active_profile: null } },
    "ffmpeg/presets": {
      status: 200,
      data: {
        hwaccel_args: ["preset-rkmpp"],
        input_args: ["preset-rtsp-generic"],
      },
    },
    users: {
      status: 200,
      data: [
        { username: "admin", role: "admin" },
        { username: "viewer1", role: "viewer" },
      ],
    },
    "go2rtc/streams": {
      status: 200,
      data: {
        front_door: {
          producers: [{ url: "rtsp://admin:pw@192.168.1.10/cam" }],
          consumers: [],
        },
      },
    },
    "config/raw": {
      status: 200,
      data: "version: 0.18\ndetect:\n  enabled: true\n",
    },
    "media/sync/current": { status: 200, data: { job: null } },
    ...overrides,
  };
}

async function renderSettings(
  path = "/fv/settings/cameras",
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

describe("Zero-YAML Settings (F5b)", () => {
  it("runs unified save bar + diff preview + immediate B3a hot reload for logger", async () => {
    const { container } = await renderSettings("/fv/settings/advanced", {
      "PUT config/set": { status: 200, data: { success: true } },
    });
    const hnswInput = container.querySelector<HTMLInputElement>(
      '[data-path="database.pool.hnsw_ef_search"] input',
    )!;
    await typeInto(hnswInput, "80");

    expect(byTestId(container, "settings-save-bar")?.textContent).toContain(
      "1 unsaved change",
    );
    await click(byRoleName(container, "button", "View diff")!);
    expect(document.querySelector("dialog[open]")?.textContent).toContain(
      "database.pool.hnsw_ef_search",
    );
    await click(byRoleName(document, "button", "Close")!);

    await click(byTestId(container, "settings-save-btn")!);
    const putCall = api.calls("PUT", "config/set")[0];
    expect(putCall.data).toEqual({
      config_data: { database: { pool: { hnsw_ef_search: 80 } } },
      requires_restart: 0,
      update_topic: "config/database/pool",
    });
    expect(document.body.textContent).toContain("Applied immediately");
  });

  it("handles camera wizard with 404 discover fallback cleanly", async () => {
    const { container } = await renderSettings("/fv/settings/cameras", {
      "POST falconview/cameras/discover": { status: 404, data: {} },
    });
    await click(byTestId(container, "open-camera-wizard")!);
    expect(document.querySelector("dialog[open]")?.textContent).toContain(
      "Add camera wizard",
    );
    await click(byTestId(document, "discover-cameras-btn")!);
    expect(document.querySelector("dialog[open]")?.textContent).toContain(
      "LAN discovery endpoint is unavailable",
    );
  });

  it("supports keyboard vertex nudging in Canvas Workbench and Reset to Global in Record", async () => {
    const canvasView = await renderSettings("/fv/settings/canvas");
    const firstVertex = byTestId(canvasView.container, "canvas-vertex-0")!;
    await keyDown(firstVertex, { key: "ArrowRight" });
    expect(byTestId(canvasView.container, "settings-save-bar")).not.toBeNull();
    await cleanup();

    const recordView = await renderSettings("/fv/settings/record");
    const scopeSelect = byTestId(
      recordView.container,
      "record-scope-select",
    ) as HTMLSelectElement;
    const setter = Object.getOwnPropertyDescriptor(
      HTMLSelectElement.prototype,
      "value",
    )?.set;
    setter?.call(scopeSelect, "front_door");
    scopeSelect.dispatchEvent(new Event("change", { bubbles: true }));
    await flush(4);
    expect(recordView.container.textContent).toContain("Overridden");
    await click(byRoleName(recordView.container, "button", "Reset to global")!);
    expect(byTestId(recordView.container, "settings-save-bar")).not.toBeNull();
  });

  it("supports provider-keyed GenAI probe, masked go2rtc URLs, empty profiles, users & YAML validation", async () => {
    const aiView = await renderSettings("/fv/settings/ai", {
      "POST genai/probe": {
        status: 200,
        data: { success: true, models: ["deepseek-v4-pro"] },
      },
    });
    expect(byTestId(aiView.container, "genai-deepseek")).not.toBeNull();
    const apiKeyInput = aiView.container.querySelector<HTMLInputElement>(
      '[data-path="genai.deepseek.api_key"] input',
    )!;
    expect(apiKeyInput.value).toBe("");
    expect(apiKeyInput.placeholder).toBe("********");
    await click(
      byRoleName(aiView.container, "button", "Test provider models")!,
    );
    expect(document.body.textContent).toContain("1 model");
    await cleanup();

    const netView = await renderSettings("/fv/settings/network");
    expect(netView.container.textContent).toContain(
      "rtsp://***:***@192.168.1.10/cam",
    );
    expect(netView.container.textContent).not.toContain("admin:pw@");
    await cleanup();

    const profView = await renderSettings("/fv/settings/profiles");
    expect(byTestId(profView.container, "profiles-empty")).not.toBeNull();
    await cleanup();

    const yamlView = await renderSettings("/fv/settings/yaml", {
      "POST config/save": {
        status: 400,
        data: { success: false, message: "Line 2: invalid field" },
      },
    });
    const editor = byTestId(
      yamlView.container,
      "yaml-editor",
    ) as HTMLTextAreaElement;
    expect(editor.value).toContain("version: 0.18");
    const taSetter = Object.getOwnPropertyDescriptor(
      HTMLTextAreaElement.prototype,
      "value",
    )!.set!;
    await act(async () => {
      taSetter.call(editor, "version: bad");
      editor.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await flush(2);
    await click(byTestId(yamlView.container, "yaml-save-only")!);
    expect(
      byTestId(yamlView.container, "yaml-validation-error")?.textContent,
    ).toContain("Line 2: invalid field");
  });

  it("edits 0.18 dict motion masks, enforces valid camera face fields, guards masked clone URLs, and handles undo errors", async () => {
    // 1. Canvas Motion Masks 0.18 dict schema
    const canvasView = await renderSettings("/fv/settings/canvas", {
      "PUT config/set": { status: 200, data: { success: true } },
    });
    await click(
      byRoleName(canvasView.container, '[role="tab"]', "Motion masks")!,
    );
    expect(canvasView.container.textContent).toContain("street");
    await click(byRoleName(canvasView.container, "button", "New polygon")!);
    await keyDown(byTestId(canvasView.container, "canvas-vertex-0")!, {
      key: "ArrowRight",
    });
    await click(byTestId(canvasView.container, "settings-save-btn")!);
    const maskCall = api.calls("PUT", "config/set")[0];
    expect(maskCall.data).toMatchObject({
      config_data: {
        cameras: {
          front_door: {
            motion: {
              mask: {
                motion_mask_2: { enabled: true },
              },
            },
          },
        },
      },
      update_topic: "config/cameras/front_door/motion",
    });
    await cleanup();

    // 2. AI camera face_recognition min_area + GenAI default roles=[]
    const aiView = await renderSettings("/fv/settings/ai");
    await click(byRoleName(aiView.container, "button", "Add GenAI provider")!);
    await click(byRoleName(aiView.container, "button", "View diff")!);
    expect(document.querySelector("dialog[open]")?.textContent).not.toContain(
      '"chat"',
    );
    await click(byRoleName(document, "button", "Close")!);
    const aiScope = aiView.container.querySelector("select")!;
    const selectSetter = Object.getOwnPropertyDescriptor(
      HTMLSelectElement.prototype,
      "value",
    )?.set;
    await act(async () => {
      selectSetter?.call(aiScope, "front_door");
      aiScope.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await flush(4);
    expect(
      aiView.container.querySelector(
        '[data-path="cameras.front_door.face_recognition.min_area"]',
      ),
    ).not.toBeNull();
    expect(
      aiView.container.querySelector(
        '[data-path="cameras.front_door.face_recognition.model_size"]',
      ),
    ).toBeNull();
    await cleanup();

    // 3. Clone camera blocks submission until masked stream credentials are replaced
    const camView = await renderSettings("/fv/settings/cameras");
    await click(byRoleName(camView.container, "button", "Clone camera")!);
    const cloneBtn = byTestId(
      document,
      "confirm-clone-btn",
    ) as HTMLButtonElement;
    expect(cloneBtn.disabled).toBe(true);
    await typeInto(
      byTestId(document, "clone-input-0") as HTMLInputElement,
      "rtsp://admin:pass@192.168.1.10:554/main",
    );
    expect(cloneBtn.disabled).toBe(false);
    await cleanup();

    // 4. Undo checks failure response and does not falsely claim "Changes reverted"
    let putCount = 0;
    const undoView = await renderSettings("/fv/settings/advanced", {
      "PUT config/set": () => {
        putCount += 1;
        if (putCount === 1) return { status: 200, data: { success: true } };
        return { status: 503, data: { success: false, message: "Busy" } };
      },
    });
    const hnswInput = undoView.container.querySelector<HTMLInputElement>(
      '[data-path="database.pool.hnsw_ef_search"] input',
    )!;
    await typeInto(hnswInput, "80");
    await click(byTestId(undoView.container, "settings-save-btn")!);
    await click(byRoleName(document, "button", "Undo")!);
    await flush(4);
    expect(document.body.textContent).not.toContain("Changes reverted");
    expect(document.body.textContent).toContain("Another process is updating");
  });

  it("protects legacy pixel-coordinate masks when detect dimensions are absent", async () => {
    const legacyView = await renderSettings("/fv/settings/canvas", {
      config: {
        status: 200,
        data: {
          ...FULL_CONFIG,
          cameras: {
            ...FULL_CONFIG.cameras,
            front_door: {
              ...FULL_CONFIG.cameras.front_door,
              zones: {
                legacy: { coordinates: "640,360,1280,360,1280,720" },
              },
            },
          },
        },
      },
    });
    expect(legacyView.container.textContent).toContain(
      "Legacy pixel coordinates are read-only",
    );
    expect(
      legacyView.container.querySelectorAll('[data-testid^="canvas-vertex-"]'),
    ).toHaveLength(0);
  });

  it("updates canvas stage aspect ratio on snapshot load and supports pointer dragging and keyboard moves with 2D vertex semantics", async () => {
    const canvasView = await renderSettings("/fv/settings/canvas");
    const stage = byTestId(canvasView.container, "canvas-stage") as HTMLElement;
    const img = stage.querySelector("img") as HTMLImageElement;

    Object.defineProperty(img, "naturalWidth", {
      value: 1600,
      configurable: true,
    });
    Object.defineProperty(img, "naturalHeight", {
      value: 1200,
      configurable: true,
    });
    await act(async () => {
      img.dispatchEvent(new Event("load", { bubbles: true }));
    });
    expect(stage.style.aspectRatio).toBe(String(1600 / 1200));
    // Width follows the height cap so portrait cameras stay on screen.
    expect(stage.getAttribute("style")).toContain(
      `min(100%, calc(70dvh * ${1600 / 1200}))`,
    );

    const vertex = byTestId(
      canvasView.container,
      "canvas-vertex-0",
    ) as HTMLButtonElement;
    // One slider value cannot carry both axes, so the vertex is a button
    // whose name holds both coordinates.
    expect(vertex.getAttribute("role")).toBeNull();
    expect(vertex.getAttribute("aria-valuenow")).toBeNull();
    expect(vertex.getAttribute("aria-roledescription")).toBe("movable vertex");
    expect(vertex.getAttribute("aria-label")).toBe("Vertex #1 at 10%, 20%");
    expect(vertex.getAttribute("aria-describedby")).toBeTruthy();
    expect(vertex.closest('[role="group"]')).not.toBeNull();

    const svg = byTestId(canvasView.container, "canvas-svg") as Element;
    svg.getBoundingClientRect = () =>
      ({
        left: 0,
        top: 0,
        width: 400,
        height: 300,
        right: 400,
        bottom: 300,
        x: 0,
        y: 0,
        toJSON: () => ({}),
      }) as DOMRect;
    const setCapture = vi.fn();
    vertex.setPointerCapture = setCapture;
    vertex.hasPointerCapture = () => true;
    vertex.releasePointerCapture = vi.fn();

    await act(async () => {
      vertex.dispatchEvent(
        new MouseEvent("pointerdown", {
          bubbles: true,
          clientX: 40,
          clientY: 60,
        }),
      );
      vertex.dispatchEvent(
        new MouseEvent("pointermove", {
          bubbles: true,
          clientX: 120,
          clientY: 150,
        }),
      );
      vertex.dispatchEvent(
        new MouseEvent("pointerup", {
          bubbles: true,
          clientX: 120,
          clientY: 150,
        }),
      );
    });

    expect(setCapture).toHaveBeenCalled();
    expect(vertex.getAttribute("aria-label")).toBe("Vertex #1 at 30%, 50%");
    expect(byTestId(canvasView.container, "settings-save-bar")).not.toBeNull();

    // A press with sub-threshold jitter selects without moving the vertex.
    await act(async () => {
      vertex.dispatchEvent(
        new MouseEvent("pointerdown", {
          bubbles: true,
          clientX: 126,
          clientY: 156,
        }),
      );
      vertex.dispatchEvent(
        new MouseEvent("pointermove", {
          bubbles: true,
          clientX: 127,
          clientY: 157,
        }),
      );
      vertex.dispatchEvent(
        new MouseEvent("pointerup", {
          bubbles: true,
          clientX: 127,
          clientY: 157,
        }),
      );
    });
    expect(vertex.getAttribute("aria-label")).toBe("Vertex #1 at 30%, 50%");

    // An off-center grab keeps its offset instead of snapping to the pointer.
    await act(async () => {
      vertex.dispatchEvent(
        new MouseEvent("pointerdown", {
          bubbles: true,
          clientX: 126,
          clientY: 156,
        }),
      );
      vertex.dispatchEvent(
        new MouseEvent("pointermove", {
          bubbles: true,
          clientX: 166,
          clientY: 186,
        }),
      );
      vertex.dispatchEvent(
        new MouseEvent("pointerup", {
          bubbles: true,
          clientX: 166,
          clientY: 186,
        }),
      );
    });
    expect(vertex.getAttribute("aria-label")).toBe("Vertex #1 at 40%, 60%");

    // Vertical keyboard moves, which a horizontal slider value would hide,
    // update the name and are announced through the live region.
    await act(async () => {
      vertex.dispatchEvent(
        new KeyboardEvent("keydown", {
          bubbles: true,
          key: "ArrowDown",
          shiftKey: true,
        }),
      );
    });
    expect(vertex.getAttribute("aria-label")).toBe("Vertex #1 at 40%, 62%");
    const status = canvasView.container.querySelector(
      '[role="status"][aria-live="polite"]',
    );
    expect(status?.textContent).toBe("Vertex #1 moved to 40%, 62%");
  });
});
