/**
 * Domain types for F5b Zero-YAML Settings (/settings/*).
 */
import type { ShellConfig } from "@/auth/types";

export type SettingsSection =
  | "cameras"
  | "canvas"
  | "record"
  | "ai"
  | "profiles"
  | "users"
  | "network"
  | "advanced"
  | "yaml";

export type EffectTier = "immediate" | "reconnect" | "restart";

export type ZoneConfig = {
  coordinates?: string;
  objects?: string[];
  inertia?: number;
  loitering_time?: number;
  speed_threshold?: number;
  color?: [number, number, number];
  friendly_name?: string;
};

export type MotionMaskConfig = {
  friendly_name?: string | null;
  coordinates?: string | string[];
  enabled?: boolean;
};

export type ObjectMaskConfig = {
  friendly_name?: string | null;
  coordinates?: string | string[];
  enabled?: boolean;
};

export type SemanticTriggerConfig = {
  enabled?: boolean;
  type?: "description" | "thumbnail";
  data?: string;
  threshold?: number;
  friendly_name?: string;
};

export type FfmpegInputConfig = {
  path: string;
  roles?: string[];
  input_args?: string | string[];
};

export type CameraFullConfig = {
  name?: string;
  friendly_name?: string | null;
  enabled?: boolean;
  enabled_in_config?: boolean;
  detect?: {
    enabled?: boolean;
    width?: number | null;
    height?: number | null;
    fps?: number;
    min_initialized?: number;
    max_disappeared?: number;
    annotation_offset?: number;
    stationary?: { interval?: number; threshold?: number };
  };
  ffmpeg?: {
    hwaccel_args?: string | string[];
    input_args?: string | string[];
    output_args?: Record<string, string | string[]>;
    inputs?: FfmpegInputConfig[];
    retry_interval?: number;
  };
  record?: {
    enabled?: boolean;
    enabled_in_config?: boolean;
    continuous?: { days?: number };
    motion?: { days?: number };
    alerts?: {
      retain?: { days?: number; mode?: string };
      pre_capture?: number;
      post_capture?: number;
    };
    detections?: {
      retain?: { days?: number; mode?: string };
      pre_capture?: number;
      post_capture?: number;
    };
  };
  snapshots?: {
    enabled?: boolean;
    bounding_box?: boolean;
    timestamp?: boolean;
    crop?: boolean;
    quality?: number;
    height?: number;
    required_zones?: string[];
    retain?: { default?: number };
  };
  review?: {
    alerts?: {
      enabled?: boolean;
      labels?: string[];
      required_zones?: string[];
    };
    detections?: {
      enabled?: boolean;
      labels?: string[];
      required_zones?: string[];
    };
  };
  motion?: {
    enabled?: boolean;
    threshold?: number;
    contour_area?: number;
    improve_contrast?: boolean;
    frame_alpha?: number;
    frame_height?: number;
    mask?: Record<string, MotionMaskConfig | null>;
  };
  objects?: {
    track?: string[];
    mask?: Record<string, ObjectMaskConfig | null>;
    filters?: Record<
      string,
      {
        min_area?: number;
        max_area?: number;
        threshold?: number;
        mask?: Record<string, ObjectMaskConfig | null>;
      }
    >;
  };
  zones?: Record<string, ZoneConfig>;
  semantic_search?: {
    triggers?: Record<string, SemanticTriggerConfig>;
  };
  face_recognition?: {
    enabled?: boolean;
    min_area?: number;
  };
  lpr?: { enabled?: boolean; min_area?: number; enhancement?: number };
  audio?: { enabled?: boolean; listen?: string[]; num_threads?: number };
  audio_transcription?: { enabled?: boolean };
  live?: {
    height?: number;
    quality?: number;
    streams?: Record<string, string>;
  };
  mqtt?: {
    enabled?: boolean;
    timestamp?: boolean;
    bounding_box?: boolean;
    crop?: boolean;
    quality?: number;
  };
  timestamp_style?: {
    enabled?: boolean;
    format?: string;
    position?: string;
    effect?: string;
  };
  onvif?: {
    host?: string;
    port?: number;
    user?: string;
    password?: string;
    autotracking?: { enabled?: boolean; calibrate_on_startup?: boolean };
  };
  birdseye?: { enabled?: boolean; mode?: string; order?: number };
  ui?: { order?: number; dashboard?: boolean; review?: boolean };
  profiles?: Record<string, Record<string, unknown>>;
};

export type GenAiProviderConfig = {
  provider?: string;
  model?: string;
  api_key?: string;
  base_url?: string;
  roles?: string[];
};

export type FrigateFullConfig = Omit<
  ShellConfig,
  "cameras" | "birdseye" | "ui" | "auth"
