/**
 * Domain types for F5a System Observability (/system/*).
 * Handles both upstream Frigate /api/stats schemas (including Rockchip
 * GPU/NPU variants and nullable go2rtc fields) and FalconView telemetry.
 */

export type SystemSection =
  | "overview"
  | "database"
  | "storage"
  | "memory"
  | "detectors"
  | "cameras"
  | "logs"
  | "debug";

export type CameraRuntimeStats = {
  audio_dBFS?: number | null;
  audio_dBFPS?: number | null;
  audio_rms?: number | null;
  camera_fps?: number | null;
  capture_pid?: number | null;
  detection_enabled?: number | boolean | null;
  detection_fps?: number | null;
  ffmpeg_pid?: number | null;
  pid?: number | null;
  process_fps?: number | null;
  skipped_fps?: number | null;
  connection_quality?: string | null;
  expected_fps?: number | null;
  reconnects_last_hour?: number | null;
  stalls_last_hour?: number | null;
  ffmpeg_cpu?: string | null;
  capture_cpu?: string | null;
  detect_cpu?: string | null;
};

export type CpuProcessStats = {
  cmdline?: string | null;
  cpu?: string | number | null;
  cpu_average?: string | number | null;
  mem?: string | number | null;
};

export type DetectorRuntimeStats = {
  detection_start?: number | null;
  inference_speed?: number | null;
  pid?: number | null;
  temperature?: number | null;
  cpu?: string | null;
  mem?: string | null;
};

export type GpuRuntimeStats = {
  vendor?: string | null;
  gpu?: string | number | null;
  mem?: string | number | null;
  enc?: string | number | null;
  dec?: string | number | null;
  compute?: string | number | null;
  pstate?: string | null;
  temp?: number | null;
  clients?: Record<string, string>;
};

export type NpuRuntimeStats = {
  npu?: number | string | null;
  mem?: string | number | null;
  temp?: number | null;
  [key: string]: unknown;
};

export type EmbeddingsStats = {
  image_embedding_speed?: number | null;
  image_embedding?: number | null;
  face_embedding_speed?: number | null;
  plate_recognition_speed?: number | null;
  text_embedding_speed?: number | null;
  text_embedding?: number | null;
};

export type ServiceProcessStats = {
  pid?: number | null;
  cpu?: string | number | null;
  mem?: string | number | null;
};

export type ServiceStorageStats = {
  total?: number | null;
  used?: number | null;
  free?: number | null;
  mount_type?: string | null;
  min_shm?: number | null;
  shm_frame_count?: number | null;
};

export type FrigateStats = {
  cameras?: Record<string, CameraRuntimeStats>;
  cpu_usages?: Record<string, CpuProcessStats>;
  detectors?: Record<string, DetectorRuntimeStats>;
  embeddings?: EmbeddingsStats | null;
  gpu_usages?: Record<string, GpuRuntimeStats> | null;
  npu_usages?: Record<string, NpuRuntimeStats> | null;
  processes?: Record<string, ServiceProcessStats>;
  service?: {
    last_updated?: number | null;
    storage?: Record<string, ServiceStorageStats>;
    temperatures?: Record<string, number> | null;
    uptime?: number | null;
    latest_version?: string | null;
    version?: string | null;
  };
  camera_fps?: number | null;
  process_fps?: number | null;
  skipped_fps?: number | null;
  detection_fps?: number | null;
};

export type RecordingsStorageEntry = {
  usage?: number | null;
  bandwidth?: number | null;
  usage_percent?: number | null;
};

export type RecordingsStorageMap = Record<string, RecordingsStorageEntry>;

export type LogServiceName = "frigate" | "go2rtc" | "nginx";

export type LogsApiResponse = {
  totalLines: number;
  lines: string[];
};

export type LogSeverity = "all" | "error" | "warning" | "info" | "debug";

export type ParsedLogLine = {
  id: number;
  timestamp: string;
  severity: "error" | "warning" | "info" | "debug" | "other";
  source: string;
  message: string;
  raw: string;
};

export type DebugReplayStatus = {
  active: boolean;
  replay_camera?: string | null;
  source_camera?: string | null;
  start_time?: number | null;
  end_time?: number | null;
  live_ready?: boolean;
};

export type HealthSeverity = "danger" | "attention" | "ok" | "unavailable";

export type HealthItem = {
  id: "cameras" | "detectors" | "storage" | "database" | "memory";
  severity: HealthSeverity;
  summaryKey: string;
  summaryParams?: Record<string, string | number>;
  section: SystemSection;
};
