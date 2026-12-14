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
import { apiRoutes, type PROFILES } from "@/test/fixtures";
import { initTestI18n } from "@/test/i18n";
import {
  byRoleName,
  cleanup,
  click,
  flush,
  render,
  typeInto,
} from "@/test/render";

let api: FakeApi | undefined;

const NOW = Math.floor(Date.now() / 1000);

const SAMPLE_CASES = [
  {
    id: "case-1",
    name: "Porch deliveries",
    description: "Package events",
    created_at: NOW - 5000,
    updated_at: NOW - 1000,
  },
];

const SAMPLE_EXPORTS = [
  {
    id: "exp-1",
    camera: "front_door",
    name: "Front package clip",
    date: NOW - 600,
    video_path: "/media/frigate/exports/front-package.mp4",
    thumb_path: "/media/frigate/exports/front-package.webp",
    in_progress: false,
    export_case_id: null,
  },
  {
    id: "exp-2",
    camera: "back_yard",
    name: "Backyard dog",
    date: NOW - 400,
    video_path: "/media/frigate/exports/backyard-dog.mp4",
    thumb_path: "/media/frigate/exports/backyard-dog.webp",
    in_progress: false,
    export_case_id: "case-1",
  },
  {
    id: "exp-3",
    camera: "garage",
    name: "Garage sedan",
    date: NOW - 300,
    video_path: "/media/frigate/exports/garage-sedan.mp4",
    thumb_path: "/media/frigate/exports/garage-sedan.webp",
    in_progress: false,
    export_case_id: null,
  },
];

