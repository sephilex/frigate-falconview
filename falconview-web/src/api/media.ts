/** Media URLs served by the Frigate API. */
import { getApiBase } from "./baseUrl";

/** Latest camera snapshot (GET /api/{camera}/latest.webp). */
export function snapshotUrl(camera: string, height: number): string {
  return `${getApiBase()}${encodeURIComponent(camera)}/latest.webp?height=${height}`;
}
