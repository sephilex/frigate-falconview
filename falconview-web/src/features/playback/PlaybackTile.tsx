/**
 * Recorded playback tile: wires DynamicVideoController + HlsPlayer over
 * PreviewScrubber (/api/vod/{cam}/start/{start}/end/{end}/master.m3u8 and
 * /api/preview/{cam}/...), with multi-cam seek throttling, gap handling,
 * Liquid Glass budget tracking, anchor toggle, PiP, snapshot, and solo ROI.
 */
import {
  Anchor,
  ArrowLeft,
  ArrowRight,
  BellRing,
  Camera,
  Ellipsis,
  Expand,
  Minimize,
  PictureInPicture2,
  ScanSearch,
  VideoOff,
  Volume2,
  VolumeX,
} from "lucide-react";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { apiClient } from "@/api/client";
import { vodPlaylistUrl } from "@/api/media";
import { transcodePlaylistUrl, useViewTranscode } from "@/api/transcode";
import { useToast } from "@/components/toastContext";
import { DynamicVideoController } from "@/kernel/players/DynamicVideoController";
import { HlsPlayer } from "@/kernel/players/HlsPlayer";
import type { Recording } from "@/kernel/types/recording";
import {
  calculateInpointOffset,
  calculateSeekPosition,
} from "@/kernel/players/videoUtil";
import { MotionSearchOverlay } from "./MotionSearchOverlay";
import { CameraPreviewController, PreviewScrubber } from "./PreviewScrubber";
import {
  fetchPreviewClips,
  fetchPreviewFrames,
  fetchRecordings,
  hasRecordingAtTime,
} from "./playbackApi";
import { usePlaybackQualityStore } from "./playbackQuality";
import { useWallClockStore } from "./wallClockStore";
import type { PlaybackRate, PreviewClip, ReviewSegment } from "./types";
import { formatTimeHms, type TimeFormatSetting } from "./timeFormat";
import tileStyles from "../live/LiveTile.module.css";

/** a transcoded segment may queue (15 s) and then run, do not call it stalled */
export const TRANSCODE_STALL_TIMEOUT_MS = 45_000;
/** longest time one slow camera may keep the shared clock waiting */
export const TRANSCODE_HOLD_LIMIT_MS = 30_000;
/**
 * A transcode of the current hour gets a longer playlist only this close to
 * the end of the one it has. It has to cover the minute that the end is
 * rounded up by and the time until a segment is stored.
 */
export const TRANSCODE_EXTEND_SECONDS = 120;

export type PlaybackTileProps = {
  camera: string;
  label: string;
  t: number;
  playing: boolean;
  rate: PlaybackRate;
  scrubbing: boolean;
  timeZone?: string;
  timeFormat?: TimeFormatSetting;
  solo?: boolean;
  big?: boolean;
  isAnchor?: boolean;
  reducedBlur: boolean;
  canApplyBlur: boolean;
  onBlurHoverChange?: (camera: string, active: boolean) => void;
  activeEvents?: readonly ReviewSegment[];
  onToggleAnchor?: () => void;
  onToggleBig?: () => void;
  onMoveStep?: (delta: -1 | 1) => void;
  canMoveEarlier?: boolean;
  canMoveLater?: boolean;
  onRecordingsChange?: (camera: string, recordings: Recording[]) => void;
  motionSearchSelecting?: boolean;
  motionSearchPoints?: number[][];
  onMotionSearchPointsChange?: (points: number[][]) => void;
  onOpenMotionSearch?: () => void;
  onDragPointerDown?: (event: ReactPointerEvent<HTMLElement>) => void;
  wasDraggedRef?: React.RefObject<boolean>;
  dragActive?: boolean;
  dropTarget?: boolean;
  forceVisible?: boolean;
};

