/** Types for Review feed, shared EventDesk, and Timeline lifecycle steps. */

export type ReviewSeverity = "alert" | "detection";

export type ReviewSegmentData = {
  detections?: string[];
  objects?: string[];
  sub_labels?: string[];
  audio?: string[];
  zones?: string[];
  significant_motion_areas?: number[];
  metadata?: {
    title?: string;
    scene?: string;
    potential_threat_level?: number;
  };
};

export type ReviewSegmentRecord = {
  id: string;
  camera: string;
  start_time: number;
  end_time: number | null;
  severity: "alert" | "detection" | "significant_motion";
  thumb_path: string;
  has_been_reviewed: boolean;
  data: ReviewSegmentData;
};

export type ReviewSummaryBuckets = {
  reviewed_alert: number;
  reviewed_detection: number;
  total_alert: number;
  total_detection: number;
};

export type ReviewSummaryResponse = {
  last24Hours?: ReviewSummaryBuckets;
  [day: string]: ReviewSummaryBuckets | undefined;
};

export type TimelineEntry = {
  timestamp: number;
  camera: string;
  source: string;
  source_id: string;
  class_type: string;
  data: {
    label?: string;
    sub_label?: string;
    zones?: string[];
    attribute?: string;
    [key: string]: unknown;
  };
};

export type EventDeskMode = "review" | "search" | "trajectory";

export type EventDeskItem = {
  id: string;
  kind: "review" | "event";
  camera: string;
  startTime: number;
  endTime: number | null;
  severity: "alert" | "detection" | "significant_motion";
  label: string;
  subLabel?: string | null;
  zones: string[];
  objects: string[];
  audio: string[];
  thumbUrl: string;
  previewUrl: string;
  clipUrl: string;
  snapshotUrl: string;
  hasClip: boolean;
  hasBeenReviewed?: boolean;
  description?: string | null;
  topScore?: number | null;
  plate?: string | null;
  similarity?: number | null;
  isSeed?: boolean;
  gapSeconds?: number | null;
  cameraChanged?: boolean;
  eventIds: string[];
  primaryEventId: string | null;
};

export type ReviewTimeRangeKey = "24h" | "3d" | "7d" | "30d";
export type ReviewSeenFilter = "unread" | "reviewed" | "all";
export type ReviewPlaybackRate = 0.5 | 1 | 2 | 4;

export type ReviewFilterState = {
  severity: ReviewSeverity;
  seen: ReviewSeenFilter;
  timeRange: ReviewTimeRangeKey;
  camera: string;
  zone: string;
  label: string;
};

export type ShellCameraZoneConfig = {
  coordinates?: unknown;
  friendly_name?: string;
};

export type ExtendedShellConfig = {
  safe_mode?: boolean;
  cameras?: Record<
    string,
    {
      name?: string;
      friendly_name?: string | null;
      enabled?: boolean;
      zones?: Record<string, ShellCameraZoneConfig>;
      objects?: { track?: string[] };
      record?: { enabled?: boolean };
      snapshots?: { enabled?: boolean };
    }
  >;
  ui?: {
    timezone?: string;
    time_format?: "browser" | "12hour" | "24hour";
    unit_system?: "metric" | "imperial";
  } | null;
  semantic_search?: {
    enabled?: boolean;
    model?: string;
    model_size?: string;
  } | null;
  face_recognition?: {
    enabled?: boolean;
    recognition_threshold?: number;
    unknown_score?: number;
  } | null;
  lpr?: {
    enabled?: boolean;
  } | null;
  classification?: {
    custom?: Record<
      string,
      {
        enabled?: boolean;
        name?: string | null;
        threshold?: number;
        object_config?: {
          objects?: string[];
          classification_type?: "sub_label" | "attribute";
        } | null;
        state_config?: {
          cameras?: Record<string, { crop?: number[] }>;
          motion?: boolean;
          interval?: number | null;
        } | null;
      }
    >;
  } | null;
  genai?: Record<
    string,
    {
      provider?: string;
      model?: string;
      roles?: string[];
    }
  > | null;
};
