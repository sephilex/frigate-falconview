/**
 * Live stream player wrapper: connects WebRtcPlayer, MsePlayer, and JSMpegPlayer
 * with automatic fallback (webrtc -> mse -> jsmpeg), capability gating, and
 * snapshot preservation while streams connect or switch quality.
 *
 * HLS is intentionally excluded from live protocols (DESIGN.md D7).
 */
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type Ref,
} from "react";
import { snapshotUrl } from "@/api/media";
import type { ShellCameraConfig, ShellConfig } from "@/auth/types";
import { JSMpegPlayer } from "@/kernel/players/JSMpegPlayer";
import { MsePlayer } from "@/kernel/players/MsePlayer";
import { WebRtcPlayer } from "@/kernel/players/WebRTCPlayer";
import type { PlayerStatus } from "@/kernel/players/types";
import {
  getProtocolCandidates,
  isStreamRestreamed,
  nextFallbackProtocol,
  resolveCameraStream,
  resolveInitialProtocol,
} from "./liveProtocol";
import {
  TranscodedLivePlayer,
  type TranscodeFailure,
} from "./TranscodedLivePlayer";
import type { TranscodeQualityId } from "@/api/transcode";
import type { LiveProtocol, LiveProtocolSetting } from "./types";
import styles from "./LiveTile.module.css";

export type LiveStreamPlayerProps = {
  camera: string;
  cameraConfig?: ShellCameraConfig;
  config?: ShellConfig;
  visible: boolean;
  enabled: boolean;
  protocolSetting: LiveProtocolSetting;
  qualitySetting: "auto" | "main" | "sub";
  /** play a transcoded stream of this quality instead of a camera stream */
  transcodeQuality?: TranscodeQualityId | null;
  onTranscodeFailed?: (reason: TranscodeFailure) => void;
  autoQuality: "main" | "sub";
  audioEnabled: boolean;
  micEnabled?: boolean;
  pip?: boolean;
  videoRef?: Ref<HTMLVideoElement>;
  onProtocolState?: (
    active: LiveProtocol,
    fallbackInfo: { from: LiveProtocol; to: LiveProtocol } | null,
    notRestreamed: boolean,
  ) => void;
  onStatusChange?: (status: PlayerStatus) => void;
  onStreamInfo?: (
    resolvedQuality: "main" | "sub",
    hasMultiple: boolean,
  ) => void;
};

