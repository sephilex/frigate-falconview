/** Types for Search Home, Search Results, and B4 Cross-Camera Trajectory. */

export type BackendEventRecord = {
  id: string;
  camera: string;
  label: string;
  sub_label: string | null;
  zones: string[];
  start_time: number;
  end_time: number | null;
  has_clip: boolean;
  has_snapshot: boolean;
  plus_id?: string | null;
  retain_indefinitely?: boolean;
  top_score?: number | null;
  false_positive?: boolean | null;
  box?: number[] | null;
  data: {
    score?: number | null;
    top_score?: number | null;
    description?: string | null;
    sub_label_score?: number | null;
    recognized_license_plate?: string | null;
    recognized_license_plate_score?: number | null;
    [key: string]: unknown;
  };
  search_distance?: number;
  search_source?: string;
  event_count?: number;
};

export type TrajectorySelector =
  | { event_id: string }
  | { image_base64: string }
  | { text: string }
  | { face: string }
  | { plate: string };

export type TrajectoryRequest = TrajectorySelector & {
  after?: number;
  before?: number;
  cameras?: string[];
  labels?: string[];
  min_similarity?: number;
  limit?: number;
};

export type TrajectoryItem = {
  id: string;
  camera: string;
  label: string;
  sub_label: string | null;
  zones: string[];
  start_time: number;
  end_time: number | null;
  has_clip: boolean;
  has_snapshot: boolean;
  top_score: number | null;
  recognized_license_plate: string | null;
  description: string | null;
  similarity: number | null;
  is_seed: boolean;
  gap_seconds: number | null;
  camera_changed: boolean;
  thumbnail_path: string;
};

export type TrajectoryResponse = {
  mode: string;
  engine: string;
  elapsed_ms: number;
  window: { after: number; before: number };
  total_candidates: number;
  truncated: boolean;
  disclaimer: "inferred_by_appearance";
  seed_event_id: string | null;
  items: TrajectoryItem[];
};

export type SearchTimeRangeKey = "1d" | "7d" | "14d" | "30d" | "all";
export type SearchSortKey = "score" | "newest";

export type UploadedSearchImage = {
  name: string;
  base64: string;
  previewUrl: string;
};
