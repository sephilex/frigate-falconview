import { describe, expect, it } from "vitest";
import {
  buildHealthRows,
  extractPrimaryGpuNpuLoad,
  extractPrimaryTemperature,
  formatBytes,
  formatMiB,
  parseLogLine,
  redactStreamUrl,
  resolveCameraStorage,
  stripAnsi,
} from "./format";

describe("system formatting & compatibility helpers", () => {
  it("formats bytes and MiB accurately", () => {
    expect(formatBytes(null)).toBe("-");
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(5 * 1024 * 1024)).toBe("5.00 MB");
    expect(formatMiB(2048)).toBe("2.00 GB");
  });

  it("strips ANSI SGR escape sequences and parses frigate/go2rtc log lines", () => {
    const ansiLine =
      "\u001b[0;93m2026-12-13 10:12:03.123  [WARNING] frigate.video : stalled frame\u001b[0m";
    expect(stripAnsi(ansiLine)).toBe(
      "2026-12-13 10:12:03.123  [WARNING] frigate.video : stalled frame",
    );
    const parsed = parseLogLine(ansiLine, 1);
    expect(parsed.timestamp).toBe("2026-12-13 10:12:03.123");
    expect(parsed.severity).toBe("warning");
    expect(parsed.source).toBe("frigate.video");
    expect(parsed.message).toBe("stalled frame");

    const go2rtc = parseLogLine(
      "10:15:00.001 ERR [rtsp] connection refused",
      2,
    );
    expect(go2rtc.severity).toBe("error");
    expect(go2rtc.source).toBe("go2rtc");

    const fnosBracketed = parseLogLine(
      "2026-12-14 15:42:34.354005361  [2026-12-14 15:42:34] frigate.record.maintainer      WARNING : Invalid segment",
      3,
    );
    expect(fnosBracketed.timestamp).toBe("2026-12-14 15:42:34");
    expect(fnosBracketed.source).toBe("frigate.record.maintainer");
    expect(fnosBracketed.severity).toBe("warning");
    expect(fnosBracketed.message).toBe("Invalid segment");

    const openCvLine = parseLogLine(
      "2026-12-14 15:42:34.325471599  [ WARN:0@54016.927] global cap.cpp:175 open VIDEOIO",
      4,
    );
    expect(openCvLine.timestamp).toBe("2026-12-14 15:42:34");
    expect(openCvLine.severity).toBe("warning");

    const go2rtcCredLine = parseLogLine(
      '20:11:44.142 WRN github.com/AlexxIT/go2rtc/internal/streams/producer.go:170 > error="start from CONN state" url=rtsp://admin:supersecret@10.1.2.31:554/stream1',
      5,
    );
    expect(go2rtcCredLine.message).not.toContain("supersecret");
    expect(go2rtcCredLine.message).toContain("rtsp://***:***@10.1.2.31:554");
    expect(go2rtcCredLine.raw).not.toContain("supersecret");
  });

  it("normalizes placeholder dash percents safely", async () => {
    const { formatPercent } = await import("./format");
    expect(formatPercent("-")).toBe("-");
    expect(formatPercent("-%")).toBe("-");
    expect(formatPercent("4.3%")).toBe("4.3%");
    expect(formatPercent(22)).toBe("22.0%");
  });

  it("matches /api/recordings/storage by both slug and friendly_name", () => {
    const map = {
      前左: { usage: 1200, bandwidth: 45.2, usage_percent: 12.5 },
      garage: { usage: 800, bandwidth: 20, usage_percent: 8.3 },
    };
    expect(resolveCameraStorage(map, "qian_zuo", "前左")?.usage).toBe(1200);
    expect(resolveCameraStorage(map, "garage", "Garage")?.usage).toBe(800);
    expect(resolveCameraStorage(map, "unknown", null)).toBeNull();
  });

  it("extracts Rockchip GPU temperature when service.temperatures is absent", () => {
    const stats = {
      service: { temperatures: null },
      gpu_usages: {
        rockchip: { vendor: "rockchip", gpu: "18%", mem: "12%", temp: 54 },
      },
    };
    expect(extractPrimaryTemperature(stats)).toBe(54);
    expect(extractPrimaryGpuNpuLoad(stats)).toEqual({
      label: "rockchip",
      percent: 18,
      temp: 54,
    });
  });

  it("redacts stream URLs with embedded credentials", () => {
    expect(
      redactStreamUrl("rtsp://admin:secret123@192.168.1.50:554/h264"),
    ).toBe("rtsp://***:***@192.168.1.50:554/h264");
    expect(redactStreamUrl("rtsp://admin:p@ss@10.0.0.1/live")).toBe(
      "rtsp://***:***@10.0.0.1/live",
    );
    expect(redactStreamUrl("rtsp://admin:p/ss@10.0.0.1/live")).toBe(
      "rtsp://***:***@10.0.0.1/live",
    );
    expect(redactStreamUrl("rtsp://admin:pa#ss@10.0.0.1/live")).toBe(
      "rtsp://***:***@10.0.0.1/live",
    );
    expect(redactStreamUrl("rtsp://admin:pa?ss@10.0.0.1/live")).toBe(
      "rtsp://***:***@10.0.0.1/live",
    );
    expect(redactStreamUrl("rtsp://admin:p'ss@10.0.0.1/live")).toBe(
      "rtsp://***:***@10.0.0.1/live",
    );
    expect(
      redactStreamUrl("rtsp://admin:pa?ss@10.0.0.1/live?email=a@b.com"),
    ).toBe("rtsp://***:***@10.0.0.1/live?email=a@b.com");
    expect(redactStreamUrl("http://admin:p/ss@10.0.0.1/snap.jpg")).toBe(
      "http://***:***@10.0.0.1/snap.jpg",
    );
    expect(
      redactStreamUrl("http://10.0.0.1/snap?user=admin&password=secret&ch=1"),
    ).toBe("http://10.0.0.1/snap?user=*&password=*&ch=1");
    expect(
      redactStreamUrl("http://10.0.0.1/snap?user=a@b.com&password=secret"),
    ).toBe("http://10.0.0.1/snap?user=*&password=*");
    expect(
      redactStreamUrl("http://10.0.0.1/snap?password=secret&user=admin"),
    ).toBe("http://10.0.0.1/snap?password=*&user=*");
    expect(redactStreamUrl("http://10.0.0.1/snap?pwd=secret")).toBe(
      "http://10.0.0.1/snap?pwd=*",
    );
    expect(redactStreamUrl("http://10.0.0.1:8080/api?email=a@b.com")).toBe(
      "http://10.0.0.1:8080/api?email=a@b.com",
    );
    expect(redactStreamUrl("http://10.0.0.1:8080/users/a@b.com")).toBe(
      "http://10.0.0.1:8080/users/a@b.com",
    );
    expect(redactStreamUrl("rtsp://10.0.0.1:554/live?email=a@b.com")).toBe(
      "rtsp://10.0.0.1:554/live?email=a@b.com",
    );
  });

  it("ranks anomalies above healthy checks and marks missing telemetry unavailable", () => {
    const rows = buildHealthRows(
      {
        cameras: {
          front_door: { camera_fps: 0 },
          garage: { camera_fps: 15 },
        },
        detectors: { coral: { inference_speed: 12 } },
        service: {
          storage: {
            "/media/frigate/recordings": { free: 50000, total: 100000 },
          },
        },
      },
      undefined,
      true,
      {
        cameras: {
          front_door: { enabled: true },
          garage: { enabled: true },
        },
      },
    );
    expect(rows[0].id).toBe("cameras");
    expect(rows[0].severity).toBe("attention");
    expect(rows.find((r) => r.id === "database")?.severity).toBe("unavailable");
  });

  it("marks null PG/SQLite database metrics and missing storage unavailable rather than fabricating zero", () => {
    const pgNullRows = buildHealthRows(
      { detectors: { coral: {} } },
      {
        database: {
          engine: "postgresql",
          postgresql: {
            in_use_connections: null as unknown as number,
            max_connections: null as unknown as number,
          },
        },
      },
      false,
      { cameras: {} },
    );
    expect(pgNullRows.find((r) => r.id === "database")?.severity).toBe(
      "unavailable",
    );
    expect(pgNullRows.find((r) => r.id === "detectors")?.severity).toBe(
      "unavailable",
    );
    expect(pgNullRows.find((r) => r.id === "storage")?.severity).toBe(
      "unavailable",
    );

    const sqliteNullRows = buildHealthRows(
      undefined,
      {
        database: {
          engine: "sqlite",
          sqlite: { freelist_ratio: null as unknown as number },
        },
      },
      false,
      { cameras: {} },
    );
    expect(sqliteNullRows.find((r) => r.id === "database")?.severity).toBe(
      "unavailable",
    );

    const memNoIdleRows = buildHealthRows(
      undefined,
      {
        memory: {
          semantic_text_model: {
            enabled: true,
            loaded: true,
            idle_seconds: null as unknown as number,
          },
        },
      },
      false,
      { cameras: {} },
    );
    const memRow = memNoIdleRows.find((r) => r.id === "memory");
    expect(memRow?.severity).toBe("ok");
    expect(memRow?.summaryKey).toBe("health.items.memory.loadedNoIdle");
    expect(memRow?.summaryParams).toBeUndefined();
  });
});
