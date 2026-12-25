/**
 * Kernel copy, taken over from the classic web UI.
 * @upstream web/src/components/player/HlsVideoPlayer.tsx@6d19ca21fae234e3e564707b24dd5158e3c99716
 *
 * Recording playback through hls.js. Kept from upstream: the hls.js config
 * (10 s / 20 MB buffer, startPosition per source), one hls.js instance per
 * source, playback rate carry-over, the fallback to hls.js when the native
 * player rejects the source, resumeBuffering on seek for iOS
 * ManagedMediaSource, the 3 s stall watchdog and the iOS 0x0 dimension
 * polling. Removed: VideoControls, zoom, toasts, SWR config and overlays,
 * which belong to the F2 playback view. Added: hls.js fatal error recovery
 * (startLoad for network errors, recoverMediaError for media errors, once
 * each before reporting "startup") and eager hls.js initialization when native
 * HLS is disabled so initial mount does not trigger a throwaway video.load().
 * Changed: the stall watchdog delay is a prop, for transcoded playback, a
 * new source stops the watchdog of the old one, and native playback also
 * starts at startPosition and keeps the playback rate. The watchdog also
 * stops when playback resumes or ends.
 */
import Hls from "hls.js";
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type Ref,
  type SyntheticEvent,
} from "react";
import { buildHlsConfig, hlsRecoveryAction, type HlsSource } from "./hlsConfig";
import styles from "./Player.module.css";
import { useForwardedRef } from "./refs";
import type {
  PlayerErrorHandler,
  RecordingPlayerError,
  VideoResolutionType,
} from "./types";

// Android native hls does not seek correctly (upstream)
const USE_NATIVE_HLS = false;
const HLS_MIME_TYPE = "application/vnd.apple.mpegurl";
const STALL_TIMEOUT_MS = 3000;

export type { HlsSource };

export type HlsPlayerProps = {
  source: HlsSource;
  className?: string;
  /** Receives the underlying <video> element. */
  videoRef?: Ref<HTMLVideoElement>;
  muted?: boolean;
  controls?: boolean;
  /** Seconds added to currentTime to map player time onto the timeline. */
  inpointOffset?: number;
  /** How long waiting for data is tolerated before "stalled" is reported. */
  stallTimeoutMs?: number;
  onPlayerLoaded?: () => void;
  onPlaying?: () => void;
  onTimeUpdate?: (time: number) => void;
  onClipEnded?: (currentTime: number) => void;
  setFullResolution?: (resolution: VideoResolutionType) => void;
  onError?: PlayerErrorHandler<RecordingPlayerError>;
};

