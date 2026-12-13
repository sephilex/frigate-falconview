/**
 * WebPush state for the account menu. Available to every role: a viewer
 * manages its own device subscription (DESIGN.md section 7.8).
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { apiClient } from "@/api/client";
import {
  detectWebPushSupport,
  getWorkerRegistration,
  subscribeToPush,
  unsubscribeFromPush,
  type SubscribeResult,
  type WebPushSupport,
} from "./webpush";

export type WebPushState =
  "unsupported" | "checking" | "subscribed" | "unsubscribed" | "busy";

export type UseWebPush = {
  support: WebPushSupport;
  state: WebPushState;
  /** result of the last enable attempt, null until one ran */
  lastResult: SubscribeResult["status"] | null;
  enable: () => Promise<SubscribeResult>;
  disable: () => Promise<boolean>;
};

async function hasSubscription(container: ServiceWorkerContainer) {
  const registration = await getWorkerRegistration(container);
  if (!registration) return false;
  return (await registration.pushManager.getSubscription()) !== null;
}

export function useWebPush(): UseWebPush {
  const support = useMemo(() => detectWebPushSupport(), []);
  const [state, setState] = useState<WebPushState>(
    support.supported ? "checking" : "unsupported",
  );
  const [lastResult, setLastResult] = useState<
    SubscribeResult["status"] | null
  >(null);

  useEffect(() => {
    if (!support.supported) return;
    let cancelled = false;
    hasSubscription(navigator.serviceWorker).then(
      (subscribed) => {
        if (!cancelled) setState(subscribed ? "subscribed" : "unsubscribed");
      },
      () => {
        if (!cancelled) setState("unsubscribed");
      },
    );
    return () => {
      cancelled = true;
    };
  }, [support.supported]);

  const enable = useCallback(async (): Promise<SubscribeResult> => {
    if (!support.supported) {
      return { status: "error", step: "worker" };
    }
    setState("busy");
    const result = await subscribeToPush({
      container: navigator.serviceWorker,
      requestPermission: () => Notification.requestPermission(),
      fetchPublicKey: async () =>
        (await apiClient.get<string>("notifications/pubkey")).data,
      postRegistration: (body) =>
        apiClient.post("notifications/register", body),
    });
    setLastResult(result.status);
    setState(result.status === "subscribed" ? "subscribed" : "unsubscribed");
    return result;
  }, [support.supported]);

  const disable = useCallback(async (): Promise<boolean> => {
    if (!support.supported) return false;
    setState("busy");
    try {
      const registration = await getWorkerRegistration(navigator.serviceWorker);
      if (registration) await unsubscribeFromPush(registration);
    } catch {
      setState("subscribed");
      return false;
    }
    setState("unsubscribed");
    return true;
  }, [support.supported]);

  return { support, state, lastResult, enable, disable };
}
