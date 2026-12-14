/**
 * API functions, mappers, localStorage recent searches, and FileReader helper
 * for Search and Cross-Camera Trajectory.
 */
import { apiClient } from "@/api/client";
import {
  eventClipUrl,
  eventSnapshotUrl,
  eventThumbnailUrl,
  parseTimestamp,
  resolveMediaOrApiUrl,
} from "@/features/review/api";
import type { EventDeskItem } from "@/features/review/types";
import type {
  BackendEventRecord,
  TrajectoryItem,
  TrajectoryRequest,
  TrajectoryResponse,
} from "./types";

export const RECENT_SEARCHES_STORAGE_KEY = "fv-search-recent";
const MAX_RECENT_SEARCHES = 8;
export const SEARCH_RESULT_LIMIT = 500;

export function readRecentSearches(storage: Storage | null): string[] {
  try {
    const raw = storage?.getItem(RECENT_SEARCHES_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(
      (item): item is string =>
        typeof item === "string" && item.trim().length > 0,
    );
  } catch {
    return [];
  }
}

export function pushRecentSearch(
  storage: Storage | null,
  query: string,
): string[] {
  const cleaned = query.trim();
  if (!cleaned) return readRecentSearches(storage);
  const next = [
    cleaned,
    ...readRecentSearches(storage).filter((q) => q !== cleaned),
  ].slice(0, MAX_RECENT_SEARCHES);
  try {
    storage?.setItem(RECENT_SEARCHES_STORAGE_KEY, JSON.stringify(next));
  } catch {
    // ignore storage failures
  }
  return next;
}

export function clearRecentSearches(storage: Storage | null): void {
  try {
    storage?.removeItem(RECENT_SEARCHES_STORAGE_KEY);
  } catch {
    // ignore storage failures
  }
}

export function readImageAsBase64(
  file: File,
): Promise<{ base64: string; previewUrl: string }> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = typeof reader.result === "string" ? reader.result : "";
      const commaIdx = result.indexOf(",");
      const base64 = commaIdx >= 0 ? result.slice(commaIdx + 1) : result;
      if (!base64) {
        reject(new Error("Empty image data"));
        return;
      }
      const previewUrl =
        typeof URL.createObjectURL === "function"
          ? URL.createObjectURL(file)
          : result;
      resolve({ base64, previewUrl });
    };
    reader.onerror = () => reject(reader.error ?? new Error("Read failed"));
    reader.readAsDataURL(file);
  });
}

export type DistanceScoreMode = "zscore" | "cosine";

export function distanceToSimilarity(
  distance: unknown,
  mode: DistanceScoreMode = "cosine",
): number | null {
  if (typeof distance !== "number" || !Number.isFinite(distance)) return null;
  if (mode === "zscore") {
    return Math.max(0, Math.min(1, 1 / (1 + Math.exp(distance))));
  }
  if (distance <= 1) return Math.max(0, Math.min(1, 1 - distance));
  return Math.max(0, Math.min(1, 1 / (1 + distance)));
}

export function normalizeEngineBadge(
  engine: string | undefined | null,
): string {
  const lower = (engine ?? "").toLowerCase();
  if (lower.includes("pg") || lower.includes("postgre")) return "PG16";
  if (lower.includes("sqlite")) return "SQLite";
  return engine || "SQLite";
}

export function backendEventToDeskItem(
  ev: BackendEventRecord,
  options?: { distanceMode?: DistanceScoreMode },
): EventDeskItem {
  const startTime = parseTimestamp(ev.start_time);
  const endTime = ev.end_time != null ? parseTimestamp(ev.end_time) : null;
  const zones = Array.isArray(ev.zones) ? ev.zones : [];
  const score = ev.top_score ?? ev.data?.top_score ?? ev.data?.score ?? null;
  const similarity = distanceToSimilarity(
    ev.search_distance,
    options?.distanceMode ?? "cosine",
  );

  return {
    id: ev.id,
    kind: "event",
    camera: ev.camera,
    startTime,
    endTime,
    severity: "detection",
    label: ev.label,
    subLabel: ev.sub_label ?? null,
    zones,
    objects: [ev.label],
    audio: [],
    thumbUrl: eventThumbnailUrl(ev.id),
    previewUrl: eventClipUrl(ev.id, 3),
    clipUrl: eventClipUrl(ev.id, 3),
    snapshotUrl: eventSnapshotUrl(ev.id),
    hasClip: Boolean(ev.has_clip),
    description: ev.data?.description ?? null,
    topScore: typeof score === "number" ? score : null,
    plate: ev.data?.recognized_license_plate ?? null,
    similarity,
    eventIds: [ev.id],
    primaryEventId: ev.id,
  };
}

