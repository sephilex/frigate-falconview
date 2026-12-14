/**
 * Three-tier configuration reload classifier (DESIGN.md section 6.7 & 12).
 *
 * Strictly reflects verified backend reload behavior:
 *  - immediate: B3a Tier-2 hot-reloaded globals + non-ffmpeg camera hot-reload topics
 *  - reconnect: camera enable/disable, ffmpeg inputs/args, record, camera add/remove
 *  - restart: detect fps/width/height/tracking, motion.frame_height, hardware/model/
 *             detector/networking/tls/mqtt broker/auth params/ai model params/db engine
 */
import type { EffectTier } from "./types";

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
  "genai",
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
  /^record(\.|$)/,
  /^objects(\.|$)/,
  /^timestamp_style(\.|$)/,
  /^notifications(\.|$)/,
  /^proxy(\.|$)/,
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
    if (section === "profiles") {
      const profileSub = path.split(".")[3];
      if (profileSub && CAMERA_IMMEDIATE_SECTIONS.has(profileSub)) {
        return "immediate";
      }
      return "restart";
    }
    if (CAMERA_IMMEDIATE_SECTIONS.has(section)) {
      return "immediate";
    }
    return "restart";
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
  if (/^ffmpeg(\.|$)/.test(path)) return "immediate";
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
    if (section === "ffmpeg" || section === "record" || section === "enabled") {
      return `config/cameras/${cam}/${section}`;
    }
    if (section === "onvif" && sub === "autotracking") {
      return `config/cameras/${cam}/autotracking`;
    }
    if (section === "object_genai") return `config/cameras/${cam}/object_genai`;
    if (section === "review_genai") return `config/cameras/${cam}/review_genai`;
    return `config/cameras/${cam}/${section}`;
  }

  if (/^logger(\.|$)/.test(path)) return "config/logger";
  if (path === "database.pool.hnsw_ef_search") return "config/database/pool";
  if (/^semantic_search(\.|$)/.test(path)) return "config/semantic_search";
  if (/^telemetry(\.|$)/.test(path)) return "config/telemetry";
  if (/^ui(\.|$)/.test(path)) return "config/ui";
  if (/^auth\.roles(\.|$)/.test(path)) return "config/auth";
  if (/^birdseye(\.|$)/.test(path)) return "config/birdseye";

  const root = path.split(".")[0];
  return root ? `config/${root}` : undefined;
}

/** Summarizes heaviest impact + affected camera list for section headers & save bar. */
export function summarizeEffects(paths: readonly string[]): {
  heaviest: EffectTier;
  restartCount: number;
  reconnectCameras: string[];
} {
  let restartCount = 0;
  const reconnectSet = new Set<string>();

  for (const path of paths) {
    const tier = classifyEffect(path);
    if (tier === "restart") {
      restartCount += 1;
    } else if (tier === "reconnect") {
      const match = path.match(/^cameras\.([^.]+)/);
      if (match) reconnectSet.add(match[1]);
    }
  }

  const heaviest: EffectTier =
    restartCount > 0
      ? "restart"
      : reconnectSet.size > 0
        ? "reconnect"
        : "immediate";

  return {
    heaviest,
    restartCount,
    reconnectCameras: Array.from(reconnectSet),
  };
}
