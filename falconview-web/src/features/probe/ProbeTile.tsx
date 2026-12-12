/** One probe tile: a kernel player (or the mock stream) plus overlays. */
import {
  memo,
  useCallback,
  useEffect,
  useRef,
  useState,
  type Ref,
} from "react";
import { useTranslation } from "react-i18next";
import { MsePlayer } from "@/kernel/players/MsePlayer";
import { WebRtcPlayer } from "@/kernel/players/WebRTCPlayer";
import { assignRef } from "@/kernel/players/refs";
import type { PlayerStatus } from "@/kernel/players/types";
import type {
  ProbeBlurBlocks,
  ProbeProtocol,
  ProbeSource,
} from "@/state/uiStore";
import { acquireMockStream } from "./mockStream";
import styles from "./ProbePage.module.css";

type MockVideoProps = {
  videoRef: Ref<HTMLVideoElement>;
  onStatus: (status: PlayerStatus) => void;
};

function MockVideo({ videoRef, onStatus }: MockVideoProps) {
  const ref = useRef<HTMLVideoElement | null>(null);

  useEffect(() => {
    const video = ref.current;
    const source = acquireMockStream();
    if (!video || !source) {
      onStatus("error");
      return;
    }
    video.srcObject = source.stream;
    video.play().catch(() => {});
    return () => {
      video.srcObject = null;
      source.release();
    };
  }, [onStatus]);

  return (
    <video
      ref={(node) => {
        ref.current = node;
        assignRef(videoRef, node);
      }}
      className={styles.video}
      muted
      playsInline
      autoPlay
      onLoadedData={() => onStatus("playing")}
    />
  );
}

export type ProbeTileProps = {
  index: number;
  camera: string;
  stream: string;
  source: ProbeSource;
  protocol: ProbeProtocol;
  /** Blur blocks rendered on this tile (0 to 3). */
  blurBlocks: ProbeBlurBlocks;
  videoRef: Ref<HTMLVideoElement>;
  onTileError: (index: number, error: string | null) => void;
};

/**
 * Three overlay regions sit on the focused tile in every mode, so the
 * baseline and the blurred runs paint the same area. Only the first
 * `blurBlocks` of them use backdrop-filter; the rest stay solid translucent.
 */
const REGIONS = ["toolbar", "timeline", "tag"] as const;

function ProbeTileImpl({
  index,
  camera,
  stream,
  source,
  protocol,
  blurBlocks,
  videoRef,
  onTileError,
}: ProbeTileProps) {
  const { t } = useTranslation(["fv/probe"]);
  const [status, setStatus] = useState<PlayerStatus>("connecting");
  const [error, setError] = useState<string | null>(null);
  const focused = index === 0;

  const handleStatus = useCallback(
    (next: PlayerStatus) => {
      setStatus(next);
      if (next === "playing") {
        setError(null);
        onTileError(index, null);
      }
    },
    [index, onTileError],
  );

  const handleError = useCallback(
    (kind: string, description: string) => {
      const message = `${kind}: ${description}`;
      setError(message);
      onTileError(index, message);
    },
    [index, onTileError],
  );

  return (
    <div className={styles.tile} data-focused={focused || undefined}>
      {source === "mock" ? (
        <MockVideo videoRef={videoRef} onStatus={setStatus} />
      ) : protocol === "mse" ? (
        <MsePlayer
          camera={stream}
          videoRef={videoRef}
          playInBackground
          onStatusChange={handleStatus}
          onError={handleError}
        />
      ) : (
        <WebRtcPlayer
          camera={stream}
          videoRef={videoRef}
          onStatusChange={handleStatus}
          onError={handleError}
        />
      )}

      <span className={styles.namePill}>{camera}</span>

      {status !== "playing" && !error && (
        <span className={styles.statusPill}>{t("status.connecting")}</span>
      )}
      {error && (
        <span className={styles.errorPill} role="status">
          {t("status.tileError", { error })}
        </span>
      )}

      {focused &&
        REGIONS.map((region, i) => (
          <div
            key={region}
            className={`${styles.region} ${styles[`region_${region}`]}`}
            data-glass={i < blurBlocks || undefined}
          >
            {t(`overlay.${region}`)}
          </div>
        ))}
    </div>
  );
}

export const ProbeTile = memo(ProbeTileImpl);
