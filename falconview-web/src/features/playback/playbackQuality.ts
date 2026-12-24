/**
 * Recording playback quality, one choice per device shared by every tile so
 * that synchronized playback loads the same quality on all cameras.
 */
import { create } from "zustand";
import { isTranscodeQualityId, type TranscodeQualityId } from "@/api/transcode";
import { safeLocalStorage } from "../live/persistence";

export const PLAYBACK_QUALITY_STORAGE_KEY = "fv-playback-quality";

export type PlaybackQuality = "original" | TranscodeQualityId;

export function readPlaybackQuality(storage: Storage | null): PlaybackQuality {
  try {
    const raw = storage?.getItem(PLAYBACK_QUALITY_STORAGE_KEY);
    return isTranscodeQualityId(raw) ? raw : "original";
  } catch {
    return "original";
  }
}

export function writePlaybackQuality(
  storage: Storage | null,
  quality: PlaybackQuality,
): void {
  try {
    storage?.setItem(PLAYBACK_QUALITY_STORAGE_KEY, quality);
  } catch {
    // keep in memory when storage is unavailable
  }
}

type PlaybackQualityState = {
  quality: PlaybackQuality;
  /** bumped on every choice, so that picking a failed quality retries it */
  selection: number;
  setQuality: (quality: PlaybackQuality) => void;
};

export const usePlaybackQualityStore = create<PlaybackQualityState>()(
  (set) => ({
    quality: readPlaybackQuality(safeLocalStorage()),
    selection: 0,
    setQuality: (quality) => {
      writePlaybackQuality(safeLocalStorage(), quality);
      set((state) => ({ quality, selection: state.selection + 1 }));
    },
  }),
);
