import type { TFunction } from "i18next";
import { describe, expect, it } from "vitest";
import { formatDeskItemLabel, formatTimelineStepLabel } from "./deskHelpers";

const zhObjects: Record<string, string> = {
  person: "人",
  motorcycle: "摩托车",
};

const translate = (label: string) => zhObjects[label] ?? label;

describe("formatDeskItemLabel", () => {
  it("translates joined multi-object labels", () => {
    expect(
      formatDeskItemLabel(
        {
          label: "person, motorcycle",
          objects: ["person", "motorcycle"],
          audio: [],
        },
        translate,
      ),
    ).toBe("人, 摩托车");
  });

  it("preserves custom metadata titles untouched", () => {
    expect(
      formatDeskItemLabel(
        {
          label: "Person on porch",
          objects: ["person"],
          audio: [],
        },
        translate,
      ),
    ).toBe("Person on porch");
  });
});

describe("formatTimelineStepLabel", () => {
  it("translates step.data.label when translateLabel is provided", () => {
    const t = ((key: string, opts?: { label?: string }) =>
      `${key}:${opts?.label ?? ""}`) as unknown as TFunction<
      ["fv/events", "fv/common"]
    >;

    const result = formatTimelineStepLabel(
      {
        timestamp: 1000,
        camera: "front_door",
        source: "tracked_object",
        source_id: "evt-1",
        class_type: "visible",
        data: { label: "person" },
      },
      t,
      translate,
    );
    expect(result).toBe("fv/events:review.lifecycle.steps.visible:人");
  });
});
