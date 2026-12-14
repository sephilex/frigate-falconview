/** API hooks, mutation helpers, error parsers, and timestamp formatting for Alerts. */
import { isAxiosError } from "axios";
import useSWR from "swr";
import { apiClient } from "@/api/client";
import { httpStatus } from "@/api/errors";
import {
  dayStartInTimeZone,
  formatTimeHms,
  type TimeFormatSetting,
} from "@/features/playback/timeFormat";
import { HISTORY_PAGE_SIZE } from "./constants";
import type {
  ChannelActionResult,
  ChannelCreatePayload,
  ChannelDeleteResponse,
  ChannelUpdatePayload,
  DeliveryHistoryResponse,
  HistoryQueryParams,
  MuteMutationResponse,
  MuteSnapshot,
  NotifyChannel,
  NotifyRule,
  ParsedValidationErrors,
  RulePayload,
  RuleUpdatePayload,
  ValidationDetailItem,
} from "./types";

export const CHANNELS_KEY = "falconview/notifications/channels";
export const RULES_KEY = "falconview/notifications/rules";
export const HISTORY_KEY = "falconview/notifications/history";
export const MUTE_KEY = "falconview/notifications/mute";
export const LABELS_KEY = "labels";

export function useChannels() {
  return useSWR<NotifyChannel[]>(CHANNELS_KEY, { revalidateOnFocus: false });
}

export function useRules() {
  return useSWR<NotifyRule[]>(RULES_KEY, { revalidateOnFocus: false });
}

export function useMuteState() {
  return useSWR<MuteSnapshot>(MUTE_KEY, { revalidateOnFocus: true });
}

export function useLabels() {
  return useSWR<string[]>(LABELS_KEY, { revalidateOnFocus: false });
}

export function historySwrKey(params: HistoryQueryParams) {
  const query: Record<string, unknown> = {
    limit: params.limit ?? HISTORY_PAGE_SIZE,
    offset: params.offset ?? 0,
  };
  if (params.channel_id) query.channel_id = params.channel_id;
  if (params.rule_id) query.rule_id = params.rule_id;
  if (params.status) query.status = params.status;
  return [HISTORY_KEY, query] as const;
}

export function isHistoryCacheKey(key: unknown): boolean {
  return (
    key === HISTORY_KEY ||
    (Array.isArray(key) && key.length > 0 && key[0] === HISTORY_KEY)
  );
}

export function useDeliveryHistory(params: HistoryQueryParams) {
  return useSWR<DeliveryHistoryResponse>(historySwrKey(params), {
    revalidateOnFocus: false,
  });
}

export async function createChannel(
  payload: ChannelCreatePayload,
): Promise<NotifyChannel> {
  const response = await apiClient.post<NotifyChannel>(CHANNELS_KEY, payload);
  return response.data;
}

export async function updateChannel(
  id: string,
  payload: ChannelUpdatePayload,
): Promise<NotifyChannel> {
  const response = await apiClient.put<NotifyChannel>(
    `${CHANNELS_KEY}/${encodeURIComponent(id)}`,
    payload,
  );
  return response.data;
}

export async function deleteChannel(
  id: string,
): Promise<ChannelDeleteResponse> {
  const response = await apiClient.delete<ChannelDeleteResponse>(
    `${CHANNELS_KEY}/${encodeURIComponent(id)}`,
  );
  return response.data;
}

export async function testChannel(id: string): Promise<ChannelActionResult> {
  const response = await apiClient.post<ChannelActionResult>(
    `${CHANNELS_KEY}/${encodeURIComponent(id)}/test`,
  );
  return response.data;
}

export async function createRule(payload: RulePayload): Promise<NotifyRule> {
  const response = await apiClient.post<NotifyRule>(RULES_KEY, payload);
  return response.data;
}

export async function updateRule(
  id: string,
  payload: RuleUpdatePayload,
): Promise<NotifyRule> {
  const response = await apiClient.put<NotifyRule>(
    `${RULES_KEY}/${encodeURIComponent(id)}`,
    payload,
  );
  return response.data;
}

export async function deleteRule(
  id: string,
): Promise<{ success: boolean; id: string }> {
  const response = await apiClient.delete<{ success: boolean; id: string }>(
    `${RULES_KEY}/${encodeURIComponent(id)}`,
  );
  return response.data;
}

export async function retryDelivery(id: string): Promise<ChannelActionResult> {
  const response = await apiClient.post<ChannelActionResult>(
    `${HISTORY_KEY}/${encodeURIComponent(id)}/retry`,
  );
  return response.data;
}

export async function createMute(payload: {
  camera?: string | null;
  duration_minutes: number;
}): Promise<MuteMutationResponse> {
  const body =
    payload.camera && payload.camera.trim()
      ? {
          camera: payload.camera.trim(),
          duration_minutes: payload.duration_minutes,
        }
      : { duration_minutes: payload.duration_minutes };
  const response = await apiClient.post<MuteMutationResponse>(MUTE_KEY, body);
  return response.data;
}

export async function clearMute(
  camera?: string,
): Promise<MuteMutationResponse> {
  const response = await apiClient.delete<MuteMutationResponse>(MUTE_KEY, {
    params: camera ? { camera } : undefined,
  });
  return response.data;
}

