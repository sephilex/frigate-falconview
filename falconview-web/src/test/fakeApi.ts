/**
 * Routes apiClient requests to fixtures and records them, so tests can
 * assert both what the UI shows and which endpoints it called.
 */
import {
  AxiosError,
  AxiosHeaders,
  type AxiosAdapter,
  type InternalAxiosRequestConfig,
} from "axios";
import { apiClient } from "@/api/client";

export type FakeResponse = { status: number; data?: unknown };
export type FakeRoute =
  FakeResponse | ((config: InternalAxiosRequestConfig) => FakeResponse);

export type RecordedRequest = {
  method: string;
  url: string;
  data: unknown;
};

export type FakeApi = {
  requests: RecordedRequest[];
  calls: (method: string, url: string) => RecordedRequest[];
  set: (key: string, route: FakeRoute) => void;
  restore: () => void;
};

/** Keys are "METHOD url" or just "url" for GET, for example "config". */
export function installFakeApi(routes: Record<string, FakeRoute>): FakeApi {
  const table = new Map<string, FakeRoute>(Object.entries(routes));
  const requests: RecordedRequest[] = [];
  const original = apiClient.defaults.adapter;

  const adapter: AxiosAdapter = async (config) => {
    const method = (config.method ?? "get").toUpperCase();
    const url = (config.url ?? "").replace(/^\/+/, "");
    let data: unknown = config.data;
    if (typeof config.data === "string") {
      try {
        data = JSON.parse(config.data);
      } catch {
        data = config.data;
      }
    }
    requests.push({ method, url, data });
    const route =
      table.get(`${method} ${url}`) ??
      (method === "GET" ? table.get(url) : undefined);
    const response =
      typeof route === "function"
        ? route(config)
        : (route ?? { status: 404, data: { message: "not found" } });
    const result = {
      data: response.data,
      status: response.status,
      statusText: String(response.status),
      headers: new AxiosHeaders(),
      config,
    };
    if (response.status >= 400) {
      throw new AxiosError(
        `Request failed with status code ${response.status}`,
        response.status >= 500 ? "ERR_BAD_RESPONSE" : "ERR_BAD_REQUEST",
        config,
        null,
        result,
      );
    }
    return result;
  };

  apiClient.defaults.adapter = adapter;
  return {
    requests,
    calls: (method, url) =>
      requests.filter((r) => r.method === method && r.url === url),
    set: (key, route) => table.set(key, route),
    restore: () => {
      apiClient.defaults.adapter = original;
    },
  };
}

/** Records sockets instead of connecting; tests drive open and close. */
export class FakeWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  static instances: FakeWebSocket[] = [];

  readonly CONNECTING = 0;
  readonly OPEN = 1;
  readonly CLOSING = 2;
  readonly CLOSED = 3;

  url: string;
  readyState = FakeWebSocket.CONNECTING;
  sent: string[] = [];
  onopen: ((event: Event) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }

  send(data: string) {
    this.sent.push(data);
  }

  close() {
    if (this.readyState === FakeWebSocket.CLOSED) return;
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.(new Event("close") as CloseEvent);
  }

  open() {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.(new Event("open"));
  }

  static latest(): FakeWebSocket | undefined {
    return FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
  }

  static reset() {
    FakeWebSocket.instances = [];
  }
}
