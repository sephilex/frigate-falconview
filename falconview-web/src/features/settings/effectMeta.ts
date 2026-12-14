/**
 * Three-tier configuration reload classifier (DESIGN.md section 6.7 & 12).
 *
 * Strictly reflects verified backend reload behavior and real subscribers:
 *  - immediate: verified global subscribers, wildcard camera hot-reload sections,
 *               profiles (swapped in memory), and non-ffmpeg camera topics
 *  - reconnect: camera enable/disable, ffmpeg inputs/args, record, camera add/remove
 *               (both per-camera and global defaults via config/cameras/<wildcard>/<section>)
 *  - restart: detect fps/width/height/tracking, motion.frame_height, proxy,
 *             hardware/model/detector/networking/tls/mqtt broker/auth params/db engine
 */
import type { EffectTier } from "./types";

/** Mirrors CameraConfigUpdateEnum in frigate/config/camera/updater.py. */
export const BACKEND_CAMERA_UPDATE_ENUMS: ReadonlySet<string> = new Set([
  "add",
  "audio",
  "audio_transcription",
  "autotracking",
  "birdseye",
  "detect",
  "enabled",
  "ffmpeg",
  "live",
  "motion",
  "mqtt",
  "notifications",
  "objects",
  "object_genai",
  "onvif",
  "record",
  "refresh",
  "remove",
  "review",
  "review_genai",
  "semantic_search",
  "face_recognition",
  "lpr",
  "snapshots",
  "timestamp_style",
  "ui",
  "zones",
]);

/** Direct global ZMQ config/* topics with verified backend subscribers. */
export const BACKEND_GLOBAL_SUBSCRIBER_TOPICS: ReadonlySet<string> = new Set([
  "config/logger",
  "config/database/pool",
  "config/semantic_search",
  "config/telemetry",
  "config/ui",
  "config/auth",
  "config/birdseye",
  "config/genai",
  "config/notifications",
  "config/face_recognition",
  "config/lpr",
]);

const CAMERA_RESTART_SUBPATHS = [
  /^cameras\.[^.]+\.detect\.(fps|width|height|min_initialized|max_disappeared)(\.|$)/,
  /^cameras\.[^.]+\.motion\.frame_height(\.|$)/,
  /^cameras\.[^.]+\.live\.(height|quality)(\.|$)/,
  /^cameras\.[^.]+\.audio\.num_threads(\.|$)/,
  /^cameras\.[^.]+\.onvif\.autotracking\.calibrate_on_startup(\.|$)/,
];

const CAMERA_RECONNECT_SUBPATHS = [
  /^cameras\.[^.]+\.enabled$/,
  /^cameras\.[^.]+\.ffmpeg(\.|$)/,
  /^cameras\.[^.]+\.record(\.|$)/,
];

const CAMERA_IMMEDIATE_SECTIONS: ReadonlySet<string> = new Set([
  "zones",
  "motion",
  "objects",
  "snapshots",
  "review",
  "detect",
  "audio",
  "audio_transcription",
  "face_recognition",
  "lpr",
  "semantic_search",
  "birdseye",
  "mqtt",
  "timestamp_style",
  "notifications",
  "onvif",
  "live",
  "ui",
  "friendly_name",
]);

/** Global sections folded into every camera via config/cameras/<wildcard>/<section>. */
const GLOBAL_WILDCARD_CAMERA_SECTIONS: ReadonlySet<string> = new Set([
  "record",
  "ffmpeg",
  "snapshots",
  "review",
  "objects",
  "motion",
  "audio",
  "detect",
  "timestamp_style",
]);

const GLOBAL_IMMEDIATE_PATTERNS = [
  /^logger(\.|$)/,
  /^database\.pool\.hnsw_ef_search$/,
  /^semantic_search\.text_model_idle_unload$/,
  /^telemetry(\.|$)/,
  /^ui\.(timezone|time_format|date_format|strftime|dashboard|review)(\.|$)/,
  /^auth\.roles(\.|$)/,
  /^profiles(\.|$)/,
  /^genai(\.|$)/,
  /^snapshots(\.|$)/,
  /^review(\.|$)/,
  /^objects(\.|$)/,
  /^timestamp_style(\.|$)/,
  /^notifications(\.|$)/,
];

