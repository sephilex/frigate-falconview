import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { installFakeApi, type FakeApi } from "@/test/fakeApi";
import { cleanup, click, flush, render } from "@/test/render";
import { useWebPush, type UseWebPush } from "./useWebPush";
import {
  detectWebPushSupport,
  getNotificationWorkerUrl,
  urlBase64ToUint8Array,
} from "./webpush";

// 65 byte uncompressed P-256 point, base64url without padding
const PUBKEY =
  "BEl62iUYgUivxIkv69yViEuiBIa-Ib9-SkvMeAtA3LFgDzkrxZJjSgSnfckjBJuBkr3qBUYIHBQFLXYp5Nksh8U";

type FakeSubscription = {
  toJSON: () => PushSubscriptionJSON;
  unsubscribe: ReturnType<typeof vi.fn>;
};

function setup() {
  let subscription: FakeSubscription | null = null;
  const registration = {
    active: {} as ServiceWorker,
    installing: null,
    waiting: null,
    unregister: vi.fn(async (_url: string, _options?: RegistrationOptions) => {
      registered = null;
      return true;
    }),
    pushManager: {
      subscribe: vi.fn(async (_options: PushSubscriptionOptionsInit) => {
        subscription = {
          toJSON: () => ({
            endpoint: "https://push.example/abc",
            keys: { p256dh: "p", auth: "a" },
          }),
          unsubscribe: vi.fn(async (_options: PushSubscriptionOptionsInit) => {
            subscription = null;
            return true;
          }),
        };
        return subscription;
      }),
      getSubscription: vi.fn(async () => subscription),
    },
  };
  let registered: typeof registration | null = null;
  const container = {
    register: vi.fn(async (_url: string, _options?: RegistrationOptions) => {
      registered = registration;
      return registration;
    }),
    getRegistration: vi.fn(async () => registered ?? undefined),
  };
  const requestPermission = vi.fn(
    async () => "granted" as NotificationPermission,
  );

  vi.stubGlobal("isSecureContext", true);
  vi.stubGlobal("Notification", { requestPermission });
  vi.stubGlobal("PushManager", function PushManager() {});
  Object.defineProperty(navigator, "serviceWorker", {
    configurable: true,
    value: container,
  });
  return {
    container,
    registration,
    requestPermission,
    current: () => subscription,
  };
}

let hook: UseWebPush;
function Harness() {
  hook = useWebPush();
  return <span data-state={hook.state} />;
}

describe("webpush helpers", () => {
  afterEach(() => {
    delete window.baseUrl;
  });

  it("always targets the shared root worker", () => {
    expect(getNotificationWorkerUrl()).toBe("/notifications-worker.js");
    window.baseUrl = "/api/hassio_ingress/tok/";
    expect(getNotificationWorkerUrl()).toBe(
      "/api/hassio_ingress/tok/notifications-worker.js",
    );
    expect(getNotificationWorkerUrl()).not.toContain("/fv/");
  });

  it("reports the first missing capability", () => {
    const sw = { serviceWorker: {} };
    expect(detectWebPushSupport({ isSecureContext: false })).toEqual({
      supported: false,
      reason: "insecure",
    });
    expect(
      detectWebPushSupport({ isSecureContext: true, navigator: sw }),
    ).toEqual({
      supported: false,
      reason: "no-notification",
    });
    expect(
      detectWebPushSupport({
        isSecureContext: true,
        Notification: {},
        navigator: {},
      }),
    ).toEqual({ supported: false, reason: "no-service-worker" });
    expect(
      detectWebPushSupport({
        isSecureContext: true,
        Notification: {},
        navigator: sw,
      }),
    ).toEqual({ supported: false, reason: "no-push" });
    expect(
      detectWebPushSupport({
        isSecureContext: true,
        Notification: {},
        PushManager: {},
        navigator: sw,
      }),
    ).toEqual({ supported: true });
  });

  it("decodes base64url keys", () => {
    const bytes = urlBase64ToUint8Array(PUBKEY);
    expect(bytes).toBeInstanceOf(Uint8Array);
    expect(bytes.length).toBe(65);
    expect(bytes[0]).toBe(4);
    expect(Array.from(urlBase64ToUint8Array("-_8"))).toEqual([251, 255]);
  });
});

