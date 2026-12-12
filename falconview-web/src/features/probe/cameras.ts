/** Picks the probe streams from GET /api/config and fills the 3x3 wall. */

export const PROBE_TILE_COUNT = 9;

/** The subset of /api/config the probe reads. */
export type ProbeFrigateConfig = {
  cameras?: Record<
    string,
    {
      enabled?: boolean;
      ui?: { order?: number };
      live?: { streams?: Record<string, string> };
    }
  >;
  go2rtc?: { streams?: Record<string, unknown> | null };
};

export type ProbeStream = {
  camera: string;
  /** go2rtc stream name passed as ?src= */
  stream: string;
  /** MSE and WebRTC only work for streams restreamed through go2rtc. */
  restreamed: boolean;
};

/**
 * Enabled cameras in dashboard order. The stream is the first entry of
 * live.streams (the classic UI default), falling back to the camera name.
 */
export function selectProbeStreams(config: ProbeFrigateConfig): ProbeStream[] {
  const restreams = new Set(Object.keys(config.go2rtc?.streams ?? {}));
  return Object.entries(config.cameras ?? {})
    .filter(([, camera]) => camera.enabled !== false)
    .sort(([nameA, a], [nameB, b]) => {
      const orderA = a.ui?.order ?? 0;
      const orderB = b.ui?.order ?? 0;
      return orderA - orderB || nameA.localeCompare(nameB);
    })
    .map(([name, camera]) => {
      const stream = Object.values(camera.live?.streams ?? {})[0] ?? name;
      return { camera: name, stream, restreamed: restreams.has(stream) };
    });
}

/** Repeats items in order until `count` slots are filled. */
export function fillTiles<T>(
  items: readonly T[],
  count = PROBE_TILE_COUNT,
): T[] {
  if (items.length === 0) return [];
  return Array.from({ length: count }, (_, i) => items[i % items.length]);
}
