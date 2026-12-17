/**
 * Overview tab (/system/overview): prioritized health checks (anomalies
 * pinned on top), key live metrics with units/window/timestamps, and real
 * performance trend sparklines from GET /api/stats/history.
 */
import {
  Activity,
  ChevronDown,
  ChevronRight,
  CircleAlert,
  CircleCheck,
  Info,
} from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import type { ShellConfig } from "@/auth/types";
import controls from "@/components/controls.module.css";
import type { Telemetry } from "@/shell/adminData";
import {
  buildHealthRows,
  extractPrimaryGpuNpuLoad,
  extractPrimaryTemperature,
  formatBytes,
  formatMiB,
  formatUptime,
  parseNumericPercent,
} from "./format";
import { Sparkline } from "./Sparkline";
import type { FrigateStats } from "./types";
import styles from "./System.module.css";

type OverviewViewProps = {
  stats: FrigateStats | undefined;
  history: FrigateStats[] | undefined;
  telemetry: Telemetry | undefined;
  telemetryUnavailable: boolean;
  config: ShellConfig | undefined;
};

export function OverviewView({
  stats,
  history,
  telemetry,
  telemetryUnavailable,
  config,
}: OverviewViewProps) {
  const { t } = useTranslation(["fv/system"]);
  const [showHealthy, setShowHealthy] = useState(false);

  const healthRows = buildHealthRows(
    stats,
    telemetry,
    telemetryUnavailable,
    config,
  );
  const priorityRows = healthRows.filter((item) => item.severity !== "ok");
  const healthyRows = healthRows.filter((item) => item.severity === "ok");

  const fullCpuPct = parseNumericPercent(
    stats?.cpu_usages?.["frigate.full_system"]?.cpu,
  );
  const gpuNpu = extractPrimaryGpuNpuLoad(stats);
  const primaryTemp = extractPrimaryTemperature(stats);

  const detectorSpeeds = Object.values(stats?.detectors ?? {})
    .map((d) => d.inference_speed)
    .filter((v): v is number => typeof v === "number" && Number.isFinite(v));
  const avgInferenceMs =
    detectorSpeeds.length > 0
      ? detectorSpeeds.reduce((sum, v) => sum + v, 0) / detectorSpeeds.length
      : null;

  const recordMount =
    stats?.service?.storage?.["/media/frigate/recordings"] ??
    Object.values(stats?.service?.storage ?? {})[0];
  const freeStorageDisplay =
    telemetry?.storage?.free_bytes != null
      ? formatBytes(telemetry.storage.free_bytes)
      : formatMiB(recordMount?.free);

  const historyList = history ?? [];
  const cpuSeries = historyList
    .map((s) => parseNumericPercent(s.cpu_usages?.["frigate.full_system"]?.cpu))
    .filter((v): v is number => v !== null);
  const detectFpsSeries = historyList
    .map((s) => s.detection_fps)
    .filter((v): v is number => typeof v === "number" && Number.isFinite(v));
  const inferenceSeries = historyList
    .map((s) => {
      const vals = Object.values(s.detectors ?? {})
        .map((d) => d.inference_speed)
        .filter(
          (x): x is number => typeof x === "number" && Number.isFinite(x),
        );
      if (vals.length === 0) return null;
      return vals.reduce((sum, x) => sum + x, 0) / vals.length;
    })
    .filter((v): v is number => v !== null);
  const gpuSeries = historyList
    .map((s) => extractPrimaryGpuNpuLoad(s)?.percent ?? null)
    .filter((v): v is number => v !== null);

  return (
    <>
      <section className={styles.card} aria-labelledby="sys-health-heading">
        <div className={styles.cardHeader}>
          <h2 id="sys-health-heading">{t("health.heading")}</h2>
          {priorityRows.length === 0 ? (
            <span className={styles.pill} data-tone="ok">
              <CircleCheck size={14} strokeWidth={1.75} aria-hidden />
              {t("health.allGood")}
            </span>
          ) : (
            <span className={styles.pill} data-tone="attention">
              <CircleAlert size={14} strokeWidth={1.75} aria-hidden />
              {t("health.anomalies", { count: priorityRows.length })}
            </span>
          )}
        </div>

        <div className={styles.healthList}>
          {priorityRows.map((item) => (
            <div
              key={item.id}
              className={styles.healthRow}
              data-severity={item.severity}
            >
              {item.severity === "unavailable" ? (
                <Info size={18} strokeWidth={1.75} aria-hidden />
              ) : (
                <CircleAlert size={18} strokeWidth={1.75} aria-hidden />
              )}
              <div className={styles.healthMain}>
                <span className={styles.healthTitle}>
                  {t(`health.items.${item.id}.name`)}
                </span>
                <span className={styles.metaText}>
                  {t(item.summaryKey, item.summaryParams)}
                </span>
              </div>
              <Link
                to={`/system/${item.section}`}
                className={styles.linkButton}
              >
                {t("health.openSection")}
              </Link>
            </div>
          ))}

          {healthyRows.length > 0 ? (
            <div>
              <button
                type="button"
                className={controls.button}
                aria-expanded={showHealthy}
                onClick={() => setShowHealthy((open) => !open)}
              >
                {showHealthy ? (
                  <ChevronDown size={16} strokeWidth={1.75} aria-hidden />
                ) : (
                  <ChevronRight size={16} strokeWidth={1.75} aria-hidden />
                )}
                {showHealthy
                  ? t("health.hideHealthy")
                  : t("health.showHealthy", { count: healthyRows.length })}
              </button>
              {showHealthy ? (
                <div
                  className={styles.healthList}
                  style={{ marginBlockStart: "var(--space-2)" }}
                >
                  {healthyRows.map((item) => (
                    <div
                      key={item.id}
                      className={styles.healthRow}
                      data-severity={item.severity}
                    >
                      <CircleCheck size={18} strokeWidth={1.75} aria-hidden />
                      <div className={styles.healthMain}>
                        <span className={styles.healthTitle}>
                          {t(`health.items.${item.id}.name`)}
                        </span>
                        <span className={styles.metaText}>
                          {t(item.summaryKey, item.summaryParams)}
                        </span>
                      </div>
                      <Link
                        to={`/system/${item.section}`}
                        className={styles.linkButton}
                      >
                        {t("health.openSection")}
                      </Link>
                    </div>
                  ))}
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      </section>

      <section aria-labelledby="sys-kpi-heading">
        <div
          className={styles.sectionBar}
          style={{ marginBlockEnd: "var(--space-2)" }}
        >
          <h2 id="sys-kpi-heading">{t("overview.kpis")}</h2>
          <span className={styles.metaText}>{t("meta.sampleWindow")}</span>
        </div>

        <div className={styles.grid}>
          <div className={styles.card}>
            <div className={`${styles.cardHeader} ${styles.kpiHeader}`}>
              <span className={styles.kvLabel}>{t("overview.cpuLoad")}</span>
              <Activity size={16} strokeWidth={1.75} aria-hidden />
            </div>
            <div className={`${styles.kpiValue} tabular`}>
              {fullCpuPct !== null ? `${fullCpuPct.toFixed(1)}%` : "-"}
            </div>
            <div className={styles.kpiSub}>
              {t("overview.version")}: {stats?.service?.version ?? "-"}
            </div>
          </div>

          <div className={styles.card}>
            <div className={`${styles.cardHeader} ${styles.kpiHeader}`}>
              <span className={styles.kvLabel}>{t("overview.gpuNpu")}</span>
            </div>
            <div className={`${styles.kpiValue} tabular`}>
              {gpuNpu !== null ? `${gpuNpu.percent.toFixed(1)}%` : "-"}
            </div>
            <div className={styles.kpiSub}>
              {[
                gpuNpu?.label,
                primaryTemp !== null
                  ? t("overview.gpuTemp", { temp: `${primaryTemp}°C` })
                  : null,
              ]
                .filter(Boolean)
                .join(" · ") || "-"}
            </div>
          </div>

          <div className={styles.card}>
            <div className={`${styles.cardHeader} ${styles.kpiHeader}`}>
              <span className={styles.kvLabel}>
                {t("overview.detectionRate")}
              </span>
              <Link to="/system/detectors" className={styles.linkButton}>
                {t("overview.openDetectors")}
              </Link>
            </div>
            <div className={`${styles.kpiValue} tabular`}>
              {stats?.detection_fps != null
                ? `${stats.detection_fps.toFixed(1)} ${t("units.fps")}`
                : "-"}
            </div>
            <div className={styles.kpiSub}>
              {t("overview.avgInference")}:{" "}
              {avgInferenceMs !== null
                ? `${avgInferenceMs.toFixed(1)} ${t("units.ms")}`
                : "-"}
            </div>
          </div>

          <div className={styles.card}>
            <div className={`${styles.cardHeader} ${styles.kpiHeader}`}>
              <span className={styles.kvLabel}>
                {t("overview.storageFree")}
              </span>
              <Link to="/system/storage" className={styles.linkButton}>
                {t("overview.openStorage")}
              </Link>
            </div>
            <div className={`${styles.kpiValue} tabular`}>
              {freeStorageDisplay}
            </div>
            <div className={styles.kpiSub}>
              {telemetry?.storage?.estimated_days_remaining != null
                ? t("overview.estimatedDays", {
                    days: telemetry.storage.estimated_days_remaining.toFixed(1),
                  })
                : `${t("overview.uptime")}: ${formatUptime(stats?.service?.uptime)}`}
            </div>
          </div>
        </div>
      </section>

      {historyList.length > 0 ? (
        <section aria-labelledby="sys-trends-heading">
          <div
            className={styles.sectionBar}
            style={{ marginBlockEnd: "var(--space-2)" }}
          >
            <h2 id="sys-trends-heading">{t("overview.trends")}</h2>
            <span className={styles.metaText}>
              {t("meta.historyWindow", { count: historyList.length })}
            </span>
          </div>
          <div className={styles.grid}>
            <Sparkline
              label={t("overview.cpuLoad")}
              unit={t("units.percent")}
              values={cpuSeries}
              tone="accent"
            />
            <Sparkline
              label={t("overview.gpuNpu")}
              unit={t("units.percent")}
              values={gpuSeries}
              tone="ok"
            />
            <Sparkline
              label={t("overview.detectionRate")}
              unit={t("units.fps")}
              values={detectFpsSeries}
              tone="accent"
            />
            <Sparkline
              label={t("overview.avgInference")}
              unit={t("units.ms")}
              values={inferenceSeries}
              tone="attention"
            />
          </div>
        </section>
      ) : null}
    </>
  );
}
