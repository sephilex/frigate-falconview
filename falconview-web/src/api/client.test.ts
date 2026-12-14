import type { AxiosAdapter, InternalAxiosRequestConfig } from "axios";
import { AxiosError, AxiosHeaders } from "axios";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  getApiBase,
  getBasePath,
  getBaseUrl,
  getRouterBasename,
  getWsBaseUrl,
  normalizeBasePath,
} from "./baseUrl";
import {
  apiClient,
  createApiClient,
  REQUIRED_HEADERS,
  swrFetcher,
} from "./client";
import { shouldRetryHttpError } from "./errors";
import { SWR_OPTIONS } from "./swrConfig";

function captureAdapter(seen: InternalAxiosRequestConfig[]): AxiosAdapter {
  return async (config) => {
    seen.push(config);
    return {
      data: { ok: true, url: config.url, params: config.params ?? null },
      status: 200,
      statusText: "OK",
      headers: {},
      config,
    };
  };
}

describe("base path helpers", () => {
  afterEach(() => {
    delete window.baseUrl;
  });

  it("defaults to the root when nginx injected nothing", () => {
    expect(getBasePath()).toBe("/");
    expect(getApiBase()).toBe("/api/");
    expect(getRouterBasename()).toBe("/fv");
  });

  it("keeps the API root and the router root separate under Ingress", () => {
    window.baseUrl = "/api/hassio_ingress/abc123/";
    expect(getApiBase()).toBe("/api/hassio_ingress/abc123/api/");
    expect(getRouterBasename()).toBe("/api/hassio_ingress/abc123/fv");
    expect(getBaseUrl()).toBe(
      `${window.location.protocol}//${window.location.host}/api/hassio_ingress/abc123/`,
    );
    expect(getWsBaseUrl().startsWith("ws")).toBe(true);
    expect(getWsBaseUrl().endsWith("/api/hassio_ingress/abc123/")).toBe(true);
  });

  it("normalizes missing and doubled slashes", () => {
    expect(normalizeBasePath(undefined)).toBe("/");
    expect(normalizeBasePath("")).toBe("/");
    expect(normalizeBasePath("frigate")).toBe("/frigate/");
    expect(normalizeBasePath("/frigate")).toBe("/frigate/");
    expect(normalizeBasePath("//frigate//")).toBe("/frigate/");
  });
});

describe("api client", () => {
  let seen: InternalAxiosRequestConfig[];
  const originalAdapter = apiClient.defaults.adapter;

  beforeEach(() => {
    seen = [];
    apiClient.defaults.adapter = captureAdapter(seen);
  });

  afterEach(() => {
    apiClient.defaults.adapter = originalAdapter;
    delete window.baseUrl;
  });

  it("sends the CSRF and cache bypass headers on every request", async () => {
    await apiClient.get("config");
    await apiClient.post(
      "events/1/retain",
      {},
      { headers: { "X-CSRF-TOKEN": "0" } },
    );
    expect(seen).toHaveLength(2);
    for (const config of seen) {
      expect(config.headers.get("X-CSRF-TOKEN")).toBe("1");
      expect(config.headers.get("X-CACHE-BYPASS")).toBe("1");
    }
    expect(REQUIRED_HEADERS).toEqual({
      "X-CSRF-TOKEN": "1",
      "X-CACHE-BYPASS": "1",
    });
  });

  it("resolves requests against window.baseUrl at call time", async () => {
    await apiClient.get("config");
    window.baseUrl = "/api/hassio_ingress/xyz/";
    await apiClient.get("config");
    expect(seen[0].baseURL).toBe("/api/");
    expect(seen[1].baseURL).toBe("/api/hassio_ingress/xyz/api/");
  });

  it("fetches SWR string and tuple keys relative to the API root", async () => {
    const plain = await swrFetcher<{ url: string }>("/config");
    expect(plain.url).toBe("config");
    const withParams = await swrFetcher<{ url: string; params: unknown }>([
      "events",
      { limit: 5 },
    ]);
    expect(withParams.url).toBe("events");
    expect(withParams.params).toEqual({ limit: 5 });
  });

  it("creates independent instances with the same policy", async () => {
    const other = createApiClient();
    other.defaults.adapter = captureAdapter(seen);
    await other.get("version");
    expect(seen[0].headers.get("X-CACHE-BYPASS")).toBe("1");
  });
});

describe("SWR HTTP retry policy", () => {
  function axiosStatusError(status?: number): AxiosError {
    const headers = new AxiosHeaders();
    return new AxiosError(
      "Request failed",
      status !== undefined ? "ERR_BAD_REQUEST" : "ERR_NETWORK",
      undefined,
      undefined,
      status !== undefined
        ? {
            status,
            statusText: String(status),
            headers,
            config: { headers },
            data: {},
          }
        : undefined,
    );
  }

  it("disables retries for deterministic 4xx statuses and retries transient/5xx errors", () => {
    expect(SWR_OPTIONS.shouldRetryOnError).toBe(shouldRetryHttpError);
    for (const status of [400, 401, 403, 404, 422]) {
      expect(shouldRetryHttpError(axiosStatusError(status))).toBe(false);
    }
    for (const status of [408, 429, 500, 503]) {
      expect(shouldRetryHttpError(axiosStatusError(status))).toBe(true);
    }
    expect(shouldRetryHttpError(axiosStatusError(undefined))).toBe(true);
  });
});
