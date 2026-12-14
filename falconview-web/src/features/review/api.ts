/**
 * Typed REST API functions and HA-Ingress-safe media URL helpers for Review.
 * Endpoints match frigate/api/review.py, frigate/api/app.py, frigate/api/export.py,
 * and frigate/api/media.py.
 */
import type { AxiosError } from "axios";
import { getApiBase, getBasePath } from "@/api/baseUrl";
import { apiClient } from "@/api/client";
import { reviewPreviewUrl, reviewThumbnailUrl } from "@/api/media";
import type {
  EventDeskItem,
  ReviewSegmentData,
  ReviewSegmentRecord,
  ReviewSeverity,
  ReviewSummaryResponse,
  TimelineEntry,
} from "./types";

export function parseTimestamp(value: unknown): number {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string") {
    const num = Number(value);
    if (Number.isFinite(num)) return num;
    const ms = Date.parse(value);
    if (Number.isFinite(ms)) return ms / 1000;
  }
  return 0;
}

export function extractApiError(
  err: unknown,
  fallback = "Request failed",
): string {
  const axiosErr = err as AxiosError<{
    message?: string;
    error?: string;
    detail?: string;
  }>;
  const msg =
    axiosErr?.response?.data?.message ||
    axiosErr?.response?.data?.error ||
    axiosErr?.response?.data?.detail;
  if (typeof msg === "string" && msg.trim()) return msg.trim();
  return fallback;
}

export function getApiErrorStatus(err: unknown): number | undefined {
  return (err as AxiosError)?.response?.status;
}

