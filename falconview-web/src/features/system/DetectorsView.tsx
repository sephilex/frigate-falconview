/**
 * Detectors tab (/system/detectors): FRIGATE_DETECTOR_CPU_AFFINITY env,
 * configured & runtime detector speeds/devices/model types, per-detector
 * inference sparklines, GPU/NPU cards (including Rockchip), and embeddings.
 */
import { Cpu } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { ShellConfig } from "@/auth/types";
import type { Telemetry } from "@/shell/adminData";
import { formatPercent } from "./format";
import { Sparkline } from "./Sparkline";
import type { FrigateStats } from "./types";
import styles from "./System.module.css";

type DetectorConfigEntry = {
  type?: string | null;
  device?: string | null;
  model?: { model_type?: string | null } | null;
};

type DetectorsViewProps = {
  stats: FrigateStats | undefined;
  history: FrigateStats[] | undefined;
  telemetry: Telemetry | undefined;
  telemetryUnavailable: boolean;
  config?: ShellConfig;
};

export function DetectorsView({
  stats,
  history,
  telemetry,
  telemetryUnavailable,
  config,
}: DetectorsViewProps) {
  const { t } = useTranslation(["fv/system"]);
  const configured = telemetry?.detectors?.configured ?? {};
  const configRecord = config as
    | (ShellConfig & {
        detectors?: Record<string, DetectorConfigEntry>;
        model?: { model_type?: string | null };
      })
    | undefined;
  const fallbackDetectors = configRecord?.detectors ?? {};
  const runtime = stats?.detectors ?? {};
  const names = Array.from(
    new Set([
      ...Object.keys(configured),
      ...Object.keys(fallbackDetectors),
      ...Object.keys(runtime),
    ]),
  );

  const gpuEntries = Object.entries(stats?.gpu_usages ?? {});
  const npuEntries = Object.entries(stats?.npu_usages ?? {});
  const embeddings = stats?.embeddings;

  return (
    <>
      <section className={styles.card} aria-labelledby="sys-affinity-heading">
        <div className={styles.cardHeader}>
          <div className={styles.metaCluster}>
            <Cpu size={18} strokeWidth={1.75} aria-hidden />
            <h2 id="sys-affinity-heading">{t("detectors.affinityHeading")}</h2>
          </div>
          <span className={styles.pill} data-tone="info">
            {t("detectors.affinityEnv")}:{" "}
            <strong className="mono">
              {telemetryUnavailable
                ? t("memory.states.unavailable")
                : telemetry?.detectors?.cpu_affinity_env ||
                  t("detectors.affinityUnset")}
            </strong>
          </span>
        </div>

        {names.length === 0 ? (
          <p className={styles.metaText}>{t("detectors.noDetectors")}</p>
        ) : (
          <div className={styles.tableWrap}>
            <table className={styles.table}>
              <thead>
                <tr>
                  <th>{t("detectors.cols.name")}</th>
                  <th>{t("detectors.cols.type")}</th>
                  <th>{t("detectors.cols.device")}</th>
                  <th>{t("detectors.cols.modelType")}</th>
                  <th>{t("detectors.cols.inference")}</th>
                  <th>{t("detectors.cols.cpu")}</th>
                  <th>{t("detectors.cols.mem")}</th>
                  <th>{t("detectors.cols.pid")}</th>
                </tr>
              </thead>
              <tbody>
                {names.map((name) => {
                  const cfg = configured[name];
                  const fb = fallbackDetectors[name];
                  const rt = runtime[name];
                  const detType = cfg?.type ?? fb?.type ?? "-";
                  const detDevice = cfg?.device ?? fb?.device ?? "-";
                  const detModel =
                    cfg?.model_type ??
                    fb?.model?.model_type ??
                    configRecord?.model?.model_type ??
                    "-";
                  return (
                    <tr key={name}>
                      <td className="mono">
                        <strong>{name}</strong>
                      </td>
                      <td className="mono">{detType}</td>
                      <td className="mono">{detDevice}</td>
                      <td className="mono">{detModel}</td>
                      <td className="tabular">
                        {rt?.inference_speed != null
                          ? `${rt.inference_speed.toFixed(1)} ${t("units.ms")}`
                          : "-"}
                      </td>
                      <td className="tabular">{formatPercent(rt?.cpu)}</td>
                      <td className="tabular">{formatPercent(rt?.mem)}</td>
                      <td className="tabular mono">{rt?.pid ?? "-"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {names.length > 0 && (history?.length ?? 0) > 1 ? (
        <section className={styles.grid}>
          {names.map((name) => {
            const series = (history ?? [])
              .map((snap) => snap.detectors?.[name]?.inference_speed)
              .filter(
                (v): v is number => typeof v === "number" && Number.isFinite(v),
              );
            return (
              <Sparkline
                key={name}
                label={t("detectors.latencyTrend", { name })}
                unit={t("units.ms")}
                values={series}
                tone="attention"
              />
            );
          })}
        </section>
      ) : null}

      {gpuEntries.length > 0 || npuEntries.length > 0 ? (
        <section aria-labelledby="sys-accel-heading">
          <h2
            id="sys-accel-heading"
            style={{ marginBlockEnd: "var(--space-2)" }}
          >
            {t("detectors.acceleratorsHeading")}
          </h2>
          <div className={styles.grid}>
            {gpuEntries.map(([name, gpu]) => (
              <div key={`gpu-${name}`} className={styles.card}>
                <div className={styles.cardHeader}>
                  <strong className="mono">GPU: {gpu.vendor || name}</strong>
                  {gpu.temp != null ? (
                    <span className={styles.pill} data-tone="info">
                      {gpu.temp}°C
                    </span>
                  ) : null}
                </div>
                <dl className={styles.kvGrid}>
                  <div className={styles.kvItem}>
                    <dt className={styles.kvLabel}>GPU</dt>
                    <dd className={`${styles.kvVal} tabular`}>
                      {formatPercent(gpu.gpu)}
                    </dd>
                  </div>
                  <div className={styles.kvItem}>
                    <dt className={styles.kvLabel}>MEM</dt>
                    <dd className={`${styles.kvVal} tabular`}>
                      {formatPercent(gpu.mem)}
                    </dd>
                  </div>
                </dl>
              </div>
            ))}
            {npuEntries.map(([name, npu]) => (
              <div key={`npu-${name}`} className={styles.card}>
                <div className={styles.cardHeader}>
                  <strong className="mono">NPU: {name}</strong>
                  {npu.temp != null ? (
                    <span className={styles.pill} data-tone="info">
                      {npu.temp}°C
                    </span>
                  ) : null}
                </div>
                <dl className={styles.kvGrid}>
                  <div className={styles.kvItem}>
                    <dt className={styles.kvLabel}>NPU</dt>
                    <dd className={`${styles.kvVal} tabular`}>
                      {formatPercent(npu.npu)}
                    </dd>
                  </div>
                  <div className={styles.kvItem}>
                    <dt className={styles.kvLabel}>MEM</dt>
                    <dd className={`${styles.kvVal} tabular`}>
                      {formatPercent(npu.mem)}
                    </dd>
                  </div>
                </dl>
              </div>
            ))}
          </div>
        </section>
      ) : null}

      {embeddings ? (
        <section className={styles.card} aria-labelledby="sys-embed-heading">
          <h2 id="sys-embed-heading">{t("detectors.embeddingsHeading")}</h2>
          <dl className={styles.kvGrid}>
            <div className={styles.kvItem}>
              <dt className={styles.kvLabel}>
                {t("detectors.imageEmbeddingSpeed")}
              </dt>
              <dd className={`${styles.kvVal} tabular`}>
                {embeddings.image_embedding_speed != null
                  ? `${embeddings.image_embedding_speed.toFixed(1)} ${t("units.ms")}`
                  : "-"}
              </dd>
            </div>
            <div className={styles.kvItem}>
              <dt className={styles.kvLabel}>
                {t("detectors.imageThroughput")}
              </dt>
              <dd className={`${styles.kvVal} tabular`}>
                {embeddings.image_embedding != null
                  ? `${embeddings.image_embedding.toFixed(1)}/s`
                  : "-"}
              </dd>
            </div>
            <div className={styles.kvItem}>
              <dt className={styles.kvLabel}>
                {t("detectors.textEmbeddingSpeed")}
              </dt>
              <dd className={`${styles.kvVal} tabular`}>
                {embeddings.text_embedding_speed != null
                  ? `${embeddings.text_embedding_speed.toFixed(1)} ${t("units.ms")}`
                  : "-"}
              </dd>
            </div>
            <div className={styles.kvItem}>
              <dt className={styles.kvLabel}>
                {t("detectors.textThroughput")}
              </dt>
              <dd className={`${styles.kvVal} tabular`}>
                {embeddings.text_embedding != null
                  ? `${embeddings.text_embedding.toFixed(1)}/s`
                  : "-"}
              </dd>
            </div>
          </dl>
        </section>
      ) : null}
    </>
  );
}
