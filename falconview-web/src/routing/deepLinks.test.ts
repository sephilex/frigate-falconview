import { describe, expect, it } from "vitest";
import { classicPathFor, resolveLegacyRoute } from "./deepLinks";

const cams = ["front_door", "garage", "back yard"];
const r = (path: string, search = "", hash = "") =>
  resolveLegacyRoute(path, search, hash, cams);

describe("resolveLegacyRoute", () => {
  it("opens a known camera from the upstream /#camera link", () => {
    expect(r("/", "", "#front_door")).toBe("/live/front_door");
    expect(r("/index.html", "", "#garage")).toBe("/live/garage");
    expect(r("/", "", "#back%20yard")).toBe("/live/back%20yard");
  });

  it("leaves unknown or unauthorized hashes alone", () => {
    expect(r("/", "", "#attic")).toBeNull();
    expect(r("/", "", "#")).toBeNull();
    expect(r("/", "", "")).toBeNull();
    expect(resolveLegacyRoute("/", "", "#front_door", [])).toBeNull();
  });

  it("keeps /review?id= where it is", () => {
    expect(r("/review", "?id=1765.123-abc")).toBeNull();
    expect(r("/review/", "?id=1")).toBeNull();
  });

  it("maps /explore?event_id= to /search?event= and keeps other params", () => {
    expect(r("/explore", "?event_id=171.5-x")).toBe("/search?event=171.5-x");
    expect(r("/explore", "?event_id=e1&labels=person")).toBe(
      "/search?labels=person&event=e1",
    );
    expect(r("/events/search", "?event_id=e2")).toBe("/search?event=e2");
  });

  it("maps every upstream and prototype path", () => {
    const table: Array<[string, string]> = [
      ["/explore", "/search"],
      ["/export", "/exports"],
      ["/events", "/review"],
      ["/events/review", "/review"],
      ["/events/search", "/search"],
      ["/events/exports", "/exports"],
      ["/faces", "/library/faces"],
      ["/classification", "/library/classify"],
      ["/chat", "/library/chat"],
      ["/logs", "/system/logs"],
      ["/replay", "/system/debug"],
      ["/config", "/settings/yaml"],
      ["/index.html", "/"],
    ];
    for (const [from, to] of table) expect(r(from)).toBe(to);
    expect(r("/export/")).toBe("/exports");
    expect(r("/review", "?id=7", "")).toBeNull();
    expect(r("/logs", "?service=go2rtc")).toBe("/system/logs?service=go2rtc");
  });

  it("does not touch current FalconView paths", () => {
    for (const path of [
      "/",
      "/search",
      "/exports",
      "/live/garage",
      "/probe",
      "/system/logs",
      "/settings/yaml",
    ]) {
      expect(r(path)).toBeNull();
    }
  });

  it("turns the earlier hash router addresses into paths", () => {
    expect(r("/", "", "#/review?id=9")).toBe("/review?id=9");
    expect(r("/", "", "#/explore?event_id=3")).toBe("/search?event=3");
    expect(r("/", "", "#/faces")).toBe("/library/faces");
  });

  it("is stable: a resolved address resolves to itself", () => {
    for (const [p, s, h] of [
      ["/explore", "?event_id=1&a=2", ""],
      ["/", "", "#front_door"],
      ["/config", "", ""],
    ]) {
      const next = new URL(r(p, s, h)!, "http://x");
      expect(r(next.pathname, next.search, next.hash)).toBeNull();
    }
  });
});

describe("classicPathFor", () => {
  it("opens the same content in the classic UI", () => {
    expect(classicPathFor("/", "")).toBe("");
    expect(classicPathFor("/live/front_door", "")).toBe("#front_door");
    expect(classicPathFor("/review", "?id=3")).toBe("review?id=3");
    expect(classicPathFor("/search", "?event=e1")).toBe("explore?event_id=e1");
    expect(classicPathFor("/exports", "")).toBe("export");
    expect(classicPathFor("/library/classify", "")).toBe("classification");
    expect(classicPathFor("/system/logs", "")).toBe("logs");
    expect(classicPathFor("/system/debug", "")).toBe("replay");
    expect(classicPathFor("/system/storage", "")).toBe("system");
    expect(classicPathFor("/settings/yaml", "")).toBe("config");
    expect(classicPathFor("/settings/users", "")).toBe("settings");
    expect(classicPathFor("/playground", "")).toBe("playground");
  });
});
