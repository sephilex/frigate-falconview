/**
 * Memory Governance tab (/system/memory): semantic search text-model idle
 * unload status + on-demand unload button, MALLOC_ARENA_MAX, and process
 * CPU/memory table from /api/stats (handling null go2rtc metrics safely).
 */
import { Cpu, Info, Trash2 } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import controls from "@/components/controls.module.css";
import { useToast } from "@/components/toastContext";
import type { Telemetry } from "@/shell/adminData";
import { unloadTextModel } from "./api";
import { formatPercent } from "./format";
import type { FrigateStats } from "./types";
import styles from "./System.module.css";

type MemoryViewProps = {
  stats: FrigateStats | undefined;
  telemetry: Telemetry | undefined;
  telemetryUnavailable: boolean;
  onRefreshTelemetry: () => void;
};

export function MemoryView({
  stats,
  telemetry,
  telemetryUnavailable,
  onRefreshTelemetry,
}: MemoryViewProps) {
  const { t } = useTranslation(["fv/system"]);
  const toast = useToast();
  const [unloading, setUnloading] = useState(false);

  const mem = telemetry?.memory;
  const textModel = mem?.semantic_text_model;

  const textModelState = (() => {
    if (!textModel) return "unavailable" as const;
    if (textModel.enabled === false) return "disabled" as const;
    if (textModel.supported === false) return "unsupported" as const;
    if (textModel.loaded === true) return "loaded" as const;
    if (textModel.loaded === false) return "unloaded" as const;
    return "unavailable" as const;
  })();

  const handleUnload = async () => {
    if (unloading) return;
    setUnloading(true);
    try {
      const result = await unloadTextModel();
      if (result.success) {
        toast.success(result.message);
      } else {
        toast.info(result.message);
      }
      onRefreshTelemetry();
    } catch {
      toast.error(t("memory.unloadFailed"));
    } finally {
      setUnloading(false);
    }
  };

  // Merge named processes + CPU stats safely (note go2rtc can report null cpu/mem)
  const processRows: {
    name: string;
    pid: string;
    cpu: string;
    mem: string;
    cmdline: string;
  }[] = [];
  const seenPids = new Set<string>();

  for (const [name, proc] of Object.entries(stats?.processes ?? {})) {
    const pidStr = proc?.pid != null ? String(proc.pid) : "";
    const cpuMatch = pidStr ? stats?.cpu_usages?.[pidStr] : undefined;
    if (pidStr) seenPids.add(pidStr);
    processRows.push({
      name,
      pid: pidStr || "-",
      cpu: formatPercent(proc?.cpu ?? cpuMatch?.cpu),
      mem: formatPercent(proc?.mem ?? cpuMatch?.mem),
      cmdline: cpuMatch?.cmdline || name,
    });
  }

  for (const [pid, cpuEntry] of Object.entries(stats?.cpu_usages ?? {})) {
    if (seenPids.has(pid)) continue;
    processRows.push({
      name: cpuEntry?.cmdline?.split(" ")[0] || pid,
      pid,
      cpu: formatPercent(cpuEntry?.cpu),
      mem: formatPercent(cpuEntry?.mem),
      cmdline: cpuEntry?.cmdline || "-",
    });
  }

  return (
    <>
      <section className={styles.card} aria-labelledby="sys-textmodel-heading">
        <div className={styles.cardHeader}>
          <div className={styles.metaCluster}>
            <Cpu size={18} strokeWidth={1.75} aria-hidden />
            <h2 id="sys-textmodel-heading">{t("memory.textModelHeading")}</h2>
          </div>
          <div className={styles.btnGroup}>
            <Link to="/settings/ai" className={styles.linkButton}>
              {t("memory.tunePolicy")}
            </Link>
            {!telemetryUnavailable && textModel?.enabled ? (
              <button
                type="button"
                className={controls.button}
                disabled={unloading || textModelState === "unsupported"}
                aria-busy={unloading || undefined}
                data-testid="unload-text-model"
                onClick={() => void handleUnload()}
              >
                <Trash2 size={15} strokeWidth={1.75} aria-hidden />
                {unloading ? t("memory.unloading") : t("memory.unloadBtn")}
              </button>
            ) : null}
          </div>
        </div>

        {telemetryUnavailable || !mem ? (
          <div className={styles.notice} data-kind="info" role="status">
            <Info size={18} strokeWidth={1.75} aria-hidden />
            <p className={styles.metaText}>{t("meta.noData")}</p>
          </div>
        ) : (
          <dl className={styles.kvGrid}>
            <div className={styles.kvItem}>
              <dt className={styles.kvLabel}>{t("memory.stateLabel")}</dt>
              <dd className={styles.kvVal}>
                <span
                  className={styles.pill}
                  data-tone={textModelState === "loaded" ? "info" : "ok"}
                >
                  {t(`memory.states.${textModelState}`)}
                </span>
              </dd>
            </div>
            <div className={styles.kvItem}>
              <dt className={styles.kvLabel}>{t("memory.modelName")}</dt>
              <dd className={`${styles.kvVal} mono`}>
                {textModel?.model ?? "-"}
              </dd>
            </div>
            <div className={styles.kvItem}>
              <dt className={styles.kvLabel}>{t("memory.modelSize")}</dt>
              <dd className={`${styles.kvVal} mono`}>
                {textModel?.model_size ?? "-"}
              </dd>
            </div>
            <div className={styles.kvItem}>
              <dt className={styles.kvLabel}>{t("memory.idleUnloadPolicy")}</dt>
              <dd className={`${styles.kvVal} tabular`}>
                {textModel?.idle_unload_seconds
                  ? `${textModel.idle_unload_seconds} ${t("units.seconds")}`
                  : t("memory.policyDisabled")}
              </dd>
            </div>
            <div className={styles.kvItem}>
              <dt className={styles.kvLabel}>{t("memory.idleSeconds")}</dt>
              <dd className={`${styles.kvVal} tabular`}>
                {textModel?.idle_seconds != null
                  ? `${Math.round(textModel.idle_seconds)} ${t("units.seconds")}`
                  : "-"}
              </dd>
            </div>
            <div className={styles.kvItem}>
              <dt className={styles.kvLabel}>{t("memory.mallocArena")}</dt>
              <dd className={`${styles.kvVal} mono`}>
                {mem.malloc_arena_max ?? t("memory.states.unavailable")}
              </dd>
            </div>
          </dl>
        )}
      </section>

      <section aria-labelledby="sys-proc-heading">
        <h2 id="sys-proc-heading" style={{ marginBlockEnd: "var(--space-2)" }}>
          {t("memory.processesHeading")}
        </h2>
        {processRows.length === 0 ? (
          <p className={styles.metaText}>{t("memory.noProcesses")}</p>
        ) : (
          <div className={styles.tableWrap}>
            <table className={styles.table}>
              <thead>
                <tr>
                  <th>{t("memory.cols.process")}</th>
                  <th>{t("memory.cols.pid")}</th>
                  <th>{t("memory.cols.cpu")}</th>
                  <th>{t("memory.cols.mem")}</th>
                  <th>{t("memory.cols.cmdline")}</th>
                </tr>
              </thead>
              <tbody>
                {processRows.slice(0, 40).map((row) => (
                  <tr key={`${row.name}-${row.pid}`}>
                    <td className={`${styles.nowrapCell} mono`}>{row.name}</td>
                    <td className={`${styles.nowrapCell} tabular mono`}>
                      {row.pid}
                    </td>
                    <td className={`${styles.nowrapCell} tabular`}>
                      {row.cpu}
                    </td>
                    <td className={`${styles.nowrapCell} tabular`}>
                      {row.mem}
                    </td>
                    <td
                      className={`${styles.cmdlineCell} ${styles.metaText} mono`}
                    >
                      {row.cmdline}
                    </td>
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
