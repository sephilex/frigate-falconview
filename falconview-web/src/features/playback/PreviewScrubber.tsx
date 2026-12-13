/**
 * Preview scrubber layer: implements PreviewController over Frigate's preview
 * MP4 clips (/api/preview/{cam}/start/{start}/end/{end}) with frame thumbnail
 * fallback (/api/preview/{cam}/start/{start}/end/{end}/frames).
 */
import { useEffect, useRef, useState } from "react";
import { previewFrameThumbnailUrl, previewMediaUrl } from "@/api/media";
import { PreviewController } from "@/kernel/players/PreviewController";
import { parsePreviewFrameTimestamp } from "./playbackApi";
import type { PreviewClip } from "./types";
import tileStyles from "../live/LiveTile.module.css";

export type PreviewFrameEntry = {
  time: number;
  url: string;
};

type PreviewSyncCallbacks = {
  onClipOffset: (clip: PreviewClip, offsetSeconds: number) => void;
  onFrameFallback: (frameUrl: string | null) => void;
  onActiveChange: (active: boolean) => void;
};

/**
 * Concrete PreviewController bridged to PreviewScrubber state so
 * DynamicVideoController can scrub synchronously without breaking the
 * kernel PreviewController interface.
 */
export class CameraPreviewController extends PreviewController {
  private clips: PreviewClip[] = [];
  private frames: PreviewFrameEntry[] = [];
  private pendingStartTime: number | null = null;
  private activeClipSrc: string | null = null;
  private callbacks: PreviewSyncCallbacks | null = null;

  attach(callbacks: PreviewSyncCallbacks): void {
    this.callbacks = callbacks;
  }

  detach(): void {
    this.callbacks = null;
  }

  setData(clips: PreviewClip[], frameFiles: string[]): void {
    this.clips = [...clips].sort((a, b) => a.start - b.start);
    this.frames = frameFiles
      .map((file) => ({
        time: parsePreviewFrameTimestamp(file),
        url: previewFrameThumbnailUrl(file),
      }))
      .filter((entry) => entry.time > 0)
      .sort((a, b) => a.time - b.time);

    if (this.pendingStartTime !== null) {
      const target = this.pendingStartTime;
      this.pendingStartTime = null;
      this.scrubToTimestamp(target);
    }
  }

  setLoadedClipSrc(src: string | null): void {
    this.activeClipSrc = src;
    if (src && this.pendingStartTime !== null) {
      const target = this.pendingStartTime;
      this.pendingStartTime = null;
      this.scrubToTimestamp(target);
    }
  }

  scrubToTimestamp(time: number): boolean {
    const clip = this.clips.find((c) => time >= c.start && time <= c.end);
    if (clip) {
      const offset = Math.max(0, time - clip.start);
      this.callbacks?.onFrameFallback(null);
      this.callbacks?.onActiveChange(true);
      this.callbacks?.onClipOffset(clip, offset);
      return this.activeClipSrc === clip.src;
    }

    if (this.frames.length > 0) {
      let best = this.frames[0];
      let bestDiff = Math.abs(best.time - time);
      for (const frame of this.frames) {
        const diff = Math.abs(frame.time - time);
        if (diff < bestDiff) {
          best = frame;
          bestDiff = diff;
        }
      }
      if (bestDiff <= 90) {
        this.callbacks?.onActiveChange(true);
        this.callbacks?.onFrameFallback(best.url);
        return true;
      }
    }

    return false;
  }

  finishedSeeking(): void {
    this.callbacks?.onActiveChange(false);
  }

  setNewPreviewStartTime(time: number): void {
    this.pendingStartTime = time;
  }
}

type PreviewScrubberProps = {
  controller: CameraPreviewController;
  clips: PreviewClip[];
  frameFiles: string[];
  alt: string;
  visible: boolean;
  onPreviewStateChange?: (showingPreview: boolean) => void;
};

export function PreviewScrubber({
  controller,
  clips,
  frameFiles,
  alt,
  visible,
  onPreviewStateChange,
}: PreviewScrubberProps) {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const [selectedClipSrc, setSelectedClipSrc] = useState<string | null>(null);
  const [pendingOffset, setPendingOffset] = useState<number | null>(null);
  const [frameUrl, setFrameUrl] = useState<string | null>(null);
  const [active, setActive] = useState(false);

  useEffect(() => {
    controller.setData(clips, frameFiles);
  }, [controller, clips, frameFiles]);

  useEffect(() => {
    controller.attach({
      onClipOffset: (clip, offset) => {
        setSelectedClipSrc((prev) => {
          if (prev !== clip.src) {
            setPendingOffset(offset);
            return clip.src;
          }
          const video = videoRef.current;
          if (video && video.readyState >= 1) {
            const bounded =
              Number.isFinite(video.duration) && video.duration > 0
                ? Math.min(offset, video.duration)
                : offset;
            if (Math.abs(video.currentTime - bounded) > 0.25) {
              video.currentTime = Math.max(0, bounded);
            }
          } else {
            setPendingOffset(offset);
          }
          return prev;
        });
      },
      onFrameFallback: (url) => {
        setFrameUrl(url);
      },
      onActiveChange: (isActive) => {
        setActive(isActive);
      },
    });
    return () => {
      controller.detach();
    };
  }, [controller]);

  const hasVisual = Boolean(selectedClipSrc || frameUrl);

  useEffect(() => {
    onPreviewStateChange?.(visible && (active || hasVisual));
  }, [visible, active, hasVisual, onPreviewStateChange]);

  const mediaUrl = selectedClipSrc ? previewMediaUrl(selectedClipSrc) : null;

  return (
    <div
      className={tileStyles.mediaLayer}
      style={{ zIndex: 0, opacity: visible ? 1 : 0 }}
      aria-hidden={!visible}
    >
      {mediaUrl && !frameUrl && (
        <video
          ref={videoRef}
          className={tileStyles.snapshotBackdrop}
          src={mediaUrl}
          muted
          playsInline
          preload="auto"
          onLoadedMetadata={(e) => {
            const video = e.currentTarget;
            controller.setLoadedClipSrc(selectedClipSrc);
            if (pendingOffset !== null) {
              const bounded =
                Number.isFinite(video.duration) && video.duration > 0
                  ? Math.min(pendingOffset, video.duration)
                  : pendingOffset;
              video.currentTime = Math.max(0, bounded);
              setPendingOffset(null);
            }
          }}
        />
      )}
      {frameUrl && (
        <img className={tileStyles.snapshotBackdrop} src={frameUrl} alt={alt} />
      )}
    </div>
  );
}
