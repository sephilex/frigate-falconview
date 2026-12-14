/**
 * System Observability workspace (/system/*). Coordinates shared polling,
 * graceful 404 telemetry degradation, and freshness timestamps across all 8
 * system sections without crowding the top navigation capsule.
 */
import { RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { httpStatus } from "@/api/errors";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { useTelemetry } from "@/shell/adminData";
import { useRecordingsStorage, useStatsHistory, useSystemStats } from "./api";
import { CamerasHealthView } from "./CamerasHealthView";
import { DatabaseView } from "./DatabaseView";
import { DetectorsView } from "./DetectorsView";
import { LogsView } from "./LogsView";
import { MemoryView } from "./MemoryView";
import { OverviewView } from "./OverviewView";
import { ReplayView } from "./ReplayView";
import { StorageView } from "./StorageView";
import type { SystemSection } from "./types";
import styles from "./System.module.css";

const STALE_THRESHOLD_MS = 60_000;

export function SystemWorkspace({ section }: { section: SystemSection }) {
  const { t } = useTranslation(["fv/system"]);
  const { config } = useAuth();
  const {
    data: stats,
    updatedAt,
    isValidating: statsValidating,
    mutate: mutateStats,
  } = useSystemStats();
  const needHistory = section === "overview" || section === "detectors";
  const needStorage = section === "storage";
  const { data: history, mutate: mutateHistory } = useStatsHistory(needHistory);
  const {
    data: recordingsStorage,
    isLoading: storageLoading,
    mutate: mutateStorage,
  } = useRecordingsStorage(needStorage);
  const {
    data: telemetry,
    error: telemetryError,
    mutate: mutateTelemetry,
  } = useTelemetry();

  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNowMs(Date.now()), 15_000);
    return () => window.clearInterval(id);
  }, []);

  const telemetryStatus = httpStatus(telemetryError);
  const telemetryUnavailable = telemetryStatus === 404;

  const ageMs = updatedAt ? Math.max(0, nowMs - updatedAt) : null;
  const ageMinutes = ageMs !== null ? Math.floor(ageMs / 60_000) : null;
  const isStale = ageMs !== null && ageMs > STALE_THRESHOLD_MS;

  const refreshAll = () => {
    void mutateStats();
    if (needHistory) void mutateHistory();
    if (needStorage) void mutateStorage();
    if (!telemetryUnavailable) void mutateTelemetry();
  };

  return (
    <div className={styles.page} data-section={`system/${section}`}>
      <div className={styles.sectionBar}>
        <div className={styles.metaCluster}>
          {ageMinutes !== null ? (
            <span
              className={`${styles.metaText} ${isStale ? styles.metaStale : ""}`}
            >
              {ageMinutes < 1
                ? t("meta.updatedJustNow")
                : t("meta.updatedAgo", { minutes: ageMinutes })}
            </span>
          ) : (
            <span className={styles.metaText}>{t("meta.loading")}</span>
          )}
        </div>
        <button
          type="button"
          className={controls.button}
          aria-busy={statsValidating || undefined}
          onClick={refreshAll}
        >
          <RefreshCw size={15} strokeWidth={1.75} aria-hidden />
          {t("meta.refresh")}
        </button>
      </div>

      {section === "overview" ? (
        <OverviewView
          stats={stats}
          history={history}
          telemetry={telemetry}
          telemetryUnavailable={telemetryUnavailable}
          config={config}
        />
      ) : null}

      {section === "database" ? (
        <DatabaseView
          telemetry={telemetry}
          telemetryUnavailable={telemetryUnavailable}
        />
      ) : null}

      {section === "storage" ? (
        <StorageView
          stats={stats}
          recordingsStorage={recordingsStorage}
          storageLoading={storageLoading && !recordingsStorage}
          telemetry={telemetry}
          telemetryUnavailable={telemetryUnavailable}
          config={config}
        />
      ) : null}

      {section === "memory" ? (
        <MemoryView
          stats={stats}
          telemetry={telemetry}
          telemetryUnavailable={telemetryUnavailable}
          onRefreshTelemetry={() => void mutateTelemetry()}
        />
      ) : null}

      {section === "detectors" ? (
        <DetectorsView
          stats={stats}
          history={history}
          telemetry={telemetry}
          telemetryUnavailable={telemetryUnavailable}
          config={config}
        />
      ) : null}

      {section === "cameras" ? (
        <CamerasHealthView stats={stats} config={config} />
      ) : null}

      {section === "logs" ? <LogsView /> : null}

      {section === "debug" ? <ReplayView /> : null}
    </div>
  );
}
