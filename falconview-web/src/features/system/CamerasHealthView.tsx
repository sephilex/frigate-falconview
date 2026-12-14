/**
 * Cameras Health tab (/system/cameras): per-camera FPS, detection/skipped
 * rates, audio dBFS, PIDs, and quick links to live stream and settings.
 */
import { Video } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import type { ShellConfig } from "@/auth/types";
import type { FrigateStats } from "./types";
import styles from "./System.module.css";

type CamerasHealthViewProps = {
  stats: FrigateStats | undefined;
  config: ShellConfig | undefined;
};

export function CamerasHealthView({ stats, config }: CamerasHealthViewProps) {
  const { t } = useTranslation(["fv/system"]);
  const configCameras = config?.cameras ?? {};
  const names = Object.keys(configCameras).filter(
    (name) => !name.startsWith("_replay_"),
  );

  const onlineCount = names.filter((name) => {
    const enabled =
      configCameras[name]?.enabled !== false &&
      configCameras[name]?.enabled_in_config !== false;
    return enabled && (stats?.cameras?.[name]?.camera_fps ?? 0) > 0;
  }).length;

  return (
    <section className={styles.card} aria-labelledby="sys-cams-heading">
      <div className={styles.cardHeader}>
        <div className={styles.metaCluster}>
          <Video size={18} strokeWidth={1.75} aria-hidden />
          <h2 id="sys-cams-heading">{t("cameras.heading")}</h2>
        </div>
        <span className={styles.pill} data-tone="info">
          {t("cameras.summary", { online: onlineCount, total: names.length })}
        </span>
      </div>

      {names.length === 0 ? (
        <p className={styles.metaText}>{t("cameras.noCameras")}</p>
      ) : (
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>{t("cameras.cols.camera")}</th>
                <th>{t("cameras.cols.status")}</th>
                <th>{t("cameras.cols.cameraFps")}</th>
                <th>{t("cameras.cols.processFps")}</th>
                <th>{t("cameras.cols.detectionFps")}</th>
                <th>{t("cameras.cols.skippedFps")}</th>
                <th>{t("cameras.cols.audio")}</th>
                <th>{t("cameras.cols.pids")}</th>
                <th>{t("cameras.cols.actions")}</th>
              </tr>
            </thead>
            <tbody>
              {names.map((slug) => {
                const cfg = configCameras[slug];
                const cam = stats?.cameras?.[slug];
                const enabled =
                  cfg?.enabled !== false && cfg?.enabled_in_config !== false;
                const healthy = enabled && (cam?.camera_fps ?? 0) > 0;
                const stateKey = !enabled
                  ? "disabled"
                  : healthy
                    ? "healthy"
                    : "degraded";
                const tone = !enabled
                  ? undefined
                  : healthy
                    ? "ok"
                    : "attention";
                const dbfs = cam?.audio_dBFS ?? cam?.audio_dBFPS;
                const pids = [cam?.capture_pid, cam?.ffmpeg_pid, cam?.pid]
                  .filter((p): p is number => typeof p === "number" && p > 0)
                  .join(" / ");

                return (
                  <tr key={slug}>
                    <td>
                      <strong>{cfg?.friendly_name || slug}</strong>
                      {cfg?.friendly_name ? (
                        <span
                          className={`${styles.metaText} mono`}
                          style={{ marginInlineStart: "6px" }}
                        >
                          {slug}
                        </span>
                      ) : null}
                    </td>
                    <td>
                      <span className={styles.pill} data-tone={tone}>
                        {t(`cameras.states.${stateKey}`)}
                      </span>
                    </td>
                    <td className="tabular">
                      {cam?.camera_fps != null
                        ? cam.camera_fps.toFixed(1)
                        : "-"}
                    </td>
                    <td className="tabular">
                      {cam?.process_fps != null
                        ? cam.process_fps.toFixed(1)
                        : "-"}
                    </td>
                    <td className="tabular">
                      {cam?.detection_fps != null
                        ? cam.detection_fps.toFixed(1)
                        : "-"}
                    </td>
                    <td className="tabular">
                      {cam?.skipped_fps != null
                        ? cam.skipped_fps.toFixed(1)
                        : "-"}
                    </td>
                    <td className="tabular">
                      {typeof dbfs === "number" && Number.isFinite(dbfs)
                        ? `${dbfs.toFixed(1)} ${t("units.dbfs")}`
                        : "-"}
                    </td>
                    <td className="tabular mono">{pids || "-"}</td>
                    <td>
                      <div className={styles.actionsCell}>
                        {enabled ? (
                          <Link
                            to={`/live/${encodeURIComponent(slug)}`}
                            className={styles.linkButton}
                          >
                            {t("cameras.openLive")}
                          </Link>
                        ) : null}
                        <Link
                          to={`/settings/cameras?camera=${encodeURIComponent(slug)}`}
                          className={styles.linkButton}
                        >
                          {t("cameras.openSettings")}
                        </Link>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
