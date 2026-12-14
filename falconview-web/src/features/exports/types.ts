/** Types for Exports, Cases, Export Jobs, and Multi-camera Export creation. */

export type ExportRecord = {
  id: string;
  camera: string;
  name: string;
  date: number;
  video_path: string;
  thumb_path: string;
  in_progress: boolean;
  export_case?: string | null;
  export_case_id?: string | null;
};

export type ExportCase = {
  id: string;
  name: string;
  description: string;
  created_at: number;
  updated_at: number;
};

export type ExportJobStep =
  | "queued"
  | "preparing"
  | "copying"
  | "encoding"
  | "encoding_retry"
  | "finalizing";

export type ExportJob = {
  id: string;
  job_type: string;
  status: string;
  camera: string;
  name?: string | null;
  export_case_id?: string | null;
  request_start_time: number;
  request_end_time: number;
  start_time?: number | null;
  end_time?: number | null;
  error_message?: string | null;
  results?: {
    export_id?: string;
    export_case_id?: string | null;
    video_path?: string;
    thumb_path?: string;
  } | null;
  current_step?: ExportJobStep;
  progress_percent?: number;
};

export type StartExportBody = {
  source?: "recordings" | "preview";
  name?: string;
  image_path?: string;
  export_case_id?: string;
};

export type StartExportResponse = {
  success: boolean;
  message: string;
  export_id?: string | null;
  status?: string | null;
};

export type RecordingSegment = {
  id: string;
  start_time: number;
  end_time: number;
  duration: number;
  events?: number;
  motion?: number;
};

export type MultiCameraExportOutcome = {
  camera: string;
  ok: boolean;
  exportId?: string | null;
  error?: string;
};

/** "all" | "unassigned" | case ID */
export type CaseFilterSelection = string;

export const EXPORT_CASE_ALL = "all";
export const EXPORT_CASE_UNASSIGNED = "unassigned";
