/**
 * Debug Replay tab (/system/debug): wraps GET /api/debug_replay/status,
 * POST /api/debug_replay/start, and POST /api/debug_replay/stop.
 * File named ReplayView.tsx rather than debug.tsx due to .gitignore rules.
 */
import { Play, Square } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { httpStatus } from "@/api/errors";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { useToast } from "@/components/toastContext";
import { startDebugReplay, stopDebugReplay, useDebugReplayStatus } from "./api";
import styles from "./System.module.css";

function toLocalDatetimeValue(unixSeconds: number): string {
  const date = new Date(unixSeconds * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function ReplayView() {
  const { t, i18n } = useTranslation(["fv/system"]);
  const { config, cameraLabel } = useAuth();
  const toast = useToast();
  const { data: status, mutate } = useDebugReplayStatus();

  const cameras = Object.keys(config?.cameras ?? {}).filter(
    (name) => !name.startsWith("_replay_"),
  );
  const [selectedCamera, setSelectedCamera] = useState(() => cameras[0] ?? "");
  const effectiveCamera = cameras.includes(selectedCamera)
    ? selectedCamera
    : (cameras[0] ?? "");

  const [startInput, setStartInput] = useState(() =>
    toLocalDatetimeValue(Math.floor(Date.now() / 1000) - 900),
  );
  const [endInput, setEndInput] = useState(() =>
    toLocalDatetimeValue(Math.floor(Date.now() / 1000)),
  );
  const [busy, setBusy] = useState(false);

  const applyPreset = (seconds: number) => {
    const now = Math.floor(Date.now() / 1000);
    setStartInput(toLocalDatetimeValue(now - seconds));
    setEndInput(toLocalDatetimeValue(now));
  };

  const formatRange = (start?: number | null, end?: number | null) => {
    if (!start || !end) return "-";
    const fmt = new Intl.DateTimeFormat(i18n.language, {
      dateStyle: "short",
      timeStyle: "medium",
    });
    return `${fmt.format(new Date(start * 1000))} - ${fmt.format(new Date(end * 1000))}`;
  };

  const handleStart = async () => {
    if (busy || !effectiveCamera) return;
    const startTs = Math.floor(new Date(startInput).getTime() / 1000);
    const endTs = Math.floor(new Date(endInput).getTime() / 1000);
    if (
      !Number.isFinite(startTs) ||
      !Number.isFinite(endTs) ||
      endTs <= startTs
    ) {
      toast.error(t("replay.invalidRange"));
      return;
    }

    setBusy(true);
    try {
      await startDebugReplay({
        camera: effectiveCamera,
        start_time: startTs,
        end_time: endTs,
      });
      toast.success(t("replay.startedToast"));
      await mutate();
    } catch (err) {
      const code = httpStatus(err);
      if (code === 404) toast.error(t("replay.noRecordings"));
      else if (code === 409) toast.error(t("replay.conflictError"));
      else toast.error(t("replay.startFailed"));
    } finally {
      setBusy(false);
    }
  };

  const handleStop = async () => {
    if (busy) return;
    setBusy(true);
    try {
      await stopDebugReplay();
      toast.info(t("replay.stoppedToast"));
      await mutate();
    } catch {
      toast.error(t("replay.stopFailed"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <section className={styles.card} aria-labelledby="sys-replay-heading">
        <div className={styles.cardHeader}>
          <h2 id="sys-replay-heading">{t("replay.heading")}</h2>
          <span
            className={styles.pill}
            data-tone={status?.active ? "ok" : undefined}
          >
            {status?.active ? t("replay.active") : t("replay.idle")}
          </span>
        </div>
        <p className={styles.metaText}>{t("replay.lead")}</p>

        {status?.active ? (
          <>
            <dl className={styles.kvGrid}>
              <div className={styles.kvItem}>
                <dt className={styles.kvLabel}>{t("replay.sourceCamera")}</dt>
                <dd className={styles.kvVal}>
                  {status.source_camera
                    ? cameraLabel(status.source_camera)
                    : "-"}
                </dd>
              </div>
              <div className={styles.kvItem}>
                <dt className={styles.kvLabel}>{t("replay.replayCamera")}</dt>
                <dd className={`${styles.kvVal} mono`}>
                  {status.replay_camera ?? "-"}
                </dd>
              </div>
              <div className={styles.kvItem}>
                <dt className={styles.kvLabel}>{t("replay.timeRange")}</dt>
                <dd className={`${styles.kvVal} tabular`}>
                  {formatRange(status.start_time, status.end_time)}
                </dd>
              </div>
              <div className={styles.kvItem}>
                <dt className={styles.kvLabel}>{t("replay.statusLabel")}</dt>
                <dd className={styles.kvVal}>
                  {status.live_ready
                    ? t("replay.liveReady")
                    : t("replay.warming")}
                </dd>
              </div>
            </dl>
            <div className={styles.btnGroup}>
              {status.replay_camera && status.live_ready ? (
                <Link
                  to={`/live/${encodeURIComponent(status.replay_camera)}`}
                  className={`${controls.button} ${controls.primary}`}
                >
                  {t("replay.openReplayStream")}
                </Link>
              ) : null}
              <button
                type="button"
                className={`${controls.button} ${controls.danger}`}
                aria-busy={busy || undefined}
                disabled={busy}
                onClick={() => void handleStop()}
              >
                <Square size={15} strokeWidth={1.75} aria-hidden />
                {busy ? t("replay.stopping") : t("replay.stopBtn")}
              </button>
            </div>
          </>
        ) : (
          <>
            <h3>{t("replay.startHeading")}</h3>
            <div className={styles.formGrid}>
              <label className={styles.field}>
                <span className={styles.fieldLabel}>
                  {t("replay.cameraField")}
                </span>
                <select
                  className={`${controls.selectField} ${styles.selectFull}`}
                  value={effectiveCamera}
                  onChange={(e) => setSelectedCamera(e.target.value)}
                >
                  {cameras.map((cam) => (
                    <option key={cam} value={cam}>
                      {cameraLabel(cam)}
                    </option>
                  ))}
                </select>
              </label>

              <label className={styles.field}>
                <span className={styles.fieldLabel}>
                  {t("replay.startField")}
                </span>
                <input
                  type="datetime-local"
                  className={styles.input}
                  value={startInput}
                  onChange={(e) => setStartInput(e.target.value)}
                />
              </label>

              <label className={styles.field}>
                <span className={styles.fieldLabel}>
                  {t("replay.endField")}
                </span>
                <input
                  type="datetime-local"
                  className={styles.input}
                  value={endInput}
                  onChange={(e) => setEndInput(e.target.value)}
                />
              </label>
            </div>

            <div className={styles.btnGroup}>
              <button
                type="button"
                className={controls.button}
                onClick={() => applyPreset(900)}
              >
                {t("replay.preset15m")}
              </button>
              <button
                type="button"
                className={controls.button}
                onClick={() => applyPreset(3600)}
              >
                {t("replay.preset1h")}
              </button>
              <button
                type="button"
                className={`${controls.button} ${controls.primary}`}
                aria-busy={busy || undefined}
                disabled={busy || !effectiveCamera}
                onClick={() => void handleStart()}
              >
                <Play size={15} strokeWidth={1.75} aria-hidden />
                {busy ? t("replay.starting") : t("replay.startBtn")}
              </button>
            </div>
          </>
        )}
      </section>
    </>
  );
}
