/**
 * Kernel copy, taken over from the classic web UI.
 * @upstream web/src/types/live.ts@6d19ca21fae234e3e564707b24dd5158e3c99716
 * @upstream web/src/types/record.ts@6d19ca21fae234e3e564707b24dd5158e3c99716
 */

export type LivePlayerError = "stalled" | "startup" | "mse-decode";
export type RecordingPlayerError = "stalled" | "startup";

/** Coarse player lifecycle reported to callers (FalconView addition). */
export type PlayerStatus = "idle" | "connecting" | "playing" | "error";

export type PlayerStatsType = {
  streamType: string;
  bandwidth: number;
  latency: number | undefined;
  totalFrames: number;
  droppedFrames: number | undefined;
  decodedFrames: number | undefined;
  droppedFrameRate: number | undefined;
};

export type VideoResolutionType = {
  width: number;
  height: number;
};

/** Error callback: the upstream error class plus a human readable reason. */
export type PlayerErrorHandler<E extends string = LivePlayerError> = (
  error: E,
  description: string,
) => void;
