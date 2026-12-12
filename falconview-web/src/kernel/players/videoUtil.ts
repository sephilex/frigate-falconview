/**
 * Kernel copy, taken over from the classic web UI.
 * @upstream web/src/utils/videoUtil.ts@6d19ca21fae234e3e564707b24dd5158e3c99716
 */
import type { Recording } from "../types/recording";

/**
 * HLS inpoint offset: when the first recording segment starts before the
 * requested range, the VOD playlist begins at the range start, so player
 * time 0 is that many seconds into the segment.
 */
export function calculateInpointOffset(
  timeRangeStart: number | undefined,
  firstRecordingSegment: Recording | undefined,
): number {
  if (!timeRangeStart || !firstRecordingSegment) {
    return 0;
  }

  if (
    firstRecordingSegment.start_time < timeRangeStart &&
    firstRecordingSegment.end_time > timeRangeStart
  ) {
    return timeRangeStart - firstRecordingSegment.start_time;
  }

  return 0;
}

/**
 * Player time (seconds) for a timestamp. The VOD stream is a concatenation
 * of segments, so gaps between segments take no player time.
 *
 * @returns undefined when the timestamp is outside the recordings
 */
export function calculateSeekPosition(
  timestamp: number,
  recordings: Recording[],
  inpointOffset: number = 0,
): number | undefined {
  if (!recordings || recordings.length === 0) {
    return undefined;
  }

  if (
    timestamp < recordings[0].start_time ||
    timestamp > recordings[recordings.length - 1].end_time
  ) {
    return undefined;
  }

  let seekSeconds = 0;

  recordings.every((segment) => {
    // the next segment is past the desired time, stop
    if (segment.start_time > timestamp) {
      return false;
    }

    if (segment.end_time < timestamp) {
      seekSeconds += segment.end_time - segment.start_time;
      return true;
    }

    // inside this segment
    seekSeconds +=
      segment.end_time - segment.start_time - (segment.end_time - timestamp);
    return true;
  });

  seekSeconds -= inpointOffset;

  return seekSeconds >= 0 ? seekSeconds : undefined;
}

/** play(), retrying muted when autoplay policy blocks audible playback. */
export function playWithTemporaryMuteFallback(
  video: HTMLVideoElement,
): Promise<void | undefined> {
  return video.play().catch((error: { name?: string }) => {
    if (error.name === "NotAllowedError" && !video.muted) {
      video.muted = true;
      return video.play().catch(() => undefined);
    }
    throw error;
  });
}
