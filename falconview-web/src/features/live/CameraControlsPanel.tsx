/**
 * Single-camera Controls tab inside the right-hand inspector (/live/:camera).
 * Provides Two-Way Talk, PTZ control pad (when GET /api/{cam}/ptz/info reports
 * PTZ features), and admin-only instant feature toggles (detect, recordings,
 * snapshots, notifications) via WebSocket useWsUpdate.
 */
import {
  ArrowDown,
  ArrowLeft,
  ArrowRight,
  ArrowUp,
  Crosshair,
  Focus,
  Mic,
  MicOff,
  Square,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import useSWR from "swr";
import type { ShellCameraConfig, ShellConfig } from "@/auth/types";
import controls from "@/components/controls.module.css";
import { useToast } from "@/components/toastContext";
import type { ToggleableSetting } from "@/kernel/types/ws";
import { useWsConnectionStatus } from "@/kernel/ws/hooks";
import type { CameraPtzInfo } from "./types";
import {
  useCameraLiveStatus,
  useCameraSwitchTopic,
  usePtzCommand,
} from "./wsHooks";
import styles from "./LiveWallView.module.css";

type InstantFeatureKey =
  "detect" | "recordings" | "snapshots" | "notifications";

type CameraControlsPanelProps = {
  camera: string;
  cameraConfig?: ShellCameraConfig;
  config?: ShellConfig;
  isAdmin: boolean;
  micEnabled: boolean;
  onToggleMic: () => void;
  clickMoveActive: boolean;
  onToggleClickMove: () => void;
};

type SwitchStatus = "idle" | "applying" | "applied" | "error";

export function CameraControlsPanel({
  camera,
  cameraConfig,
  config,
  isAdmin,
  micEnabled,
  onToggleMic,
  clickMoveActive,
  onToggleClickMove,
}: CameraControlsPanelProps) {
  const { t } = useTranslation(["fv/live"]);
  const wsConnection = useWsConnectionStatus();
  const liveStatus = useCameraLiveStatus(camera);
  const { send: sendPtz } = usePtzCommand(camera);
  const toast = useToast();

  const { data: ptzInfo } = useSWR<CameraPtzInfo>(
    `${encodeURIComponent(camera)}/ptz/info`,
    { revalidateOnFocus: false, shouldRetryOnError: false },
  );

  // Check if camera supports two-way audio via go2rtc metadata or config
  const primaryStream = useMemo(
    () => Object.values(cameraConfig?.live?.streams ?? {})[0] ?? camera,
    [cameraConfig, camera],
  );
  const isRestreamed = Boolean(
    config?.go2rtc?.streams &&
    Object.prototype.hasOwnProperty.call(config.go2rtc.streams, primaryStream),
  );
  const { data: streamMeta } = useSWR<{
    producers?: Array<{ medias?: string[] }>;
    consumers?: Array<{ medias?: string[] }>;
  }>(
    isRestreamed ? `go2rtc/streams/${encodeURIComponent(primaryStream)}` : null,
    { revalidateOnFocus: false, shouldRetryOnError: false },
  );

  const supportsTwoWayTalk = useMemo(() => {
    const producers = streamMeta?.producers ?? [];
    return producers.some((p) =>
      (p.medias ?? []).some(
        (m) => m.includes("audio, sendonly") || m.includes("audio, sendrecv"),
      ),
    );
  }, [streamMeta]);

  const hasPtz = Boolean(
    ptzInfo &&
    ((ptzInfo.features?.length ?? 0) > 0 || (ptzInfo.presets?.length ?? 0) > 0),
  );

  const features = useMemo(
    () => new Set(ptzInfo?.features ?? []),
    [ptzInfo?.features],
  );
  const presets = ptzInfo?.presets ?? [];

  const cameraEnabled =
    liveStatus.enabled !== undefined
      ? liveStatus.enabled
      : cameraConfig?.enabled !== false;
  const ptzInteractive =
    cameraEnabled && !liveStatus.offline && wsConnection !== "disconnected";

  const activeHoldRef = useRef<string | null>(null);

  const handlePtzStop = useCallback(() => {
    activeHoldRef.current = null;
    sendPtz("STOP");
  }, [sendPtz]);

  const releaseHold = useCallback(() => {
    if (activeHoldRef.current === null) return;
    activeHoldRef.current = null;
    sendPtz("STOP");
  }, [sendPtz]);

  const ptzHoldHandlers = (cmd: string) => ({
    onPointerDown: (event: React.PointerEvent<HTMLButtonElement>) => {
      if (!ptzInteractive) return;
      activeHoldRef.current = cmd;
      if (typeof event.currentTarget.setPointerCapture === "function") {
        try {
          event.currentTarget.setPointerCapture(event.pointerId);
        } catch {
          // Synthetic test events may lack active pointer capture state.
        }
      }
      sendPtz(cmd);
    },
    onPointerUp: releaseHold,
    onPointerCancel: releaseHold,
    onPointerLeave: releaseHold,
    onKeyDown: (event: React.KeyboardEvent<HTMLButtonElement>) => {
      if (!ptzInteractive || event.repeat) return;
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        activeHoldRef.current = cmd;
        sendPtz(cmd);
      }
    },
    onKeyUp: (event: React.KeyboardEvent<HTMLButtonElement>) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        releaseHold();
      }
    },
  });

  if (!supportsTwoWayTalk && !hasPtz && !isAdmin) {
    return <p className={styles.controlsMuted}>{t("controls.noControls")}</p>;
  }

  return (
    <div className={styles.controlsBody}>
      {supportsTwoWayTalk ? (
        <section className={styles.controlSection}>
          <h3 className={styles.controlHeading}>{t("controls.twoWayTalk")}</h3>
          <button
            type="button"
            className={`${controls.button} ${micEnabled ? controls.primary : ""}`}
            aria-pressed={micEnabled}
            disabled={!ptzInteractive}
            onClick={onToggleMic}
          >
            {micEnabled ? (
              <Mic size={16} strokeWidth={1.75} aria-hidden />
            ) : (
              <MicOff size={16} strokeWidth={1.75} aria-hidden />
            )}
            <span>
              {micEnabled ? t("controls.talkStop") : t("controls.talkStart")}
            </span>
          </button>
          <p className={styles.controlsMuted}>{t("controls.talkHint")}</p>
        </section>
      ) : null}

      {hasPtz ? (
        <section className={styles.controlSection}>
          <h3 className={styles.controlHeading}>{t("controls.ptzTitle")}</h3>
          {features.has("pt") ||
          features.has("pt-r") ||
          features.has("pt-r-fov") ? (
            <div
              className={styles.ptzPad}
              role="group"
              aria-label={t("controls.ptzGroupAria")}
            >
              <button
                type="button"
                className={`${controls.button} ${styles.ptzUp}`}
                aria-label={t("controls.ptzUp")}
                disabled={!ptzInteractive}
                {...ptzHoldHandlers("MOVE_UP")}
              >
                <ArrowUp size={18} strokeWidth={1.75} aria-hidden />
              </button>
              <button
                type="button"
                className={`${controls.button} ${styles.ptzLeft}`}
                aria-label={t("controls.ptzLeft")}
                disabled={!ptzInteractive}
                {...ptzHoldHandlers("MOVE_LEFT")}
              >
                <ArrowLeft size={18} strokeWidth={1.75} aria-hidden />
              </button>
              <button
                type="button"
                className={`${controls.button} ${styles.ptzStop}`}
                aria-label={t("controls.ptzStop")}
                disabled={!ptzInteractive}
                onClick={handlePtzStop}
              >
                <Square size={16} strokeWidth={1.75} aria-hidden />
              </button>
              <button
                type="button"
                className={`${controls.button} ${styles.ptzRight}`}
                aria-label={t("controls.ptzRight")}
                disabled={!ptzInteractive}
                {...ptzHoldHandlers("MOVE_RIGHT")}
              >
                <ArrowRight size={18} strokeWidth={1.75} aria-hidden />
              </button>
              <button
                type="button"
                className={`${controls.button} ${styles.ptzDown}`}
                aria-label={t("controls.ptzDown")}
                disabled={!ptzInteractive}
                {...ptzHoldHandlers("MOVE_DOWN")}
              >
                <ArrowDown size={18} strokeWidth={1.75} aria-hidden />
              </button>
            </div>
          ) : null}

          {features.has("zoom") ||
          features.has("zoom-r") ||
          features.has("zoom-a") ? (
            <div className={styles.ptzZoomRow}>
              <button
                type="button"
                className={controls.button}
                aria-label={t("controls.ptzZoomOut")}
                disabled={!ptzInteractive}
                {...ptzHoldHandlers("ZOOM_OUT")}
              >
                <ZoomOut size={16} strokeWidth={1.75} aria-hidden />
                <span>{t("controls.ptzZoomOut")}</span>
              </button>
              <button
                type="button"
                className={controls.button}
                aria-label={t("controls.ptzZoomIn")}
                disabled={!ptzInteractive}
                {...ptzHoldHandlers("ZOOM_IN")}
              >
                <ZoomIn size={16} strokeWidth={1.75} aria-hidden />
                <span>{t("controls.ptzZoomIn")}</span>
              </button>
            </div>
          ) : null}

          {features.has("focus") ? (
            <div className={styles.ptzZoomRow}>
              <button
                type="button"
                className={controls.button}
                aria-label={t("controls.ptzFocusOut")}
                disabled={!ptzInteractive}
                {...ptzHoldHandlers("FOCUS_OUT")}
              >
                <Focus size={16} strokeWidth={1.75} aria-hidden />
                <span>{t("controls.ptzFocusOut")}</span>
              </button>
              <button
                type="button"
                className={controls.button}
                aria-label={t("controls.ptzFocusIn")}
                disabled={!ptzInteractive}
                {...ptzHoldHandlers("FOCUS_IN")}
              >
                <Focus size={16} strokeWidth={1.75} aria-hidden />
                <span>{t("controls.ptzFocusIn")}</span>
              </button>
            </div>
          ) : null}

          {features.has("pt-r-fov") ? (
            <button
              type="button"
              className={`${controls.button} ${clickMoveActive ? controls.primary : ""}`}
              aria-pressed={clickMoveActive}
              disabled={!ptzInteractive}
              onClick={onToggleClickMove}
            >
              <Crosshair size={16} strokeWidth={1.75} aria-hidden />
              <span>{t("controls.ptzClickMove")}</span>
            </button>
          ) : null}

          {presets.length > 0 ? (
            <div className={styles.controlSubsection}>
              <span className={styles.controlsMuted}>
                {t("controls.ptzPresets")}
              </span>
              <div className={styles.presetChips}>
                {presets.map((preset) => (
                  <button
                    key={preset}
                    type="button"
                    className={styles.chipButton}
                    disabled={!ptzInteractive}
                    onClick={() => {
                      sendPtz(`preset_${preset}`);
                      toast.info(t("controls.ptzMovedPreset", { preset }));
                    }}
                  >
                    {preset}
                  </button>
                ))}
              </div>
            </div>
          ) : null}
        </section>
      ) : null}

      {isAdmin ? (
        <section className={styles.controlSection}>
          <h3 className={styles.controlHeading}>
            {t("controls.switchesTitle")}
          </h3>
          <p className={styles.controlsMuted}>{t("controls.switchesHint")}</p>
          <InstantFeatureSwitch
            camera={camera}
            feature="detect"
            label={t("controls.switchDetect")}
            fallbackEnabled={cameraConfig?.detect?.enabled !== false}
            disabled={!cameraEnabled}
          />
          <InstantFeatureSwitch
            camera={camera}
            feature="recordings"
            label={t("controls.switchRecord")}
            fallbackEnabled={cameraConfig?.record?.enabled !== false}
            disabled={!cameraEnabled}
          />
          <InstantFeatureSwitch
            camera={camera}
            feature="snapshots"
            label={t("controls.switchSnapshots")}
            fallbackEnabled={cameraConfig?.snapshots?.enabled !== false}
            disabled={!cameraEnabled}
          />
          <InstantFeatureSwitch
            camera={camera}
            feature="notifications"
            label={t("controls.switchNotifications")}
            fallbackEnabled={cameraConfig?.notifications?.enabled !== false}
            disabled={!cameraEnabled}
          />
        </section>
      ) : null}
    </div>
  );
}

