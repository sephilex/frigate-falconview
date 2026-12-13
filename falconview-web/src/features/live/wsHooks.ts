/**
 * Camera WebSocket hooks built on top of the F0 kernel WS store (`src/kernel/ws/`).
 */
import { useMemo } from "react";
import { useInitialCameraState, useWs } from "@/kernel/ws/hooks";
import type { ToggleableSetting } from "@/kernel/types/ws";

export type CameraStatsSnapshot = {
  camera_fps?: number;
  detection_fps?: number;
  process_fps?: number;
  skipped_fps?: number;
};

export type FrigateStatsPayload = {
  cameras?: Record<string, CameraStatsSnapshot>;
  service?: { uptime?: number };
};

export type BirdseyeLayoutRect = {
  x: number;
  y: number;
  width: number;
  height: number;
};

export type WsReviewMessage = {
  type: "new" | "update" | "end" | "genai";
  before: {
    id: string;
    camera: string;
    start_time: number;
    end_time?: number;
    severity: "alert" | "detection" | "significant_motion";
    thumb_path?: string;
    data?: { objects?: string[]; audio?: string[]; zones?: string[] };
  };
  after: {
    id: string;
    camera: string;
    start_time: number;
    end_time?: number;
    severity: "alert" | "detection" | "significant_motion";
    thumb_path?: string;
    data?: { objects?: string[]; audio?: string[]; zones?: string[] };
  };
};

export function useMotionActivity(camera: string): boolean {
  const {
    value: { payload },
  } = useWs(`${camera}/motion`, "");
  return payload === "ON";
}

export function useCameraSwitchTopic(
  camera: string,
  feature: "detect" | "recordings" | "snapshots" | "notifications" | "enabled",
): {
  payload: ToggleableSetting | null;
  send: (value: ToggleableSetting, retain?: boolean) => void;
} {
  const {
    value: { payload },
    send,
  } = useWs(`${camera}/${feature}/state`, `${camera}/${feature}/set`);
  const parsed = payload === "ON" || payload === "OFF" ? payload : null;
  return { payload: parsed, send };
}

export function usePtzCommand(camera: string): {
  send: (command: string) => void;
} {
  const { send } = useWs(`${camera}/ptz`, `${camera}/ptz`);
  return {
    send: (command: string) => send(command, false),
  };
}

export function useLiveStats(): FrigateStatsPayload | undefined {
  const {
    value: { payload },
  } = useWs("stats", "");
  return useMemo(() => {
    if (typeof payload !== "string" || !payload) return undefined;
    try {
      return JSON.parse(payload) as FrigateStatsPayload;
    } catch {
      return undefined;
    }
  }, [payload]);
}

export function useLiveReviewsTopic(): WsReviewMessage | undefined {
  const {
    value: { payload },
  } = useWs("reviews", "");
  return useMemo(() => {
    if (typeof payload !== "string" || !payload) return undefined;
    try {
      return JSON.parse(payload) as WsReviewMessage;
    } catch {
      return undefined;
    }
  }, [payload]);
}

export function useBirdseyeLayout(): Record<string, BirdseyeLayoutRect> | null {
  const {
    value: { payload },
  } = useWs("birdseye_layout", "birdseyeLayout");
  return useMemo(() => {
    if (typeof payload !== "string" || !payload) return null;
    try {
      const parsed = JSON.parse(payload) as Record<
        string,
        string | BirdseyeLayoutRect
      >;
      const out: Record<string, BirdseyeLayoutRect> = {};
      for (const [cam, rect] of Object.entries(parsed)) {
        out[cam] =
          typeof rect === "string"
            ? (JSON.parse(rect) as BirdseyeLayoutRect)
            : rect;
      }
      return out;
    } catch {
      return null;
    }
  }, [payload]);
}

export type CameraLiveActivity = {
  enabled?: boolean;
  activeMotion: boolean;
  activeObjects: Array<{
    id: string;
    label: string;
    stationary?: boolean;
  }>;
  offline: boolean;
};

/**
 * Combines WS camera_activity snapshot, motion topic, and stats FPS to
 * determine live badge / offline / enabled states for one tile.
 */
export function useCameraLiveStatus(
  camera: string,
  revalidateOnFocus = true,
): CameraLiveActivity {
  const { payload: initial } = useInitialCameraState(
    camera,
    Boolean(camera) && revalidateOnFocus,
  );
  const { payload: enabledTopic } = useCameraSwitchTopic(camera, "enabled");
  const motionTopic = useMotionActivity(camera);
  const stats = useLiveStats();

  const enabled =
    enabledTopic !== null
      ? enabledTopic === "ON"
      : initial?.config?.enabled !== undefined
        ? initial.config.enabled
        : undefined;

  const activeObjects = useMemo(() => {
    const raw = (initial?.objects ?? []) as Array<{
      id?: string;
      label?: string;
      stationary?: boolean;
    }>;
    return raw
      .filter((obj) => obj && !obj.stationary && typeof obj.label === "string")
      .map((obj, index) => ({
        id: obj.id ?? `${camera}-${index}`,
        label: obj.label as string,
        stationary: obj.stationary,
      }));
  }, [initial?.objects, camera]);

  const offline = useMemo(() => {
    const camStats = stats?.cameras?.[camera];
    const uptime = stats?.service?.uptime ?? 0;
    if (!camStats) return false;
    return camStats.camera_fps === 0 && uptime > 60;
  }, [stats, camera]);

  const activeMotion = motionTopic || initial?.motion === true;

  return {
    enabled,
    activeMotion,
    activeObjects,
    offline,
  };
}
