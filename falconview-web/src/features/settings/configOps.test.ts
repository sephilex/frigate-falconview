import { afterEach, describe, expect, it } from "vitest";
import { installFakeApi, type FakeApi } from "@/test/fakeApi";
import {
  REDACTED_CREDENTIAL_SENTINEL,
  buildConfigSetBatches,
  commitConfigBatches,
  formatCoordinateString,
  parseCoordinateString,
  resolveInheritance,
} from "./configOps";
import {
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
    // Immediate (B3a hot-reloaded globals + non-ffmpeg camera settings)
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
    expect(classifyEffect("auth.roles.custom")).toBe("immediate");

    // Brief camera reconnect
    expect(classifyEffect("cameras.front_door.enabled")).toBe("reconnect");
    expect(classifyEffect("cameras.front_door.ffmpeg.inputs")).toBe(
      "reconnect",
    );
    expect(classifyEffect("cameras.front_door.record.continuous.days")).toBe(
      "reconnect",
    );

    // Restart required
    expect(classifyEffect("cameras.front_door.detect.fps")).toBe("restart");
    expect(classifyEffect("cameras.front_door.motion.frame_height")).toBe(
      "restart",
    );
    expect(classifyEffect("detect.fps")).toBe("restart");
    expect(classifyEffect("database.engine")).toBe("restart");
    expect(classifyEffect("networking.listen.external")).toBe("restart");
    expect(classifyEffect("tls.enabled")).toBe("restart");
    expect(classifyEffect("ui.unit_system")).toBe("restart");
  });

  it("resolves backend update_topic accurately and groups batches cleanly", () => {
    expect(resolveUpdateTopic("logger.default")).toBe("config/logger");
    expect(resolveUpdateTopic("database.pool.hnsw_ef_search")).toBe(
      "config/database/pool",
    );
    expect(
      resolveUpdateTopic("cameras.front_door.zones.porch.coordinates"),
    ).toBe("config/cameras/front_door/zones");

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
    ]);

    expect(batches).toHaveLength(3);
    expect(batches[0].requires_restart).toBe(0);
    expect(batches[0].update_topic).toBe("config/logger");
    expect(batches[1].requires_restart).toBe(0);
    expect(batches[1].update_topic).toBe("config/database/pool");
    expect(batches[2].requires_restart).toBe(1);
    expect(batches[2].update_topic).toBeUndefined();
  });

  it("summarizes heaviest effect tier and affected reconnect cameras", () => {
    const res = summarizeEffects([
      "logger.default",
      "cameras.front_door.record.enabled",
      "cameras.garage.ffmpeg.hwaccel_args",
    ]);
    expect(res.heaviest).toBe("reconnect");
    expect(res.reconnectCameras).toEqual(["front_door", "garage"]);
  });

  it("handles 503 lock contention and partial failures without dropping unsaved items", async () => {
    let callIdx = 0;
    api = installFakeApi({
      "PUT config/set": () => {
        callIdx += 1;
        if (callIdx === 1) return { status: 200, data: { success: true } };
        return {
          status: 503,
          data: { success: false, message: "Config locked" },
        };
      },
    });

    const result = await commitConfigBatches([
      { path: "logger.default", previousValue: "info", nextValue: "debug" },
      { path: "detect.fps", previousValue: 5, nextValue: 10 },
    ]);

    expect(result.succeededPaths).toEqual(["logger.default"]);
    expect(result.lockContention503).toBe(true);
    expect(result.failedErrors["detect.fps"]).toBe("Config locked");
  });

  it("resolves inheritance and normalized polygon coordinates cleanly", () => {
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
  });
});
