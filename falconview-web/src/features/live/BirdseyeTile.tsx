/**
 * Birdseye overview tile for the live wall.
 * Connects to the `birdseye` restream (MSE / WebRTC) or JSMpeg fallback and maps
 * clicks to authorized cameras via the WS `birdseye_layout` topic.
 */
import { Lock, WifiOff } from "lucide-react";
import { useCallback, useMemo, useState, type MouseEvent } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import type { ShellConfig } from "@/auth/types";
import { JSMpegPlayer } from "@/kernel/players/JSMpegPlayer";
import { MsePlayer } from "@/kernel/players/MsePlayer";
import { WebRtcPlayer } from "@/kernel/players/WebRTCPlayer";
import type { PlayerStatus } from "@/kernel/players/types";
import {
  getProtocolCandidates,
  nextFallbackProtocol,
  resolveInitialProtocol,
} from "./liveProtocol";
import type { LiveProtocol } from "./types";
import { useBirdseyeLayout } from "./wsHooks";
import styles from "./LiveTile.module.css";

type BirdseyeTileProps = {
  config?: ShellConfig;
  canAccessCamera: (camera: string) => boolean;
  hasFullCameraAccess?: boolean;
};

export function BirdseyeTile({
  config,
  canAccessCamera,
  hasFullCameraAccess = true,
}: BirdseyeTileProps) {
  const { t } = useTranslation(["fv/live"]);
  const navigate = useNavigate();
  const layout = useBirdseyeLayout();
  const enabled = config?.birdseye?.enabled !== false;
  const restreamed = config?.birdseye?.restream === true;
  const candidates = useMemo(
    () => getProtocolCandidates(restreamed),
    [restreamed],
  );
  const [protocol, setProtocol] = useState<LiveProtocol>(() =>
    resolveInitialProtocol("auto", restreamed),
  );
  const [status, setStatus] = useState<PlayerStatus>("connecting");

  const handleError = useCallback(() => {
    const next = nextFallbackProtocol(protocol, candidates);
    if (next) {
      setProtocol(next);
      setStatus("connecting");
    } else {
      setStatus("error");
    }
  }, [protocol, candidates]);

  const handleClick = useCallback(
    (event: MouseEvent<HTMLButtonElement>) => {
      if (!layout || !config?.birdseye) return;
      const rect = event.currentTarget.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;
      const bw = config.birdseye.width || 1280;
      const bh = config.birdseye.height || 720;
      const x = ((event.clientX - rect.left) / rect.width) * bw;
      const y = ((event.clientY - rect.top) / rect.height) * bh;
      for (const [cam, box] of Object.entries(layout)) {
        if (
          x >= box.x &&
          x < box.x + box.width &&
          y >= box.y &&
          y < box.y + box.height &&
          canAccessCamera(cam)
        ) {
          navigate(`/live/${encodeURIComponent(cam)}`);
          break;
        }
      }
    },
    [layout, config?.birdseye, canAccessCamera, navigate],
  );

  if (!enabled || !hasFullCameraAccess) {
    return (
      <div className={styles.birdseye} data-testid="birdseye-restricted">
        <div className={styles.centerOverlay}>
          {!hasFullCameraAccess ? (
            <Lock size={20} strokeWidth={1.75} aria-hidden="true" />
          ) : null}
          <span>
            {!hasFullCameraAccess
              ? t("birdseye.restricted")
              : t("birdseye.disabled")}
          </span>
        </div>
      </div>
    );
  }

  return (
    <div className={styles.birdseye} data-testid="birdseye-tile">
      <div className={styles.mediaLayer}>
        {protocol === "webrtc" ? (
          <WebRtcPlayer
            camera="birdseye"
            playbackEnabled
            onStatusChange={setStatus}
            onError={handleError}
          />
        ) : protocol === "mse" ? (
          <MsePlayer
            camera="birdseye"
            playbackEnabled
            onStatusChange={setStatus}
            onError={handleError}
          />
        ) : (
          <JSMpegPlayer
            camera="birdseye"
            playbackEnabled
            onStatusChange={setStatus}
          />
        )}
      </div>

      {status === "error" ? (
        <div className={styles.centerOverlay}>
          <WifiOff size={20} strokeWidth={1.75} aria-hidden="true" />
          <span className={styles.centerTitle}>{t("tile.status.stale")}</span>
        </div>
      ) : (
        <button
          type="button"
          className={styles.birdseyeHit}
          aria-label={t("birdseye.ariaLabel")}
          onClick={handleClick}
        />
      )}

      <div className={styles.pill}>
        {status === "playing" ? (
          <i className={styles.liveDot} aria-hidden />
        ) : null}
        <span className={styles.pillName}>{t("birdseye.name")}</span>
        <span>
          {status === "playing"
            ? t("tile.status.live")
            : status === "error"
              ? t("tile.status.stale")
              : t("tile.status.connecting")}
        </span>
      </div>
    </div>
  );
}