export function PlaybackTile({
  camera,
  label,
  t: clockTime,
  playing,
  rate,
  scrubbing,
  timeZone,
  timeFormat,
  solo = false,
  big = false,
  isAnchor = false,
  reducedBlur,
  canApplyBlur,
  onBlurHoverChange,
  activeEvents = [],
  onToggleAnchor,
  onToggleBig,
  onMoveStep,
  canMoveEarlier = false,
  canMoveLater = false,
  onRecordingsChange,
  motionSearchSelecting = false,
  motionSearchPoints = [],
  onMotionSearchPointsChange,
  onOpenMotionSearch,
  onDragPointerDown,
  wasDraggedRef,
  dragActive = false,
  dropTarget = false,
  forceVisible = false,
}: PlaybackTileProps) {
  const { t } = useTranslation(["fv/live"]);
  const toast = useToast();

  const tileRef = useRef<HTMLDivElement | null>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const moreRef = useRef<HTMLDivElement | null>(null);

  const [inViewport, setInViewport] = useState(
    forceVisible || solo || typeof IntersectionObserver === "undefined",
  );
  const [hovered, setHovered] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  const [muted, setMuted] = useState(!solo);
  const [recordings, setRecordings] = useState<Recording[]>([]);
  const [clips, setClips] = useState<PreviewClip[]>([]);
  const [frameFiles, setFrameFiles] = useState<string[]>([]);
  const [noRecording, setNoRecording] = useState(false);
  const [vodReady, setVodReady] = useState(false);
  const [vodError, setVodError] = useState(false);
  const [previewActive, setPreviewActive] = useState(false);
  const [controller, setController] = useState<DynamicVideoController | null>(
    null,
  );
  const [videoEl, setVideoEl] = useState<HTMLVideoElement | null>(null);

  const { loaded: transcodeLoaded, recordingQualities } = useViewTranscode();
  const savedQuality = usePlaybackQualityStore((s) => s.quality);
  const selection = usePlaybackQualityStore((s) => s.selection);
  const [failedSelection, setFailedSelection] = useState<number | null>(null);
  const failed = failedSelection === selection;
  const quality =
    savedQuality !== "original" &&
    !failed &&
    recordingQualities.some((item) => item.id === savedQuality)
      ? savedQuality
      : "original";
  const transcoded = quality !== "original";
  // do not start loading the original while a saved quality is still unknown
  const qualityPending = savedQuality !== "original" && !transcodeLoaded;
  const [buffering, setBuffering] = useState(false);
  const held = useWallClockStore((s) => s.holds.length > 0);
  const setHold = useWallClockStore((s) => s.setHold);

  const previewController = useMemo(
    () => new CameraPreviewController(camera),
    [camera],
  );

  // Align fetches to 1-hour boundaries: past hours stay fixed at windowStart+3600;
  // current live hour quantizes to 60s ticks so HLS / fetch URLs never churn per frame.
  const hourBucket = Math.floor(clockTime / 3600);
  const windowStart = hourBucket * 3600;
  const [minuteBucket, setMinuteBucket] = useState(
    () => Math.ceil(Date.now() / 60000) * 60,
  );
  const isCurrentHour =
    hourBucket >= Math.floor(Math.floor(minuteBucket) / 3600);

  useEffect(() => {
    if (!isCurrentHour) return;
    const id = setInterval(() => {
      setMinuteBucket(Math.ceil(Date.now() / 60000) * 60);
    }, 60_000);
    return () => clearInterval(id);
  }, [isCurrentHour]);

  const windowEnd = isCurrentHour
    ? Math.min(windowStart + 3600, Math.max(windowStart + 60, minuteBucket))
    : windowStart + 3600;

  useEffect(() => {
    if (forceVisible || solo || typeof IntersectionObserver === "undefined") {
      setInViewport(true);
      return;
    }
    const el = tileRef.current;
    if (!el) return;
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          setInViewport(entry.isIntersecting);
        }
      },
      { threshold: 0.05 },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [forceVisible, solo]);

  useEffect(() => {
    if (!inViewport) return;
    let cancelled = false;

    Promise.all([
      fetchRecordings(camera, { after: windowStart, before: windowEnd }).catch(
        () => [] as Recording[],
      ),
      fetchPreviewClips(camera, windowStart, windowEnd).catch(
        () => [] as PreviewClip[],
      ),
      fetchPreviewFrames(camera, windowStart, windowEnd).catch(
        () => [] as string[],
      ),
    ]).then(([recs, previewClips, frames]) => {
      if (cancelled) return;
      setRecordings(recs);
      setClips(previewClips);
      setFrameFiles(frames);
      onRecordingsChange?.(camera, recs);
    });

    return () => {
      cancelled = true;
    };
  }, [camera, inViewport, onRecordingsChange, windowEnd, windowStart]);

  const handleVideoRef = useCallback((el: HTMLVideoElement | null) => {
    videoRef.current = el;
    setVideoEl(el);
  }, []);

  useEffect(() => {
    if (!videoEl) {
      setController(null);
      return;
    }
    const ctrl = new DynamicVideoController(
      camera,
      videoEl,
      previewController,
      0,
      "playback",
      setNoRecording,
      () => {},
    );
    setController(ctrl);
  }, [camera, previewController, videoEl]);

  useEffect(() => {
    if (!controller) return;
    controller.newPlayback({
      recordings,
      timeRange: { after: windowStart, before: windowEnd },
    });
  }, [controller, recordings, windowEnd, windowStart]);

  const hasRecAtClock = useMemo(
    () => hasRecordingAtTime(recordings, clockTime),
    [clockTime, recordings],
  );

  useEffect(() => {
    setNoRecording(recordings.length === 0 || !hasRecAtClock);
  }, [hasRecAtClock, recordings.length]);

  const lastSeekMsRef = useRef(0);
  const lastClockRef = useRef(clockTime);

  useEffect(() => {
    // more than a tick of the shared clock: somebody moved the timeline
    const jumped = Math.abs(clockTime - lastClockRef.current) > 2.5;
    lastClockRef.current = clockTime;
    if (!controller) return;
    if (scrubbing) {
      controller.scrubToTimestamp(clockTime, true);
      return;
    }
    if (!hasRecAtClock) {
      controller.pause();
      return;
    }

    if (videoEl) {
      const targetRate = Math.min(Math.max(rate, 0.5), 16);
      if (Math.abs(videoEl.playbackRate - targetRate) > 0.05) {
        try {
          videoEl.playbackRate = targetRate;
        } catch {
          // Some browsers cap playbackRate silently.
        }
      }
    }

    if (playing && held && !buffering) {
      if (videoEl && !videoEl.paused) controller.pause();
      return;
    }
    // chasing the clock would abort the segment that is being transcoded
    if (transcoded && playing && buffering && !jumped) return;

    const nowMs = Date.now();
    const minIntervalMs = solo ? 120 : 280;
    // Player time 0 can be seconds into the first segment. Ignoring that looks
    // like drift, and every correcting seek would interrupt a transcode.
    const inpoint = transcoded
      ? calculateInpointOffset(windowStart, recordings[0])
      : 0;
    const progress =
      videoEl && recordings.length > 0
        ? controller.getProgress(videoEl.currentTime + inpoint)
        : 0;
    const drift = Math.abs(progress - clockTime);

    if (playing) {
      if (drift > 2.5 && nowMs - lastSeekMsRef.current >= minIntervalMs) {
        lastSeekMsRef.current = nowMs;
        controller.seekToTimestamp(clockTime, true);
      } else if (videoEl?.paused) {
        // a hold may pause again before playback starts, which rejects play()
        videoEl.play()?.catch(() => {});
      }
    } else if (drift > 0.9 && nowMs - lastSeekMsRef.current >= minIntervalMs) {
      lastSeekMsRef.current = nowMs;
      controller.seekToTimestamp(clockTime, false);
    } else if (!playing && videoEl && !videoEl.paused) {
      controller.pause();
    }
  }, [
    buffering,
    clockTime,
    controller,
    hasRecAtClock,
    held,
    playing,
    rate,
    recordings,
    scrubbing,
    solo,
    transcoded,
    videoEl,
    windowStart,
  ]);

  // Close popover menu on outside click / Escape.
  useEffect(() => {
    if (!moreOpen) return;
    const onPointerDown = (event: PointerEvent) => {
      if (
        moreRef.current &&
        event.target instanceof Node &&
        !moreRef.current.contains(event.target)
      ) {
        setMoreOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        setMoreOpen(false);
      }
    };
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [moreOpen]);

  const activeAlert = useMemo(
    () =>
      activeEvents.find(
        (ev) =>
          ev.camera === camera &&
          ev.severity === "alert" &&
          ev.start_time <= clockTime &&
          (ev.end_time ?? ev.start_time + 15) >= clockTime,
      ),
    [activeEvents, camera, clockTime],
  );

  const activeDetection = useMemo(
    () =>
      activeEvents.find(
        (ev) =>
          ev.camera === camera &&
          ev.severity === "detection" &&
          ev.start_time <= clockTime &&
          (ev.end_time ?? ev.start_time + 15) >= clockTime,
      ),
    [activeEvents, camera, clockTime],
  );

  const controlsActive = hovered || moreOpen;
  useEffect(() => {
    onBlurHoverChange?.(camera, controlsActive);
    return () => onBlurHoverChange?.(camera, false);
  }, [camera, controlsActive, onBlurHoverChange]);

  const useReducedBlur = reducedBlur || !canApplyBlur;
  const showVodLayer =
    hasRecAtClock && !scrubbing && !vodError && (vodReady || !previewActive);

  const handleSnapshot = useCallback(async () => {
    try {
      const video = videoRef.current;
      // a transcoded picture is scaled down, ask the server for the original
      if (
        !transcoded &&
        video &&
        video.videoWidth > 0 &&
        video.videoHeight > 0
      ) {
        const canvas = document.createElement("canvas");
        canvas.width = video.videoWidth;
        canvas.height = video.videoHeight;
        const ctx = canvas.getContext("2d");
        if (ctx) {
          ctx.drawImage(video, 0, 0);
          const dataUrl = canvas.toDataURL("image/jpeg", 0.92);
          const link = document.createElement("a");
          link.href = dataUrl;
          link.download = `${camera}-${Math.floor(clockTime)}.jpg`;
          document.body.appendChild(link);
          link.click();
          link.remove();
          toast.info(t("tile.snapshotSaved"));
          return;
        }
      }
      if (!hasRecAtClock) {
        toast.error(t("tile.snapshotFailed"));
        return;
      }
      const response = await apiClient.get<Blob>(
        `${encodeURIComponent(camera)}/recordings/${Math.floor(clockTime)}/snapshot.jpg`,
        { responseType: "blob" },
      );
      const url = URL.createObjectURL(response.data);
      const link = document.createElement("a");
      link.href = url;
      link.download = `${camera}-${Math.floor(clockTime)}.jpg`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
      toast.info(t("tile.snapshotSaved"));
    } catch {
      toast.error(t("tile.snapshotFailed"));
    }
  }, [camera, clockTime, hasRecAtClock, t, toast, transcoded]);

  const handlePip = useCallback(async () => {
    const video = videoRef.current;
    if (
      !video ||
      typeof video.requestPictureInPicture !== "function" ||
      document.pictureInPictureEnabled === false
    ) {
      toast.info(t("tile.pipUnsupported"));
      return;
    }
    try {
      if (document.pictureInPictureElement === video) {
        await document.exitPictureInPicture();
      } else {
        await video.requestPictureInPicture();
      }
    } catch {
      toast.info(t("tile.pipUnsupported"));
    }
  }, [t, toast]);

  const tileClass = [
    tileStyles.tile,
    big && tileStyles.tileBig,
    isAnchor && tileStyles.tileAnchor,
    activeAlert
      ? tileStyles.tileAlert
      : activeDetection
        ? tileStyles.tileDetection
        : undefined,
    dragActive && tileStyles.tileDragging,
    dropTarget && tileStyles.tileDropTarget,
  ]
    .filter(Boolean)
    .join(" ");

  // A new playlist drops the buffer, which a slow connection cannot afford
  // every minute. A transcode therefore keeps its playlist for as long as it
  // reaches far enough.
  const transcodeEndRef = useRef({ key: "", end: 0 });
  const transcodeKey = `${camera}/${quality}/${windowStart}`;
  if (
    transcodeEndRef.current.key !== transcodeKey ||
    clockTime > transcodeEndRef.current.end - TRANSCODE_EXTEND_SECONDS
  ) {
    transcodeEndRef.current = { key: transcodeKey, end: windowEnd };
  }
  const playlistEnd = transcoded ? transcodeEndRef.current.end : windowEnd;
  const playlistUrl = useMemo(
    () =>
      quality === "original"
        ? vodPlaylistUrl(camera, windowStart, playlistEnd)
        : transcodePlaylistUrl(camera, quality, windowStart, playlistEnd),
    [camera, playlistEnd, quality, windowStart],
  );
  // A source created by a quality change starts at the current moment, which
  // also holds while paused; both playlists share one timeline.
  const positionRef = useRef({ clockTime, recordings, windowStart });
  positionRef.current = { clockTime, recordings, windowStart };
  const keepPosition = transcoded || selection > 0 || failed;
  const hasRecordings = recordings.length > 0;
  const hlsSource = useMemo(() => {
    if (!keepPosition || !hasRecordings) return { playlist: playlistUrl };
    const current = positionRef.current;
    return {
      playlist: playlistUrl,
      transcoded,
      startPosition: calculateSeekPosition(
        current.clockTime,
        current.recordings,
        calculateInpointOffset(current.windowStart, current.recordings[0]),
      ),
    };
  }, [hasRecordings, keepPosition, playlistUrl, transcoded]);

  const playingRef = useRef(playing);
  playingRef.current = playing;

  useEffect(() => {
    if (!videoEl || !transcoded) {
      setBuffering(false);
      return;
    }
    setBuffering(true);
    const wait = () => setBuffering(true);
    const ready = () => setBuffering(false);
    const seeked = () => {
      if (videoEl.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA) ready();
    };
    // iOS ManagedMediaSource only loads while playing
    const metadata = () => {
      if (playingRef.current) videoEl.play()?.catch(() => {});
    };
    const listeners = {
      waiting: wait,
      seeking: wait,
      canplay: ready,
      playing: ready,
      seeked,
      loadedmetadata: metadata,
    };
    for (const [name, listener] of Object.entries(listeners)) {
      videoEl.addEventListener(name, listener);
    }
    return () => {
      for (const [name, listener] of Object.entries(listeners)) {
        videoEl.removeEventListener(name, listener);
      }
    };
  }, [playlistUrl, transcoded, videoEl]);

  const wantsHold =
    transcoded &&
    buffering &&
    playing &&
    !scrubbing &&
    inViewport &&
    hasRecAtClock &&
    !vodError;

  useEffect(() => {
    if (!wantsHold) return;
    setHold(camera, true);
    const limit = setTimeout(
      () => setHold(camera, false),
      TRANSCODE_HOLD_LIMIT_MS,
    );
    return () => {
      clearTimeout(limit);
      setHold(camera, false);
    };
  }, [camera, setHold, wantsHold]);

  useEffect(() => {
    setVodReady(false);
    setVodError(false);
  }, [inViewport, playlistUrl]);

  const eventLabel =
    activeAlert?.data?.objects?.[0] ?? activeDetection?.data?.objects?.[0];
  const anchorSuffix = isAnchor ? t("tile.anchoredSuffix") : "";

  return (
    <div
      ref={tileRef}
      className={tileClass}
      data-tile-camera={camera}
      onPointerEnter={() => setHovered(true)}
      onPointerLeave={() => setHovered(false)}
      onPointerDown={solo ? undefined : onDragPointerDown}
    >
      <PreviewScrubber
        controller={previewController}
        clips={clips}
        frameFiles={frameFiles}
        alt={label}
        visible={!showVodLayer || scrubbing || !vodReady}
        onPreviewStateChange={setPreviewActive}
      />

      {inViewport && recordings.length > 0 && !qualityPending && (
        <div
          className={tileStyles.mediaLayer}
          style={{ zIndex: 1, opacity: showVodLayer ? 1 : 0 }}
        >
          <HlsPlayer
            source={hlsSource}
            videoRef={handleVideoRef}
            muted={muted}
            stallTimeoutMs={transcoded ? TRANSCODE_STALL_TIMEOUT_MS : undefined}
            onPlayerLoaded={() => {
              setVodReady(true);
              setVodError(false);
              previewController.finishedSeeking();
            }}
            onPlaying={() => {
              setVodReady(true);
              setVodError(false);
              previewController.finishedSeeking();
            }}
            onError={() => {
              if (transcoded) {
                setFailedSelection(selection);
                toast.error(t("transcode.playbackFailed", { name: label }));
                return;
              }
              setVodError(true);
            }}
          />
        </div>
      )}

      {solo && motionSearchSelecting && onMotionSearchPointsChange && (
        <MotionSearchOverlay
          points={motionSearchPoints}
          onChange={onMotionSearchPointsChange}
        />
      )}

      {!solo && !motionSearchSelecting && (
        <Link
          to={`/live/${encodeURIComponent(camera)}?mode=rec&t=${Math.floor(clockTime)}`}
          className={tileStyles.tileOpen}
          data-camera={camera}
          aria-label={t("tile.openRecordedAria", {
            name: label,
            anchor: anchorSuffix,
          })}
          onClick={(e) => {
            if (wasDraggedRef?.current) e.preventDefault();
          }}
        >
          <span className="sr">{label}</span>
        </Link>
      )}

      {(noRecording || (!hasRecAtClock && recordings.length > 0)) && (
        <div className={tileStyles.centerOverlay}>
          <VideoOff size={18} aria-hidden="true" />
          <span>{t("playback.noRecording")}</span>
        </div>
      )}

      {transcoded &&
        buffering &&
        hasRecAtClock &&
        !scrubbing &&
        !noRecording && (
          <div
            className={`${tileStyles.centerOverlay} ${tileStyles.delayed}`}
            role="status"
          >
            <span>{t("transcode.preparing")}</span>
          </div>
        )}

      {/* Bottom row shared with LiveTile: pill gives way beside the controls */}
      <div className={tileStyles.bottomRow}>
        {/* Idle solid name + timestamp pill */}
        <div className={tileStyles.pill}>
          <span className={tileStyles.dotRec} aria-hidden="true" />
          <span className={tileStyles.pillName}>{label}</span>
          <span className={`mono ${tileStyles.wideText}`}>
            {formatTimeHms(clockTime, { timeZone, timeFormat })}
          </span>
        </div>

        {/* Hover / focus control bar */}
        <div
          className={tileStyles.ctlBar}
          data-blur={!useReducedBlur && controlsActive ? "true" : undefined}
        >
          <button
            type="button"
            className={tileStyles.ctl}
            data-reduced-blur={useReducedBlur ? "true" : "false"}
            aria-label={muted ? t("tile.unmute") : t("tile.mute")}
            title={muted ? t("tile.unmute") : t("tile.mute")}
            onClick={() => setMuted((m) => !m)}
          >
            {muted ? (
              <VolumeX size={16} aria-hidden="true" />
            ) : (
              <Volume2 size={16} aria-hidden="true" />
            )}
          </button>

          {!solo && onToggleAnchor && (
            <button
              type="button"
              className={tileStyles.ctl}
              data-reduced-blur={useReducedBlur ? "true" : "false"}
              aria-pressed={isAnchor}
              aria-label={isAnchor ? t("tile.unanchor") : t("tile.anchor")}
              title={isAnchor ? t("tile.unanchor") : t("tile.anchor")}
              onClick={onToggleAnchor}
            >
              <Anchor size={16} aria-hidden="true" />
            </button>
          )}

          <button
            type="button"
            className={`${tileStyles.ctl} ${tileStyles.w480}`}
            data-reduced-blur={useReducedBlur ? "true" : "false"}
            aria-label={t("tile.snapshot")}
            title={t("tile.snapshot")}
            onClick={() => void handleSnapshot()}
          >
            <Camera size={16} aria-hidden="true" />
          </button>

          <button
            type="button"
            className={`${tileStyles.ctl} ${tileStyles.w480}`}
            data-reduced-blur={useReducedBlur ? "true" : "false"}
            aria-label={t("tile.pip")}
            title={t("tile.pip")}
            onClick={() => void handlePip()}
          >
            <PictureInPicture2 size={16} aria-hidden="true" />
          </button>

          {!solo && onToggleBig && (
            <button
              type="button"
              className={tileStyles.ctl}
              data-reduced-blur={useReducedBlur ? "true" : "false"}
              aria-pressed={big}
              aria-label={big ? t("tile.restoreSize") : t("tile.enlarge")}
              title={big ? t("tile.restoreSize") : t("tile.enlarge")}
              onClick={onToggleBig}
            >
              {big ? (
                <Minimize size={16} aria-hidden="true" />
              ) : (
                <Expand size={16} aria-hidden="true" />
              )}
            </button>
          )}

          {(!solo || onOpenMotionSearch) && (
            <div className={tileStyles.menuHost} ref={moreRef}>
              <button
                type="button"
                className={tileStyles.ctl}
                data-reduced-blur={useReducedBlur ? "true" : "false"}
                aria-haspopup="menu"
                aria-expanded={moreOpen}
                aria-label={t("tile.moreAria", { name: label })}
                onClick={() => setMoreOpen((v) => !v)}
              >
                <Ellipsis size={16} aria-hidden="true" />
              </button>

              {moreOpen && (
                <div
                  className={tileStyles.tileMenu}
                  data-reduced-blur={useReducedBlur ? "true" : "false"}
                  role="menu"
                >
                  {solo && onOpenMotionSearch && (
                    <button
                      type="button"
                      role="menuitem"
                      className={tileStyles.tileMenuItem}
                      onClick={() => {
                        setMoreOpen(false);
                        onOpenMotionSearch();
                      }}
                    >
                      <ScanSearch size={14} aria-hidden="true" />
                      <span>{t("tile.motionSearch")}</span>
                    </button>
                  )}
                  {!solo && onMoveStep && (
                    <>
                      <div className={tileStyles.tileMenuHead}>
                        {t("tile.positionSection")}
                      </div>
                      <button
                        type="button"
                        role="menuitem"
                        className={tileStyles.tileMenuItem}
                        disabled={!canMoveEarlier}
                        onClick={() => {
                          setMoreOpen(false);
                          onMoveStep(-1);
                        }}
                      >
                        <ArrowLeft size={14} aria-hidden="true" />
                        <span>{t("tile.moveEarlier")}</span>
                      </button>
                      <button
                        type="button"
                        role="menuitem"
                        className={tileStyles.tileMenuItem}
                        disabled={!canMoveLater}
                        onClick={() => {
                          setMoreOpen(false);
                          onMoveStep(1);
                        }}
                      >
                        <ArrowRight size={14} aria-hidden="true" />
                        <span>{t("tile.moveLater")}</span>
                      </button>
                    </>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {/* Top badges: preview indicator or active event */}
      <div className={tileStyles.topBadges}>
        {(scrubbing || (previewActive && !showVodLayer)) && (
          <span className={tileStyles.badge}>{t("playback.previewBadge")}</span>
        )}
        {activeAlert && eventLabel && (
          <span className={`${tileStyles.badge} ${tileStyles.badgeAlert}`}>
            <BellRing size={12} aria-hidden="true" />
            <span>{t("tile.activityAlert", { label: eventLabel })}</span>
          </span>
        )}
        {!activeAlert && activeDetection && eventLabel && (
          <span className={`${tileStyles.badge} ${tileStyles.badgeDetection}`}>
            <span>{t("tile.activityDetection", { label: eventLabel })}</span>
          </span>
        )}
      </div>
    </div>
  );
}
