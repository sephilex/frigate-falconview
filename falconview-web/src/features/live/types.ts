/** Types for the unified live wall, layout packing, and camera controls. */
import type { TranscodeQualityId } from "@/api/transcode";

export type WallLayout =
  "auto" | "1" | "2x2" | "1+5" | "3x3" | "4x4" | "birdseye";

export type WallMode = "live" | "rec";

/** Live streaming protocols (HLS is VOD playback only, never live). */
export type LiveProtocol = "webrtc" | "mse" | "jsmpeg";

export type LiveProtocolSetting = "auto" | LiveProtocol;

export type StreamQualitySetting = "auto" | "main" | "sub" | TranscodeQualityId;

export type CameraGroupOption = {
  id: string;
  /** Group key; "all" uses localized label in the UI. */
  isAll: boolean;
  cameras: string[];
  order: number;
};

export type WallPreset = {
  id: string;
  name: string;
  group: string;
  layout: WallLayout;
  big: string[];
};

export type TileVisualState =
  "connecting" | "live" | "reconnecting" | "offline" | "disabled" | "stale";

export type TileActivity = {
  severity: "alert" | "detection";
  label: string;
} | null;

export type CameraPtzInfo = {
  name: string;
  features: string[];
  presets: string[];
  profiles?: Array<{ name: string; token: string }>;
};

export type TileStreamPreference = {
  protocol: LiveProtocolSetting;
  quality: StreamQualitySetting;
};
