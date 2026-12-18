import { afterEach, describe, expect, it } from "vitest";
import { buildI18nOptions, pickLanguage, resolveLoadPath } from "./index";

describe("dictionary paths", () => {
  afterEach(() => {
    delete window.baseUrl;
  });

  it("loads shared namespaces from the classic locales", () => {
    expect(resolveLoadPath("en", "common", "/")).toBe(
      "/locales/en/common.json",
    );
    expect(resolveLoadPath("zh-CN", "config/cameras", "/")).toBe(
      "/locales/zh-CN/config/cameras.json",
    );
  });

  it("loads fv namespaces from the FalconView locales", () => {
    expect(resolveLoadPath("en", "fv/probe", "/")).toBe(
      "/fv/locales/en/fv/probe.json",
    );
  });

  it("follows window.baseUrl by default", () => {
    window.baseUrl = "/api/hassio_ingress/t/";
    expect(resolveLoadPath("en", "objects")).toBe(
      "/api/hassio_ingress/t/locales/en/objects.json",
    );
    expect(resolveLoadPath("en", "fv/common")).toBe(
      "/api/hassio_ingress/t/fv/locales/en/fv/common.json",
    );
  });

  it("maps browser languages to the provided dictionaries", () => {
    expect(pickLanguage(["zh-TW"])).toBe("zh-CN");
    expect(pickLanguage(["de-DE", "en-US"])).toBe("en");
    expect(pickLanguage(["fr"])).toBe("en");
  });

  it("uses currentOnly loading to avoid probing missing base-language folders", () => {
    const opts = buildI18nOptions("zh-CN");
    expect(opts.load).toBe("currentOnly");
    expect(opts.fallbackLng).toBe("en");
  });

  it("preloads the shared objects namespace so label lookups never suspend the root", () => {
    const opts = buildI18nOptions("en");
    expect(opts.ns).toEqual(["fv/common", "objects"]);
  });

  it("revalidates locale dictionaries with cache no-cache", () => {
    const opts = buildI18nOptions("en");
    expect(
      (opts.backend as { requestOptions?: RequestInit }).requestOptions?.cache,
    ).toBe("no-cache");
  });
});
