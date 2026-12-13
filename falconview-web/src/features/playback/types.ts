/** Types for shared-clock playback, timeline tracks, calendar heatmap, export, and motion search. */

export type PlaybackRate = 0.5 | 1 | 2 | 4 | 8 | 16;

export type TimelineLayerKey = "alert" | "detection" | "motion";

export type ReviewSegmentData = {
  objects?: string[];
  sub_labels?: string[];
  audio?: string[];
  zones?: string[];
  significant_motion_areas?: number[];
};

export type ReviewSegment = {
  id: string;
  camera: string;
  severity: "alert" | "detection" | "significant_motion";
  start_time: number;
  end_time?: number | null;
  thumb_path: string;
  has_been_reviewed?: boolean;
  data?: ReviewSegmentData;
};

export type MotionActivityPoint = {
  start_time: number;
  motion: number;
  audio?: number;
  camera: string;
};

export type PreviewClip = {
  camera: string;
  src: string;
  type: string;
  start: number;
  end: number;
};

/** GET /api/recordings/summary response. */
export type RecordingsSummaryMap = Record<string, boolean>;

export type CameraRecordingsSummaryHour = {
  hour: string;
  events: number;
  motion: number;
  objects: number;
  duration: number;
};

/** GET /api/{camera}/recordings/summary response item. */
export type CameraRecordingsSummaryDay = {
  day: string;
  events: number;
  hours: CameraRecordingsSummaryHour[];
};

export type CalendarMetric = "events" | "duration";

export type MotionSearchRequest = {
  start_time: number;
  end_time: number;
  polygon_points: number[][];
  threshold?: number;
  min_area?: number;
  parallel?: boolean;
  max_results?: number;
};

export type MotionSearchStartResponse = {
  success: boolean;
  message: string;
  job_id: string;
};

export type MotionSearchHit = {
  timestamp: number;
  change_percentage: number;
};

export type MotionSearchStatus =
  "queued" | "running" | "success" | "failed" | "cancelled";

export type MotionSearchStatusResponse = {
  success: boolean;
  message: string;
  status: MotionSearchStatus;
  results?: MotionSearchHit[] | null;
  total_frames_processed?: number | null;
  error_message?: string | null;
  scanning_timestamp?: number | null;
  progress?: number | null;
};

export type StartExportResponse = {
  success: boolean;
  message: string;
  export_id?: string;
  status?: string;
};
