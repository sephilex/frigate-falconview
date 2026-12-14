/** Timezone and 12h/24h formatting helpers matching ui.timezone and ui.time_format. */

export type TimeFormatSetting = "browser" | "12hour" | "24hour" | undefined;

/** Resolves the configured IANA timezone, defaulting to browser local time when unset. */
export function resolveUiTimeZone(timeZone?: string | null): string {
  const trimmed = timeZone?.trim();
  if (trimmed) return trimmed;
  try {
    const resolved = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (resolved) return resolved;
  } catch {
    // Ignore Intl errors in restricted environments.
  }
  return "UTC";
}

export function formatTimeHms(
  epochSeconds: number,
  options: { timeZone?: string; timeFormat?: TimeFormatSetting } = {},
): string {
  const date = new Date(epochSeconds * 1000);
  const hour12 =
    options.timeFormat === "12hour"
      ? true
      : options.timeFormat === "24hour"
        ? false
        : undefined;

  try {
    return new Intl.DateTimeFormat(hour12 === false ? "en-GB" : undefined, {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      ...(hour12 !== undefined ? { hour12 } : {}),
      ...(options.timeZone ? { timeZone: options.timeZone } : {}),
    }).format(date);
  } catch {
    const pad = (n: number) => String(n).padStart(2, "0");
    return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
  }
}

/**
 * Returns the Unix epoch seconds for the start (00:00:00) of the day containing
 * `epochSeconds` in `timeZone` (defaulting to browser local time when unset/invalid).
 */
export function dayStartInTimeZone(
  epochSeconds: number,
  timeZone?: string,
): number {
  const date = new Date(epochSeconds * 1000);
  if (!timeZone) {
    return (
      new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime() /
      1000
    );
  }
  try {
    const parts = new Intl.DateTimeFormat("en-US", {
      timeZone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    }).formatToParts(date);

    const get = (type: string) =>
      Number(parts.find((p) => p.type === type)?.value ?? 0);
    const hour = get("hour") === 24 ? 0 : get("hour");
    const minute = get("minute");
    const second = get("second");
    // Step back from the instant by elapsed local-tz clock seconds within the day
    return Math.floor(epochSeconds) - (hour * 3600 + minute * 60 + second);
  } catch {
    return (
      new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime() /
      1000
    );
  }
}