export function HlsPlayer({
  source,
  className,
  videoRef: externalVideoRef,
  muted = true,
  controls = false,
  inpointOffset = 0,
  stallTimeoutMs = STALL_TIMEOUT_MS,
  onPlayerLoaded,
  onPlaying,
  onTimeUpdate,
  onClipEnded,
  setFullResolution,
  onError,
}: HlsPlayerProps) {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const setVideoRef = useForwardedRef(videoRef, externalVideoRef);
  const hlsRef = useRef<Hls | undefined>(undefined);
  const [useHlsCompat, setUseHlsCompat] = useState(
    () => !USE_NATIVE_HLS && Hls.isSupported(),
  );
  const bufferTimeoutRef = useRef<ReturnType<typeof setTimeout> | undefined>(
    undefined,
  );
  const onErrorRef = useRef(onError);

  useEffect(() => {
    onErrorRef.current = onError;
  }, [onError]);

  const clearBufferTimeout = () => {
    if (bufferTimeoutRef.current) {
      clearTimeout(bufferTimeoutRef.current);
      bufferTimeoutRef.current = undefined;
    }
  };

  const handleLoadedMetadata = useCallback(() => {
    const video = videoRef.current;
    if (!video || !setFullResolution) {
      return;
    }

    // iOS Safari occasionally reports 0x0, so poll with rAF (~2 s at 60 fps)
    let attempts = 0;
    const maxAttempts = 120;
    const tryGetDims = () => {
      const current = videoRef.current;
      if (!current) return;
      if (current.videoWidth > 0 && current.videoHeight > 0) {
        setFullResolution({
          width: current.videoWidth,
          height: current.videoHeight,
        });
        return;
      }
      if (attempts < maxAttempts) {
        attempts += 1;
        requestAnimationFrame(tryGetDims);
      }
    };
    tryGetDims();
  }, [setFullResolution]);

  useEffect(() => {
    if (!videoRef.current) {
      return;
    }

    if (USE_NATIVE_HLS && videoRef.current.canPlayType(HLS_MIME_TYPE)) {
      return;
    } else if (Hls.isSupported()) {
      setUseHlsCompat(true);
    }
  }, []);

  useEffect(() => {
    const video = videoRef.current;
    if (!video) {
      return;
    }

    const currentPlaybackRate = video.playbackRate;

    if (!useHlsCompat) {
      const { startPosition } = source;
      const seekToStart = () => {
        if (startPosition !== undefined) video.currentTime = startPosition;
        // some WebKit versions reset the rate again at this point
        video.playbackRate = currentPlaybackRate;
      };
      video.addEventListener("loadedmetadata", seekToStart, { once: true });
      video.src = source.playlist;
      video.load();
      // load() resets the rate
      video.playbackRate = currentPlaybackRate;
      return () => {
        video.removeEventListener("loadedmetadata", seekToStart);
      };
    }

    const hls = new Hls(buildHlsConfig(source));
    const attempts = { network: 0, media: 0 };
    hls.on(Hls.Events.ERROR, (_event, data) => {
      const action = hlsRecoveryAction(data, attempts);
      if (action === "startLoad") {
        attempts.network++;
        hls.startLoad();
      } else if (action === "recoverMediaError") {
        attempts.media++;
        hls.recoverMediaError();
      } else if (action === "fail") {
        onErrorRef.current?.(
          "startup",
          `hls.js fatal ${data.type}: ${data.details}`,
        );
      }
    });
    hls.on(Hls.Events.FRAG_BUFFERED, () => {
      // a successful fragment resets the retry budget
      attempts.network = 0;
      attempts.media = 0;
    });
    hlsRef.current = hls;
    hls.attachMedia(video);
    hls.loadSource(source.playlist);
    video.playbackRate = currentPlaybackRate;

    return () => {
      // A new instance per source keeps startPosition at the optimal point
      hls.destroy();
      if (hlsRef.current === hls) {
        hlsRef.current = undefined;
      }
    };
  }, [useHlsCompat, source]);

  // a stall of the previous source says nothing about the next one
  useEffect(() => clearBufferTimeout, [source]);

  const getVideoTime = () => {
    const currentTime = videoRef.current?.currentTime;
    if (!currentTime) {
      return undefined;
    }
    return currentTime + inpointOffset;
  };

  const handleNativeError = (e: SyntheticEvent<HTMLVideoElement>) => {
    const error = e.currentTarget.error;
    if (!error) return;
    const unsupported =
      error.code === MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED ||
      error.code === MediaError.MEDIA_ERR_DECODE;

    if (!hlsRef.current && unsupported && Hls.isSupported()) {
      setUseHlsCompat(true);
    } else {
      onError?.(
        "startup",
        `Failed to play recordings (error ${error.code}): ${error.message}`,
      );
    }
  };

  return (
    <video
      ref={setVideoRef}
      className={className ? `${styles.video} ${className}` : styles.video}
      playsInline
      preload="auto"
      muted={muted}
      controls={controls}
      onPlaying={() => {
        // the buffer can cover the rest, without another progress event
        clearBufferTimeout();
        onPlaying?.();
      }}
      onPause={clearBufferTimeout}
      onSeeking={() => {
        // iOS ManagedMediaSource gates hls.js fragment loading off while
        // paused and never resumes it on seek, so a seek into unbuffered
        // media would never complete
        hlsRef.current?.resumeBuffering();
      }}
      onWaiting={() => {
        if (onError == undefined || videoRef.current?.paused) {
          return;
        }
        clearBufferTimeout();
        bufferTimeoutRef.current = setTimeout(() => {
          if (document.visibilityState === "visible" && videoRef.current) {
            onErrorRef.current?.(
              "stalled",
              `Recording playback stalled for ${stallTimeoutMs / 1000} seconds.`,
            );
          }
        }, stallTimeoutMs);
      }}
      onProgress={() => {
        if (onError == undefined || videoRef.current?.paused) {
          return;
        }
        clearBufferTimeout();
      }}
      onTimeUpdate={() => {
        if (!onTimeUpdate) {
          return;
        }
        const frameTime = getVideoTime();
        if (frameTime) {
          onTimeUpdate(frameTime);
        }
      }}
      onLoadedData={() => {
        onPlayerLoaded?.();
        handleLoadedMetadata();
      }}
      onEnded={() => {
        clearBufferTimeout();
        onClipEnded?.(getVideoTime() ?? 0);
      }}
      onError={handleNativeError}
    />
  );
}

export default HlsPlayer;
