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
import { useToast } from "@/components/toastContext";
import { DynamicVideoController } from "@/kernel/players/DynamicVideoController";
import { HlsPlayer } from "@/kernel/players/HlsPlayer";
import type { Recording } from "@/kernel/types/recording";
import { MotionSearchOverlay } from "./MotionSearchOverlay";
import { CameraPreviewController, PreviewScrubber } from "./PreviewScrubber";
import {
  fetchPreviewClips,
  fetchPreviewFrames,
  fetchRecordings,
  hasRecordingAtTime,
} from "./playbackApi";
import type { PlaybackRate, PreviewClip, ReviewSegment } from "./types";
import { formatTimeHms, type TimeFormatSetting } from "./timeFormat";
import tileStyles from "../live/LiveTile.module.css";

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
    setVodReady(false);
    setVodError(false);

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

  useEffect(() => {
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

    const nowMs = Date.now();
    const minIntervalMs = solo ? 120 : 280;
    const progress =
      videoEl && recordings.length > 0
        ? controller.getProgress(videoEl.currentTime)
        : 0;
    const drift = Math.abs(progress - clockTime);

    if (playing) {
      if (drift > 2.5 && nowMs - lastSeekMsRef.current >= minIntervalMs) {
        lastSeekMsRef.current = nowMs;
        controller.seekToTimestamp(clockTime, true);
      } else if (videoEl?.paused) {
        controller.play();
      }
    } else if (drift > 0.9 && nowMs - lastSeekMsRef.current >= minIntervalMs) {
      lastSeekMsRef.current = nowMs;
      controller.seekToTimestamp(clockTime, false);
    } else if (!playing && videoEl && !videoEl.paused) {
      controller.pause();
    }
  }, [
    clockTime,
    controller,
    hasRecAtClock,
    playing,
    rate,
    recordings.length,
    scrubbing,
    solo,
    videoEl,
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
      if (video && video.videoWidth > 0 && video.videoHeight > 0) {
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
  }, [camera, clockTime, hasRecAtClock, t, toast]);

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

  const playlistUrl = useMemo(
    () => vodPlaylistUrl(camera, windowStart, windowEnd),
    [camera, windowEnd, windowStart],
  );
  const hlsSource = useMemo(() => ({ playlist: playlistUrl }), [playlistUrl]);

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

      {inViewport && recordings.length > 0 && (
        <div
          className={tileStyles.mediaLayer}
          style={{ zIndex: 1, opacity: showVodLayer ? 1 : 0 }}
        >
          <HlsPlayer
            source={hlsSource}
            videoRef={handleVideoRef}
            muted={muted}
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
