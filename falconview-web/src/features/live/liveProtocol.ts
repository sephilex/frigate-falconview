/**
 * Live protocol resolution, stream selection, and automatic fallback.
 *
 * CRITICAL (DESIGN.md section 6.4 / decision D7):
 * Live streaming only uses WebRTC, MSE, and JSMpeg. HLS is VOD playback only
 * and is never offered in the live protocol selector or fallback chain.
 */
import type { ShellCameraConfig, ShellConfig } from "@/auth/types";
import type { LiveProtocol, LiveProtocolSetting } from "./types";

export const LIVE_PROTOCOLS: readonly LiveProtocol[] = [
  "webrtc",
  "mse",
  "jsmpeg",
] as const;

export function isLiveProtocol(value: unknown): value is LiveProtocol {
  return (LIVE_PROTOCOLS as readonly unknown[]).includes(value);
}

export function isLiveProtocolSetting(
  value: unknown,
): value is LiveProtocolSetting {
  return value === "auto" || isLiveProtocol(value);
}

export type BrowserMediaCapabilities = {
  webrtc: boolean;
  mse: boolean;
};

export function detectBrowserMediaCapabilities(): BrowserMediaCapabilities {
  const hasWebRtc =
    typeof globalThis !== "undefined" &&
    typeof globalThis.RTCPeerConnection !== "undefined";
  const hasMse =
    typeof window !== "undefined" &&
    ("MediaSource" in window || "ManagedMediaSource" in window);
  return { webrtc: hasWebRtc, mse: hasMse };
}

export type ResolvedCameraStream = {
  streamName: string;
  resolvedQuality: "main" | "sub";
  hasMultipleStreams: boolean;
};

/** Resolves the go2rtc stream name for auto / main / sub stream quality. */
export function resolveCameraStream(
  cameraName: string,
  cameraConfig: ShellCameraConfig | undefined,
  qualitySetting: "auto" | "main" | "sub",
  autoQuality: "main" | "sub",
): ResolvedCameraStream {
  const entries = Object.entries(cameraConfig?.live?.streams ?? {});
  const resolvedQuality =
    qualitySetting === "auto" ? autoQuality : qualitySetting;

  if (entries.length === 0) {
    return {
      streamName: cameraName,
      resolvedQuality,
      hasMultipleStreams: false,
    };
  }

  const mainEntry =
    entries.find(([key]) => /main|high|hd/i.test(key)) ?? entries[0];
  const subEntry =
    entries.find(([key]) => /sub|low|sd|detect/i.test(key)) ??
    (entries.length > 1 ? entries[entries.length - 1] : mainEntry);

  const chosen = resolvedQuality === "main" ? mainEntry : subEntry;
  return {
    streamName: chosen[1] || cameraName,
    resolvedQuality,
    hasMultipleStreams: entries.length > 1 && mainEntry[1] !== subEntry[1],
  };
}

/** True when go2rtc exposes the requested stream for WebRTC / MSE. */
export function isStreamRestreamed(
  streamName: string,
  config: ShellConfig | undefined,
): boolean {
  const streams = config?.go2rtc?.streams;
  if (!streams) return false;
  return Object.prototype.hasOwnProperty.call(streams, streamName);
}

/** Ordered live protocol fallback chain (webrtc -> mse -> jsmpeg). */
export function getProtocolCandidates(
  restreamed: boolean,
  capabilities: BrowserMediaCapabilities = detectBrowserMediaCapabilities(),
): LiveProtocol[] {
  if (!restreamed) {
    return ["jsmpeg"];
  }
  const chain: LiveProtocol[] = [];
  if (capabilities.webrtc) chain.push("webrtc");
  if (capabilities.mse) chain.push("mse");
  chain.push("jsmpeg");
  return chain;
}

export function resolveInitialProtocol(
  setting: LiveProtocolSetting,
  restreamed: boolean,
  capabilities: BrowserMediaCapabilities = detectBrowserMediaCapabilities(),
): LiveProtocol {
  const candidates = getProtocolCandidates(restreamed, capabilities);
  if (setting === "auto") {
    return candidates[0];
  }
  if (!restreamed && setting !== "jsmpeg") {
    return "jsmpeg";
  }
  if (setting === "webrtc" && !capabilities.webrtc) {
    return candidates[0];
  }
  if (setting === "mse" && !capabilities.mse) {
    return candidates[0];
  }
  return setting;
}

export function nextFallbackProtocol(
  current: LiveProtocol,
  candidates: readonly LiveProtocol[],
): LiveProtocol | null {
  const idx = candidates.indexOf(current);
  if (idx < 0 || idx + 1 >= candidates.length) return null;
  return candidates[idx + 1];
}

/** Protocols for a transcoded stream; JSMpeg cannot play one. */
export function getTranscodeProtocols(
  setting: LiveProtocolSetting,
  capabilities: BrowserMediaCapabilities = detectBrowserMediaCapabilities(),
): LiveProtocol[] {
  const chain: LiveProtocol[] = getProtocolCandidates(
    true,
    capabilities,
  ).filter((protocol) => protocol !== "jsmpeg");
  return chain.includes(setting as LiveProtocol)
    ? [setting as LiveProtocol]
    : chain;
}