describe("useWebPush", () => {
  let api: FakeApi;
  const serviceWorker = Object.getOwnPropertyDescriptor(
    navigator,
    "serviceWorker",
  );

  beforeEach(() => {
    window.baseUrl = "/api/hassio_ingress/tok/";
  });

  afterEach(async () => {
    await cleanup();
    api?.restore();
    vi.unstubAllGlobals();
    if (serviceWorker) {
      Object.defineProperty(navigator, "serviceWorker", serviceWorker);
    } else {
      delete (navigator as { serviceWorker?: unknown }).serviceWorker;
    }
    delete window.baseUrl;
  });

  it("registers the root worker, subscribes and posts the subscription", async () => {
    const env = setup();
    api = installFakeApi({
      "notifications/pubkey": { status: 200, data: PUBKEY },
      "POST notifications/register": { status: 200, data: { success: true } },
    });
    const { container } = await render(<Harness />);
    expect(container.firstElementChild?.getAttribute("data-state")).toBe(
      "unsubscribed",
    );

    let result: unknown;
    await act(async () => {
      result = await hook.enable();
    });
    expect(result).toMatchObject({ status: "subscribed" });
    expect(env.container.register).toHaveBeenCalledTimes(1);
    expect(env.container.register).toHaveBeenCalledWith(
      "/api/hassio_ingress/tok/notifications-worker.js",
      { updateViaCache: "none" },
    );
    // no custom scope: the classic UI and Home Assistant share it
    const options = env.container.register.mock
      .calls[0][1] as RegistrationOptions;
    expect(options.scope).toBeUndefined();

    const subscribeArgs =
      env.registration.pushManager.subscribe.mock.calls[0][0];
    expect(subscribeArgs.userVisibleOnly).toBe(true);
    expect((subscribeArgs.applicationServerKey as Uint8Array).length).toBe(65);

    expect(api.calls("POST", "notifications/register")[0].data).toEqual({
      sub: {
        endpoint: "https://push.example/abc",
        keys: { p256dh: "p", auth: "a" },
      },
    });
    expect(hook.state).toBe("subscribed");
  });

  it("explains a 400 pubkey (notifications off on the server)", async () => {
    const env = setup();
    api = installFakeApi({
      "notifications/pubkey": {
        status: 400,
        data: { success: false, message: "Notifications are not enabled." },
      },
    });
    await render(<Harness />);
    let result: unknown;
    await act(async () => {
      result = await hook.enable();
    });
    expect(result).toEqual({ status: "server-disabled" });
    expect(env.container.register).not.toHaveBeenCalled();
    expect(api.calls("POST", "notifications/register")).toHaveLength(0);
    expect(hook.state).toBe("unsubscribed");
  });

  it("stops when the permission is refused", async () => {
    const env = setup();
    env.requestPermission.mockResolvedValue("denied");
    api = installFakeApi({});
    await render(<Harness />);
    let result: unknown;
    await act(async () => {
      result = await hook.enable();
    });
    expect(result).toEqual({ status: "denied" });
    expect(api.requests).toHaveLength(0);
  });

  it("rolls back the subscription when the server does not save it", async () => {
    const env = setup();
    api = installFakeApi({
      "notifications/pubkey": { status: 200, data: PUBKEY },
      "POST notifications/register": { status: 500, data: {} },
    });
    await render(<Harness />);
    let result: unknown;
    await act(async () => {
      result = await hook.enable();
    });
    expect(result).toEqual({ status: "error", step: "register" });
    expect(env.registration.unregister).toHaveBeenCalledTimes(1);
    expect(env.current()).toBeNull();
  });

  it("detects an existing subscription and unsubscribes", async () => {
    const env = setup();
    api = installFakeApi({
      "notifications/pubkey": { status: 200, data: PUBKEY },
      "POST notifications/register": { status: 200, data: {} },
    });
    await render(<Harness />);
    await act(async () => {
      await hook.enable();
    });
    const subscription = env.current()!;

    // a fresh mount reads the state back from the shared registration
    await cleanup();
    const { container } = await render(<Harness />);
    await flush();
    expect(env.container.getRegistration).toHaveBeenLastCalledWith(
      "/api/hassio_ingress/tok/notifications-worker.js",
    );
    expect(container.firstElementChild?.getAttribute("data-state")).toBe(
      "subscribed",
    );

    let ok: unknown;
    await act(async () => {
      ok = await hook.disable();
    });
    expect(ok).toBe(true);
    expect(subscription.unsubscribe).toHaveBeenCalledTimes(1);
    expect(env.registration.unregister).toHaveBeenCalledTimes(1);
    expect(hook.state).toBe("unsubscribed");
  });

  it("is unsupported outside a secure context", async () => {
    setup();
    vi.stubGlobal("isSecureContext", false);
    api = installFakeApi({});
    const { container } = await render(<Harness />);
    expect(container.firstElementChild?.getAttribute("data-state")).toBe(
      "unsupported",
    );
    expect(hook.support).toEqual({ supported: false, reason: "insecure" });
    await click(container.firstElementChild);
    expect(api.requests).toHaveLength(0);
  });
});