async function mountExports(
  role: keyof typeof PROFILES = "admin",
  overrides: Record<string, FakeRoute> = {},
) {
  api = installFakeApi(
    apiRoutes(role, {
      exports: { status: 200, data: SAMPLE_EXPORTS },
      cases: { status: 200, data: SAMPLE_CASES },
      "jobs/export": { status: 200, data: [] },
      "front_door/recordings": {
        status: 200,
        data: [
          {
            id: "rec-1",
            start_time: NOW - 600,
            end_time: NOW - 60,
            duration: 540,
          },
        ],
      },
      "back_yard/recordings": { status: 200, data: [] },
      "POST cases": {
        status: 200,
        data: {
          id: "case-new",
          name: "Driveway watch",
          description: "",
          created_at: NOW,
          updated_at: NOW,
        },
      },
      "PATCH cases/case-1": {
        status: 200,
        data: { ...SAMPLE_CASES[0], name: "Updated case" },
      },
      "DELETE cases/case-1": { status: 200, data: { success: true } },
      "POST exports/reassign": { status: 200, data: { success: true } },
      "PATCH export/exp-1/rename": { status: 200, data: { success: true } },
      "POST exports/delete": { status: 200, data: { success: true } },
      ...overrides,
    }),
  );
  window.history.pushState({}, "", "/fv/exports");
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

describe("ExportsWorkspace", () => {
  it("supports Move to case + Undo toast and Case CRUD with delete-exports option for admin", async () => {
    const { container } = await mountExports("admin");

    expect(container.textContent).toContain("Front package clip");
    expect(container.textContent).toContain("Porch deliveries");

    // Accessible Move to case action from selected export details
    const moveBtn = byRoleName(container, "button", "Move to case");
    await click(moveBtn!);
    await flush(4);
    const dialog = document.querySelector("dialog[open]")!;
    await click(byRoleName(dialog, "button", "Porch deliveries")!);
    const confirmMove = Array.from(dialog.querySelectorAll("button")).find(
      (b) =>
        b.textContent?.trim() === "Move to case" &&
        b.className.includes("primary"),
    );
    await click(confirmMove!);
    await flush(8);

    const reassignCalls = api!.calls("POST", "exports/reassign");
    expect(reassignCalls).toHaveLength(1);
    expect(reassignCalls[0].data).toEqual({
      ids: ["exp-1"],
      export_case_id: "case-1",
    });

    // Undo toast appears and reverts reassignment on click
    const undoBtn = byRoleName(document.body, "button", "Undo");
    expect(undoBtn).not.toBeNull();
    await click(undoBtn!);
    await flush(8);
    const undoCalls = api!.calls("POST", "exports/reassign");
    expect(undoCalls).toHaveLength(2);
    expect(undoCalls[1].data).toEqual({
      ids: ["exp-1"],
      export_case_id: null,
    });

    // Delete Case with "Also permanently delete" checkbox
    const delSpy = vi.spyOn(apiClient, "delete");
    await click(
      byRoleName(container, "button", "Delete case: Porch deliveries")!,
    );
    await flush(4);
    const deleteDialog = document.querySelector("dialog[open]")!;
    const checkbox = deleteDialog.querySelector(
      'input[type="checkbox"]',
    ) as HTMLInputElement;
    await click(checkbox);
    await click(byRoleName(deleteDialog, "button", "Delete")!);
    await flush(8);
    expect(api!.calls("DELETE", "cases/case-1")).toHaveLength(1);
    expect(delSpy).toHaveBeenCalledWith("cases/case-1", {
      params: { delete_exports: true },
    });
    delSpy.mockRestore();
  });

  it("supports multi-select drag onto a Case row", async () => {
    const { container } = await mountExports("admin");

    // Select exp-1 and exp-2
    await click(byRoleName(container, "button", "Select: Front package clip")!);
    await click(byRoleName(container, "button", "Select: Backyard dog")!);
    await flush(4);

    const card = container.querySelector('[draggable="true"]') as HTMLElement;
    const caseBtn = byRoleName(container, "button", /Porch deliveries/)!;
    const dropRow = caseBtn.parentElement as HTMLElement;

    await act(async () => {
      card.dispatchEvent(new Event("dragstart", { bubbles: true }));
      dropRow.dispatchEvent(
        new Event("dragover", { bubbles: true, cancelable: true }),
      );
      dropRow.dispatchEvent(
        new Event("drop", { bubbles: true, cancelable: true }),
      );
    });
    await flush(8);

    const reassign = api!.calls("POST", "exports/reassign");
    expect(reassign).toHaveLength(1);
    expect(reassign[0].data).toEqual({
      ids: ["exp-1", "exp-2"],
      export_case_id: "case-1",
    });
  });

  it("handles multi-camera New Export with Promise.allSettled partial failures", async () => {
    const startEpoch = Math.floor(
      new Date("2026-12-13T10:00:00").getTime() / 1000,
    );
    const endEpoch = Math.floor(
      new Date("2026-12-13T10:05:00").getTime() / 1000,
    );
    const { container } = await mountExports("admin", {
      [`POST export/front_door/start/${startEpoch}/end/${endEpoch}`]: {
        status: 200,
        data: { success: true, message: "Started", export_id: "new-1" },
      },
      [`POST export/back_yard/start/${startEpoch}/end/${endEpoch}`]: {
        status: 400,
        data: { message: "No recordings found" },
      },
    });

    await click(byRoleName(container, "button", "New export")!);
    await flush(6);
    const dialog = document.querySelector("dialog[open]")!;

    // Select back_yard (index 2; index 0 is front_door, index 1 is garage)
    const checkboxes = Array.from(
      dialog.querySelectorAll<HTMLInputElement>('input[type="checkbox"]'),
    );
    expect(checkboxes.length).toBeGreaterThanOrEqual(3);
    await click(checkboxes[2]);
    await flush(4);

    const dateInput = dialog.querySelector(
      'input[type="date"]',
    ) as HTMLInputElement;
    const timeInputs = Array.from(
      dialog.querySelectorAll<HTMLInputElement>('input[type="time"]'),
    );
    await typeInto(dateInput, "2026-12-13");
    await typeInto(timeInputs[0], "10:00");
    await typeInto(timeInputs[1], "10:05");
    await flush(6);

    const nameInput = dialog.querySelector(
      'input[type="text"]',
    ) as HTMLInputElement;
    await typeInto(nameInput, "Incident 42");
    await click(byRoleName(dialog, "button", "Create export")!);
    await flush(10);

    const frontReq = api!.requests.find(
      (r) =>
        r.method === "POST" &&
        r.url === `export/front_door/start/${startEpoch}/end/${endEpoch}`,
    );
    expect(frontReq).toBeDefined();
    expect(frontReq?.data).toEqual({
      name: "Incident 42 (Front door)",
      source: "recordings",
    });
    expect(
      api!.requests.some(
        (r) =>
          r.method === "POST" &&
          r.url === `export/back_yard/start/${startEpoch}/end/${endEpoch}`,
      ),
    ).toBe(true);
    expect(document.body.textContent).toContain("Queued 1 export(s)");
  });

  it("enforces strict RBAC for viewer: hides Case CRUD/Move/Rename/Delete while allowing viewing, downloading, and New Export", async () => {
    const startEpoch = Math.floor(
      new Date("2026-12-13T10:00:00").getTime() / 1000,
    );
    const endEpoch = Math.floor(
      new Date("2026-12-13T10:05:00").getTime() / 1000,
    );
    const { container } = await mountExports("viewer", {
      [`POST export/front_door/start/${startEpoch}/end/${endEpoch}`]: {
        status: 200,
        data: { success: true, message: "Started", export_id: "v-1" },
      },
    });

    // Only allowed cameras shown (garage hidden)
    expect(container.textContent).toContain("Front package clip");
    expect(container.textContent).toContain("Backyard dog");
    expect(container.textContent).not.toContain("Garage sedan");

    // Admin actions absent
    expect(byRoleName(container, "button", "New case")).toBeNull();
    expect(byRoleName(container, "button", "Move to case")).toBeNull();
    expect(byRoleName(container, "button", "Rename")).toBeNull();
    expect(byRoleName(container, "button", "Delete")).toBeNull();

    // Download link present for non-admin
    const downloadLink = byRoleName(container, "a", "Download");
    expect(downloadLink?.getAttribute("href")).toContain(
      "exports/front-package.mp4",
    );

    // Non-admin can create New export and payload omits export_case_id
    await click(byRoleName(container, "button", "New export")!);
    await flush(6);
    const dialog = document.querySelector("dialog[open]")!;
    expect(dialog.querySelector("select")).toBeNull();
    const dateInput = dialog.querySelector(
      'input[type="date"]',
    ) as HTMLInputElement;
    const timeInputs = Array.from(
      dialog.querySelectorAll<HTMLInputElement>('input[type="time"]'),
    );
    await typeInto(dateInput, "2026-12-13");
    await typeInto(timeInputs[0], "10:00");
    await typeInto(timeInputs[1], "10:05");
    await flush(4);
    await click(byRoleName(dialog, "button", "Create export")!);
    await flush(8);

    const exportReq = api!.requests.find(
      (r) =>
        r.method === "POST" && r.url.startsWith("export/front_door/start/"),
    );
    expect(exportReq).toBeDefined();
    expect(
      (exportReq?.data as { export_case_id?: string }).export_case_id,
    ).toBeUndefined();
  });
});
