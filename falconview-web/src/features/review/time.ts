/** Time, date, and duration formatting helpers respecting ui.timezone and ui.time_format. */
import type { TFunction } from "i18next";
import {
  dayStartInTimeZone,
  formatTimeHms,
  resolveUiTimeZone,
  type TimeFormatSetting,
} from "@/features/playback/timeFormat";

export { dayStartInTimeZone, formatTimeHms, resolveUiTimeZone };

export function formatShortDate(
  epochSeconds: number,
  timeZone?: string,
  locale?: string,
): string {
  const date = new Date(epochSeconds * 1000);
  try {
    return new Intl.DateTimeFormat(locale || undefined, {
      month: "short",
      day: "numeric",
      ...(timeZone ? { timeZone } : {}),
    }).format(date);
  } catch {
    return `${date.getMonth() + 1}/${date.getDate()}`;
  }
}

export function formatTimestamp(
  epochSeconds: number,
  options: {
    timeZone?: string;
    timeFormat?: TimeFormatSetting;
    locale?: string;
    includeDate?: boolean;
  } = {},
): string {
  const hms = formatTimeHms(epochSeconds, {
    timeZone: options.timeZone,
    timeFormat: options.timeFormat,
  });
  if (!options.includeDate) return hms;
  const datePart = formatShortDate(
    epochSeconds,
    options.timeZone,
    options.locale,
  );
  return `${datePart} ${hms}`;
}

export function isSameDayInTimeZone(
  aSeconds: number,
  bSeconds: number,
  timeZone?: string,
): boolean {
  return (
    dayStartInTimeZone(aSeconds, timeZone) ===
    dayStartInTimeZone(bSeconds, timeZone)
  );
}

export function formatDayHeading(
  epochSeconds: number,
  nowSeconds: number,
  t: TFunction<["fv/events", "fv/common"]>,
  timeZone?: string,
  locale?: string,
): string {
  const targetDay = dayStartInTimeZone(epochSeconds, timeZone);
  const todayStart = dayStartInTimeZone(nowSeconds, timeZone);
  if (targetDay === todayStart) return t("fv/events:common.today");
  if (targetDay === todayStart - 86400) return t("fv/events:common.yesterday");
  return formatShortDate(epochSeconds, timeZone, locale);
}

export function formatDurationCompact(
  seconds: number,
  t: TFunction<["fv/events", "fv/common"]>,
): string {
  const safe = Math.max(0, Math.round(seconds));
  if (safe < 60) {
    return t("fv/events:common.durationSec", { sec: safe });
  }
  const hours = Math.floor(safe / 3600);
  const mins = Math.floor((safe % 3600) / 60);
  const secs = safe % 60;
  if (hours > 0) {
    return t("fv/events:common.durationHours", { hours, minutes: mins });
  }
  return t("fv/events:common.durationMinSec", { min: mins, sec: secs });
}

export function formatStopwatch(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}