export function trajectoryItemToDeskItem(item: TrajectoryItem): EventDeskItem {
  const startTime = parseTimestamp(item.start_time);
  const endTime = item.end_time != null ? parseTimestamp(item.end_time) : null;
  const thumbUrl = item.thumbnail_path
    ? resolveMediaOrApiUrl(item.thumbnail_path)
    : eventThumbnailUrl(item.id);

  return {
    id: item.id,
    kind: "event",
    camera: item.camera,
    startTime,
    endTime,
    severity: "detection",
    label: item.label,
    subLabel: item.sub_label ?? null,
    zones: Array.isArray(item.zones) ? item.zones : [],
    objects: [item.label],
    audio: [],
    thumbUrl,
    previewUrl: eventClipUrl(item.id, 3),
    clipUrl: eventClipUrl(item.id, 3),
    snapshotUrl: eventSnapshotUrl(item.id),
    hasClip: Boolean(item.has_clip),
    description: item.description ?? null,
    topScore: item.top_score ?? null,
    plate: item.recognized_license_plate ?? null,
    similarity: item.similarity ?? null,
    isSeed: Boolean(item.is_seed),
    gapSeconds: item.gap_seconds ?? null,
    cameraChanged: Boolean(item.camera_changed),
    eventIds: [item.id],
    primaryEventId: item.id,
  };
}

export async function fetchEventsExplore(
  limit = 12,
): Promise<BackendEventRecord[]> {
  const res = await apiClient.get<BackendEventRecord[]>("events/explore", {
    params: { limit },
  });
  return Array.isArray(res.data) ? res.data : [];
}

export async function fetchEventById(
  eventId: string,
): Promise<BackendEventRecord> {
  const res = await apiClient.get<BackendEventRecord>(
    `events/${encodeURIComponent(eventId)}`,
  );
  return res.data;
}

export async function fetchEventsBrowse(params: {
  cameras?: string;
  labels?: string;
  subLabels?: string;
  plate?: string;
  after?: number;
  before?: number;
  limit?: number;
  sort?: string;
}): Promise<BackendEventRecord[]> {
  const query: Record<string, string | number> = {
    cameras: params.cameras || "all",
    labels: params.labels || "all",
    sub_labels: params.subLabels || "all",
    recognized_license_plate: params.plate || "all",
    limit: params.limit ?? SEARCH_RESULT_LIMIT,
    sort: params.sort ?? "date_desc",
    include_thumbnails: 0,
  };
  if (params.after !== undefined) query.after = Math.floor(params.after);
  if (params.before !== undefined) query.before = Math.ceil(params.before);

  const res = await apiClient.get<BackendEventRecord[]>("events", {
    params: query,
  });
  return Array.isArray(res.data) ? res.data : [];
}

export async function fetchEventsSemantic(params: {
  query?: string;
  eventId?: string;
  searchType: "thumbnail,description" | "similarity";
  cameras?: string;
  labels?: string;
  after?: number;
  before?: number;
  limit?: number;
  sort?: "relevance" | "date_desc";
}): Promise<BackendEventRecord[]> {
  const queryParams: Record<string, string | number> = {
    search_type: params.searchType,
    cameras: params.cameras || "all",
    labels: params.labels || "all",
    limit: params.limit ?? SEARCH_RESULT_LIMIT,
    sort: params.sort ?? "relevance",
    include_thumbnails: 0,
  };
  if (params.query) queryParams.query = params.query;
  if (params.eventId) queryParams.event_id = params.eventId;
  if (params.after !== undefined) queryParams.after = Math.floor(params.after);
  if (params.before !== undefined)
    queryParams.before = Math.ceil(params.before);

  const res = await apiClient.get<BackendEventRecord[]>("events/search", {
    params: queryParams,
  });
  return Array.isArray(res.data) ? res.data : [];
}

export async function fetchTrajectory(
  body: TrajectoryRequest,
): Promise<TrajectoryResponse> {
  const res = await apiClient.post<TrajectoryResponse>(
    "falconview/search/trajectory",
    body,
  );
  return res.data;
}
