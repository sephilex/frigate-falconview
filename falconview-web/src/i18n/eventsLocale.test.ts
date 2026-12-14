import { describe, expect, it } from "vitest";
import enEvents from "../../public/locales/en/fv/events.json";
import zhEvents from "../../public/locales/zh-CN/fv/events.json";

function collectLeafEntries(
  obj: Record<string, unknown>,
  prefix = "",
): Array<[string, string]> {
  const out: Array<[string, string]> = [];
  for (const [key, value] of Object.entries(obj)) {
    const path = prefix ? `${prefix}.${key}` : key;
    if (typeof value === "string") {
      out.push([path, value]);
    } else if (Array.isArray(value)) {
      value.forEach((item, idx) => {
        out.push([`${path}[${idx}]`, String(item)]);
      });
    } else if (value && typeof value === "object") {
      out.push(...collectLeafEntries(value as Record<string, unknown>, path));
    }
  }
  return out;
}

describe("fv/events locale parity", () => {
  it("has identical keys, non-empty values, and zero Unicode em dashes across en and zh-CN", () => {
    const enEntries = collectLeafEntries(enEvents as Record<string, unknown>);
    const zhEntries = collectLeafEntries(zhEvents as Record<string, unknown>);

    const enMap = new Map(enEntries);
    const zhMap = new Map(zhEntries);

    expect([...enMap.keys()].sort()).toEqual([...zhMap.keys()].sort());

    for (const [key, value] of enEntries) {
      expect(value.trim().length, `Empty en value for ${key}`).toBeGreaterThan(
        0,
      );
      expect(value, `Em dash in en key ${key}`).not.toContain("\u2014");
    }

    for (const [key, value] of zhEntries) {
      expect(
        value.trim().length,
        `Empty zh-CN value for ${key}`,
      ).toBeGreaterThan(0);
      expect(value, `Em dash in zh-CN key ${key}`).not.toContain("\u2014");
    }
  });
});