export function LiveStreamPlayer({
  camera,
  cameraConfig,
  config,
  visible,
  enabled,
  protocolSetting,
  qualitySetting,
  transcodeQuality = null,
  onTranscodeFailed,
  autoQuality,
  audioEnabled,
  micEnabled = false,
  pip = false,
  videoRef,
  onProtocolState,
  onStatusChange,
  onStreamInfo,
}: LiveStreamPlayerProps) {
  const { streamName, resolvedQuality, hasMultipleStreams } = useMemo(
    () =>
      resolveCameraStream(camera, cameraConfig, qualitySetting, autoQuality),
    [camera, cameraConfig, qualitySetting, autoQuality],
  );

  const restreamed = useMemo(
    () => isStreamRestreamed(streamName, config),
    [streamName, config],
  );
  const candidates = useMemo(
    () => getProtocolCandidates(restreamed),
    [restreamed],
  );

  const [activeProtocol, setActiveProtocol] = useState<LiveProtocol>(() =>
    resolveInitialProtocol(protocolSetting, restreamed),
  );
  const [fallbackInfo, setFallbackInfo] = useState<{
    from: LiveProtocol;
    to: LiveProtocol;
  } | null>(null);
  const [playerStatus, setPlayerStatus] = useState<PlayerStatus>("connecting");
  const [snapshotFailed, setSnapshotFailed] = useState(false);
  const [retryCount, setRetryCount] = useState(0);

  const prevResetKey = useRef("");
  const resetKey = `${camera}|${streamName}|${protocolSetting}|${restreamed}|${transcodeQuality}`;
  useEffect(() => {
    if (prevResetKey.current === resetKey) return;
    prevResetKey.current = resetKey;
    const next = resolveInitialProtocol(protocolSetting, restreamed);
    setActiveProtocol(next);
    setFallbackInfo(null);
    setPlayerStatus("connecting");
    setRetryCount(0);
  }, [resetKey, protocolSetting, restreamed]);

  // Bounded automatic retry when a locked single protocol encounters an error
  useEffect(() => {
    if (
      transcodeQuality ||
      protocolSetting === "auto" ||
      playerStatus !== "error" ||
      !visible ||
      !enabled ||
      retryCount >= 3
    ) {
      return;
    }
    const timer = setTimeout(() => {
      setPlayerStatus("connecting");
      setRetryCount((c) => c + 1);
    }, 3000);
    return () => clearTimeout(timer);
  }, [
    enabled,
    playerStatus,
    protocolSetting,
    retryCount,
    transcodeQuality,
    visible,
  ]);

  useEffect(() => {
    if (playerStatus === "playing" && retryCount > 0) {
      setRetryCount(0);
    }
  }, [playerStatus, retryCount]);

  useEffect(() => {
    onStreamInfo?.(resolvedQuality, hasMultipleStreams);
  }, [resolvedQuality, hasMultipleStreams, onStreamInfo]);

  useEffect(() => {
    if (transcodeQuality) return;
    onProtocolState?.(activeProtocol, fallbackInfo, !restreamed);
  }, [
    activeProtocol,
    fallbackInfo,
    restreamed,
    onProtocolState,
    transcodeQuality,
  ]);

  useEffect(() => {
    onStatusChange?.(playerStatus);
  }, [playerStatus, onStatusChange]);

  const handlePlayerStatus = useCallback((status: PlayerStatus) => {
    setPlayerStatus(status);
  }, []);

  const handlePlayerError = useCallback(() => {
    if (protocolSetting === "auto") {
      const next = nextFallbackProtocol(activeProtocol, candidates);
      if (next) {
        setFallbackInfo({ from: activeProtocol, to: next });
        setActiveProtocol(next);
        setPlayerStatus("connecting");
        return;
      }
    }
    setPlayerStatus("error");
  }, [protocolSetting, activeProtocol, candidates]);

  const showSnapshotBackdrop = playerStatus !== "playing";

  return (
    <div className={styles.mediaLayer}>
      {enabled && visible ? (
        transcodeQuality ? (
          <TranscodedLivePlayer
            key={`${camera}-${transcodeQuality}-${protocolSetting}`}
            camera={camera}
            quality={transcodeQuality}
            protocolSetting={protocolSetting}
            audioEnabled={audioEnabled}
            pip={pip}
            videoRef={videoRef}
            onProtocol={(active) => onProtocolState?.(active, null, false)}
            onStatusChange={handlePlayerStatus}
            onFailed={(reason) => onTranscodeFailed?.(reason)}
          />
        ) : activeProtocol === "webrtc" ? (
          <WebRtcPlayer
            key={`webrtc-${streamName}-${retryCount}`}
            camera={streamName}
            playbackEnabled={visible && enabled}
            audioEnabled={audioEnabled}
            microphoneEnabled={micEnabled}
            pip={pip}
            videoRef={videoRef}
            onStatusChange={handlePlayerStatus}
            onError={handlePlayerError}
          />
        ) : activeProtocol === "mse" ? (
          <MsePlayer
            key={`mse-${streamName}-${retryCount}`}
            camera={streamName}
            playbackEnabled={visible && enabled}
            audioEnabled={audioEnabled}
            playInBackground={false}
            pip={pip}
            videoRef={videoRef}
            onStatusChange={handlePlayerStatus}
            onError={handlePlayerError}
          />
        ) : (
          <JSMpegPlayer
            key={`jsmpeg-${camera}-${retryCount}`}
            camera={camera}
            playbackEnabled={visible && enabled}
            onStatusChange={handlePlayerStatus}
          />
        )
      ) : null}

      {showSnapshotBackdrop ? (
        snapshotFailed ? (
          <div className={styles.skeleton} aria-hidden="true" />
        ) : (
          <img
            className={styles.snapshotBackdrop}
            src={snapshotUrl(camera, 540)}
            alt=""
            loading="lazy"
            decoding="async"
            onError={() => setSnapshotFailed(true)}
          />
        )
      ) : null}
    </div>
  );
}
