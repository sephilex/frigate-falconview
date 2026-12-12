/**
 * REST client for the Frigate API.
 *
 * Every request carries `X-CSRF-TOKEN: 1` (required by the API for
 * state-changing calls) and `X-CACHE-BYPASS: 1`, which skips the 5 second
 * nginx `api_cache` so the UI never shows a stale response.
 */
import axios, { type AxiosInstance, type AxiosRequestConfig } from "axios";
import { getApiBase } from "./baseUrl";

export const REQUIRED_HEADERS: Readonly<Record<string, string>> = {
  "X-CSRF-TOKEN": "1",
  "X-CACHE-BYPASS": "1",
};

/** Creates an axios instance bound to the current API base path. */
export function createApiClient(): AxiosInstance {
  const instance = axios.create({
    baseURL: getApiBase(),
    withCredentials: true,
  });

  // Applied per request so the headers survive per-call overrides and the
  // base path is re-read if window.baseUrl changes (tests, Ingress).
  instance.interceptors.request.use((config) => {
    config.baseURL = getApiBase();
    for (const [name, value] of Object.entries(REQUIRED_HEADERS)) {
      config.headers.set(name, value);
    }
    return config;
  });

  return instance;
}

export const apiClient = createApiClient();

/** Strips a leading slash so keys like "/config" and "config" match. */
function toApiPath(key: string): string {
  return key.replace(/^\/+/, "");
}

/**
 * SWR fetcher. Keys are API paths relative to `${window.baseUrl}api/`, either
 * a string ("config") or a tuple ([path, params]).
 */
export async function swrFetcher<T = unknown>(
  key: string | readonly [string, Record<string, unknown>?],
): Promise<T> {
  const [path, params] = typeof key === "string" ? [key, undefined] : key;
  const config: AxiosRequestConfig = params ? { params } : {};
  const response = await apiClient.get<T>(toApiPath(path), config);
  return response.data;
}
