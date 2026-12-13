/** Media URLs served by the Frigate API and nginx. */
import { getApiBase, getBasePath } from "./baseUrl";

/** Latest camera snapshot (GET /api/{camera}/latest.webp). */
export function snapshotUrl(camera: string, height: number): string {
  return `${getApiBase()}${encodeURIComponent(camera)}/latest.webp?height=${height}`;
}

/** Full-resolution downloadable snapshot (GET /api/{camera}/latest.jpg). */
export function latestJpgUrl(camera: string, cacheBust?: number): string {
  const qs = cacheBust != null ? `?ts=${cacheBust}` : "";
  return `${getApiBase()}${encodeURIComponent(camera)}/latest.jpg${qs}`;
}

/** Review thumbnail resolved relative to window.baseUrl. */
export function reviewThumbnailUrl(thumbPath: string): string {
  const cleaned = thumbPath
    .replace(/^\/?media\/frigate\//, "")
    .replace(/^\/+/, "");
  if (!cleaned) return "";
  return `${getBasePath()}${cleaned}`;
}

/** Short MP4 preview clip for a review segment (GET /api/review/{id}/preview). */
export function reviewPreviewUrl(reviewId: string): string {
  return `${getApiBase()}review/${encodeURIComponent(reviewId)}/preview?format=mp4`;
}

/** VOD HLS master playlist URL (served via nginx location /vod/). */
export function vodPlaylistUrl(
  camera: string,
  startTs: number,
  endTs: number,
): string {
  return `${getBasePath()}vod/${encodeURIComponent(camera)}/start/${Math.floor(startTs)}/end/${Math.ceil(endTs)}/master.m3u8`;
}

/** Preview clip URL from Preview.src (relative to base path). */
export function previewMediaUrl(src: string): string {
  return `${getBasePath()}${src.replace(/^\/+/, "")}`;
}

/** Preview frame thumbnail URL (GET /api/preview/{filename}/thumbnail.webp). */
export function previewFrameThumbnailUrl(filename: string): string {
  return `${getApiBase()}preview/${encodeURIComponent(filename)}/thumbnail.webp`;
}
