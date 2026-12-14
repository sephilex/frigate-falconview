import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { installFakeApi, type FakeApi } from "@/test/fakeApi";
import {
  MASKED_CREDENTIAL_PLACEHOLDER,
  REDACTED_CREDENTIAL_SENTINEL,
  buildConfigSetBatches,
  commitConfigBatches,
  containsRedactedCredential,
  formatCoordinateString,
  hasMaskedStreamCredentials,
  hasPixelCoordinates,
  parseCoordinateString,
  resolveInheritance,
} from "./configOps";
import {
  BACKEND_CAMERA_UPDATE_ENUMS,
  BACKEND_GLOBAL_SUBSCRIBER_TOPICS,
  classifyEffect,
  resolveUpdateTopic,
  summarizeEffects,
} from "./effectMeta";

let api: FakeApi | null = null;

afterEach(() => {
  api?.restore();
  api = null;
});

describe("Zero-YAML Settings effect classification & batching", () => {
  it("classifies Immediate, Camera Reconnect, and Restart Required accurately", () => {
    // Verified global subscribers & non-ffmpeg camera hot-reload topics
    expect(classifyEffect("logger.default")).toBe("immediate");
    expect(classifyEffect("database.pool.hnsw_ef_search")).toBe("immediate");
    expect(classifyEffect("semantic_search.text_model_idle_unload")).toBe(
      "immediate",
    );
    expect(classifyEffect("telemetry.version_check")).toBe("immediate");
    expect(classifyEffect("ui.timezone")).toBe("immediate");
    expect(classifyEffect("cameras.front_door.zones")).toBe("immediate");
    expect(classifyEffect("cameras.front_door.motion.threshold")).toBe(
      "immediate",
    );
    expect(classifyEffect("cameras.front_door.objects.genai.enabled")).toBe(
      "immediate",
    );
    expect(classifyEffect("cameras.front_door.review.genai.enabled")).toBe(
      "immediate",
    );
    expect(classifyEffect("auth.roles.custom")).toBe("immediate");
    expect(classifyEffect("profiles.night")).toBe("immediate");
    expect(classifyEffect("snapshots.enabled")).toBe("immediate");
    expect(classifyEffect("review.alerts.labels")).toBe("immediate");
    expect(classifyEffect("objects.track")).toBe("immediate");
    expect(classifyEffect("motion.threshold")).toBe("immediate");
    expect(classifyEffect("audio.enabled")).toBe("immediate");
    expect(classifyEffect("detect.enabled")).toBe("immediate");
    expect(classifyEffect("timestamp_style.enabled")).toBe("immediate");

    // Brief camera reconnect (per-camera AND global record/ffmpeg)
    expect(classifyEffect("cameras.front_door.enabled")).toBe("reconnect");
    expect(classifyEffect("cameras.front_door.ffmpeg.inputs")).toBe(
      "reconnect",
    );
    expect(classifyEffect("cameras.front_door.record.continuous.days")).toBe(
      "reconnect",
    );
    expect(classifyEffect("record.enabled")).toBe("reconnect");
    expect(classifyEffect("record.continuous.days")).toBe("reconnect");
    expect(classifyEffect("ffmpeg.hwaccel_args")).toBe("reconnect");

    // Restart required (including proxy and unsupported camera sections)
    expect(classifyEffect("cameras.front_door.detect.fps")).toBe("restart");
    expect(classifyEffect("cameras.front_door.motion.frame_height")).toBe(
      "restart",
    );
    expect(classifyEffect("cameras.front_door.genai.enabled")).toBe("restart");
    expect(
      classifyEffect("cameras.front_door.profiles.night.motion.threshold"),
    ).toBe("restart");
    expect(classifyEffect("detect.fps")).toBe("restart");
    expect(classifyEffect("database.engine")).toBe("restart");
    expect(classifyEffect("networking.listen.external")).toBe("restart");
    expect(classifyEffect("tls.enabled")).toBe("restart");
    expect(classifyEffect("proxy.default_role")).toBe("restart");
    expect(classifyEffect("proxy.auth_secret")).toBe("restart");
    expect(classifyEffect("ui.unit_system")).toBe("restart");
  });

  it("maps every non-restart topic to a verified backend subscriber or wildcard enum", () => {
    const samplePaths = [
      "logger.default",
      "database.pool.hnsw_ef_search",
      "semantic_search.enabled",
      "semantic_search.text_model_idle_unload",
      "telemetry.version_check",
      "telemetry.stats.network_bandwidth",
      "ui.timezone",
      "ui.time_format",
      "auth.roles.viewer",
      "birdseye.mode",
      "genai.deepseek.model",
      "notifications.enabled",
      "face_recognition.min_area",
      "lpr.enabled",
      "profiles.night",
      "record.enabled",
      "record.continuous.days",
      "ffmpeg.hwaccel_args",
      "snapshots.enabled",
      "review.alerts.labels",
      "objects.track",
      "motion.threshold",
      "audio.enabled",
      "detect.enabled",
      "timestamp_style.enabled",
      "cameras.front_door",
      "cameras.front_door.enabled",
      "cameras.front_door.friendly_name",
      "cameras.front_door.ffmpeg.inputs",
      "cameras.front_door.record.enabled",
      "cameras.front_door.snapshots.enabled",
      "cameras.front_door.review.alerts.labels",
      "cameras.front_door.objects.track",
      "cameras.front_door.objects.genai.enabled",
      "cameras.front_door.review.genai.enabled",
      "cameras.front_door.motion.threshold",
      "cameras.front_door.motion.mask.street.coordinates",
      "cameras.front_door.objects.mask.roof.enabled",
      "cameras.front_door.zones.porch.coordinates",
      "cameras.front_door.detect.annotation_offset",
      "cameras.front_door.audio.enabled",
      "cameras.front_door.audio_transcription.enabled",
      "cameras.front_door.face_recognition.min_area",
      "cameras.front_door.lpr.enhancement",
      "cameras.front_door.semantic_search.triggers.t1.threshold",
      "cameras.front_door.birdseye.mode",
      "cameras.front_door.mqtt.timestamp",
      "cameras.front_door.timestamp_style.format",
      "cameras.front_door.notifications.enabled",
      "cameras.front_door.onvif.host",
      "cameras.front_door.onvif.autotracking.enabled",
      "cameras.front_door.live.streams.main",
      "cameras.front_door.ui.dashboard",
      "cameras.front_door.genai.enabled",
      "cameras.front_door.profiles.night.motion.threshold",
      "proxy.default_role",
      "detect.fps",
    ];

    for (const p of samplePaths) {
      const tier = classifyEffect(p);
      const topic = resolveUpdateTopic(p);
      if (tier === "restart") {
        expect(topic).toBeUndefined();
        continue;
      }
      if (p.startsWith("profiles.")) {
        expect(topic).toBeUndefined();
        continue;
      }
      expect(topic).toBeDefined();
      const camMatch = topic!.match(/^config\/cameras\/(?:\*|[^/]+)\/([^/]+)$/);
      if (camMatch) {
        expect(BACKEND_CAMERA_UPDATE_ENUMS.has(camMatch[1])).toBe(true);
      } else {
        expect(BACKEND_GLOBAL_SUBSCRIBER_TOPICS.has(topic!)).toBe(true);
      }
    }

    expect(resolveUpdateTopic("record.continuous.days")).toBe(
      "config/cameras/*/record",
    );
    expect(resolveUpdateTopic("ffmpeg.hwaccel_args")).toBe(
      "config/cameras/*/ffmpeg",
    );
    expect(resolveUpdateTopic("snapshots.quality")).toBe(
      "config/cameras/*/snapshots",
    );
    expect(resolveUpdateTopic("motion.threshold")).toBe(
      "config/cameras/*/motion",
    );
    expect(resolveUpdateTopic("detect.enabled")).toBe(
      "config/cameras/*/detect",
    );

    // Ensure every backend camera update enum value can be emitted and matched
    const coveredCamEnums = new Set<string>();
    for (const p of samplePaths) {
      const topic = resolveUpdateTopic(p);
      const m = topic?.match(/^config\/cameras\/front_door\/([^/]+)$/);
      if (m) coveredCamEnums.add(m[1]);
    }
    expect(coveredCamEnums).toContain("ffmpeg");
    expect(coveredCamEnums).toContain("record");
    expect(coveredCamEnums).toContain("autotracking");
    expect(coveredCamEnums).toContain("object_genai");
    expect(coveredCamEnums).toContain("review_genai");
    expect(
      BACKEND_CAMERA_UPDATE_ENUMS.size - coveredCamEnums.size,
    ).toBeLessThanOrEqual(2);
    // "remove" is dispatched explicitly on camera deletion
    expect(
      resolveUpdateTopic(
        "cameras.front_door",
        "config/cameras/front_door/remove",
      ),
    ).toBe("config/cameras/front_door/remove");

    // Bidirectional parity check against backend CameraConfigUpdateEnum (runs in PR and release CI)
    const updaterPath = [
      resolve(process.cwd(), "../frigate/config/camera/updater.py"),
      resolve(process.cwd(), "frigate/config/camera/updater.py"),
    ].find((p) => existsSync(p));
    expect(updaterPath).toBeDefined();
    const updaterSource = readFileSync(updaterPath!, "utf-8");
    const enumBlock = updaterSource.match(
      /class CameraConfigUpdateEnum\([^)]*\):([\s\S]*?)(?:\r?\n@|\r?\nclass |\r?\ndef |$)/,
    )?.[1];
    expect(enumBlock).toBeDefined();
    const backendEnums = new Set(
      Array.from(
        enumBlock!.matchAll(/^\s+[a-z_]+\s*=\s*"([^"]+)"/gm),
        (m) => m[1],
      ),
    );
    expect(backendEnums.size).toBeGreaterThan(0);
    expect(BACKEND_CAMERA_UPDATE_ENUMS).toEqual(backendEnums);
  });

  it("groups batches by (requires_restart, update_topic) cleanly", () => {
    const batches = buildConfigSetBatches([
      { path: "logger.default", previousValue: "info", nextValue: "debug" },
      {
        path: "database.pool.hnsw_ef_search",
        previousValue: 40,
        nextValue: 80,
      },
      { path: "detect.fps", previousValue: 5, nextValue: 10 },
      {
        path: "mqtt.password",
        previousValue: REDACTED_CREDENTIAL_SENTINEL,
        nextValue: REDACTED_CREDENTIAL_SENTINEL,
      },
      {
        path: "proxy.auth_secret",
        previousValue: MASKED_CREDENTIAL_PLACEHOLDER,
        nextValue: MASKED_CREDENTIAL_PLACEHOLDER,
      },
      {
        path: "cameras.front_door.friendly_name",
        previousValue: "Front door",
        nextValue: MASKED_CREDENTIAL_PLACEHOLDER,
      },
    ]);

    expect(batches).toHaveLength(4);
    expect(batches[0].requires_restart).toBe(0);
    expect(batches[0].update_topic).toBe("config/logger");
    expect(batches[1].requires_restart).toBe(0);
    expect(batches[1].update_topic).toBe("config/database/pool");
    expect(batches[2].requires_restart).toBe(1);
    expect(batches[2].update_topic).toBeUndefined();
    expect(batches[3].requires_restart).toBe(0);
    expect(batches[3].paths).toEqual(["cameras.front_door.friendly_name"]);
  });

  it("summarizes heaviest effect tier for both camera and global reconnect items", () => {
    const res = summarizeEffects([
      "logger.default",
      "cameras.front_door.record.enabled",
      "cameras.garage.ffmpeg.hwaccel_args",
    ]);
    expect(res.heaviest).toBe("reconnect");
    expect(res.reconnectCameras).toEqual(["front_door", "garage"]);

    const globalReconnect = summarizeEffects(["record.enabled"]);
    expect(globalReconnect.heaviest).toBe("reconnect");
    expect(globalReconnect.reconnectCameras).toEqual([]);
  });

  it("handles 503 lock contention, partial failures, and excludes redacted secrets and masked URLs from undo", async () => {
    let callIdx = 0;
    api = installFakeApi({
      "PUT config/set": () => {
        callIdx += 1;
        if (callIdx <= 3) return { status: 200, data: { success: true } };
        return {
          status: 503,
          data: { success: false, message: "Config locked" },
        };
      },
    });

    const result = await commitConfigBatches([
      { path: "logger.default", previousValue: "info", nextValue: "debug" },
      {
        path: "cameras.front_door.onvif.password",
        previousValue: REDACTED_CREDENTIAL_SENTINEL,
        nextValue: "new-secret",
      },
      {
        path: "cameras.front_door.ffmpeg.inputs",
        previousValue: [
          {
            path: "rtsp://*:*@192.168.1.10:554/stream",
            roles: ["detect"],
          },
        ],
        nextValue: [
          {
            path: "rtsp://admin:newpw@192.168.1.10:554/stream",
            roles: ["detect"],
          },
        ],
      },
      { path: "detect.fps", previousValue: 5, nextValue: 10 },
    ]);

    expect(result.succeededPaths).toEqual([
      "logger.default",
      "cameras.front_door.onvif.password",
      "cameras.front_door.ffmpeg.inputs",
    ]);
    expect(result.skippedCredentialUndoCount).toBe(2);
    expect(result.undoPatches).toHaveLength(1);
    expect(result.undoPatches[0].path).toBe("logger.default");
    expect(result.lockContention503).toBe(true);
    expect(result.failedErrors["detect.fps"]).toBe("Config locked");
  });

  it("detects masked camera URLs, legacy pixel coords, and handles inheritance cleanly", () => {
    expect(
      hasMaskedStreamCredentials("rtsp://*:*@192.168.1.10:554/stream"),
    ).toBe(true);
    expect(
      hasMaskedStreamCredentials("http://192.168.1.10/flv?user=*&password=*"),
    ).toBe(true);
    expect(
      hasMaskedStreamCredentials("rtsp://admin:pass@192.168.1.10:554/stream"),
    ).toBe(false);
    expect(
      containsRedactedCredential([{ path: "rtsp://*:*@192.168.1.10/main" }]),
    ).toBe(true);
    expect(containsRedactedCredential("__FRIGATE_SAVED_CREDENTIAL__")).toBe(
      true,
    );
    expect(
      containsRedactedCredential(
        "postgresql://frigate:*****@postgres:5432/frigate",
      ),
    ).toBe(true);
    expect(containsRedactedCredential([{ path: "rtsp://admin:pw@h/m" }])).toBe(
      false,
    );

    expect(resolveInheritance(undefined, 30)).toBe("inherited");
    expect(resolveInheritance(30, 30)).toBe("inherited");
    expect(resolveInheritance(14, 30)).toBe("overridden");
    expect(resolveInheritance(14, 30, 7)).toBe("profile");

    const pts = parseCoordinateString("0.1,0.2,0.8,0.2,0.8,0.9");
    expect(pts).toEqual([
      [0.1, 0.2],
      [0.8, 0.2],
      [0.8, 0.9],
    ]);
    expect(formatCoordinateString(pts)).toBe(
      "0.100,0.200,0.800,0.200,0.800,0.900",
    );

    expect(hasPixelCoordinates("640,360,1280,720")).toBe(true);
    expect(hasPixelCoordinates("0.5,0.5,1.0,1.0")).toBe(false);
    expect(parseCoordinateString("640,360,1280,720")).toEqual([]);
    expect(
      parseCoordinateString("640,360,1280,720", { width: 1280, height: 720 }),
    ).toEqual([
      [0.5, 0.5],
      [1, 1],
    ]);
  });
});
