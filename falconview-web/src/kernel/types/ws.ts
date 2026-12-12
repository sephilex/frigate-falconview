/**
 * Kernel copy, taken over from the classic web UI.
 * @upstream web/src/types/ws.ts@6d19ca21fae234e3e564707b24dd5158e3c99716
 * @upstream web/src/api/wsContext.ts@6d19ca21fae234e3e564707b24dd5158e3c99716
 *
 * Only the shapes the WebSocket kernel needs are kept; payload details that
 * belong to later milestones are typed as unknown.
 */

export type ToggleableSetting = "ON" | "OFF";

export interface FrigateCameraState {
  config: {
    enabled: boolean;
    detect: boolean;
    snapshots: boolean;
    record: boolean;
    audio: boolean;
    audio_transcription: boolean;
    notifications: boolean;
    notifications_suspended: number;
    autotracking: boolean;
    alerts: boolean;
    detections: boolean;
    object_descriptions: boolean;
    review_descriptions: boolean;
  };
  motion: boolean;
  objects: unknown[];
  audio_detections: unknown[];
}

export type Update = {
  topic: string;
  payload: unknown;
  retain: boolean;
};

export type WsSend = (update: Update) => void;

export type WsFeedMessage = {
  topic: string;
  payload: unknown;
  timestamp: number;
  id: string;
};
