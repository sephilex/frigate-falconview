/**
 * Individual live camera tile: idle restraint, width-driven controls,
 * protocol/quality selection (no HLS), snapshot download, PiP, fullscreen,
 * enlarge 2x2, drag-swap trigger, and WS activity overlays.
 */
import {
  ArrowLeft,
  ArrowRight,
  BellRing,
  Camera,
  Check,
  Ellipsis,
  Expand,
  Lock,
  Minimize,
  PictureInPicture2,
  RefreshCw,
  ScanSearch,
  TriangleAlert,
  Unplug,
  Video,
  VideoOff,
  Volume2,
  VolumeX,
  WifiOff,
} from "lucide-react";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { Link, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { apiClient } from "@/api/client";
import { isTranscodeQualityId, useViewTranscode } from "@/api/transcode";
import type { ShellCameraConfig, ShellConfig } from "@/auth/types";
import controls from "@/components/controls.module.css";
import { useToast } from "@/components/toastContext";
import { useObjectLabel } from "@/i18n/objectLabel";
import type { PlayerStatus } from "@/kernel/players/types";
import { useWsConnectionStatus } from "@/kernel/ws/hooks";
import { formatTimeHms, type TimeFormatSetting } from "../playback/timeFormat";
import {
  getTranscodeProtocols,
  isStreamRestreamed,
  LIVE_PROTOCOLS,
} from "./liveProtocol";
import { LiveStreamPlayer } from "./LiveStreamPlayer";
import { pickAutoStreamQuality } from "./packing";
import type { TranscodeFailure } from "./TranscodedLivePlayer";
import type {
  LiveProtocol,
  LiveProtocolSetting,
  StreamQualitySetting,
  TileVisualState,
} from "./types";
import {
  useCameraLiveStatus,
  useCameraSwitchTopic,
  useLiveReviewsTopic,
} from "./wsHooks";
import styles from "./LiveTile.module.css";

export type LiveTileProps = {
  camera: string;
  cameraConfig?: ShellCameraConfig;
  config?: ShellConfig;
  label: string;
  timeZone?: string;
  timeFormat?: TimeFormatSetting;
  solo?: boolean;
  big?: boolean;
  tileWidth?: number;
  isAdmin: boolean;
  reducedBlur: boolean;
  canApplyBlur: boolean;
  onBlurHoverChange?: (camera: string, active: boolean) => void;
  protocolSetting: LiveProtocolSetting;
  qualitySetting: StreamQualitySetting;
  onProtocolSettingChange: (protocol: LiveProtocolSetting) => void;
  onQualitySettingChange: (quality: StreamQualitySetting) => void;
  onToggleBig?: () => void;
  onMoveStep?: (delta: -1 | 1) => void;
  canMoveEarlier?: boolean;
  canMoveLater?: boolean;
  onStartMotionSearch?: () => void;
  onDragPointerDown?: (event: ReactPointerEvent<HTMLElement>) => void;
  wasDraggedRef?: React.RefObject<boolean>;
  dragActive?: boolean;
  dropTarget?: boolean;
  forceVisible?: boolean;
  micEnabled?: boolean;
  clickMoveActive?: boolean;
  onClickMovePtz?: (pan: number, tilt: number) => void;
};

type TileMenuKind = "protocol" | "quality" | "more" | null;

export function LiveTile({
  camera,
  cameraConfig,
  config,
  label,
  timeZone,
  timeFormat,
  solo = false,
  big = false,
  tileWidth = 480,
  isAdmin,
  reducedBlur,
  canApplyBlur,
  onBlurHoverChange,
  protocolSetting,
  qualitySetting,
  onProtocolSettingChange,
  onQualitySettingChange,
  onToggleBig,
  onMoveStep,
  canMoveEarlier = false,
  canMoveLater = false,
  onStartMotionSearch,
  onDragPointerDown,
  wasDraggedRef,
  dragActive = false,
  dropTarget = false,
  forceVisible = false,
  micEnabled = false,
  clickMoveActive = false,
  onClickMovePtz,
}: LiveTileProps) {
  const { t } = useTranslation(["fv/live", "fv/common"]);
  const toast = useToast();
  const navigate = useNavigate();
  const tileRef = useRef<HTMLDivElement>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const lastPointerTypeRef = useRef<string>("mouse");
  const touchTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(
    undefined,
  );

  const [inViewport, setInViewport] = useState(forceVisible);
  const [playerStatus, setPlayerStatus] = useState<PlayerStatus>("connecting");
  const [activeProtocol, setActiveProtocol] = useState<LiveProtocol>("webrtc");
  const [fallbackReason, setFallbackReason] = useState<string | null>(null);
  const [resolvedQuality, setResolvedQuality] = useState<"main" | "sub">("sub");
  const [hasMultipleStreams, setHasMultipleStreams] = useState(false);
  const [audioEnabled, setAudioEnabled] = useState(false);
  const [touchShown, setTouchShown] = useState(false);
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const [openMenu, setOpenMenu] = useState<TileMenuKind>(null);
  const [lastLiveAt, setLastLiveAt] = useState<number>(() =>
    Math.floor(Date.now() / 1000),
  );
  const [offlineSince, setOfflineSince] = useState<number | null>(null);

  const wsConnection = useWsConnectionStatus();
  const liveActivity = useCameraLiveStatus(camera);
  const reviewUpdate = useLiveReviewsTopic();
  const { send: sendEnabled } = useCameraSwitchTopic(camera, "enabled");
  const { payload: recTopic } = useCameraSwitchTopic(camera, "recordings");

  // Track intersection so off-screen tiles do not consume decoders; when
  // forceVisible is true (solo / tests), connect immediately.
  useEffect(() => {
    if (forceVisible) {
      setInViewport(true);
      return;
    }
    const el = tileRef.current;
    if (!el || typeof IntersectionObserver === "undefined") {
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.target === el) {
            setInViewport(entry.isIntersecting);
          }
        }
      },
      { threshold: 0.1 },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [forceVisible]);

  // Active alert from WS reviews topic
  const [activeAlert, setActiveAlert] = useState(false);
  useEffect(() => {
    if (!reviewUpdate) return;
    if (reviewUpdate.after.camera !== camera) return;
    if (reviewUpdate.after.severity === "alert") {
      setActiveAlert(reviewUpdate.type !== "end");
    }
  }, [reviewUpdate, camera]);

  const cameraEnabled =
    liveActivity.enabled !== undefined
      ? liveActivity.enabled
      : cameraConfig?.enabled !== false;

  const visualState: TileVisualState = useMemo(() => {
    if (wsConnection === "disconnected") return "stale";
    if (!cameraEnabled) return "disabled";
    if (liveActivity.offline) return "offline";
    if (playerStatus === "error") return "reconnecting";
    if (playerStatus === "playing") return "live";
    return "connecting";
  }, [wsConnection, cameraEnabled, liveActivity.offline, playerStatus]);

  useEffect(() => {
    if (visualState === "live") {
      setLastLiveAt(Math.floor(Date.now() / 1000));
      setOfflineSince(null);
    } else if (visualState === "offline" && offlineSince === null) {
      setOfflineSince(Math.floor(Date.now() / 1000));
    }
  }, [visualState, offlineSince]);

  // Report active blur demand for the <=3 concurrent blurred overlays budget
  const controlsShown = hovered || focused || touchShown || openMenu !== null;
  useEffect(() => {
    onBlurHoverChange?.(camera, controlsShown);
    return () => onBlurHoverChange?.(camera, false);
  }, [camera, controlsShown, onBlurHoverChange]);

  // Close menus on outside pointerdown or Escape
  useEffect(() => {
    if (!openMenu) return;
    const onPointerDown = (event: PointerEvent) => {
      if (!tileRef.current?.contains(event.target as Node)) {
        setOpenMenu(null);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        setOpenMenu(null);
      }
    };
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [openMenu]);

  useEffect(() => {
    return () => {
      if (touchTimerRef.current) clearTimeout(touchTimerRef.current);
    };
  }, []);

  // Transcoded qualities are offered in the single camera view only, so that a
  // wall never starts more transcodes than the server allows. There a camera
  // saved with one plays its sub stream.
  const { loaded: transcodeLoaded, liveQualities } = useViewTranscode();
  const restreamed = [
    camera,
    ...Object.values(cameraConfig?.live?.streams ?? {}),
  ].some((name) => isStreamRestreamed(name, config));
  const transcodeOptions =
    solo && restreamed && getTranscodeProtocols("auto").length > 0
      ? liveQualities
      : [];
  const [transcodeFailed, setTranscodeFailed] = useState(false);
  const savedTranscode = isTranscodeQualityId(qualitySetting)
    ? qualitySetting
    : null;
  const transcodeQuality =
    !transcodeFailed &&
    !micEnabled &&
    transcodeOptions.some((item) => item.id === savedTranscode)
      ? savedTranscode
      : null;
  // do not start another stream while a saved quality is still unknown
  const transcodePending = solo && savedTranscode !== null && !transcodeLoaded;
  // what the player and the menu use when no transcode is playing
  const streamQuality: "auto" | "main" | "sub" = !isTranscodeQualityId(
    qualitySetting,
  )
    ? qualitySetting
    : !solo || (transcodeLoaded && (transcodeFailed || micEnabled))
      ? "sub"
      : "auto";
  // a wall tile never plays a transcode: its saved one shows as the sub stream
  const selectedQuality = transcodeQuality ?? streamQuality;

  const handleTranscodeFailed = useCallback(
    (reason: TranscodeFailure) => {
      setTranscodeFailed(true);
      toast.error(
        t(reason === "busy" ? "transcode.liveBusy" : "transcode.liveFailed", {
          name: label,
        }),
      );
    },
    [label, t, toast],
  );

  const autoQuality = useMemo(
    () =>
      pickAutoStreamQuality(
        tileWidth,
        typeof window !== "undefined" ? window.devicePixelRatio || 1 : 1,
      ),
    [tileWidth],
  );

  const handleProtocolState = useCallback(
    (
      active: LiveProtocol,
      fallback: { from: LiveProtocol; to: LiveProtocol } | null,
      notRestreamed: boolean,
    ) => {
      setActiveProtocol(active);
      if (fallback) {
        setFallbackReason(
          t("tile.fallbackReason", {
            from: fallback.from.toUpperCase(),
            proto: fallback.to.toUpperCase(),
          }),
        );
      } else if (notRestreamed && protocolSetting === "auto") {
        setFallbackReason(t("tile.notRestreamed"));
      } else {
        setFallbackReason(null);
      }
    },
    [protocolSetting, t],
  );

  const handleStreamInfo = useCallback(
    (quality: "main" | "sub", hasMulti: boolean) => {
      setResolvedQuality(quality);
      setHasMultipleStreams(hasMulti);
    },
    [],
  );

  const handleSnapshot = useCallback(async () => {
    try {
      const response = await apiClient.get<Blob>(
        `${encodeURIComponent(camera)}/latest.jpg`,
        { responseType: "blob", params: { ts: Date.now() } },
      );
      const url = URL.createObjectURL(response.data);
      const link = document.createElement("a");
      link.href = url;
      link.download = `${camera}_${Math.floor(Date.now() / 1000)}.jpg`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
      toast.success(t("tile.snapshotSaved"));
    } catch {
      toast.error(t("tile.snapshotFailed"));
    }
  }, [camera, toast, t]);

  const handlePip = useCallback(async () => {
    try {
      if (document.pictureInPictureElement) {
        await document.exitPictureInPicture();
        return;
      }
      const video = videoRef.current;
      if (video && typeof video.requestPictureInPicture === "function") {
        await video.requestPictureInPicture();
        return;
      }
      const canvas = tileRef.current?.querySelector("canvas");
      if (canvas && typeof canvas.captureStream === "function") {
        const tempVideo = document.createElement("video");
        tempVideo.muted = true;
        tempVideo.srcObject = canvas.captureStream(8);
        await tempVideo.play();
        await tempVideo.requestPictureInPicture();
        return;
      }
      toast.info(t("tile.pipUnsupported"));
    } catch {
      toast.info(t("tile.pipUnsupported"));
    }
  }, [toast, t]);

  const handleTileFullscreen = useCallback(async () => {
    const el = tileRef.current;
    if (!el) return;
    try {
      if (document.fullscreenElement) {
        await document.exitFullscreen();
        return;
      }
      if (typeof el.requestFullscreen === "function") {
        await el.requestFullscreen();
        return;
      }
      toast.info(t("tile.fullscreenDenied"));
    } catch {
      toast.info(t("tile.fullscreenDenied"));
    }
  }, [toast, t]);

  const handleEnableCamera = useCallback(() => {
    if (wsConnection !== "open") {
      toast.error(t("tile.enableFailed", { name: label }));
      return;
    }
    try {
      sendEnabled("ON", true);
      toast.success(t("tile.cameraEnabled", { name: label }));
    } catch {
      toast.error(t("tile.enableFailed", { name: label }));
    }
  }, [wsConnection, sendEnabled, toast, t, label]);

  const handleMuteToggle = useCallback(() => {
    if (activeProtocol === "jsmpeg" && !audioEnabled) {
      toast.info(t("tile.jsmpegNoAudio"));
      return;
    }
    setAudioEnabled((prev) => !prev);
  }, [activeProtocol, audioEnabled, toast, t]);

  const objectLabel = useObjectLabel();
  const activityObj = liveActivity.activeObjects[0];
  const translatedActivityLabel = objectLabel(activityObj?.label?.trim());
  const activitySeverity: "alert" | "detection" | null =
    visualState === "live"
      ? activeAlert
        ? "alert"
        : activityObj || liveActivity.activeMotion
          ? "detection"
          : null
      : null;

  const statusText = useMemo(() => {
    if (visualState === "offline") {
      const mins = offlineSince
        ? Math.max(0, Math.floor((Date.now() / 1000 - offlineSince) / 60))
        : 0;
      return mins > 0
        ? t("tile.status.offline", { minutes: mins })
        : t("tile.status.offlineZero");
    }
    return t(`tile.status.${visualState}`);
  }, [visualState, offlineSince, t]);

  const activityAriaSuffix = activitySeverity
    ? translatedActivityLabel
      ? activitySeverity === "alert"
        ? `, ${t("tile.activityAlert", { label: translatedActivityLabel })}`
        : `, ${t("tile.activityDetection", { label: translatedActivityLabel })}`
      : `, ${t(`inspector.severity.${activitySeverity}`)}`
    : "";

  const tileAriaLabel = `${t("tile.openCameraAria", { name: label, status: statusText })}${activityAriaSuffix}`;

  const protocolDisplay =
    activeProtocol === "webrtc"
      ? "WebRTC"
      : activeProtocol === "mse"
        ? "MSE"
        : "JSMpeg";

  const qualityDisplay =
    transcodeQuality ??
    (resolvedQuality === "main" ? t("tile.qualityMain") : t("tile.qualitySub"));

  const recordingBadgeVisible =
    solo &&
    visualState === "live" &&
    (recTopic === "ON" ||
      (recTopic === null && cameraConfig?.record?.enabled !== false));

  const tileClassNames = [
    styles.tile,
    big && !solo ? styles.tileBig : "",
    solo ? styles.tileSolo : "",
    solo && clickMoveActive ? styles.tileSoloClickMove : "",
    visualState === "disabled" ? styles.tileDisabled : "",
    activitySeverity === "alert" ? styles.tileAlert : "",
    activitySeverity === "detection" ? styles.tileDetection : "",
    touchShown ? styles.tileShown : "",
    dragActive ? styles.tileDragging : "",
    dropTarget ? styles.tileDropTarget : "",
  ]
    .filter(Boolean)
    .join(" ");

  const useBlurOnControls = !reducedBlur && canApplyBlur && controlsShown;

  return (
    <div
      ref={tileRef}
      className={tileClassNames}
      data-tile-camera={camera}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      onFocusCapture={() => setFocused(true)}
      onBlurCapture={(event) => {
        if (!tileRef.current?.contains(event.relatedTarget as Node)) {
          setFocused(false);
        }
      }}
      onPointerDown={(event) => {
        lastPointerTypeRef.current = event.pointerType;
        if (!solo) {
          onDragPointerDown?.(event);
        }
      }}
    >
      {visualState !== "disabled" ? (
        <LiveStreamPlayer
          camera={camera}
          cameraConfig={cameraConfig}
          config={config}
          visible={inViewport}
          enabled={cameraEnabled && !transcodePending}
          protocolSetting={protocolSetting}
          qualitySetting={streamQuality}
          transcodeQuality={transcodeQuality}
          onTranscodeFailed={handleTranscodeFailed}
          autoQuality={autoQuality}
          audioEnabled={audioEnabled}
          micEnabled={micEnabled}
          videoRef={videoRef}
          onProtocolState={handleProtocolState}
          onStatusChange={setPlayerStatus}
          onStreamInfo={handleStreamInfo}
        />
      ) : null}

      {/* Middle status overlays (stale / reconnecting / offline / disabled) */}
      {visualState === "stale" ||
      visualState === "reconnecting" ||
      visualState === "offline" ||
      visualState === "disabled" ? (
        <div className={styles.centerOverlay}>
          {visualState === "stale" ? (
            <WifiOff size={20} strokeWidth={1.75} aria-hidden />
          ) : visualState === "reconnecting" ? (
            <RefreshCw size={20} strokeWidth={1.75} aria-hidden />
          ) : visualState === "offline" ? (
            <Unplug size={20} strokeWidth={1.75} aria-hidden />
          ) : (
            <VideoOff size={20} strokeWidth={1.75} aria-hidden />
          )}
          <span className={styles.centerTitle}>{statusText}</span>
          {visualState !== "disabled" ? (
            <span className={`mono ${styles.wideText}`}>
              {t("tile.lastFrameAt", {
                time: formatTimeHms(lastLiveAt, { timeZone, timeFormat }),
              })}
            </span>
          ) : null}
          {visualState === "offline" && isAdmin ? (
            <Link
              to="/system/cameras"
              className={`${controls.button} ${styles.centerOverlayAction}`}
            >
              {t("tile.viewDiagnostics")}
            </Link>
          ) : null}
          {visualState === "disabled" && isAdmin ? (
            <button
              type="button"
              className={`${controls.button} ${styles.centerOverlayAction}`}
              onClick={handleEnableCamera}
            >
              {t("tile.enableCamera")}
            </button>
          ) : null}
        </div>
      ) : null}

      {/* Primary open / click overlay */}
      {!solo ? (
        <Link
          to={`/live/${encodeURIComponent(camera)}`}
          className={styles.tileOpen}
          data-camera={camera}
          aria-label={tileAriaLabel}
          onClick={(event) => {
            if (wasDraggedRef?.current) {
              event.preventDefault();
              return;
            }
            if (
              lastPointerTypeRef.current !== "mouse" &&
              (tileRef.current?.clientWidth ?? tileWidth) >= 240 &&
              !touchShown
            ) {
              event.preventDefault();
              setTouchShown(true);
              if (touchTimerRef.current) clearTimeout(touchTimerRef.current);
              touchTimerRef.current = setTimeout(
                () => setTouchShown(false),
                3000,
              );
            }
          }}
        >
          <span className="sr">{label}</span>
        </Link>
      ) : (
        <button
          type="button"
          className={styles.tileOpen}
          data-camera={camera}
          aria-label={tileAriaLabel}
          onClick={(event) => {
            if (clickMoveActive && onClickMovePtz && tileRef.current) {
              const rect = tileRef.current.getBoundingClientRect();
              const normX = (event.clientX - rect.left) / rect.width;
              const normY = (event.clientY - rect.top) / rect.height;
              const pan = (normX - 0.5) * 2;
              const tilt = (0.5 - normY) * 2;
              onClickMovePtz(pan, tilt);
              return;
            }
            if (lastPointerTypeRef.current !== "mouse") {
              setTouchShown((prev) => !prev);
              if (touchTimerRef.current) clearTimeout(touchTimerRef.current);
              touchTimerRef.current = setTimeout(
                () => setTouchShown(false),
                3000,
              );
            }
          }}
        >
          <span className="sr">{label}</span>
        </button>
      )}

      {/* Bottom row: the name pill shrinks (ellipsis) beside the control bar,
          so the two never overlap at any tile width. */}
      <div className={styles.bottomRow}>
        {/* Idle bottom-left pill: solid translucent, never blurred */}
        <div className={styles.pill}>
          {visualState === "live" ? (
            <i className={styles.liveDot} aria-hidden />
          ) : null}
          <span className={styles.pillName}>{label}</span>
          {visualState === "live" && !activitySeverity ? (
            <span className={styles.w480}>{t("tile.status.live")}</span>
          ) : null}
          {activitySeverity ? (
            <span
              className={`${styles.activityBadge} ${
                activitySeverity === "alert"
                  ? styles.activityAlert
                  : styles.activityDetection
              }`}
            >
              {activitySeverity === "alert" ? (
                <BellRing size={13} strokeWidth={1.75} aria-hidden />
              ) : (
                <ScanSearch size={13} strokeWidth={1.75} aria-hidden />
              )}
              {translatedActivityLabel ? (
                <span className={styles.w240}>{translatedActivityLabel}</span>
              ) : null}
            </span>
          ) : null}
          {visualState === "connecting" ? (
            <span>{t("tile.status.connecting")}</span>
          ) : null}
          {visualState === "live" &&
          fallbackReason &&
          activeProtocol === "jsmpeg" ? (
            <span
              className={styles.warnBadge}
              title={fallbackReason}
              role="img"
              aria-label={fallbackReason}
            >
              <TriangleAlert size={13} strokeWidth={1.75} aria-hidden />
            </span>
          ) : null}
        </div>

        {/* Hover / focus control bar */}
        {visualState !== "disabled" ? (
          <div
            className={styles.ctlBar}
            data-blur={useBlurOnControls ? "true" : undefined}
          >
            {visualState === "live" ? (
              <>
                <button
                  type="button"
                  className={styles.ctl}
                  aria-label={audioEnabled ? t("tile.mute") : t("tile.unmute")}
                  title={audioEnabled ? t("tile.mute") : t("tile.unmute")}
                  aria-pressed={audioEnabled}
                  onClick={handleMuteToggle}
                >
                  {audioEnabled ? (
                    <Volume2 size={16} strokeWidth={1.75} aria-hidden />
                  ) : (
                    <VolumeX size={16} strokeWidth={1.75} aria-hidden />
                  )}
                </button>

                <button
                  type="button"
                  className={`${styles.ctl} ${solo ? "" : styles.w480}`}
                  aria-label={t("tile.snapshot")}
                  title={t("tile.snapshot")}
                  onClick={() => void handleSnapshot()}
                >
                  <Camera size={16} strokeWidth={1.75} aria-hidden />
                </button>

                {solo ? (
                  <button
                    type="button"
                    className={styles.ctl}
                    aria-label={t("tile.pip")}
                    title={t("tile.pip")}
                    onClick={() => void handlePip()}
                  >
                    <PictureInPicture2
                      size={16}
                      strokeWidth={1.75}
                      aria-hidden
                    />
                  </button>
                ) : null}
              </>
            ) : null}

            {/* Live protocol selector (WebRTC / MSE / JSMpeg, NEVER HLS) */}
            <div className={styles.menuHost}>
              <button
                type="button"
                className={`${styles.ctl} ${styles.ctlTxt} ${solo ? "" : styles.w480}`}
                aria-label={`${t("tile.protocolMenuTitle")}: ${protocolDisplay}`}
                title={
                  fallbackReason ??
                  `${t("tile.protocolMenuTitle")}: ${protocolDisplay}`
                }
                aria-haspopup="menu"
                aria-expanded={openMenu === "protocol"}
                onClick={() =>
                  setOpenMenu((prev) =>
                    prev === "protocol" ? null : "protocol",
                  )
                }
              >
                {protocolSetting !== "auto" ? (
                  <Lock size={12} strokeWidth={1.75} aria-hidden />
                ) : null}
                <span>{protocolDisplay}</span>
              </button>
              {openMenu === "protocol" ? (
                <div
                  className={styles.tileMenu}
                  role="menu"
                  aria-label={t("tile.protocolMenuTitle")}
                  data-reduced-blur={reducedBlur ? "true" : undefined}
                >
                  <p className={styles.tileMenuHead}>
                    {t("tile.protocolMenuTitle")}
                  </p>
                  <button
                    type="button"
                    role="menuitemradio"
                    aria-checked={protocolSetting === "auto"}
                    className={styles.tileMenuItem}
                    onClick={() => {
                      onProtocolSettingChange("auto");
                      setOpenMenu(null);
                    }}
                  >
                    <span className={styles.grow}>
                      {t("tile.protocolAuto")}
                    </span>
                    <span className={styles.tileMenuHint}>
                      {t("tile.protocolAutoHint")}
                    </span>
                    {protocolSetting === "auto" ? (
                      <Check size={14} strokeWidth={1.75} aria-hidden />
                    ) : null}
                  </button>
                  {LIVE_PROTOCOLS.map((proto) => (
                    <button
                      key={proto}
                      type="button"
                      role="menuitemradio"
                      aria-checked={protocolSetting === proto}
                      disabled={transcodeQuality !== null && proto === "jsmpeg"}
                      className={styles.tileMenuItem}
                      onClick={() => {
                        onProtocolSettingChange(proto);
                        setOpenMenu(null);
                      }}
                    >
                      <span className={styles.grow}>
                        {proto === "webrtc"
                          ? "WebRTC"
                          : proto === "mse"
                            ? "MSE"
                            : "JSMpeg"}
                      </span>
                      <span className={styles.tileMenuHint}>
                        {t(`tile.protocolHints.${proto}`)}
                      </span>
                      {protocolSetting === proto ? (
                        <Check size={14} strokeWidth={1.75} aria-hidden />
                      ) : null}
                    </button>
                  ))}
                </div>
              ) : null}
            </div>

            {/* a slow transcode must stay cancellable while it connects */}
            {visualState === "live" || savedTranscode !== null ? (
              <div className={styles.menuHost}>
                <button
                  type="button"
                  className={`${styles.ctl} ${styles.ctlTxt} ${solo ? "" : styles.w480}`}
                  aria-label={`${t("tile.qualityMenuTitle")}: ${qualityDisplay}`}
                  aria-haspopup="menu"
                  aria-expanded={openMenu === "quality"}
                  onClick={() =>
                    setOpenMenu((prev) =>
                      prev === "quality" ? null : "quality",
                    )
                  }
                >
                  {selectedQuality !== "auto" ? (
                    <Lock size={12} strokeWidth={1.75} aria-hidden />
                  ) : null}
                  <span>{qualityDisplay}</span>
                </button>
                {openMenu === "quality" ? (
                  <div
                    className={styles.tileMenu}
                    role="menu"
                    aria-label={t("tile.qualityMenuTitle")}
                    data-reduced-blur={reducedBlur ? "true" : undefined}
                  >
                    <p className={styles.tileMenuHead}>
                      {t("tile.qualityMenuTitle")}
                    </p>
                    {(["auto", "main", "sub"] as const).map((q) => (
                      <button
                        key={q}
                        type="button"
                        role="menuitemradio"
                        aria-checked={selectedQuality === q}
                        disabled={q !== "auto" && !hasMultipleStreams}
                        className={styles.tileMenuItem}
                        onClick={() => {
                          setTranscodeFailed(false);
                          onQualitySettingChange(q);
                          setOpenMenu(null);
                        }}
                      >
                        <span className={styles.grow}>
                          {q === "auto"
                            ? t("tile.qualityAuto")
                            : q === "main"
                              ? t("tile.qualityMain")
                              : t("tile.qualitySub")}
                        </span>
                        {selectedQuality === q ? (
                          <Check size={14} strokeWidth={1.75} aria-hidden />
                        ) : null}
                      </button>
                    ))}
                    {transcodeOptions.map((item) => (
                      <button
                        key={item.id}
                        type="button"
                        role="menuitemradio"
                        aria-checked={selectedQuality === item.id}
                        className={styles.tileMenuItem}
                        onClick={() => {
                          setTranscodeFailed(false);
                          onQualitySettingChange(item.id);
                          setOpenMenu(null);
                        }}
                      >
                        <span className={styles.grow}>{item.id}</span>
                        <span className={styles.tileMenuHint}>
                          {t("transcode.bitrate", { value: item.bitrate })}
                        </span>
                        {selectedQuality === item.id ? (
                          <Check size={14} strokeWidth={1.75} aria-hidden />
                        ) : null}
                      </button>
                    ))}
                  </div>
                ) : null}
              </div>
            ) : null}

            {!solo ? (
              <>
                <button
                  type="button"
                  className={styles.ctl}
                  aria-label={big ? t("tile.restoreSize") : t("tile.enlarge")}
                  title={big ? t("tile.restoreSize") : t("tile.enlarge")}
                  aria-pressed={big}
                  onClick={onToggleBig}
                >
                  {big ? (
                    <Minimize size={16} strokeWidth={1.75} aria-hidden />
                  ) : (
                    <Expand size={16} strokeWidth={1.75} aria-hidden />
                  )}
                </button>

                <div className={styles.menuHost}>
                  <button
                    type="button"
                    className={styles.ctl}
                    aria-label={t("tile.moreAria", { name: label })}
                    title={t("tile.moreAria", { name: label })}
                    aria-haspopup="menu"
                    aria-expanded={openMenu === "more"}
                    onClick={() =>
                      setOpenMenu((prev) => (prev === "more" ? null : "more"))
                    }
                  >
                    <Ellipsis size={16} strokeWidth={1.75} aria-hidden />
                  </button>
                  {openMenu === "more" ? (
                    <div
                      className={styles.tileMenu}
                      role="menu"
                      aria-label={t("tile.moreAria", { name: label })}
                      data-reduced-blur={reducedBlur ? "true" : undefined}
                    >
                      <button
                        type="button"
                        role="menuitem"
                        className={styles.tileMenuItem}
                        onClick={() => {
                          setOpenMenu(null);
                          navigate(`/live/${encodeURIComponent(camera)}`);
                        }}
                      >
                        <Video size={14} strokeWidth={1.75} aria-hidden />
                        <span>{t("tile.openSingle")}</span>
                      </button>
                      <button
                        type="button"
                        role="menuitem"
                        className={styles.tileMenuItem}
                        onClick={() => {
                          setOpenMenu(null);
                          onToggleBig?.();
                        }}
                      >
                        {big ? (
                          <Minimize size={14} strokeWidth={1.75} aria-hidden />
                        ) : (
                          <Expand size={14} strokeWidth={1.75} aria-hidden />
                        )}
                        <span>
                          {big ? t("tile.restoreSize") : t("tile.enlarge")}
                        </span>
                      </button>
                      {onStartMotionSearch ? (
                        <button
                          type="button"
                          role="menuitem"
                          className={styles.tileMenuItem}
                          onClick={() => {
                            setOpenMenu(null);
                            onStartMotionSearch();
                          }}
                        >
                          <ScanSearch
                            size={14}
                            strokeWidth={1.75}
                            aria-hidden
                          />
                          <span>{t("tile.motionSearch")}</span>
                        </button>
                      ) : null}
                      <p className={styles.tileMenuHead}>
                        {t("tile.positionSection")}
                      </p>
                      <button
                        type="button"
                        role="menuitem"
                        className={styles.tileMenuItem}
                        disabled={!canMoveEarlier}
                        onClick={() => {
                          setOpenMenu(null);
                          onMoveStep?.(-1);
                        }}
                      >
                        <ArrowLeft size={14} strokeWidth={1.75} aria-hidden />
                        <span>{t("tile.moveEarlier")}</span>
                      </button>
                      <button
                        type="button"
                        role="menuitem"
                        className={styles.tileMenuItem}
                        disabled={!canMoveLater}
                        onClick={() => {
                          setOpenMenu(null);
                          onMoveStep?.(1);
                        }}
                      >
                        <ArrowRight size={14} strokeWidth={1.75} aria-hidden />
                        <span>{t("tile.moveLater")}</span>
                      </button>
                    </div>
                  ) : null}
                </div>
              </>
            ) : (
              <button
                type="button"
                className={styles.ctl}
                aria-label={t("tile.fullscreen")}
                title={t("tile.fullscreen")}
                onClick={() => void handleTileFullscreen()}
              >
                <Expand size={16} strokeWidth={1.75} aria-hidden />
              </button>
            )}
          </div>
        ) : null}
      </div>

      {recordingBadgeVisible ? (
        <div className={styles.recordingBadge}>
          <i className={styles.liveDot} aria-hidden />
          <span>{t("tile.status.recording")}</span>
        </div>
      ) : null}
    </div>
  );
}