export function resolveMediaOrApiUrl(
  rawPath: string | null | undefined,
): string {
  if (!rawPath) return "";
  const trimmed = rawPath.trim();
  if (!trimmed) return "";
  if (/^https?:\/\//i.test(trimmed)) return trimmed;
  if (trimmed.startsWith("/api/")) {
    return `${getApiBase()}${trimmed.slice(5)}`;
  }
  if (trimmed.startsWith("api/")) {
    return `${getApiBase()}${trimmed.slice(4)}`;
  }
  if (
    trimmed.startsWith("/media/frigate/") ||
    trimmed.startsWith("media/frigate/")
  ) {
    const cleaned = trimmed
      .replace(/^\/?media\/frigate\//, "")
      .replace(/^\/+/, "");
    return cleaned ? `${getBasePath()}${cleaned}` : "";
  }
  const stripped = trimmed.replace(/^\/+/, "");
  if (
    stripped.startsWith("events/") ||
    stripped.startsWith("review/") ||
    stripped.startsWith("cases/")
  ) {
    return `${getApiBase()}${stripped}`;
  }
  return `${getBasePath()}${stripped}`;
}

export function eventThumbnailUrl(eventId: string): string {
  return `${getApiBase()}events/${encodeURIComponent(eventId)}/thumbnail.webp`;
}

export function eventSnapshotUrl(eventId: string): string {
  return `${getApiBase()}events/${encodeURIComponent(eventId)}/snapshot.jpg`;
}

export function eventClipUrl(eventId: string, padding = 3): string {
  return `${getApiBase()}events/${encodeURIComponent(eventId)}/clip.mp4?padding=${padding}`;
}

export function reviewClipUrl(reviewId: string, padding = 3): string {
  return `${getApiBase()}review/${encodeURIComponent(reviewId)}/clip.mp4?padding=${padding}`;
}

export function recordingSnapshotUrl(camera: string, ts: number): string {
  return `${getApiBase()}${encodeURIComponent(camera)}/recordings/${Math.floor(ts)}/snapshot.jpg`;
}

export function vodClipMasterUrl(
  camera: string,
  startTs: number,
  endTs: number,
): string {
  return `${getBasePath()}vod/clip/${encodeURIComponent(camera)}/start/${Math.floor(startTs)}/end/${Math.ceil(endTs)}/master.m3u8`;
}

export function normalizeReviewSegment(
  raw: Record<string, unknown>,
): ReviewSegmentRecord {
  let data: ReviewSegmentData = {};
  if (typeof raw.data === "string") {
    try {
      data = JSON.parse(raw.data) as ReviewSegmentData;
    } catch {
      data = {};
    }
  } else if (raw.data && typeof raw.data === "object") {
    data = raw.data as ReviewSegmentData;
  }

  return {
    id: String(raw.id ?? ""),
    camera: String(raw.camera ?? ""),
    start_time: parseTimestamp(raw.start_time),
    end_time: raw.end_time != null ? parseTimestamp(raw.end_time) : null,
    severity: (raw.severity as ReviewSegmentRecord["severity"]) ?? "detection",
    thumb_path: String(raw.thumb_path ?? ""),
    has_been_reviewed: Boolean(raw.has_been_reviewed),
    data,
  };
}

export function reviewToDeskItem(review: ReviewSegmentRecord): EventDeskItem {
  const detections = Array.isArray(review.data.detections)
    ? review.data.detections.filter((d): d is string => typeof d === "string")
    : [];
  const primaryEventId = detections[0] ?? null;
  const objects = Array.isArray(review.data.objects)
    ? review.data.objects.map((o) => o.replace(/-verified$/, ""))
    : [];
  const audio = Array.isArray(review.data.audio) ? review.data.audio : [];
  const subLabels = Array.isArray(review.data.sub_labels)
    ? review.data.sub_labels
    : [];
  const zones = Array.isArray(review.data.zones) ? review.data.zones : [];
  const titleLabel =
    review.data.metadata?.title ||
    [...objects, ...audio].join(", ") ||
    review.severity;

  const resolvedThumb = review.thumb_path
    ? reviewThumbnailUrl(review.thumb_path)
    : primaryEventId
      ? eventThumbnailUrl(primaryEventId)
      : "";

  return {
    id: review.id,
    kind: "review",
    camera: review.camera,
    startTime: review.start_time,
    endTime: review.end_time,
    severity: review.severity,
    label: titleLabel,
    subLabel: subLabels.length > 0 ? subLabels.join(", ") : null,
    zones,
    objects,
    audio,
    thumbUrl: resolvedThumb,
    previewUrl: reviewPreviewUrl(review.id),
    clipUrl: reviewClipUrl(review.id, 3),
    snapshotUrl: primaryEventId
      ? eventSnapshotUrl(primaryEventId)
      : recordingSnapshotUrl(review.camera, review.start_time),
    hasClip: true,
    hasBeenReviewed: review.has_been_reviewed,
    description: review.data.metadata?.scene ?? null,
    topScore: null,
    plate: null,
    similarity: null,
    eventIds: detections,
    primaryEventId,
  };
}

export async function fetchReviewFeed(params: {
  cameras: string;
  labels: string;
  zones: string;
  severity?: ReviewSeverity;
  reviewed?: 0 | 1;
  after: number;
  before: number;
  limit?: number;
}): Promise<ReviewSegmentRecord[]> {
  const query: Record<string, string | number> = {
    cameras: params.cameras || "all",
    labels: params.labels || "all",
    zones: params.zones || "all",
    after: Math.floor(params.after),
    before: Math.ceil(params.before),
  };
  if (params.severity) query.severity = params.severity;
  if (params.reviewed !== undefined) query.reviewed = params.reviewed;
  if (params.limit !== undefined) query.limit = params.limit;

  const res = await apiClient.get<Record<string, unknown>[]>("review", {
    params: query,
  });
  return Array.isArray(res.data) ? res.data.map(normalizeReviewSegment) : [];
}

export async function fetchReviewById(
  reviewId: string,
): Promise<ReviewSegmentRecord> {
  const res = await apiClient.get<Record<string, unknown>>(
    `review/${encodeURIComponent(reviewId)}`,
  );
  return normalizeReviewSegment(res.data ?? {});
}

export async function fetchReviewSummary(params: {
  cameras: string;
  labels: string;
  zones: string;
  timezone: string;
}): Promise<ReviewSummaryResponse> {
  const res = await apiClient.get<ReviewSummaryResponse>("review/summary", {
    params,
  });
  return res.data ?? {};
}

export async function markReviewsViewed(
  ids: readonly string[],
  reviewed: boolean,
): Promise<void> {
  if (ids.length === 0) return;
  await apiClient.post("reviews/viewed", { ids: [...ids], reviewed });
}

export async function deleteReviewItems(ids: readonly string[]): Promise<void> {
  if (ids.length === 0) return;
  await apiClient.post("reviews/delete", { ids: [...ids], reviewed: true });
}

export async function fetchTimeline(
  sourceIds: readonly string[],
  camera = "all",
): Promise<TimelineEntry[]> {
  if (sourceIds.length === 0) return [];
  const res = await apiClient.get<TimelineEntry[]>("timeline", {
    params: {
      camera,
      source_id: sourceIds.join(","),
      limit: 100,
    },
  });
  return Array.isArray(res.data) ? res.data : [];
}

export async function fetchAvailableLabels(camera = ""): Promise<string[]> {
  const res = await apiClient.get<string[]>("labels", {
    params: camera ? { camera } : undefined,
  });
  return Array.isArray(res.data) ? res.data : [];
}

export async function createClipExport(
  camera: string,
  startTime: number,
  endTime: number,
  name?: string,
): Promise<{ export_id?: string }> {
  const start = Math.floor(startTime);
  const end = Math.max(start + 1, Math.ceil(endTime));
  const res = await apiClient.post<{ export_id?: string }>(
    `export/${encodeURIComponent(camera)}/start/${start}/end/${end}`,
    {
      source: "recordings",
      ...(name ? { name } : {}),
    },
  );
  return res.data ?? {};
}
