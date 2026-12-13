import {
  afterAll,
  afterEach,
  beforeAll,
  describe,
  expect,
  it,
  vi,
} from "vitest";
import { initTestI18n } from "@/test/i18n";
import { installFakeApi, type FakeApi } from "@/test/fakeApi";
import { byRoleName, cleanup, click, flush, render } from "@/test/render";
import { CalendarHeatmap } from "./CalendarHeatmap";

let api: FakeApi | undefined;

beforeAll(async () => {
  await initTestI18n("en");
});

afterEach(async () => {
  await cleanup();
  api?.restore();
  vi.restoreAllMocks();
});

afterAll(() => {
  vi.restoreAllMocks();
});

function localMiddayEpoch(year: number, month: number, day: number): number {
  return Math.floor(new Date(year, month - 1, day, 12, 0, 0).getTime() / 1000);
}

describe("CalendarHeatmap", () => {
  it("loads multi-camera dot summary and selects recorded days", async () => {
    const selectedEpoch = localMiddayEpoch(2025, 11, 14);
    const onSelectDay = vi.fn();
    const onClose = vi.fn();

    api = installFakeApi({
      "recordings/summary": {
        status: 200,
        data: {
          "2025-11-12": true,
          "2025-11-14": true,
          "2025-11-15": false,
        },
      },
    });

    const { container } = await render(
      <CalendarHeatmap
        open
        onClose={onClose}
        selectedTimestamp={selectedEpoch}
        cameras={["front_door", "garage"]}
        anchorCamera={null}
        timezone="UTC"
        onSelectDay={onSelectDay}
      />,
    );
    await flush(5);

    expect(api.calls("GET", "recordings/summary")).toHaveLength(1);
    const day12 = container.querySelector(
      '[data-day="2025-11-12"]',
    ) as HTMLButtonElement | null;
    const day15 = container.querySelector(
      '[data-day="2025-11-15"]',
    ) as HTMLButtonElement | null;

    expect(day12?.disabled).toBe(false);
    expect(day12?.getAttribute("data-metric")).toBe("summary");
    expect(day15?.getAttribute("aria-disabled")).toBe("true");

    await click(day12);
    expect(onSelectDay).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("switches single-camera heatmap from events to duration without refetching", async () => {
    const selectedEpoch = localMiddayEpoch(2025, 11, 14);

    api = installFakeApi({
      "front_door/recordings/summary": {
        status: 200,
        data: [
          {
            day: "2025-11-10",
            events: 0,
            hours: [
              { hour: "08", events: 0, motion: 10, objects: 0, duration: 3600 },
            ],
          },
          {
            day: "2025-11-14",
            events: 12,
            hours: [
              {
                hour: "10",
                events: 12,
                motion: 80,
                objects: 10,
                duration: 14400,
              },
            ],
          },
        ],
      },
    });

    const { container } = await render(
      <CalendarHeatmap
        open
        onClose={() => {}}
        selectedTimestamp={selectedEpoch}
        cameras={["front_door", "garage"]}
        anchorCamera="front_door"
        timezone="UTC"
        onSelectDay={() => {}}
      />,
    );
    await flush(5);

    expect(api.calls("GET", "front_door/recordings/summary")).toHaveLength(1);
    const day10 = container.querySelector('[data-day="2025-11-10"]');
    const day14 = container.querySelector('[data-day="2025-11-14"]');
    expect(day14?.getAttribute("data-metric")).toBe("events");
    expect(day10?.getAttribute("aria-label")).toContain("0 events");
    expect(day14?.getAttribute("aria-label")).toContain("12 events");

    const durationRadio = byRoleName(container, "label", /Recording duration/i);
    await click(durationRadio);
    await flush(3);

    // Switching heatmap metric must reuse fetched data without a second GET
    expect(api.calls("GET", "front_door/recordings/summary")).toHaveLength(1);
    expect(day14?.getAttribute("data-metric")).toBe("duration");
    expect(day14?.getAttribute("aria-label")).toContain("4.0 hours recorded");
    expect(day10?.getAttribute("aria-label")).toContain("1.0 hours recorded");
  });

  it("renders inline error and retries calendar summary fetch", async () => {
    const selectedEpoch = localMiddayEpoch(2025, 11, 14);
    api = installFakeApi({
      "recordings/summary": { status: 500, data: { message: "boom" } },
    });

    const { container } = await render(
      <CalendarHeatmap
        open
        onClose={() => {}}
        selectedTimestamp={selectedEpoch}
        cameras={["front_door"]}
        anchorCamera={null}
        timezone="UTC"
        onSelectDay={() => {}}
      />,
    );
    await flush(5);

    expect(container.textContent).toContain("Activity summary failed to load");
    api.set("recordings/summary", {
      status: 200,
      data: { "2025-11-14": true },
    });

    const retryBtn = byRoleName(container, "button", /Try again/i);
    await click(retryBtn);
    await flush(5);

    expect(api.calls("GET", "recordings/summary")).toHaveLength(2);
    expect(container.querySelector('[data-day="2025-11-14"]')).not.toBeNull();
  });
});
