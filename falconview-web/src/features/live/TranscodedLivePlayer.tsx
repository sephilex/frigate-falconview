/**
 * Live view of a transcoded stream (WebRTC or MSE only, never JSMpeg). The
 * stream is requested again before every connection because the server drops
 * unwatched ones. Failed attempts are limited, then the caller falls back.
 */
import { isAxiosError } from "axios";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type Ref,
} from "react";
import { requestLiveTranscode, type TranscodeQualityId } from "@/api/transcode";
import { MsePlayer } from "@/kernel/players/MsePlayer";
import { WebRtcPlayer } from "@/kernel/players/WebRTCPlayer";
import type { PlayerStatus } from "@/kernel/players/types";
import { getTranscodeProtocols } from "./liveProtocol";
import type { LiveProtocol, LiveProtocolSetting } from "./types";

export type TranscodeFailure = "busy" | "failed";

export const MAX_TRANSCODE_ATTEMPTS = 3;
export const TRANSCODE_RETRY_DELAY_MS = 2000;
/** playback this long clears the failed attempts */
export const TRANSCODE_STABLE_MS = 30_000;
/** the encoder starts at the next keyframe, 15 s away on some cameras */
export const TRANSCODE_FIRST_FRAME_TIMEOUT_MS = 25_000;
const TRANSCODE_MSE_TIMEOUT_SECONDS = 25;

type Props = {
  camera: string;
  quality: TranscodeQualityId;
  protocolSetting: LiveProtocolSetting;
  audioEnabled: boolean;
  pip?: boolean;
  videoRef?: Ref<HTMLVideoElement>;
  onProtocol: (active: LiveProtocol) => void;
  onStatusChange: (status: PlayerStatus) => void;
  onFailed: (reason: TranscodeFailure) => void;
};

function useDocumentHidden(): boolean {
  const [hidden, setHidden] = useState(() => document.hidden);
  useEffect(() => {
    const update = () => setHidden(document.hidden);
    document.addEventListener("visibilitychange", update);
    return () => document.removeEventListener("visibilitychange", update);
  }, []);
  return hidden;
}

export function TranscodedLivePlayer({
  camera,
  quality,
  protocolSetting,
  audioEnabled,
  pip = false,
  videoRef,
  onProtocol,
  onStatusChange,
  onFailed,
}: Props) {
  const protocols = useMemo(
    () => getTranscodeProtocols(protocolSetting),
    [protocolSetting],
  );
  const hidden = useDocumentHidden();
  const [attempt, setAttempt] = useState(0);
  const [connection, setConnection] = useState<{
    attempt: number;
    stream: string;
  } | null>(null);
  const [protocolIndex, setProtocolIndex] = useState(0);
  const protocol = protocols[protocolIndex] ?? protocols[0];

  const failures = useRef(0);
  const settledAttempt = useRef(-1);
  const retryTimer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const stableTimer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const callbacks = useRef({ onProtocol, onStatusChange, onFailed });
  callbacks.current = { onProtocol, onStatusChange, onFailed };

  useEffect(() => {
    if (protocol) callbacks.current.onProtocol(protocol);
  }, [protocol]);

  /** One attempt can report several errors; only the first one counts. */
  const retry = useCallback(
    (current: number) => {
      if (settledAttempt.current >= current) return;
      settledAttempt.current = current;
      clearTimeout(stableTimer.current);
      setConnection(null);
      failures.current += 1;
      if (failures.current >= MAX_TRANSCODE_ATTEMPTS) {
        callbacks.current.onFailed("failed");
        return;
      }
      callbacks.current.onStatusChange("connecting");
      retryTimer.current = setTimeout(() => {
        setProtocolIndex((index) => Math.min(index + 1, protocols.length - 1));
        setAttempt(current + 1);
      }, TRANSCODE_RETRY_DELAY_MS);
    },
    [protocols.length],
  );

  useEffect(
    () => () => {
      clearTimeout(retryTimer.current);
      clearTimeout(stableTimer.current);
    },
    [],
  );

  useEffect(() => {
    if (hidden) return;
    if (!protocol) {
      callbacks.current.onFailed("failed");
      return;
    }
    let cancelled = false;
    callbacks.current.onStatusChange("connecting");
    requestLiveTranscode(camera, quality).then(
      (stream) => {
        if (!cancelled) setConnection({ attempt, stream });
      },
      (error: unknown) => {
        if (cancelled) return;
        const status = isAxiosError(error) ? error.response?.status : undefined;
        if (status === 503) {
          callbacks.current.onFailed("busy");
        } else if (status && status < 500) {
          callbacks.current.onFailed("failed");
        } else {
          retry(attempt);
        }
      },
    );
    return () => {
      cancelled = true;
      clearTimeout(stableTimer.current);
      setConnection(null);
    };
    // the protocol only changes together with the attempt
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [attempt, camera, hidden, quality, retry]);

  const handleStatus = (status: PlayerStatus) => {
    // "error" is followed by onError, which retries
    if (status === "error") return;
    if (status === "playing") {
      clearTimeout(stableTimer.current);
      stableTimer.current = setTimeout(() => {
        failures.current = 0;
      }, TRANSCODE_STABLE_MS);
    }
    callbacks.current.onStatusChange(status);
  };

  if (hidden || !connection || connection.attempt !== attempt) return null;

  const key = `${protocol}-${attempt}`;
  return protocol === "webrtc" ? (
    <WebRtcPlayer
      key={key}
      camera={connection.stream}
      audioEnabled={audioEnabled}
      pip={pip}
      videoRef={videoRef}
      firstFrameTimeoutMs={TRANSCODE_FIRST_FRAME_TIMEOUT_MS}
      onStatusChange={handleStatus}
      onError={() => retry(attempt)}
    />
  ) : (
    <MsePlayer
      key={key}
      camera={connection.stream}
      audioEnabled={audioEnabled}
      // reconnecting, also after the page was hidden, goes through this component
      playInBackground
      pip={pip}
      videoRef={videoRef}
      fallbackTimeout={TRANSCODE_MSE_TIMEOUT_SECONDS}
      onStatusChange={handleStatus}
      onError={() => retry(attempt)}
      onConnectionLost={() => retry(attempt)}
    />
  );
}
