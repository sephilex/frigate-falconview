/**
 * Typed Frigate API functions for playback, timeline tracks, calendar heatmap,
 * range export, and motion search. All calls go through apiClient so CSRF,
 * cache-bypass headers, credentials, and Ingress baseUrl are preserved.
 */
import { apiClient } from "@/api/client";
import type { Recording } from "@/kernel/types/recording";
import type {
  CameraRecordingsSummaryDay,
  MotionActivityPoint,
  MotionSearchRequest,
  MotionSearchStartResponse,
  MotionSearchStatusResponse,
  PreviewClip,
  RecordingsSummaryMap,
  ReviewSegment,
  StartExportResponse,
} from "./types";

function parseTimestamp(value: unknown): number {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string") {
    const asNum = Number(value);
    if (Number.isFinite(asNum)) return asNum;
    const ms = Date.parse(value);
    if (Number.isFinite(ms)) return ms / 1000;
  }
  return 0;
}

function normalizeReview(raw: Record<string, unknown>): ReviewSegment {
  const rawData = raw.data;
  let parsedData = rawData as ReviewSegment["data"];
  if (typeof rawData === "string") {
    try {
      parsedData = JSON.parse(rawData) as ReviewSegment["data"];
    } catch {
      parsedData = {};
    }
  }
  return {
    id: String(raw.id ?? ""),
    camera: String(raw.camera ?? ""),
    severity: (raw.severity as ReviewSegment["severity"]) ?? "detection",
    start_time: parseTimestamp(raw.start_time),
    end_time: raw.end_time != null ? parseTimestamp(raw.end_time) : undefined,
    thumb_path: String(raw.thumb_path ?? ""),
    has_been_reviewed: Boolean(raw.has_been_reviewed),
    data: parsedData ?? {},
  };
}

export async function fetchReviewEvents(params: {
  cameras: string;
  after: number;
  before: number;
  limit?: number;
}): Promise<ReviewSegment[]> {
  const response = await apiClient.get<Record<string, unknown>[]>("review", {
    params: {
      cameras: params.cameras,
      after: Math.floor(params.after),
      before: Math.ceil(params.before),
      limit: params.limit ?? 200,
    },
  });
  return Array.isArray(response.data) ? response.data.map(normalizeReview) : [];
}

export async function fetchMotionActivity(params: {
  cameras: string;
  after: number;
  before: number;
  scale: number;
}): Promise<MotionActivityPoint[]> {
  const response = await apiClient.get<MotionActivityPoint[]>(
    "review/activity/motion",
    {
      params: {
        cameras: params.cameras,
        after: Math.floor(params.after),
        before: Math.ceil(params.before),
        scale: Math.max(1, Math.round(params.scale)),
      },
    },
  );
  return Array.isArray(response.data) ? response.data : [];
}

export async function fetchRecordings(
  camera: string,
  params: { after: number; before: number },
): Promise<Recording[]> {
  const response = await apiClient.get<Recording[]>(
    `${encodeURIComponent(camera)}/recordings`,
    {
      params: {
        after: Math.floor(params.after),
        before: Math.ceil(params.before),
      },
    },
  );
  return Array.isArray(response.data) ? response.data : [];
}

export async function fetchRecordingsSummary(
  cameras: string,
  timezone: string,
): Promise<RecordingsSummaryMap> {
  const response = await apiClient.get<RecordingsSummaryMap>(
    "recordings/summary",
    { params: { cameras, timezone } },
  );
  return response.data ?? {};
}

export async function fetchCameraRecordingsSummary(
  camera: string,
  timezone: string,
): Promise<CameraRecordingsSummaryDay[]> {
  const response = await apiClient.get<CameraRecordingsSummaryDay[]>(
    `${encodeURIComponent(camera)}/recordings/summary`,
    { params: { timezone } },
  );
  return Array.isArray(response.data) ? response.data : [];
}

export async function fetchPreviewClips(
  camera: string,
  start: number,
  end: number,
): Promise<PreviewClip[]> {
  try {
    const response = await apiClient.get<PreviewClip[]>(
      `preview/${encodeURIComponent(camera)}/start/${Math.floor(start)}/end/${Math.ceil(end)}`,
    );
    return Array.isArray(response.data) ? response.data : [];
  } catch (err) {
    // Backend returns 404 when no preview MP4 clips exist yet for the range
    const status = (err as { response?: { status?: number } })?.response
      ?.status;
    if (status === 404) return [];
    throw err;
  }
}

export async function fetchPreviewFrames(
  camera: string,
  start: number,
  end: number,
): Promise<string[]> {
  try {
    const response = await apiClient.get<string[]>(
      `preview/${encodeURIComponent(camera)}/start/${Math.floor(start)}/end/${Math.ceil(end)}/frames`,
    );
    return Array.isArray(response.data) ? response.data : [];
  } catch (err) {
    const status = (err as { response?: { status?: number } })?.response
      ?.status;
    if (status === 404) return [];
    throw err;
  }
}

export async function createExport(
  camera: string,
  start: number,
  end: number,
  name?: string,
): Promise<StartExportResponse> {
  const response = await apiClient.post<StartExportResponse>(
    `export/${encodeURIComponent(camera)}/start/${Math.round(start)}/end/${Math.round(end)}`,
    {
      source: "recordings",
      ...(name ? { name } : {}),
    },
  );
  return response.data;
}

export async function startMotionSearch(
  camera: string,
  body: MotionSearchRequest,
): Promise<MotionSearchStartResponse> {
  const response = await apiClient.post<MotionSearchStartResponse>(
    `${encodeURIComponent(camera)}/search/motion`,
    body,
  );
  return response.data;
}

export async function pollMotionSearch(
  camera: string,
  jobId: string,
): Promise<MotionSearchStatusResponse> {
  const response = await apiClient.get<MotionSearchStatusResponse>(
    `${encodeURIComponent(camera)}/search/motion/${encodeURIComponent(jobId)}`,
  );
  return response.data;
}

export async function cancelMotionSearch(
  camera: string,
  jobId: string,
): Promise<void> {
  await apiClient.post(
    `${encodeURIComponent(camera)}/search/motion/${encodeURIComponent(jobId)}/cancel`,
  );
}

/** Merges overlapping/adjacent recording segments into sorted [start, end] pairs. */
export function mergeRecordingIntervals(
  recordings: readonly Pick<Recording, "start_time" | "end_time">[],
): Array<[number, number]> {
  const sorted = [...recordings]
    .map((r): [number, number] => [r.start_time, r.end_time])
    .sort((a, b) => a[0] - b[0]);

  const out: Array<[number, number]> = [];
  for (const [start, end] of sorted) {
    const last = out.at(-1);
    if (last && start <= last[1] + 1) {
      last[1] = Math.max(last[1], end);
    } else {
      out.push([start, end]);
    }
  }
  return out;
}

export function hasRecordingAtTime(
  recordings: readonly Pick<Recording, "start_time" | "end_time">[],
  timestamp: number,
): boolean {
  return recordings.some(
    (r) => r.start_time <= timestamp && r.end_time >= timestamp,
  );
}

/** Extracts timestamp float from `preview_<cam>-<ts>.webp`. */
export function parsePreviewFrameTimestamp(filename: string): number {
  const base = filename.replace(/\.[^.]+$/, "");
  const dash = base.lastIndexOf("-");
  if (dash < 0) return 0;
  const val = Number(base.slice(dash + 1));
  return Number.isFinite(val) ? val : 0;
}
