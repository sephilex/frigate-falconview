/**
 * Browser WebPush for this device, shared with the classic UI.
 *
 * The service worker is always the classic one at
 * `${window.baseUrl}notifications-worker.js` with its default root scope.
 * Registering a copy under /fv/ (or passing a /fv/ scope) would create a
 * second registration and a second push subscription, so the classic UI and
 * Home Assistant would no longer see the same device (07 decision A3/D9).
 */
import { getBasePath } from "@/api/baseUrl";
import { httpStatus } from "@/api/errors";

export const NOTIFICATION_WORKER_FILE = "notifications-worker.js";

/** Absolute path of the shared worker, for example "/notifications-worker.js". */
export function getNotificationWorkerUrl(): string {
  return `${getBasePath()}${NOTIFICATION_WORKER_FILE}`;
}

export type WebPushUnsupportedReason =
  "insecure" | "no-notification" | "no-service-worker" | "no-push";

export type WebPushSupport =
  { supported: true } | { supported: false; reason: WebPushUnsupportedReason };

type SupportEnv = {
  isSecureContext?: boolean;
  Notification?: unknown;
  PushManager?: unknown;
  navigator?: { serviceWorker?: unknown };
};

/** Checks the browser capabilities WebPush needs, most basic first. */
export function detectWebPushSupport(
  env: SupportEnv = window as unknown as SupportEnv,
): WebPushSupport {
  if (!env.isSecureContext) return { supported: false, reason: "insecure" };
  if (!env.Notification) return { supported: false, reason: "no-notification" };
  if (!env.navigator?.serviceWorker) {
    return { supported: false, reason: "no-service-worker" };
  }
  if (!env.PushManager) return { supported: false, reason: "no-push" };
  return { supported: true };
}

/** Decodes the base64url VAPID key for pushManager.subscribe. */
export function urlBase64ToUint8Array(value: string): Uint8Array<ArrayBuffer> {
  const padding = "=".repeat((4 - (value.length % 4)) % 4);
  const base64 = (value + padding).replace(/-/g, "+").replace(/_/g, "/");
  const raw = atob(base64);
  const bytes = new Uint8Array(new ArrayBuffer(raw.length));
  for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
  return bytes;
}

/** Existing registration of the shared worker, if any. */
export async function getWorkerRegistration(
  container: ServiceWorkerContainer,
): Promise<ServiceWorkerRegistration | undefined> {
  return container.getRegistration(getNotificationWorkerUrl());
}

/** Registers the shared worker with its default (root) scope. */
export function registerNotificationWorker(
  container: ServiceWorkerContainer,
): Promise<ServiceWorkerRegistration> {
  return container.register(getNotificationWorkerUrl(), {
    updateViaCache: "none",
  });
}

/**
 * Resolves once the registration has an active worker, which
 * pushManager.subscribe requires.
 */
export function waitForActiveWorker(
  registration: ServiceWorkerRegistration,
  timeoutMs = 10000,
): Promise<void> {
  if (registration.active) return Promise.resolve();
  const worker = registration.installing ?? registration.waiting;
  if (!worker) return Promise.resolve();

  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      worker.removeEventListener("statechange", onChange);
      reject(new Error("service worker activation timed out"));
    }, timeoutMs);
    function onChange() {
      if (worker!.state === "activated") {
        clearTimeout(timer);
        worker!.removeEventListener("statechange", onChange);
        resolve();
      } else if (worker!.state === "redundant") {
        clearTimeout(timer);
        worker!.removeEventListener("statechange", onChange);
        reject(new Error("service worker became redundant"));
      }
    }
    worker.addEventListener("statechange", onChange);
  });
}

export type SubscribeResult =
  | { status: "subscribed"; registration: ServiceWorkerRegistration }
  /** the user or the browser refused the notification permission */
  | { status: "denied" }
  /** GET /api/notifications/pubkey answered 400: notifications are off */
  | { status: "server-disabled" }
  | { status: "error"; step: "pubkey" | "worker" | "subscribe" | "register" };

export type SubscribeDeps = {
  container: ServiceWorkerContainer;
  requestPermission: () => Promise<NotificationPermission>;
  fetchPublicKey: () => Promise<string>;
  postRegistration: (body: { sub: PushSubscriptionJSON }) => Promise<unknown>;
};

/**
 * Permission, VAPID key, shared worker, push subscription and server
 * registration, in that order. Every failure is reported as a result so the
 * caller can explain it instead of crashing.
 */
export async function subscribeToPush(
  deps: SubscribeDeps,
): Promise<SubscribeResult> {
  const permission = await deps.requestPermission();
  if (permission !== "granted") return { status: "denied" };

  let publicKey: string;
  try {
    publicKey = await deps.fetchPublicKey();
  } catch (error) {
    if (httpStatus(error) === 400) return { status: "server-disabled" };
    return { status: "error", step: "pubkey" };
  }

  let registration: ServiceWorkerRegistration;
  try {
    registration = await registerNotificationWorker(deps.container);
    await waitForActiveWorker(registration);
  } catch {
    return { status: "error", step: "worker" };
  }

  let subscription: PushSubscription;
  try {
    subscription = await registration.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: urlBase64ToUint8Array(publicKey),
    });
  } catch {
    return { status: "error", step: "subscribe" };
  }

  try {
    await deps.postRegistration({ sub: subscription.toJSON() });
  } catch {
    // keep browser and server in agreement: no server record, no subscription
    await unsubscribeFromPush(registration);
    return { status: "error", step: "register" };
  }

  return { status: "subscribed", registration };
}

/** Drops the push subscription and the worker registration of this device. */
export async function unsubscribeFromPush(
  registration: ServiceWorkerRegistration,
): Promise<void> {
  const subscription = await registration.pushManager.getSubscription();
  await subscription?.unsubscribe();
  await registration.unregister();
}
