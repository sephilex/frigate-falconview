import {
  AxiosError,
  AxiosHeaders,
  type InternalAxiosRequestConfig,
} from "axios";
import { describe, expect, it } from "vitest";
import enAlerts from "../../../public/locales/en/fv/alerts.json";
import zhAlerts from "../../../public/locales/zh-CN/fv/alerts.json";
import {
  extractCameraZones,
  formatDeliveryTimestamp,
  formatMuteUntil,
  parseValidationDetail,
} from "./api";

function makeAxiosError(status: number, data: unknown): AxiosError {
  const config = { headers: new AxiosHeaders() } as InternalAxiosRequestConfig;
  return new AxiosError(`HTTP ${status}`, "ERR_BAD_REQUEST", config, null, {
    data,
    status,
    statusText: String(status),
    headers: new AxiosHeaders(),
    config,
  });
}

function collectLeaves(
  obj: Record<string, unknown>,
  prefix = "",
): Array<[string, string]> {
  const out: Array<[string, string]> = [];
  for (const [key, value] of Object.entries(obj)) {
    const path = prefix ? `${prefix}.${key}` : key;
    if (value && typeof value === "object" && !Array.isArray(value)) {
      out.push(...collectLeaves(value as Record<string, unknown>, path));
    } else {
      out.push([path, String(value)]);
    }
  }
  return out.sort(([a], [b]) => a.localeCompare(b));
}

describe("alerts i18n parity and hygiene", () => {
  it("keeps identical en and zh-CN keys without U+2014 em dashes", () => {
    const enLeaves = collectLeaves(enAlerts);
    const zhLeaves = collectLeaves(zhAlerts);
    expect(enLeaves.map(([k]) => k)).toEqual(zhLeaves.map(([k]) => k));
    for (const [key, val] of [...enLeaves, ...zhLeaves]) {
      expect(val.trim().length, `empty value for ${key}`).toBeGreaterThan(0);
      expect(val, `U+2014 found in ${key}`).not.toContain("\u2014");
    }
  });
});

describe("parseValidationDetail", () => {
  it("maps channel config loc paths onto config field names", () => {
    const err = makeAxiosError(422, {
      detail: [
        {
          type: "int_type",
          loc: ["body", "config", "smtp_port"],
          msg: "Input should be a valid integer",
        },
        {
          type: "value_error",
          loc: ["body", "config", "to_addrs", 0],
          msg: "must be an email address",
        },
        {
          type: "string_too_short",
          loc: ["body", "name"],
          msg: "must not be empty",
        },
      ],
    });
    expect(parseValidationDetail(err, { stripConfigPrefix: true })).toEqual({
      fieldErrors: {
        smtp_port: "Input should be a valid integer",
        to_addrs: "must be an email address",
        name: "must not be empty",
      },
      formError: null,
    });
  });

  it("maps rule loc paths and body-level errors", () => {
    const err = makeAxiosError(422, {
      detail: [
        {
          type: "value_error",
          loc: ["body", "time_from"],
          msg: "must be between 00:00 and 23:59",
        },
        {
          type: "value_error",
          loc: ["body"],
          msg: "Invalid rule configuration",
        },
      ],
    });
    expect(parseValidationDetail(err)).toEqual({
      fieldErrors: {
        time_from: "must be between 00:00 and 23:59",
      },
      formError: "Invalid rule configuration",
    });
  });
});

describe("extractCameraZones", () => {
  const cameras = {
    front_door: { zones: { porch: {}, driveway: {} } },
    garage: { zones: { bay: {} } },
  };

  it("extracts sorted unique zones from selected cameras", () => {
    expect(
      extractCameraZones(cameras, ["front_door"], ["front_door", "garage"]),
    ).toEqual(["driveway", "porch"]);
  });

  it("falls back to all cameras when none are selected", () => {
    expect(extractCameraZones(cameras, [], ["front_door", "garage"])).toEqual([
      "bay",
      "driveway",
      "porch",
    ]);
  });
});

describe("timestamp formatting", () => {
  it("formats mute end timestamp with 24h time and adds date across days", () => {
    const base = Date.UTC(2026, 5, 1, 10, 0, 0) / 1000;
    const sameDay = Date.UTC(2026, 5, 1, 11, 15, 30) / 1000;
    const nextDay = Date.UTC(2026, 5, 2, 10, 0, 0) / 1000;

    expect(
      formatMuteUntil(sameDay, {
        timeZone: "UTC",
        timeFormat: "24hour",
        nowSeconds: base,
      }),
    ).toBe("11:15:30");

    const nextStr = formatMuteUntil(nextDay, {
      timeZone: "UTC",
      timeFormat: "24hour",
      nowSeconds: base,
    });
    expect(nextStr).toContain("10:00:00");
    expect(nextStr.length).toBeGreaterThan("10:00:00".length);
  });

  it("formats delivery timestamp in configured timezone", () => {
    const ts = Date.UTC(2026, 5, 1, 14, 5, 9) / 1000;
    const formatted = formatDeliveryTimestamp(ts, {
      timeZone: "UTC",
      timeFormat: "24hour",
    });
    expect(formatted).toContain("14:05:09");
  });
});
