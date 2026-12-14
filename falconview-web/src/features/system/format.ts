/**
 * Defensive formatting, ANSI stripping, storage-key matching, and health
 * evaluation helpers for F5a System Observability.
 */
import type { ShellConfig } from "@/auth/types";
import type { Telemetry } from "@/shell/adminData";
import type {
  FrigateStats,
  HealthItem,
  ParsedLogLine,
  RecordingsStorageEntry,
  RecordingsStorageMap,
} from "./types";

const MIB = 1024 * 1024;
// eslint-disable-next-line no-control-regex
const ANSI_ESCAPE_RE = /\u001b\[[0-9;?]*[ -/]*[@-~]/g;

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) {
    return "-";
  }
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (Math.abs(value) >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const decimals = unit === 0 ? 0 : value >= 100 ? 0 : value >= 10 ? 1 : 2;
  return `${value.toFixed(decimals)} ${units[unit]}`;
}

/** Formats upstream stats MiB counts into human-readable bytes. */
export function formatMiB(mib: number | null | undefined): string {
  if (mib === null || mib === undefined || !Number.isFinite(mib)) {
    return "-";
  }
  return formatBytes(mib * MIB);
}

export function formatUptime(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) {
    return "-";
  }
  const total = Math.max(0, Math.floor(seconds));
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const mins = Math.floor((total % 3600) / 60);
  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return `${hours}h ${mins}m`;
  return `${mins}m ${total % 60}s`;
}

export function formatPercent(
  value: string | number | null | undefined,
): string {
  if (value === null || value === undefined || value === "") return "-";
  const trimmed = String(value).trim();
  if (trimmed === "-" || trimmed === "-%" || /^n\/?a$/i.test(trimmed)) {
    return "-";
  }
  const num = typeof value === "number" ? value : parseFloat(trimmed);
  if (!Number.isFinite(num)) return trimmed;
  return `${num.toFixed(1)}%`;
}

export function parseNumericPercent(
  value: string | number | null | undefined,
): number | null {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  const parsed = parseFloat(String(value).replace("%", "").trim());
  return Number.isFinite(parsed) ? parsed : null;
}

/** Strips ANSI SGR sequences returned by Frigate container log readers. */
export function stripAnsi(line: string): string {
  return line.replace(ANSI_ESCAPE_RE, "");
}

/**
 * Parses one log line from frigate, go2rtc, or nginx into severity + message.
 * Strips ANSI escape sequences first so colors never leak as escape tokens.
 */