> & {
  cameras?: Record<string, CameraFullConfig>;
  profiles?: Record<string, { friendly_name?: string | null }>;
  detect?: CameraFullConfig["detect"];
  record?: CameraFullConfig["record"];
  snapshots?: CameraFullConfig["snapshots"];
  review?: CameraFullConfig["review"];
  motion?: CameraFullConfig["motion"];
  objects?: CameraFullConfig["objects"];
  timestamp_style?: CameraFullConfig["timestamp_style"];
  semantic_search?: {
    enabled?: boolean;
    model?: string;
    model_size?: string;
    device?: string;
    text_model_idle_unload?: number;
  };
  face_recognition?: {
    enabled?: boolean;
    model_size?: string;
    recognition_threshold?: number;
    unknown_score?: number;
    min_area?: number;
  };
  lpr?: {
    enabled?: boolean;
    model_size?: string;
    recognition_threshold?: number;
    enhancement?: number;
    device?: string;
  };
  audio?: { enabled?: boolean; listen?: string[]; num_threads?: number };
  audio_transcription?: {
    enabled?: boolean;
    language?: string;
    model_size?: string;
    device?: string;
  };
  classification?: {
    bird?: { enabled?: boolean; threshold?: number };
    custom?: Record<string, unknown>;
  };
  genai?: Record<string, GenAiProviderConfig>;
  mqtt?: {
    enabled?: boolean;
    host?: string;
    port?: number;
    topic_prefix?: string;
    client_id?: string;
    user?: string;
    password?: string;
    stats_interval?: number;
  };
  birdseye?: {
    enabled?: boolean;
    restream?: boolean;
    width?: number;
    height?: number;
    quality?: number;
    mode?: string;
    layout?: { scaling_factor?: number };
    idle_heartbeat_fps?: number;
  };
  networking?: {
    ipv6?: { enabled?: boolean };
    listen?: { internal?: number | string; external?: number | string };
  };
  tls?: { enabled?: boolean };
  auth?: {
    enabled?: boolean;
    reset_admin_password?: boolean;
    failed_login_rate_limit?: string;
    cookie_secure?: boolean;
    session_length?: number;
    roles?: Record<string, string[]>;
  };
  proxy?: {
    header_map?: { user?: string; role?: string };
    default_role?: string;
    auth_secret?: string;
  };
  database?: {
    engine?: string;
    path?: string;
    url?: string;
    sqlite?: { cache_size_mb?: number };
    pool?: {
      max_connections?: number;
      hnsw_ef_search?: number;
      statement_timeout_ms?: number;
      maintenance_statement_timeout_ms?: number;
    };
  };
  logger?: {
    default?: string;
    logs?: Record<string, string>;
  };
  telemetry?: {
    version_check?: boolean;
    stats?: { network_bandwidth?: boolean };
  };
  ui?: {
    timezone?: string | null;
    time_format?: "browser" | "12hour" | "24hour";
    date_format?: string | null;
    unit_system?: "metric" | "imperial";
  };
  detectors?: Record<
    string,
    { type?: string; device?: string; model?: Record<string, unknown> }
  >;
  model?: {
    path?: string;
    width?: number;
    height?: number;
    model_type?: string;
  };
  environment_vars?: Record<string, string>;
  plus?: { enabled?: boolean };
  ffmpeg?: CameraFullConfig["ffmpeg"];
};

export type PendingPatch = {
  path: string;
  previousValue: unknown;
  nextValue: unknown;
  /** Optional explicit backend update_topic override (e.g. camera add). */
  explicitTopic?: string;
  /** Optional explicit restart flag override. */
  explicitRequiresRestart?: boolean;
};

export type SaveBatchResult = {
  succeededPaths: string[];
  failedErrors: Record<string, string>;
  lockContention503: boolean;
  anyRestartRequired: boolean;
  undoPatches: PendingPatch[];
  skippedCredentialUndoCount: number;
};

export type DiscoveryDevice = {
  ip?: string;
  port?: number;
  name?: string;
  manufacturer?: string;
  model?: string;
  rtsp_urls?: string[];
  onvif_xaddr?: string | null;
  sources?: string[];
  [key: string]: unknown;
};

export type DiscoveryResponse = {
  devices: DiscoveryDevice[];
  methods_tried?: string[];
  elapsed_ms?: number;
  network_mode_hint?: string | null;
  warnings?: string[];
};

export type FfprobeStreamResult = {
  return_code: number;
  stderr: string[];
  stdout: unknown;
  metadata?: {
    video?: {
      codec?: string;
      width?: number;
      height?: number;
      fps?: number;
      resolution?: string;
    };
    audio?: {
      codec?: string;
      channels?: number;
      sample_rate?: string;
    };
  };
};

export type KeyframeAnalysisResult = {
  severity: "ok" | "warning" | "error" | "unknown" | "record_disabled";
  stream_index?: number;
  keyframe_count?: number;
  max_gap?: number | null;
  mean_gap?: number | null;
  min_gap?: number | null;
  segment_time?: number;
};

export type UserRecord = {
  username: string;
  role: string;
};

export type Go2rtcStreamRuntime = {
  producers?: {
    id?: string | number;
    format_name?: string;
    protocol?: string;
    url?: string;
    bytes_recv?: number;
  }[];
  consumers?: {
    id?: string | number;
    format_name?: string;
    protocol?: string;
    user_agent?: string;
  }[];
};

export type Go2rtcStreamsMap = Record<string, Go2rtcStreamRuntime>;

export type MediaSyncJob = {
  id: string;
  job_type?: string;
  status: string;
  dry_run?: boolean;
  results?: Record<string, unknown>;
  error_message?: string | null;
};

export type CanvasPoint = [number, number];
export type CanvasTab =
  "zones" | "motionMasks" | "objectMasks" | "tuner" | "triggers";
