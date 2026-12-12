/**
 * Kernel copy, taken over from the classic web UI.
 * @upstream web/src/types/record.ts@6d19ca21fae234e3e564707b24dd5158e3c99716
 * @upstream web/src/types/timeline.ts@6d19ca21fae234e3e564707b24dd5158e3c99716
 * @upstream web/src/types/playback.ts@6d19ca21fae234e3e564707b24dd5158e3c99716
 */

export type Recording = {
  id: string;
  camera: string;
  start_time: number;
  end_time: number;
  path: string;
  segment_size: number;
  duration: number;
  motion: number;
  objects: number;
  motion_heatmap?: Record<string, number> | null;
  dBFS: number;
};

export type TimeRange = { before: number; after: number };

export type TrackingDetailsSequence = {
  camera: string;
  timestamp: number;
  data: {
    camera: string;
    label: string;
    score: number;
    computed_score?: number;
    top_score?: number;
    sub_label: string;
    box?: [number, number, number, number];
    region: [number, number, number, number];
    attribute: string;
    attribute_box?: [number, number, number, number];
    zones: string[];
    zones_friendly_names?: string[];
  };
  /** Upstream LifecycleClassType, kept as a string in the kernel. */
  class_type: string;
  source_id: string;
  source: string;
};

export type DynamicPlayback = {
  recordings: Recording[];
  timeRange: TimeRange;
};