export function parseLogLine(rawLine: string, id: number): ParsedLogLine {
  const clean = redactStreamUrl(stripAnsi(rawLine).trimEnd());
  if (!clean) {
    return {
      id,
      timestamp: "",
      severity: "other",
      source: "",
      message: "",
      raw: clean,
    };
  }

  // Strip optional s6-log nanosecond prefix (e.g. "2026-12-14 15:42:34.354005361  ")
  let normalized = clean;
  let s6Timestamp = "";
  const s6PrefixMatch = normalized.match(
    /^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})(?:\.\d+)?\s+(.*)$/,
  );
  if (s6PrefixMatch) {
    s6Timestamp = s6PrefixMatch[1];
    normalized = s6PrefixMatch[2];
  }

  // Matches fnOS/docker Frigate format:
  // "[2026-12-14 15:42:34] frigate.record.maintainer      WARNING : message"
  const bracketedFrigateMatch = normalized.match(
    /^\[(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}(?:\.\d+)?)\]\s+([^\s:]+)\s+(ERROR|CRITICAL|FATAL|WARNING|WARN|INFO|DEBUG)\s*:\s*(.*)$/i,
  );
  if (bracketedFrigateMatch) {
    const [, timestamp, source, rawLevel, message] = bracketedFrigateMatch;
    return {
      id,
      timestamp,
      severity: normalizeSeverity(rawLevel),
      source,
      message: message.trim(),
      raw: clean,
    };
  }

  // Matches older Frigate format: "2026-12-13 10:12:03.123  [INFO] ... module : msg"
  // and go2rtc/standard formats: "10:12:03.123 INF ... msg"
  const frigateMatch = clean.match(
    /^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}(?:\.\d+)?)\s+\[?(ERROR|CRITICAL|FATAL|WARNING|WARN|INFO|DEBUG)\]?\s*(.*)$/i,
  );
  if (frigateMatch) {
    const [, timestamp, rawLevel, rest] = frigateMatch;
    const severity = normalizeSeverity(rawLevel);
    const colonIdx = rest.indexOf(" : ");
    const source = colonIdx > 0 ? rest.slice(0, colonIdx).trim() : "";
    const message =
      colonIdx > 0 ? rest.slice(colonIdx + 3).trim() : rest.trim();
    return { id, timestamp, severity, source, message, raw: clean };
  }

  const go2rtcMatch = normalized.match(
    /^(\d{2}:\d{2}:\d{2}(?:\.\d+)?)\s+(ERR|WRN|INF|DBG|FTL)\s+(.*)$/i,
  );
  if (go2rtcMatch) {
    const [, timestamp, rawLevel, rest] = go2rtcMatch;
    return {
      id,
      timestamp,
      severity: normalizeSeverity(rawLevel),
      source: "go2rtc",
      message: rest.trim(),
      raw: clean,
    };
  }

  const openCvWarn = /^\[\s*WARN\b/i.test(normalized);
  const lower = normalized.toLowerCase();
  let severity: ParsedLogLine["severity"] = "other";
  if (openCvWarn || /\bwarn(?:ing)?\b/.test(lower)) severity = "warning";
  else if (/\b(?:error|critical|fatal)\b/.test(lower)) severity = "error";
  else if (/\binfo\b/.test(lower)) severity = "info";
  else if (/\bdebug\b/.test(lower)) severity = "debug";

  return {
    id,
    timestamp: s6Timestamp,
    severity,
    source: "",
    message: normalized,
    raw: clean,
  };
}

function normalizeSeverity(level: string): ParsedLogLine["severity"] {
  const upper = level.toUpperCase();
  if (
    upper === "ERROR" ||
    upper === "ERR" ||
    upper === "CRITICAL" ||
    upper === "FATAL" ||
    upper === "FTL"
  ) {
    return "error";
  }
  if (upper === "WARNING" || upper === "WARN" || upper === "WRN") {
    return "warning";
  }
  if (upper === "INFO" || upper === "INF") {
    return "info";
  }
  if (upper === "DEBUG" || upper === "DBG") {
    return "debug";
  }
  return "other";
}

/**
 * Matches /api/recordings/storage entries carefully: fnOS and upstream setups
 * may key that map by `friendly_name` when set, or by canonical camera slug.
 */
export function resolveCameraStorage(
  storageMap: RecordingsStorageMap | undefined,
  cameraSlug: string,
  friendlyName?: string | null,
): RecordingsStorageEntry | null {
  if (!storageMap) return null;
  if (Object.prototype.hasOwnProperty.call(storageMap, cameraSlug)) {
    return storageMap[cameraSlug] ?? null;
  }
  if (
    friendlyName &&
    Object.prototype.hasOwnProperty.call(storageMap, friendlyName)
  ) {
    return storageMap[friendlyName] ?? null;
  }
  return null;
}

/**
 * Reads GPU/system temperature cleanly: prefers service.temperatures when
 * populated, falling back to gpu_usages[vendor].temp (Rockchip hosts put GPU
 * thermal readings under gpu_usages.rockchip.temp with service.temperatures null).
 */
