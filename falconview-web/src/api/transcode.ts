/**
 * Viewing transcodes (FalconView extension): recordings and live streams at a
 * lower bitrate, produced by the backend only while somebody watches.
 *
 * Older backends answer the discovery request with 404 or 403, so every
 * failure means "not supported" and the UI stays as it was.
 */
import useSWR from "swr";
import { apiClient } from "./client";
import { getApiBase } from "./baseUrl";

export type TranscodeQualityId = `${number}p`;

export type TranscodeQuality = {
  id: TranscodeQualityId;
  height: number;
  bitrate: number;
};

export type ViewTranscodeInfo = {
  /** false until the discovery request has settled */
  loaded: boolean;
  recordingQualities: readonly TranscodeQuality[];
  liveQualities: readonly TranscodeQuality[];
};

const NONE: readonly TranscodeQuality[] = [];

export function isTranscodeQualityId(
  value: unknown,
): value is TranscodeQualityId {
  return typeof value === "string" && /^\d{1,4}p$/.test(value);
}

type DiscoveryResult = {
  recording: readonly TranscodeQuality[];
  live: readonly TranscodeQuality[];
};

export function parseViewTranscodeInfo(data: unknown): DiscoveryResult {
  const raw = (data ?? {}) as {
    enabled?: unknown;
    qualities?: unknown;
    live?: unknown;
  };
  if (raw.enabled !== true || !Array.isArray(raw.qualities)) {
    return { recording: NONE, live: NONE };
  }
  const qualities = raw.qualities.filter(
    (item): item is TranscodeQuality =>
      Boolean(item) && isTranscodeQualityId((item as TranscodeQuality).id),
  );
  return { recording: qualities, live: raw.live === true ? qualities : NONE };
}

async function fetchViewTranscodeInfo(path: string): Promise<DiscoveryResult> {
  const response = await apiClient.get<unknown>(path);
  return parseViewTranscodeInfo(response.data);
}

export function useViewTranscode(): ViewTranscodeInfo {
  const { data, error } = useSWR("falconview/transcode", {
    fetcher: fetchViewTranscodeInfo,
    revalidateOnFocus: false,
    shouldRetryOnError: false,
  });
  return {
    loaded: data !== undefined || error !== undefined,
    recordingQualities: data?.recording ?? NONE,
    liveQualities: data?.live ?? NONE,
  };
}

/** HLS playlist with the same timeline as the /vod/ one. */
export function transcodePlaylistUrl(
  camera: string,
  quality: TranscodeQualityId,
  startTs: number,
  endTs: number,
): string {
  return `${getApiBase()}falconview/transcode/${encodeURIComponent(camera)}/${quality}/start/${Math.floor(startTs)}/end/${Math.ceil(endTs)}/index.m3u8`;
}

/**
 * Registers the transcoded live stream and returns its go2rtc name. Call it
 * before every connection: unwatched streams are removed after a minute.
 */
export async function requestLiveTranscode(
  camera: string,
  quality: TranscodeQualityId,
): Promise<string> {
  const response = await apiClient.post<{ stream?: unknown }>(
    `falconview/transcode/${encodeURIComponent(camera)}/live`,
    { quality },
  );
  const stream = response.data?.stream;
  if (typeof stream !== "string" || !stream) {
    throw new Error("Missing stream name");
  }
  return stream;
}
