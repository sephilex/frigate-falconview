import {
  afterEach,
  beforeAll,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";
import { act, useState } from "react";
import { MemoryRouter } from "react-router-dom";
import { ToastProvider } from "@/components/Toast";
import { initTestI18n } from "@/test/i18n";
import { installFakeApi, type FakeApi } from "@/test/fakeApi";
import {
  byRoleName,
  byTestId,
  cleanup,
  click,
  flush,
  render,
} from "@/test/render";
import { TimelineDock } from "./TimelineDock";
import { useWallClockStore } from "./wallClockStore";

let api: FakeApi | undefined;

beforeAll(async () => {
  await initTestI18n("en");
});

beforeEach(() => {
  useWallClockStore.setState({
    mode: "live",
    t: 1765500000,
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
});

afterEach(async () => {
  vi.useRealTimers();
  await cleanup();
  api?.restore();
  vi.restoreAllMocks();
});

function DockHarness({ soloCamera = null }: { soloCamera?: string | null }) {
  const [msOpen, setMsOpen] = useState(false);
  const [msPoints, setMsPoints] = useState<number[][]>([]);
  const baseT = 1765500000;
  return (
    <MemoryRouter>
      <ToastProvider>
        <TimelineDock
          visibleCameras={soloCamera ? [soloCamera] : ["front_door", "garage"]}
          soloCamera={soloCamera}
          cameraLabel={(c) => c.replace(/_/g, " ")}
          events={[
            {
              id: "ev-1",
              camera: "front_door",
              severity: "alert",
              start_time: baseT - 30,
              end_time: baseT - 10,
              thumb_path: "",
              data: { objects: ["person"] },
            },
          ]}
          recordingsByCamera={{
            front_door: [
              {
                id: "rec-1",
                camera: "front_door",
                path: "/media/rec-1.mp4",
                start_time: baseT - 300,
                end_time: baseT + 300,
                duration: 600,
                motion: 12,
                objects: 2,
                segment_size: 1024,
                dBFS: -30,
              },
            ],
            garage: [],
          }}
          reducedBlur={false}
          timezone="UTC"
          motionSearchOpen={msOpen}
          onMotionSearchOpenChange={setMsOpen}
          motionSearchPoints={msPoints}
          onMotionSearchPointsChange={setMsPoints}
        />
      </ToastProvider>
    </MemoryRouter>
  );
}

describe("TimelineDock", () => {
  it("transitions from live Time Capsule to recorded dock, zooms, and retries failed motion load", async () => {
    let motionShouldFail = true;
    api = installFakeApi({
      "review/activity/motion": () =>
        motionShouldFail
          ? { status: 500, data: { message: "motion error" } }
          : {
              status: 200,
              data: [
                { start_time: 1765500000, motion: 18, camera: "front_door" },
              ],
            },
    });

    const { container } = await render(<DockHarness />);
    expect(byTestId(container, "timeline-dock-live")).not.toBeNull();

    // Click live Time Capsule to enter recorded mode
    const capsule = byRoleName(
      container,
      "button",
      /Review recordings starting one minute ago/i,
    );
    await click(capsule);
    await flush(5);

    expect(byTestId(container, "timeline-dock-rec")).not.toBeNull();
    expect(container.textContent).toContain("Motion data failed to load");

    // Inline retry recovers motion track
    motionShouldFail = false;
    const retryBtn = byRoleName(container, "button", /^Try again$/i);
    await click(retryBtn);
    await flush(5);
    expect(api.calls("GET", "review/activity/motion")).toHaveLength(2);
    expect(container.textContent).not.toContain("Motion data failed to load");

    // Zoom controls step from 1 h -> 15 min -> 5 min
    const zoomIn = byRoleName(container, "button", /Zoom in/i);
    await click(zoomIn);
    await flush(2);
    expect(container.textContent).toContain("15 min");

    // Playhead exposes accessible slider role with formatted value text
    const playhead = byRoleName(
      container,
      '[role="slider"]',
      /Playback position/i,
    );
    expect(playhead?.getAttribute("aria-valuetext")).toMatch(
      /\d{2}:\d{2}:\d{2}/,
    );
  });

  it("opens export dialog from selection bar, disables cameras without recordings, and shows /exports toast link", async () => {
    useWallClockStore.getState().enterRecorded(1765500000, false);

    api = installFakeApi({
      "review/activity/motion": { status: 200, data: [] },
      "garage/recordings": { status: 200, data: [] },
      "POST export/front_door/start/1765499940/end/1765500060": {
        status: 200,
        data: { success: true, message: "Started export" },
      },
    });

    const { container } = await render(<DockHarness />);
    await flush(5);

    const rangeBtn = byRoleName(container, "button", /Select range/i);
    await click(rangeBtn);
    await flush(3);

    expect(byTestId(container, "export-selection-bar")).not.toBeNull();
    const createBtn = byRoleName(container, "button", /Create export/i);
    await click(createBtn);
    await flush(5);

    const dialog = document.querySelector("dialog");
    expect(dialog).not.toBeNull();
    const checkboxes = Array.from(
      dialog!.querySelectorAll<HTMLInputElement>('input[type="checkbox"]'),
    );
    expect(checkboxes).toHaveLength(2);
    expect(checkboxes[0].checked).toBe(true); // front_door has recordings
    expect(checkboxes[1].disabled).toBe(true); // garage has no recordings

    const submitExport = byRoleName(dialog!, "button", /Create export/i);
    await click(submitExport);
    await flush(6);

    expect(
      api.requests.some(
        (r) =>
          r.method === "POST" && r.url.startsWith("export/front_door/start/"),
      ),
    ).toBe(true);

    // Toast displays action link to /exports
    const exportLink = document.querySelector('a[href="/exports"]');
    expect(exportLink?.textContent).toContain("View exports");
  });

  it("runs solo motion search polling via chained timeout, handles camera switches, and supports cancellation", async () => {
    useWallClockStore.getState().enterRecorded(1765500000, false);

    let pollCount = 0;
    api = installFakeApi({
      "review/activity/motion": { status: 200, data: [] },
      "POST front_door/search/motion": {
        status: 200,
        data: { success: true, message: "Started", job_id: "job-42" },
      },
      "front_door/search/motion/job-42": () => {
        pollCount++;
        if (pollCount === 1) {
          return {
            status: 200,
            data: {
              success: true,
              message: "running",
              status: "running",
              progress: 0.45,
            },
          };
        }
        return {
          status: 200,
          data: {
            success: true,
            message: "done",
            status: "success",
            progress: 1,
            results: [{ timestamp: 1765500012, change_percentage: 28 }],
          },
        };
      },
      "POST front_door/search/motion/job-42/cancel": {
        status: 200,
        data: { success: true },
      },
    });

    const view = await render(<DockHarness soloCamera="front_door" />);
    const { container } = view;
    await flush(3);

    const msBtn = byRoleName(container, "button", /^Motion search$/i)!;
    await click(msBtn);
    await flush(2);

    // Attempting start before setting polygon shows validation message
    const startBtn = byRoleName(container, "button", /^Start search$/i)!;
    await click(startBtn);
    await flush(2);
    expect(container.textContent).toContain("Draw a box");

    // Pick Center ROI preset and enable fake timers for chained poll timeouts
    const centerPreset = byRoleName(container, "button", /^Center$/i)!;
    await click(centerPreset);

    vi.useFakeTimers({
      toFake: [
        "setTimeout",
        "clearTimeout",
        "setInterval",
        "clearInterval",
        "Date",
      ],
      shouldAdvanceTime: true,
    });

    await click(startBtn);
    await flush(3);

    expect(api.calls("POST", "front_door/search/motion")).toHaveLength(1);

    // First poll: running 45%
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1050);
    });
    await flush(2);
    expect(container.textContent).toContain("45%");
    expect(byRoleName(container, "button", /^Cancel$/i)).not.toBeNull();

    // Second poll: completes with hit markers
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1050);
    });
    await flush(2);
    expect(container.textContent).toContain("Found 1 motion hits");
    expect(useWallClockStore.getState().motionSearchMarks).toEqual([
      1765500012,
    ]);

    // Start a second run, then switch soloCamera -> old job cancels automatically
    await click(byRoleName(container, "button", /^Start search$/i));
    await view.rerender(<DockHarness soloCamera="garage" />);
    await flush(3);
    expect(
      api.calls("POST", "front_door/search/motion/job-42/cancel"),
    ).toHaveLength(1);
    expect(useWallClockStore.getState().motionSearchMarks).toEqual([]);
  });

  it("handles partial multi-camera export failure by retaining only failed cameras for retry", async () => {
    const baseT = 1765500000;
    useWallClockStore.getState().enterRecorded(baseT, false);
    let garageFails = true;

    api = installFakeApi({
      "review/activity/motion": { status: 200, data: [] },
      "garage/recordings": {
        status: 200,
        data: [
          {
            id: "rec-g1",
            camera: "garage",
            path: "/media/rec-g1.mp4",
            start_time: baseT - 300,
            end_time: baseT + 300,
            duration: 600,
            motion: 4,
            objects: 0,
            segment_size: 512,
            dBFS: -32,
          },
        ],
      },
      [`POST export/front_door/start/${baseT - 60}/end/${baseT + 60}`]: {
        status: 200,
        data: { success: true, message: "Started" },
      },
      [`POST export/garage/start/${baseT - 60}/end/${baseT + 60}`]: () =>
        garageFails
          ? { status: 500, data: { message: "ffmpeg disk full" } }
          : { status: 200, data: { success: true, message: "Started" } },
    });

    const view = await render(
      <MemoryRouter>
        <ToastProvider>
          <TimelineDock
            visibleCameras={["front_door", "garage"]}
            soloCamera={null}
            cameraLabel={(c) => c.replace(/_/g, " ")}
            events={[]}
            recordingsByCamera={{
              front_door: [
                {
                  id: "rec-f1",
                  camera: "front_door",
                  path: "/media/rec-f1.mp4",
                  start_time: baseT - 300,
                  end_time: baseT + 300,
                  duration: 600,
                  motion: 8,
                  objects: 1,
                  segment_size: 512,
                  dBFS: -30,
                },
              ],
              garage: [
                {
                  id: "rec-g1",
                  camera: "garage",
                  path: "/media/rec-g1.mp4",
                  start_time: baseT - 300,
                  end_time: baseT + 300,
                  duration: 600,
                  motion: 4,
                  objects: 0,
                  segment_size: 512,
                  dBFS: -32,
                },
              ],
            }}
            reducedBlur={false}
            timezone="UTC"
            motionSearchOpen={false}
            onMotionSearchOpenChange={() => {}}
            motionSearchPoints={[]}
            onMotionSearchPointsChange={() => {}}
          />
        </ToastProvider>
      </MemoryRouter>,
    );
    await flush(5);

    await click(byRoleName(view.container, "button", /Select range/i));
    await click(byRoleName(view.container, "button", /Create export/i));
    await flush(4);

    const dialog = document.querySelector("dialog")!;
    await click(byRoleName(dialog, "button", /Create export/i));
    await flush(5);

    // Dialog remains open surfacing backend error and keeping ONLY failed garage checked
    expect(dialog.textContent).toContain("ffmpeg disk full");
    const checkboxes = Array.from(
      dialog.querySelectorAll<HTMLInputElement>('input[type="checkbox"]'),
    );
    expect(checkboxes[0].checked).toBe(false);
    expect(checkboxes[1].checked).toBe(true);

    garageFails = false;
    await click(byRoleName(dialog, "button", /Create export/i));
    await flush(5);

    // Retry must NOT duplicate front_door export
    expect(
      api.calls(
        "POST",
        `export/front_door/start/${baseT - 60}/end/${baseT + 60}`,
      ),
    ).toHaveLength(1);
    expect(
      api.calls("POST", `export/garage/start/${baseT - 60}/end/${baseT + 60}`),
    ).toHaveLength(2);
  });
});
