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
import { CONFIG, apiRoutes, type PROFILES } from "@/test/fixtures";
import { initTestI18n } from "@/test/i18n";
import {
  byRoleName,
  cleanup,
  click,
  flush,
  render,
  typeInto,
} from "@/test/render";
import { parseNdjsonCompletion } from "./api";

let api: FakeApi | undefined;

const LIBRARY_CONFIG = {
  ...CONFIG,
  face_recognition: { enabled: true },
  lpr: { enabled: true },
  classification: {
    custom: {
      package_state: {
        enabled: true,
        name: "Porch package",
        threshold: 0.85,
        object_config: {
          objects: ["person"],
          classification_type: "attribute",
        },
      },
    },
  },
  genai: {},
};

async function mountLibrary(
  role: keyof typeof PROFILES = "admin",
  path = "/fv/library/faces",
  overrides: Record<string, FakeRoute> = {},
) {
  api = installFakeApi(
    apiRoutes(role, {
      config: { status: 200, data: LIBRARY_CONFIG },
      faces: {
        status: 200,
        data: {
          train: ["evt-1-alex-0.88.webp"],
          alex: ["face-1.webp", "face-2.webp"],
        },
      },
      "POST faces/reprocess": {
        status: 200,
        data: { success: true, face_name: "alex", score: 0.94 },
      },
      "POST faces/train/alex/classify": {
        status: 200,
        data: { success: true },
      },
      "POST faces/sam/create": {
        status: 200,
        data: { success: false, message: "Successfully created face folder." },
      },
      "POST faces/alex/register": {
        status: 200,
        data: { success: true },
      },
      recognized_license_plates: {
        status: 200,
        data: ["ABC123", "XYZ789"],
      },
      events: {
        status: 200,
        data: [
          {
            id: "evt-plate-1",
            camera: "front_door",
            label: "car",
            start_time: 1700000100,
            recognized_license_plate: "ABC123",
          },
        ],
      },
      "classification/package_state/dataset": {
        status: 200,
        data: {
          categories: { delivered: ["d1.png"], empty: ["e1.png"] },
          training_metadata: {
            has_trained: true,
            last_training_date: "2026-12-01",
            last_training_image_count: 2,
            current_image_count: 2,
            new_images_count: 0,
            dataset_changed: false,
          },
        },
      },
      "classification/package_state/train": {
        status: 200,
        data: ["pending-1.png"],
      },
      "POST classification/package_state/train": {
        status: 200,
        data: { success: true },
      },
      "POST classification/package_state/dataset/categorize": {
        status: 200,
        data: { success: true },
      },
      "genai/models": { status: 200, data: {} },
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
  await cleanup();
  api?.restore();
  vi.unstubAllGlobals();
  resetAuthRedirectForTest();
});

describe("Library pages", () => {
  it("blocks non-admins from /library/*", async () => {
    await mountLibrary("viewer", "/fv/library/faces");
    expect(window.location.pathname).toBe("/fv/unauthorized");
  });

  it("manages faces, handles /faces/{name}/create 200 quirk, registers multipart, and links to /search?face=", async () => {
    const { container } = await mountLibrary("admin", "/fv/library/faces");

    expect(container.textContent).toContain("alex");
    const viewEventsLink = byRoleName(container, "a", "View events");
    expect(viewEventsLink?.getAttribute("href")).toBe("/fv/search?face=alex");

    // Reprocess pending face
    await click(
      byRoleName(container, "button", "Reprocess: evt-1-alex-0.88.webp")!,
    );
    await flush(6);
    expect(api!.calls("POST", "faces/reprocess")).toHaveLength(1);

    // Create person succeeds despite backend { success: false } on HTTP 200
    await click(byRoleName(container, "button", "Create person")!);
    await flush(4);
    const dialog = document.querySelector("dialog[open]")!;
    await typeInto(dialog.querySelector("input")!, "sam");
    await click(byRoleName(dialog, "button", "Save")!);
    await flush(8);
    expect(api!.calls("POST", "faces/sam/create")).toHaveLength(1);
    expect(document.body.textContent).toContain('Created person "sam"');

    // Rename failure surfaces inline error inside the open rename dialog
    api!.set("PUT faces/alex/rename", {
      status: 400,
      data: { message: "Name already exists" },
    });
    await click(byRoleName(container, "button", "Rename: alex")!);
    await flush(4);
    const renameDialog = document.querySelector("dialog[open]")!;
    await typeInto(renameDialog.querySelector("input")!, "sam");
    await click(byRoleName(renameDialog, "button", "Save")!);
    await flush(6);
    expect(renameDialog.textContent).toContain("Name already exists");
  });

  it("lists and filters recognized license plates with /search?plate= links", async () => {
    const { container } = await mountLibrary("admin", "/fv/library/plates");

    expect(container.textContent).toContain("ABC123");
    expect(container.textContent).toContain("XYZ789");
    const links = Array.from(
      container.querySelectorAll('a[href*="/search?plate="]'),
    );
    expect(links.map((a) => a.getAttribute("href"))).toEqual([
      "/fv/search?plate=ABC123",
      "/fv/search?plate=XYZ789",
    ]);

    const filterInput = container.querySelector(
      'input[type="search"]',
    ) as HTMLInputElement;
    await typeInto(filterInput, "XYZ");
    expect(container.textContent).not.toContain("ABC123");
    expect(container.textContent).toContain("XYZ789");
  });

  it("skips querying recognized_license_plates automatically when LPR is disabled", async () => {
    const { container } = await mountLibrary("admin", "/fv/library/plates", {
      config: {
        status: 200,
        data: {
          ...LIBRARY_CONFIG,
          lpr: { enabled: false },
        },
      },
    });

    expect(api!.calls("GET", "recognized_license_plates")).toHaveLength(0);
    expect(container.textContent).toContain(
      "License plate recognition is disabled",
    );
    expect(container.textContent).toContain("No recognized license plates");
  });

  it("lists custom classification models, browses dataset, categorizes pending images, and triggers training", async () => {
    const { container } = await mountLibrary("admin", "/fv/library/classify");

    expect(container.textContent).toContain("Porch package");
    await click(byRoleName(container, "button", "Dataset")!);
    await flush(6);

    const dialog = document.querySelector("dialog[open]")!;
    const categorizeSelect = dialog.querySelector(
      "select",
    ) as HTMLSelectElement;
    const selectSetter = Object.getOwnPropertyDescriptor(
      window.HTMLSelectElement.prototype,
      "value",
    )!.set!;
    selectSetter.call(categorizeSelect, "delivered");
    categorizeSelect.dispatchEvent(new Event("change", { bubbles: true }));
    await flush(6);
    expect(
      api!.calls("POST", "classification/package_state/dataset/categorize")[0]
        .data,
    ).toEqual({ training_file: "pending-1.png", category: "delivered" });

    await click(byRoleName(dialog, "button", "Train model")!);
    await flush(6);
    expect(
      api!.calls("POST", "classification/package_state/train"),
    ).toHaveLength(1);
  });

  it("shows clear unconfigured GenAI state and executes chat completion + tool calls when configured", async () => {
    const { container } = await mountLibrary("admin", "/fv/library/chat");
    expect(container.textContent).toContain(
      "GenAI assistant is not configured",
    );
    expect(
      byRoleName(container, "a", "Open AI settings")?.getAttribute("href"),
    ).toBe("/fv/settings/ai");
    await cleanup();

    let turn = 0;
    const configuredView = await mountLibrary("admin", "/fv/library/chat", {
      "genai/models": {
        status: 200,
        data: { openai: { models: ["gpt-4o-mini"], roles: ["chat"] } },
      },
      "POST chat/completion": () => {
        turn += 1;
        if (turn === 1) {
          return {
            status: 200,
            data: {
              finish_reason: "tool_calls",
              message: {
                role: "assistant",
                content: null,
                tool_calls: [
                  {
                    id: "tc-1",
                    function: {
                      name: "get_events",
                      arguments: JSON.stringify({ camera: "front_door" }),
                    },
                  },
                ],
              },
            },
          };
        }
        return {
          status: 200,
          data: {
            finish_reason: "stop",
            message: {
              role: "assistant",
              content: "Found event 1700000100.123-abc at front door.",
            },
          },
        };
      },
      "POST chat/execute": {
        status: 200,
        data: { events: ["1700000100.123-abc"] },
      },
    });

    const textarea = configuredView.container.querySelector(
      "textarea",
    ) as HTMLTextAreaElement;
    const setter = Object.getOwnPropertyDescriptor(
      window.HTMLTextAreaElement.prototype,
      "value",
    )!.set!;
    setter.call(textarea, "Who was at the front door?");
    textarea.dispatchEvent(new Event("input", { bubbles: true }));
    await flush(2);
    await click(byRoleName(configuredView.container, "button", "Send")!);
    await flush(12);

    expect(api!.calls("POST", "chat/execute")).toHaveLength(1);
    expect(configuredView.container.textContent).toContain("Tool: get_events");
    expect(configuredView.container.textContent).toContain(
      "Found event 1700000100.123-abc at front door.",
    );
    const eventLink = byRoleName(
      configuredView.container,
      "a",
      "1700000100.123-abc",
    );
    expect(eventLink?.getAttribute("href")).toBe(
      "/fv/search?event=1700000100.123-abc",
    );
  });

  it("parses NDJSON delta streaming chunks for content and reasoning", () => {
    const ndjson = [
      JSON.stringify({ type: "reasoning", delta: "Checking cameras..." }),
      JSON.stringify({ type: "content", delta: "One person " }),
      JSON.stringify({ type: "content", delta: "at front door." }),
      JSON.stringify({ type: "done" }),
    ].join("\n");
    const parsed = parseNdjsonCompletion(ndjson);
    expect(parsed.message?.content).toBe("One person at front door.");
    expect(parsed.message?.reasoning).toBe("Checking cameras...");
    expect(parsed.reasoning).toBe("Checking cameras...");
  });

  it("uses h2 for section headings and links disabled-feature banners to /settings/ai", async () => {
    const { container } = await mountLibrary("admin", "/fv/library/faces", {
      config: {
        status: 200,
        data: {
          cameras: { front_door: {} },
          face_recognition: { enabled: false },
          lpr: { enabled: false },
          ui: { timezone: "UTC", time_format: "24hour" },
        },
      },
    });

    // Only Topbar owns h1; section heading is h2
    expect(container.querySelectorAll("h1")).toHaveLength(1);
    const sectionHeading = container.querySelector("main h2");
    expect(sectionHeading).not.toBeNull();

    const settingsLink = byRoleName(container, "a", "Open AI settings");
    expect(settingsLink?.getAttribute("href")).toBe("/fv/settings/ai");
  });
});
