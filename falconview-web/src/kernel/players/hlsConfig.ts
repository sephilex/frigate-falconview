/**
 * Kernel copy, taken over from the classic web UI.
 * @upstream web/src/components/player/HlsVideoPlayer.tsx@6d19ca21fae234e3e564707b24dd5158e3c99716
 *
 * hls.js configuration and fatal error recovery policy for HlsPlayer.
 */
import Hls, { type ErrorData, type HlsConfig } from "hls.js";

export interface HlsSource {
  playlist: string;
  startPosition?: number;
}

/** hls.js options shared by every recording player. */
export function buildHlsConfig(source: HlsSource): Partial<HlsConfig> {
  return {
    maxBufferLength: 10,
    maxBufferSize: 20 * 1000 * 1000,
    startPosition: source.startPosition,
  };
}

export type HlsRecoveryAction = "startLoad" | "recoverMediaError" | "fail";

/**
 * Decides how to react to an hls.js error. Non-fatal errors are left to
 * hls.js; each fatal class is retried once before giving up.
 */
export function hlsRecoveryAction(
  data: Pick<ErrorData, "fatal" | "type">,
  attempts: { network: number; media: number },
): HlsRecoveryAction | null {
  if (!data.fatal) return null;
  if (data.type === Hls.ErrorTypes.NETWORK_ERROR && attempts.network < 1) {
    return "startLoad";
  }
  if (data.type === Hls.ErrorTypes.MEDIA_ERROR && attempts.media < 1) {
    return "recoverMediaError";
  }
  return "fail";
}
