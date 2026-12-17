/**
 * Maintenance & Advanced section (/settings/advanced):
 *  - Database & PostgreSQL (engine/path/url restart-required, hnsw_ef_search
 *    badged Immediate via B3a config/database/pool)
 *  - Logger levels (B3a config/logger Immediate)
 *  - Telemetry settings
 *  - Storage Media Sync job trigger (POST /api/media/sync & /current)
 *  - Detectors, Model & Read-Only masked Environment Variables
 *  - Region Grid preview (/${cam}/grid.jpg) & Manual Restart confirm dialog
 */
import { Play, RotateCw, ShieldAlert } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import useSWR from "swr";
import { getApiBase } from "@/api/baseUrl";
import { apiClient } from "@/api/client";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { Dialog } from "@/components/Dialog";
import { useToast } from "@/components/toastContext";
import { MASKED_CREDENTIAL_PLACEHOLDER } from "./configOps";
import { SectionEffectSummary } from "./EffectBadge";
import {
  ConfigNumberField,
  ConfigSelectField,
  ConfigSwitchField,
  ConfigTextField,
} from "./FieldRow";
import { useSettingsContext } from "./SettingsContext";
import type { MediaSyncJob } from "./types";
import styles from "./Settings.module.css";

const DB_ENGINES = [
  { value: "sqlite", label: "SQLite" },
  { value: "postgresql", label: "PostgreSQL 16 + pgvector" },
];

const LOG_LEVELS = [
  { value: "debug", label: "debug" },
  { value: "info", label: "info" },
  { value: "warning", label: "warning" },
  { value: "error", label: "error" },
];

const MEDIA_TYPES = [
  "event_snapshots",
  "event_thumbnails",
  "review_thumbnails",
  "previews",
  "exports",
  "recordings",
] as const;

const SECRET_ENV_RE = /(KEY|TOKEN|SECRET|PASS|PWD|CREDENTIAL|AUTH)/i;