function InstantFeatureSwitch({
  camera,
  feature,
  label,
  fallbackEnabled,
  disabled,
}: {
  camera: string;
  feature: InstantFeatureKey;
  label: string;
  fallbackEnabled: boolean;
  disabled: boolean;
}) {
  const { t } = useTranslation(["fv/live"]);
  const toast = useToast();
  const wsConnection = useWsConnectionStatus();
  const { payload, send } = useCameraSwitchTopic(camera, feature);

  const serverOn = payload !== null ? payload === "ON" : fallbackEnabled;
  const [optimisticOn, setOptimisticOn] = useState<boolean | null>(null);
  const optimisticRef = useRef<boolean | null>(null);
  const [status, setStatus] = useState<SwitchStatus>("idle");
  const timerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => {
    if (optimisticOn !== null && payload !== null) {
      const matches = (payload === "ON") === optimisticOn;
      if (matches) {
        optimisticRef.current = null;
        setOptimisticOn(null);
        setStatus("applied");
        if (timerRef.current) clearTimeout(timerRef.current);
        timerRef.current = setTimeout(() => setStatus("idle"), 4000);
      }
    }
  }, [payload, optimisticOn]);

  useEffect(() => {
    return () => {
      if (timerRef.current) clearTimeout(timerRef.current);
    };
  }, []);

  const checked = optimisticOn !== null ? optimisticOn : serverOn;
  const applying = status === "applying";

  const handleToggle = () => {
    if (disabled || applying) return;
    if (wsConnection !== "open") {
      setStatus("error");
      toast.error(t("controls.switchFailed", { feature: label }));
      return;
    }

    const wantOn = !checked;
    const nextValue: ToggleableSetting = wantOn ? "ON" : "OFF";
    optimisticRef.current = wantOn;
    setOptimisticOn(wantOn);
    setStatus("applying");
    send(nextValue, true);

    if (timerRef.current) clearTimeout(timerRef.current);
    timerRef.current = setTimeout(() => {
      if (optimisticRef.current !== null) {
        optimisticRef.current = null;
        setOptimisticOn(null);
        setStatus("error");
        toast.error(t("controls.switchFailed", { feature: label }));
      }
    }, 5000);
  };

  return (
    <div className={styles.switchRow}>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        aria-disabled={disabled || applying || undefined}
        aria-busy={applying || undefined}
        className={styles.switchControl}
        onClick={handleToggle}
      >
        <span className={styles.switchTrack} aria-hidden />
        <span className={styles.switchLabel}>{label}</span>
      </button>
      <span className={styles.switchFeedback} role="status">
        {status === "applying"
          ? t("controls.switchApplying")
          : status === "applied"
            ? t("controls.switchApplied")
            : status === "error"
              ? t("controls.switchFailed", { feature: label })
              : ""}
      </span>
    </div>
  );
}