/** Classifies a single dotted config path into Immediate / Reconnect / Restart. */
export function classifyEffect(path: string): EffectTier {
  if (CAMERA_RECONNECT_SUBPATHS.some((re) => re.test(path))) {
    return "reconnect";
  }
  if (CAMERA_RESTART_SUBPATHS.some((re) => re.test(path))) {
    return "restart";
  }

  // Camera root or section paths
  const camMatch = path.match(/^cameras\.([^.]+)(?:\.([^.]+))?/);
  if (camMatch) {
    const section = camMatch[2];
    if (!section) return "reconnect"; // Adding or cloning an entire camera
    if (CAMERA_IMMEDIATE_SECTIONS.has(section)) {
      return "immediate";
    }
    return "restart";
  }

  // Global defaults that trigger camera ffmpeg / recording pipeline reloads
  if (/^(record|ffmpeg)(\.|$)/.test(path)) {
    return "reconnect";
  }

  // Global sections where selected sub-fields do not require restart
  if (/^motion(\.|$)/.test(path)) {
    return /^motion\.frame_height(\.|$)/.test(path) ? "restart" : "immediate";
  }
  if (/^audio\.num_threads(\.|$)/.test(path)) return "restart";
  if (/^audio(\.|$)/.test(path)) return "immediate";
  if (
    /^face_recognition\.(recognition_threshold|unknown_score|min_area)(\.|$)/.test(
      path,
    )
  ) {
    return "immediate";
  }
  if (/^lpr\.(recognition_threshold|min_area|enabled)(\.|$)/.test(path)) {
    return "immediate";
  }
  if (/^birdseye\.(mode|inactivity_threshold|idle_heartbeat_fps)$/.test(path)) {
    return path === "birdseye.idle_heartbeat_fps" ? "restart" : "immediate";
  }
  if (/^detect\.(enabled|annotation_offset|stationary)(\.|$)/.test(path)) {
    return "immediate";
  }

  if (GLOBAL_IMMEDIATE_PATTERNS.some((re) => re.test(path))) {
    return "immediate";
  }

  return "restart";
}

/**
 * Resolves the exact backend update_topic for /api/config/set so ZMQ/B3a
 * hot-reload handlers publish the change without restarting.
 */
export function resolveUpdateTopic(
  path: string,
  explicitTopic?: string,
): string | undefined {
  if (explicitTopic) return explicitTopic;
  if (classifyEffect(path) === "restart") return undefined;

  const camMatch = path.match(/^cameras\.([^.]+)(?:\.([^.]+))?(?:\.([^.]+))?/);
  if (camMatch) {
    const [, cam, section, sub] = camMatch;
    if (!section) return `config/cameras/${cam}/add`;
    if (section === "friendly_name") return `config/cameras/${cam}/refresh`;
    if (section === "onvif" && sub === "autotracking") {
      return `config/cameras/${cam}/autotracking`;
    }
    if (section === "objects" && sub === "genai") {
      return `config/cameras/${cam}/object_genai`;
    }
    if (section === "review" && sub === "genai") {
      return `config/cameras/${cam}/review_genai`;
    }
    return BACKEND_CAMERA_UPDATE_ENUMS.has(section)
      ? `config/cameras/${cam}/${section}`
      : undefined;
  }

  if (/^logger(\.|$)/.test(path)) return "config/logger";
  if (path === "database.pool.hnsw_ef_search") return "config/database/pool";
  if (/^semantic_search(\.|$)/.test(path)) return "config/semantic_search";
  if (/^telemetry(\.|$)/.test(path)) return "config/telemetry";
  if (/^ui(\.|$)/.test(path)) return "config/ui";
  if (/^auth\.roles(\.|$)/.test(path)) return "config/auth";
  if (/^birdseye(\.|$)/.test(path)) return "config/birdseye";
  if (/^genai(\.|$)/.test(path)) return "config/genai";
  if (/^notifications(\.|$)/.test(path)) return "config/notifications";
  if (/^face_recognition(\.|$)/.test(path)) return "config/face_recognition";
  if (/^lpr(\.|$)/.test(path)) return "config/lpr";
  if (/^profiles(\.|$)/.test(path)) return undefined;

  const root = path.split(".")[0];
  if (root && GLOBAL_WILDCARD_CAMERA_SECTIONS.has(root)) {
    return `config/cameras/*/${root}`;
  }
  return undefined;
}

/** Summarizes heaviest impact + affected camera list for section headers & save bar. */
export function summarizeEffects(paths: readonly string[]): {
  heaviest: EffectTier;
  restartCount: number;
  reconnectCameras: string[];
} {
  let restartCount = 0;
  let hasReconnect = false;
  const reconnectSet = new Set<string>();

  for (const path of paths) {
    const tier = classifyEffect(path);
    if (tier === "restart") {
      restartCount += 1;
    } else if (tier === "reconnect") {
      hasReconnect = true;
      const match = path.match(/^cameras\.([^.]+)/);
      if (match) reconnectSet.add(match[1]);
    }
  }

  const heaviest: EffectTier =
    restartCount > 0 ? "restart" : hasReconnect ? "reconnect" : "immediate";

  return {
    heaviest,
    restartCount,
    reconnectCameras: Array.from(reconnectSet),
  };
}