export function isConflictError(error: unknown): boolean {
  return httpStatus(error) === 409;
}

type ErrorBody = {
  message?: unknown;
  detail?: unknown;
};

/** Extracts a user-displayable message from axios errors without leaking sensitive details. */
export function extractApiErrorMessage(error: unknown, fallback = ""): string {
  if (!isAxiosError(error)) {
    return error instanceof Error && error.message ? error.message : fallback;
  }
  const data = error.response?.data as ErrorBody | undefined;
  if (data && typeof data.message === "string" && data.message.trim()) {
    return data.message;
  }
  if (data && Array.isArray(data.detail) && data.detail.length > 0) {
    const first = data.detail[0] as ValidationDetailItem | undefined;
    if (first && typeof first.msg === "string" && first.msg.trim()) {
      return first.msg;
    }
  }
  if (error.message) return error.message;
  return fallback;
}

/**
 * Maps FastAPI / Pydantic 422 `detail[].loc` entries onto field names.
 * Supports both channel paths (`["body", "config", "<field>", ...]`) and rule
 * paths (`["body", "<field>", ...]`).
 */
export function parseValidationDetail(
  error: unknown,
  options: { stripConfigPrefix?: boolean } = {},
): ParsedValidationErrors {
  const fieldErrors: Record<string, string> = {};
  let formError: string | null = null;

  if (!isAxiosError(error)) {
    return {
      fieldErrors,
      formError: error instanceof Error && error.message ? error.message : null,
    };
  }

  const data = error.response?.data as ErrorBody | undefined;
  if (!data) {
    return { fieldErrors, formError: error.message || null };
  }

  if (typeof data.message === "string" && data.message.trim()) {
    formError = data.message;
  }

  if (!Array.isArray(data.detail)) {
    return { fieldErrors, formError };
  }

  for (const raw of data.detail) {
    const item = raw as ValidationDetailItem;
    const msg = typeof item.msg === "string" ? item.msg : "";
    if (!msg) continue;

    const loc = Array.isArray(item.loc) ? item.loc : [];
    const parts = loc[0] === "body" ? loc.slice(1) : [...loc];
    const cleanParts =
      options.stripConfigPrefix && parts[0] === "config"
        ? parts.slice(1)
        : parts;
    const fieldName = typeof cleanParts[0] === "string" ? cleanParts[0] : null;

    if (fieldName) {
      if (!fieldErrors[fieldName]) {
        fieldErrors[fieldName] = msg;
      }
    } else if (!formError) {
      formError = msg;
    }
  }

  return { fieldErrors, formError };
}

/** Reads camera zone names from GET /api/config without assuming shell types carry zones. */
export function extractCameraZones(
  configCameras: Record<string, unknown> | undefined,
  selectedCameras: readonly string[],
  fallbackCameras: readonly string[],
): string[] {
  if (!configCameras) return [];
  const targets =
    selectedCameras.length > 0 ? selectedCameras : fallbackCameras;
  const zones = new Set<string>();
  for (const cam of targets) {
    const entry = configCameras[cam] as { zones?: unknown } | undefined;
    const rawZones = entry?.zones;
    if (rawZones && typeof rawZones === "object" && !Array.isArray(rawZones)) {
      for (const zoneName of Object.keys(rawZones as Record<string, unknown>)) {
        if (zoneName) zones.add(zoneName);
      }
    }
  }
  return Array.from(zones).sort((a, b) => a.localeCompare(b));
}

function formatDateShort(epochSeconds: number, timeZone?: string): string {
  const date = new Date(epochSeconds * 1000);
  try {
    return new Intl.DateTimeFormat(undefined, {
      month: "short",
      day: "numeric",
      ...(timeZone ? { timeZone } : {}),
    }).format(date);
  } catch {
    return `${date.getMonth() + 1}/${date.getDate()}`;
  }
}

/**
 * Formats an end-of-mute timestamp using ui.timezone and ui.time_format.
 * Includes the date when the mute crosses a calendar day boundary (DESIGN.md 3).
 */
export function formatMuteUntil(
  epochSeconds: number,
  options: {
    timeZone?: string;
    timeFormat?: TimeFormatSetting;
    nowSeconds?: number;
  } = {},
): string {
  const timeStr = formatTimeHms(epochSeconds, {
    timeZone: options.timeZone,
    timeFormat: options.timeFormat,
  });
  const nowSec = options.nowSeconds ?? Date.now() / 1000;
  const targetDay = dayStartInTimeZone(epochSeconds, options.timeZone);
  const currentDay = dayStartInTimeZone(nowSec, options.timeZone);
  if (Math.abs(targetDay - currentDay) >= 3600) {
    return `${formatDateShort(epochSeconds, options.timeZone)} ${timeStr}`;
  }
  return timeStr;
}

/** Formats a delivery timestamp with date and HH:MM:SS in ui.timezone/ui.time_format. */
export function formatDeliveryTimestamp(
  epochSeconds: number,
  options: { timeZone?: string; timeFormat?: TimeFormatSetting } = {},
): string {
  const datePart = formatDateShort(epochSeconds, options.timeZone);
  const timePart = formatTimeHms(epochSeconds, {
    timeZone: options.timeZone,
    timeFormat: options.timeFormat,
  });
  return `${datePart} ${timePart}`;
}