export function extractPrimaryTemperature(
  stats: FrigateStats | undefined,
): number | null {
  if (!stats) return null;
  const temps = stats.service?.temperatures;
  if (temps) {
    for (const value of Object.values(temps)) {
      if (typeof value === "number" && Number.isFinite(value)) return value;
    }
  }
  if (stats.gpu_usages) {
    for (const gpu of Object.values(stats.gpu_usages)) {
      if (typeof gpu?.temp === "number" && Number.isFinite(gpu.temp)) {
        return gpu.temp;
      }
    }
  }
  if (stats.npu_usages) {
    for (const npu of Object.values(stats.npu_usages)) {
      if (typeof npu?.temp === "number" && Number.isFinite(npu.temp)) {
        return npu.temp;
      }
    }
  }
  return null;
}

export function extractPrimaryGpuNpuLoad(stats: FrigateStats | undefined): {
  label: string;
  percent: number;
  temp: number | null;
} | null {
  if (!stats) return null;
  if (stats.gpu_usages) {
    for (const [key, gpu] of Object.entries(stats.gpu_usages)) {
      const pct = parseNumericPercent(gpu?.gpu);
      if (pct !== null) {
        return {
          label: gpu?.vendor || key,
          percent: pct,
          temp:
            typeof gpu?.temp === "number" && Number.isFinite(gpu.temp)
              ? gpu.temp
              : null,
        };
      }
    }
  }
  if (stats.npu_usages) {
    for (const [key, npu] of Object.entries(stats.npu_usages)) {
      const pct = parseNumericPercent(npu?.npu);
      if (pct !== null) {
        return {
          label: key,
          percent: pct,
          temp:
            typeof npu?.temp === "number" && Number.isFinite(npu.temp)
              ? npu.temp
              : null,
        };
      }
    }
  }
  return null;
}

const STREAM_USERINFO_SCHEMES =
  /^(?:rtsp|rtsps|rtmp|rtmps|rtspu|ffmpeg|mqtt|mqtts|postgres|postgresql|smtp|smtps):\/\/$/i;
