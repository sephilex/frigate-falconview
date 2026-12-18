/** Helper functions for EventDesk lifecycle steps, clip windows, and links. */
import type { TFunction } from "i18next";
import type { EventDeskItem, TimelineEntry } from "./types";

export const CLIP_PADDING_SECONDS = 3;
export const DEFAULT_ONGOING_DURATION_SECONDS = 15;
export const PLAYBACK_RATES = [0.5, 1, 2, 4] as const;

export function computeClipWindow(
  startTime: number,
  endTime: number | null,
  nowSeconds = Date.now() / 1000,
): { clipStart: number; clipEnd: number; eventEnd: number } {
  const effectiveEnd =
    endTime !== null && endTime > startTime
      ? endTime
      : Math.max(startTime + DEFAULT_ONGOING_DURATION_SECONDS, nowSeconds);
  const clipStart = Math.max(0, startTime - CLIP_PADDING_SECONDS);
  const clipEnd = Math.min(
    Math.max(effectiveEnd + CLIP_PADDING_SECONDS, clipStart + 6),
    Math.max(nowSeconds, effectiveEnd + CLIP_PADDING_SECONDS),
  );
  return {
    clipStart,
    clipEnd,
    eventEnd: Math.min(effectiveEnd, clipEnd),
  };
}

export function clampNumber(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), max);
}

/** Translates default joined object/audio titles while preserving custom metadata titles. */
export function formatDeskItemLabel(
  item: Pick<EventDeskItem, "label" | "objects" | "audio">,
  translateLabel: (label: string) => string,
): string {
  const parts = [...item.objects, ...item.audio];
  if (parts.length > 0 && item.label === parts.join(", ")) {
    return parts.map((part) => translateLabel(part)).join(", ");
  }
  return translateLabel(item.label);
}

export function formatTimelineStepLabel(
  step: TimelineEntry,
  t: TFunction<["fv/events", "fv/common"]>,
  translateLabel: (label: string) => string = (label) => label,
): string {
  const label = step.data?.label
    ? translateLabel(step.data.label)
    : step.class_type;
  switch (step.class_type) {
    case "visible":
      return t("fv/events:review.lifecycle.steps.visible", { label });
    case "entered_zone": {
      const zones = Array.isArray(step.data?.zones)
        ? step.data.zones.join(", ")
        : "";
      return t("fv/events:review.lifecycle.steps.entered_zone", {
        zones: zones || label,
      });
    }
    case "attribute": {
      const attr =
        step.data?.sub_label || step.data?.attribute || step.data?.label || "";
      return t("fv/events:review.lifecycle.steps.attribute", {
        attribute: attr,
      });
    }
    case "active":
      return t("fv/events:review.lifecycle.steps.active", { label });
    case "stationary":
      return t("fv/events:review.lifecycle.steps.stationary", { label });
    case "gone":
      return t("fv/events:review.lifecycle.steps.gone", { label });
    case "heard":
      return t("fv/events:review.lifecycle.steps.heard", { label });
    default:
      return t("fv/events:review.lifecycle.steps.external");
  }
}

export function shouldHandleSpaceShortcut(
  target: EventTarget | null,
  selectionMode: boolean,
): boolean {
  if (!(target instanceof HTMLElement)) return true;
  if (selectionMode) return false;
  if (
    target.dataset.deskStage === "true" ||
    target.dataset.deskRow === "true"
  ) {
    return true;
  }
  if (target.closest("button, a[href], [role='button'], [role='menuitem']")) {
    return false;
  }
  return true;
}