export function AdvancedSection() {
  const { t } = useTranslation(["fv/settings", "fv/common"]);
  const { cameraLabel, allowedCameras } = useAuth();
  const { config, getValue } = useSettingsContext();
  const toast = useToast();

  const { data: syncCurrent, mutate: mutateSync } = useSWR<{
    job: MediaSyncJob | null;
  }>("media/sync/current", {
    refreshInterval: (data) =>
      data?.job &&
      (data.job.status === "queued" || data.job.status === "running")
        ? 2000
        : 0,
    revalidateOnFocus: false,
  });

  const [dryRun, setDryRun] = useState(true);
  const [selectedMediaTypes, setSelectedMediaTypes] = useState<string[]>([
    "all",
  ]);
  const [syncBusy, setSyncBusy] = useState(false);

  const cameraNames = Object.keys(config?.cameras ?? {}).filter(
    (name) => !name.startsWith("_replay_"),
  );
  const [gridCam, setGridCam] = useState(() => cameraNames[0] ?? "");
  const effectiveGridCam = cameraNames.includes(gridCam)
    ? gridCam
    : (cameraNames[0] ?? "");
  const [showGrid, setShowGrid] = useState(false);

  const [restartOpen, setRestartOpen] = useState(false);
  const [restartBusy, setRestartBusy] = useState(false);

  const engine = getValue<string>("database.engine", "sqlite");
  const envEntries = Object.entries(config?.environment_vars ?? {});
  const sectionPaths = [
    "database.engine",
    ...(engine === "postgresql"
      ? [
          "database.url",
          "database.pool.max_connections",
          "database.pool.hnsw_ef_search",
          "database.pool.statement_timeout_ms",
        ]
      : ["database.path", "database.sqlite.cache_size_mb"]),
    "logger.default",
    "telemetry.version_check",
    "telemetry.stats.network_bandwidth",
    "model.path",
    "model.width",
    "model.height",
  ];

  const startMediaSync = async () => {
    if (syncBusy) return;
    setSyncBusy(true);
    try {
      await apiClient.post("media/sync", {
        dry_run: dryRun,
        media_types: selectedMediaTypes,
      });
      await mutateSync();
      toast.info(t("advanced.mediaSync.started"));
    } catch {
      toast.error(t("advanced.mediaSync.startFailed"));
    } finally {
      setSyncBusy(false);
    }
  };

  const confirmRestart = async () => {
    if (restartBusy) return;
    setRestartBusy(true);
    try {
      await apiClient.post("restart");
      setRestartOpen(false);
      toast.info(t("yaml.savedRestart"));
    } catch {
      toast.error(t("advanced.restartFailed"));
    } finally {
      setRestartBusy(false);
    }
  };

  const toggleMediaType = (type: string) => {
    setSelectedMediaTypes((prev) => {
      const cleaned = prev.filter((item) => item !== "all");
      const next = cleaned.includes(type)
        ? cleaned.filter((item) => item !== type)
        : [...cleaned, type];
      return next.length === 0 ? ["all"] : next;
    });
  };

  return (
    <div className={styles.fieldList}>
      <div className={styles.sectionLead}>
        <h2>{t("advanced.heading")}</h2>
        <SectionEffectSummary paths={sectionPaths} />
      </div>

      <section className={styles.card}>
        <h3>{t("advanced.dbHeading")}</h3>
        <ConfigSelectField
          path="database.engine"
          label={t("advanced.fields.dbEngine")}
          options={DB_ENGINES}
          fallback="sqlite"
        />
        {engine === "postgresql" ? (
          <>
            <ConfigTextField
              path="database.url"
              type="password"
              label={t("advanced.fields.dbUrl")}
              placeholder={MASKED_CREDENTIAL_PLACEHOLDER}
            />
            <ConfigNumberField
              path="database.pool.max_connections"
              label={t("advanced.fields.pgMaxConnections")}
              fallback={10}
            />
            <ConfigNumberField
              path="database.pool.hnsw_ef_search"
              label={t("advanced.fields.pgHnswEfSearch")}
              fallback={40}
            />
            <ConfigNumberField
              path="database.pool.statement_timeout_ms"
              label={t("advanced.fields.pgStatementTimeout")}
              fallback={30000}
            />
          </>
        ) : (
          <>
            <ConfigTextField
              path="database.path"
              label={t("advanced.fields.dbPath")}
              fallback="/config/frigate.db"
            />
            <ConfigNumberField
              path="database.sqlite.cache_size_mb"
              label={t("advanced.fields.sqliteCacheMb")}
              fallback={64}
            />
          </>
        )}
      </section>

      <section className={styles.card}>
        <h3>{t("advanced.loggerHeading")}</h3>
        <ConfigSelectField
          path="logger.default"
          label={t("advanced.fields.loggerDefault")}
          options={LOG_LEVELS}
          fallback="info"
        />
      </section>

      <section className={styles.card}>
        <h3>{t("advanced.telemetryHeading")}</h3>
        <ConfigSwitchField
          path="telemetry.version_check"
          label={t("advanced.fields.versionCheck")}
          fallback
        />
        <ConfigSwitchField
          path="telemetry.stats.network_bandwidth"
          label={t("advanced.fields.statsInterval")}
        />
      </section>

      <section className={styles.card}>
        <h3>{t("advanced.mediaSyncHeading")}</h3>
        <label className={styles.checkLabel}>
          <input
            type="checkbox"
            checked={dryRun}
            onChange={(e) => setDryRun(e.target.checked)}
          />
          {t("advanced.mediaSync.dryRun")}
        </label>
        <div className={styles.pillGrid}>
          {MEDIA_TYPES.map((mt) => (
            <label key={mt} className={styles.checkLabel}>
              <input
                type="checkbox"
                checked={
                  selectedMediaTypes.includes("all") ||
                  selectedMediaTypes.includes(mt)
                }
                onChange={() => toggleMediaType(mt)}
              />
              <span className="mono">{mt}</span>
            </label>
          ))}
        </div>
        <div className={styles.btnGroup}>
          <button
            type="button"
            className={controls.button}
            disabled={syncBusy}
            onClick={() => void startMediaSync()}
          >
            <Play size={14} strokeWidth={1.75} aria-hidden />
            {t("advanced.mediaSync.startBtn")}
          </button>
          {syncCurrent?.job ? (
            <span className={styles.metaText}>
              {t("advanced.mediaSync.lastResult", {
                status: syncCurrent.job.status,
              })}
            </span>
          ) : null}
        </div>
      </section>

      <section className={styles.card}>
        <h3>{t("advanced.detectorsHeading")}</h3>
        <p className={styles.metaText}>{t("advanced.envNote")}</p>
        {envEntries.length > 0 ? (
          <div className={styles.tableWrap}>
            <table className={styles.table}>
              <tbody>
                {envEntries.map(([k, v]) => (
                  <tr key={k}>
                    <td className="mono">{k}</td>
                    <td className="mono">
                      {SECRET_ENV_RE.test(k)
                        ? MASKED_CREDENTIAL_PLACEHOLDER
                        : v}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}

        <ConfigTextField path="model.path" label="model.path" />
        <ConfigNumberField
          path="model.width"
          label="model.width"
          fallback={320}
        />
        <ConfigNumberField
          path="model.height"
          label="model.height"
          fallback={320}
        />
      </section>

      {effectiveGridCam ? (
        <section className={styles.card}>
          <div className={styles.cardHeader}>
            <h3>{t("advanced.regionGridHeading")}</h3>
            <div className={styles.btnGroup}>
              <select
                className={controls.select}
                value={effectiveGridCam}
                onChange={(e) => setGridCam(e.target.value)}
                style={{ inlineSize: "auto" }}
              >
                {cameraNames.map((cam) => (
                  <option key={cam} value={cam}>
                    {cameraLabel(cam)}
                  </option>
                ))}
              </select>
              <button
                type="button"
                className={controls.button}
                onClick={() => setShowGrid((v) => !v)}
              >
                {showGrid
                  ? t("fv/common:actions.close")
                  : t("advanced.regionGridPreview")}
              </button>
            </div>
          </div>
          {showGrid ? (
            <img
              src={`${getApiBase()}${encodeURIComponent(effectiveGridCam)}/grid.jpg`}
              alt={`${effectiveGridCam} region grid`}
              className={styles.snapshotThumb}
            />
          ) : null}
        </section>
      ) : null}

      <section className={styles.card}>
        <div className={styles.cardHeader}>
          <div>
            <h3>{t("advanced.restartCardTitle")}</h3>
            <p className={styles.metaText}>{t("advanced.restartCardBody")}</p>
          </div>
          <button
            type="button"
            className={controls.button}
            onClick={() => setRestartOpen(true)}
          >
            <RotateCw size={15} strokeWidth={1.75} aria-hidden />
            {t("advanced.restartBtn")}
          </button>
        </div>
      </section>

      <Dialog
        open={restartOpen}
        onClose={() => setRestartOpen(false)}
        size="confirm"
        title={t("fv/common:banners.restart.confirmTitle")}
        footer={
          <>
            <button
              type="button"
              className={controls.button}
              data-autofocus
              onClick={() => setRestartOpen(false)}
            >
              {t("fv/common:actions.cancel")}
            </button>
            <button
              type="button"
              className={`${controls.button} ${controls.danger}`}
              disabled={restartBusy}
              onClick={() => void confirmRestart()}
            >
              <ShieldAlert size={14} strokeWidth={1.75} aria-hidden />
              {t("fv/common:actions.restart")}
            </button>
          </>
        }
      >
        <p>
          {t("fv/common:banners.restart.confirmBody", {
            count: allowedCameras.length,
          })}
        </p>
      </Dialog>
    </div>
  );
}