const HOST_AFTER_AT_RE =
  /^(?:\[[0-9a-fA-F:]+\]|[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*)(?::\d+)?(?:[/?#'"]|$)/;
const HOST_PORT_SLASH_RE =
  /^(?:\[[^\]]+\]|(?:\d{1,3}\.){3}\d{1,3}|[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)+):\d+\//;

/** Masks user:pass credentials inside stream URLs and query strings before rendering or downloading. */
export function redactStreamUrl(line: string): string {
  const maskedUrls = line.replace(
    /([a-zA-Z][a-zA-Z0-9+.-]{0,15}:\/\/)([^\s"<>]+)/g,
    (full, scheme: string, rest: string) => {
      if (STREAM_USERINFO_SCHEMES.test(scheme)) {
        for (
          let pos = rest.indexOf("@");
          pos !== -1;
          pos = rest.indexOf("@", pos + 1)
        ) {
          if (pos === 0) continue;
          const userInfo = rest.slice(0, pos);
          const hostCandidate = rest.slice(pos + 1);
          const hasQueryOrSlash = /[/?#]/.test(userInfo);
          const looksLikeCreds =
            !hasQueryOrSlash ||
            (!HOST_PORT_SLASH_RE.test(userInfo) &&
              /^[a-zA-Z0-9_.-]+:/.test(userInfo));
          if (looksLikeCreds && HOST_AFTER_AT_RE.test(hostCandidate)) {
            return `${scheme}***:***@${hostCandidate}`;
          }
        }
        return full;
      }

      const qIdx = rest.search(/[?#]/);
      const beforeQuery = qIdx === -1 ? rest : rest.slice(0, qIdx);
      const afterQuery = qIdx === -1 ? "" : rest.slice(qIdx);
      const lastAt = beforeQuery.lastIndexOf("@");
      if (lastAt <= 0) return full;

      const userInfo = beforeQuery.slice(0, lastAt);
      const hostAndPath = beforeQuery.slice(lastAt + 1);
      if (
        !userInfo.includes("/") ||
        (!HOST_PORT_SLASH_RE.test(userInfo) &&
          /^[a-zA-Z0-9_.-]+:/.test(userInfo) &&
          HOST_AFTER_AT_RE.test(hostAndPath))
      ) {
        return `${scheme}***:***@${hostAndPath}${afterQuery}`;
      }
      return full;
    },
  );
  return maskedUrls.replace(/\?[^\s"'<>#]+/g, (query) => {
    if (!/[?&](?:password|pwd)=/i.test(query)) {
      return query;
    }
    return query
      .replace(/([?&](?:password|pwd)=)[^&]+/gi, "$1*")
      .replace(/([?&](?:user|username)=)[^&]+/gi, "$1*");
  });
}

/** Derives prioritized system health items without fabricating missing data. */
export function buildHealthRows(
  stats: FrigateStats | undefined,
  telemetry: Telemetry | undefined,
  telemetryUnavailable: boolean,
  config: ShellConfig | undefined,
): HealthItem[] {
  const items: HealthItem[] = [];

  // 1. Cameras health
  const camConfigs = config?.cameras ?? {};
  const enabledSlugs = Object.keys(camConfigs).filter(
    (name) =>
      !name.startsWith("_replay_") &&
      camConfigs[name]?.enabled !== false &&
      camConfigs[name]?.enabled_in_config !== false,
  );
  if (enabledSlugs.length === 0) {
    items.push({
      id: "cameras",
      severity: "ok",
      summaryKey: "health.items.cameras.none",
      section: "cameras",
    });
  } else if (stats?.cameras) {
    const offline = enabledSlugs.filter(
      (slug) => (stats.cameras?.[slug]?.camera_fps ?? 0) <= 0,
    ).length;
    items.push({
      id: "cameras",
      severity: offline > 0 ? "attention" : "ok",
      summaryKey:
        offline > 0
          ? "health.items.cameras.offline"
          : "health.items.cameras.ok",
      summaryParams: { offline, total: enabledSlugs.length },
      section: "cameras",
    });
  }

  // 2. Detectors health
  const detectorEntries = Object.values(stats?.detectors ?? {});
  const speeds = detectorEntries
    .map((d) => d.inference_speed)
    .filter((v): v is number => typeof v === "number" && Number.isFinite(v));
  if (detectorEntries.length > 0 && speeds.length > 0) {
    const avgMs = speeds.reduce((sum, v) => sum + v, 0) / speeds.length;
    const isSlow = avgMs > 120;
    items.push({
      id: "detectors",
      severity: isSlow ? "attention" : "ok",
      summaryKey: isSlow
        ? "health.items.detectors.slow"
        : "health.items.detectors.ok",
      summaryParams: { count: detectorEntries.length, ms: avgMs.toFixed(1) },
      section: "detectors",
    });
  } else {
    items.push({
      id: "detectors",
      severity: "unavailable",
      summaryKey: "health.items.detectors.none",
      section: "detectors",
    });
  }

  // 3. Storage health (combines upstream stats disk usage + telemetry days left)
  const recordMount =
    stats?.service?.storage?.["/media/frigate/recordings"] ??
    Object.values(stats?.service?.storage ?? {})[0];
  const hasFreeBytes =
    typeof telemetry?.storage?.free_bytes === "number" ||
    typeof recordMount?.free === "number";
  const freeText =
    telemetry?.storage?.free_bytes != null
      ? formatBytes(telemetry.storage.free_bytes)
      : formatMiB(recordMount?.free);
  const daysLeft = telemetry?.storage?.estimated_days_remaining ?? null;
  const freeRatio =
    recordMount?.total && recordMount.free != null
      ? recordMount.free / recordMount.total
      : telemetry?.storage?.total_bytes &&
          telemetry?.storage?.free_bytes != null
        ? telemetry.storage.free_bytes / telemetry.storage.total_bytes
        : null;

  if (!hasFreeBytes && daysLeft === null) {
    items.push({
      id: "storage",
      severity: "unavailable",
      summaryKey: "health.items.storage.unavailable",
      section: "storage",
    });
  } else if (daysLeft !== null && daysLeft < 2) {
    items.push({
      id: "storage",
      severity: "danger",
      summaryKey: "health.items.storage.critical",
      summaryParams: { days: daysLeft.toFixed(1), free: freeText },
      section: "storage",
    });
  } else if (freeRatio !== null && freeRatio < 0.08) {
    items.push({
      id: "storage",
      severity: "attention",
      summaryKey: "health.items.storage.low",
      summaryParams: { free: freeText },
      section: "storage",
    });
  } else {
    items.push({
      id: "storage",
      severity: "ok",
      summaryKey:
        daysLeft !== null
          ? "health.items.storage.ok"
          : "health.items.storage.okNoDays",
      summaryParams: {
        free: freeText,
        days: daysLeft !== null ? daysLeft.toFixed(1) : "-",
      },
      section: "storage",
    });
  }

  // 4. Database telemetry
  if (telemetryUnavailable || !telemetry?.database?.engine) {
    items.push({
      id: "database",
      severity: "unavailable",
      summaryKey: "health.items.database.unavailable",
      section: "database",
    });
  } else if (telemetry.database.engine === "postgresql") {
    const used = telemetry.database.postgresql?.in_use_connections;
    const max = telemetry.database.postgresql?.max_connections;
    if (
      typeof used !== "number" ||
      !Number.isFinite(used) ||
      typeof max !== "number" ||
      !Number.isFinite(max)
    ) {
      items.push({
        id: "database",
        severity: "unavailable",
        summaryKey: "health.items.database.unavailable",
        section: "database",
      });
    } else {
      const busy = max > 0 && used / max >= 0.85;
      items.push({
        id: "database",
        severity: busy ? "attention" : "ok",
        summaryKey: busy
          ? "health.items.database.pgBusy"
          : "health.items.database.pgOk",
        summaryParams: { used, max },
        section: "database",
      });
    }
  } else {
    const ratio = telemetry.database.sqlite?.freelist_ratio;
    if (typeof ratio !== "number" || !Number.isFinite(ratio)) {
      items.push({
        id: "database",
        severity: "unavailable",
        summaryKey: "health.items.database.unavailable",
        section: "database",
      });
    } else {
      const frag = ratio >= 0.15;
      items.push({
        id: "database",
        severity: frag ? "attention" : "ok",
        summaryKey: frag
          ? "health.items.database.sqliteFrag"
          : "health.items.database.sqliteOk",
        summaryParams: { pct: (ratio * 100).toFixed(1) },
        section: "database",
      });
    }
  }

  // 5. Semantic text encoder memory lifecycle
  const textModel = telemetry?.memory?.semantic_text_model;
  if (telemetryUnavailable || !textModel) {
    items.push({
      id: "memory",
      severity: "unavailable",
      summaryKey: "health.items.memory.unavailable",
      section: "memory",
    });
  } else if (textModel.enabled === false) {
    items.push({
      id: "memory",
      severity: "ok",
      summaryKey: "health.items.memory.disabled",
      section: "memory",
    });
  } else if (textModel.loaded === true) {
    const idleSeconds = textModel.idle_seconds;
    if (idleSeconds != null && Number.isFinite(idleSeconds)) {
      items.push({
        id: "memory",
        severity: "ok",
        summaryKey: "health.items.memory.loaded",
        summaryParams: { idle: Math.round(idleSeconds) },
        section: "memory",
      });
    } else {
      items.push({
        id: "memory",
        severity: "ok",
        summaryKey: "health.items.memory.loadedNoIdle",
        section: "memory",
      });
    }
  } else {
    items.push({
      id: "memory",
      severity: "ok",
      summaryKey: "health.items.memory.unloaded",
      section: "memory",
    });
  }

  const rank: Record<HealthItem["severity"], number> = {
    danger: 0,
    attention: 1,
    unavailable: 2,
    ok: 3,
  };
  return items.sort((a, b) => rank[a.severity] - rank[b.severity]);
}
