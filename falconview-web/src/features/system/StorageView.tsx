/**
 * Storage tab (/system/storage): upstream filesystem mounts (/api/stats),
 * retention & daily byte forecast (FalconView telemetry with graceful 404
 * fallback), and per-camera storage matched defensively by slug and friendly_name.
 */
import { HardDrive, Info } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { ShellConfig } from "@/auth/types";
import type { Telemetry } from "@/shell/adminData";
import { formatBytes, formatMiB, resolveCameraStorage } from "./format";
import type { FrigateStats, RecordingsStorageMap } from "./types";
import styles from "./System.module.css";

type StorageViewProps = {
  stats: FrigateStats | undefined;
  recordingsStorage: RecordingsStorageMap | undefined;
  storageLoading?: boolean;
  telemetry: Telemetry | undefined;
  telemetryUnavailable: boolean;
  config: ShellConfig | undefined;
};

export function StorageView({
  stats,
  recordingsStorage,
  storageLoading = false,
  telemetry,
  telemetryUnavailable,
  config,
}: StorageViewProps) {
  const { t } = useTranslation(["fv/system"]);

  const mounts = Object.entries(stats?.service?.storage ?? {});
  const configCameras = Object.keys(config?.cameras ?? {}).filter(
    (name) => !name.startsWith("_replay_"),
  );
  const dailyBytes = telemetry?.storage?.per_camera_daily_bytes;

  // Include both configured cameras and any extra keys returned by /recordings/storage
  const seenKeys = new Set<string>();
  const cameraRows = configCameras.map((slug) => {
    const friendly = config?.cameras?.[slug]?.friendly_name;
    const entry = resolveCameraStorage(recordingsStorage, slug, friendly);
    seenKeys.add(slug);
    if (friendly) seenKeys.add(friendly);
    const dayBytes = dailyBytes?.[slug];
    return {
      id: slug,
      label: friendly || slug,
      slug,
      usageMiB: entry?.usage ?? null,
      usagePct: entry?.usage_percent ?? null,
      bandwidth: entry?.bandwidth ?? null,
      dayBytes: typeof dayBytes === "number" ? dayBytes : null,
    };
  });

  for (const [key, entry] of Object.entries(recordingsStorage ?? {})) {
    if (!seenKeys.has(key)) {
      cameraRows.push({
        id: key,
        label: key,
        slug: key,
        usageMiB: entry?.usage ?? null,
        usagePct: entry?.usage_percent ?? null,
        bandwidth: entry?.bandwidth ?? null,
        dayBytes: dailyBytes?.[key] ?? null,
      });
    }
  }

  return (
    <>
      <section aria-labelledby="sys-mounts-heading">
        <h2
          id="sys-mounts-heading"
          style={{ marginBlockEnd: "var(--space-2)" }}
        >
          {t("storage.mountsHeading")}
        </h2>
        <div className={styles.grid}>
          {mounts.map(([path, mount]) => {
            const hasCapacity =
              typeof mount.total === "number" &&
              Number.isFinite(mount.total) &&
              mount.total > 0 &&
              typeof mount.used === "number" &&
              Number.isFinite(mount.used);
            const pct = hasCapacity
              ? Math.min(100, Math.max(0, (mount.used! / mount.total!) * 100))
              : null;
            const tone =
              pct !== null && pct >= 92
                ? "danger"
                : pct !== null && pct >= 82
                  ? "attention"
                  : "accent";
            return (
              <div key={path} className={styles.card}>
                <div className={styles.cardHeader}>
                  <span className="mono">{path}</span>
                  <HardDrive size={16} strokeWidth={1.75} aria-hidden />
                </div>
                {pct !== null ? (
                  <div className={styles.meterTrack} aria-hidden>
                    <div
                      className={styles.meterFill}
                      data-tone={tone}
                      style={{ inlineSize: `${pct.toFixed(1)}%` }}
                    />
                  </div>
                ) : null}
                <dl className={styles.kvGrid}>
                  <div className={styles.kvItem}>
                    <dt className={styles.kvLabel}>
                      {t("storage.usedCapacity")}
                    </dt>
                    <dd className={`${styles.kvVal} tabular`}>
                      {formatMiB(mount.used)} / {formatMiB(mount.total)}
                    </dd>
                  </div>
                  <div className={styles.kvItem}>
                    <dt className={styles.kvLabel}>
                      {t("storage.freeCapacity")}
                    </dt>
                    <dd className={`${styles.kvVal} tabular`}>
                      {formatMiB(mount.free)}
                    </dd>
                  </div>
                </dl>
                {mount.mount_type ? (
                  <p className={styles.metaText}>
                    {t("storage.mountType", { type: mount.mount_type })}
                  </p>
                ) : null}
              </div>
            );
          })}
        </div>
      </section>

      <section className={styles.card} aria-labelledby="sys-forecast-heading">
        <h2 id="sys-forecast-heading">{t("storage.forecastHeading")}</h2>
        {telemetryUnavailable || !telemetry?.storage ? (
          <div className={styles.notice} data-kind="info" role="status">
            <Info size={18} strokeWidth={1.75} aria-hidden />
            <p className={styles.metaText}>{t("meta.noData")}</p>
          </div>
        ) : (
          <dl className={styles.kvGrid}>
            <div className={styles.kvItem}>
              <dt className={styles.kvLabel}>
                {t("storage.estimatedRemaining")}
              </dt>
              <dd className={`${styles.kvVal} tabular`}>
                {telemetry.storage.estimated_days_remaining != null
                  ? `${telemetry.storage.estimated_days_remaining.toFixed(1)} ${t("units.days")}`
                  : "-"}
              </dd>
            </div>
            <div className={styles.kvItem}>
              <dt className={styles.kvLabel}>
                {t("storage.recordingsDbSize")}
              </dt>
              <dd className={`${styles.kvVal} tabular`}>
                {formatBytes(telemetry.storage.recordings_bytes)}
              </dd>
            </div>
            <div className={styles.kvItem}>
              <dt className={styles.kvLabel}>{t("storage.totalCapacity")}</dt>
              <dd className={`${styles.kvVal} tabular`}>
                {formatBytes(telemetry.storage.total_bytes)}
              </dd>
            </div>
            <div className={styles.kvItem}>
              <dt className={styles.kvLabel}>{t("storage.freeCapacity")}</dt>
              <dd className={`${styles.kvVal} tabular`}>
                {formatBytes(telemetry.storage.free_bytes)}
              </dd>
            </div>
          </dl>
        )}
      </section>

      <section aria-labelledby="sys-cam-storage-heading">
        <div
          className={styles.sectionBar}
          style={{ marginBlockEnd: "var(--space-2)" }}
        >
          <h2 id="sys-cam-storage-heading">{t("storage.perCameraHeading")}</h2>
          {storageLoading ? (
            <span className={styles.pill} data-tone="info" role="status">
              {t("storage.loadingStorage")}
            </span>
          ) : null}
        </div>
        {cameraRows.length === 0 ? (
          <p className={styles.metaText}>{t("storage.noCameras")}</p>
        ) : (
          <div className={styles.tableWrap}>
            <table className={styles.table}>
              <thead>
                <tr>
                  <th>{t("storage.cols.camera")}</th>
                  <th>{t("storage.cols.usage")}</th>
                  <th>{t("storage.cols.percent")}</th>
                  <th>{t("storage.cols.bandwidth")}</th>
                  <th>{t("storage.cols.dailyBytes")}</th>
                </tr>
              </thead>
              <tbody>
                {cameraRows.map((row) => (
                  <tr key={row.id}>
                    <td>
                      <strong>{row.label}</strong>
                      {row.label !== row.slug ? (
                        <span
                          className={`${styles.metaText} mono`}
                          style={{ marginInlineStart: "6px" }}
                        >
                          {row.slug}
                        </span>
                      ) : null}
                    </td>
                    <td className="tabular">{formatMiB(row.usageMiB)}</td>
                    <td className="tabular">
                      {row.usagePct != null
                        ? `${row.usagePct.toFixed(1)}%`
                        : "-"}
                    </td>
                    <td className="tabular">
                      {row.bandwidth != null
                        ? `${row.bandwidth.toFixed(1)} ${t("units.mbps")}`
                        : "-"}
                    </td>
                    <td className="tabular">{formatBytes(row.dayBytes)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
