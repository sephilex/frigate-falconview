/**
 * Database tab (/system/database): displays SQLite (page cache, freelist
 * ratio, auto-vacuum, last VACUUM, file size) or PostgreSQL 16 + pgvector
 * (pool utilization, hnsw_ef_search, timeouts) from FalconView telemetry.
 */
import { CircleAlert, Database, Info } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import type { Telemetry } from "@/shell/adminData";
import { formatBytes } from "./format";
import styles from "./System.module.css";

type DatabaseViewProps = {
  telemetry: Telemetry | undefined;
  telemetryUnavailable: boolean;
};

export function DatabaseView({
  telemetry,
  telemetryUnavailable,
}: DatabaseViewProps) {
  const { t, i18n } = useTranslation(["fv/system"]);

  if (telemetryUnavailable || !telemetry?.database?.engine) {
    return (
      <section className={styles.card} data-testid="database-unavailable">
        <h2>{t("database.heading")}</h2>
        <div className={styles.notice} data-kind="info" role="status">
          <Info size={18} strokeWidth={1.75} aria-hidden />
          <div>
            <strong>{t("meta.unavailableTitle")}</strong>
            <p className={styles.metaText}>
              {t("meta.unavailableBody", {
                endpoint: "/api/falconview/system/telemetry",
              })}
            </p>
          </div>
        </div>
      </section>
    );
  }

  const db = telemetry.database;
  const isPg = db.engine === "postgresql";
  const sqlite = db.sqlite;
  const pg = db.postgresql;

  const formatVacuumTime = (ts: number | null | undefined) => {
    if (!ts) return t("database.sqlite.never");
    return new Intl.DateTimeFormat(i18n.language, {
      dateStyle: "medium",
      timeStyle: "short",
    }).format(new Date(ts * 1000));
  };

  const freelistPct =
    sqlite?.freelist_ratio != null ? sqlite.freelist_ratio * 100 : null;
  const highFragmentation = freelistPct !== null && freelistPct >= 15;

  return (
    <section className={styles.card} data-testid="database-telemetry">
      <div className={styles.cardHeader}>
        <div className={styles.metaCluster}>
          <Database size={18} strokeWidth={1.75} aria-hidden />
          <h2>{isPg ? t("database.pgTitle") : t("database.sqliteTitle")}</h2>
        </div>
        {isPg ? (
          <Link to="/settings/advanced" className={styles.linkButton}>
            {t("database.tuneHnsw")}
          </Link>
        ) : null}
      </div>

      {highFragmentation ? (
        <div className={styles.notice} data-kind="attention" role="status">
          <CircleAlert size={18} strokeWidth={1.75} aria-hidden />
          <span>{t("database.sqlite.freelistWarning")}</span>
        </div>
      ) : null}

      {isPg && pg ? (
        <dl className={styles.kvGrid}>
          <div className={styles.kvItem}>
            <dt className={styles.kvLabel}>{t("database.pg.poolUsage")}</dt>
            <dd className={`${styles.kvVal} tabular`}>
              {pg.in_use_connections != null && pg.max_connections != null
                ? `${pg.in_use_connections} / ${pg.max_connections}`
                : "-"}
            </dd>
          </div>
          <div className={styles.kvItem}>
            <dt className={styles.kvLabel}>{t("database.pg.hnswEfSearch")}</dt>
            <dd className={`${styles.kvVal} tabular`}>
              {pg.hnsw_ef_search ?? "-"}
            </dd>
          </div>
          <div className={styles.kvItem}>
            <dt className={styles.kvLabel}>
              {t("database.pg.statementTimeout")}
            </dt>
            <dd className={`${styles.kvVal} tabular`}>
              {pg.statement_timeout_ms != null
                ? `${pg.statement_timeout_ms} ${t("units.ms")}`
                : "-"}
            </dd>
          </div>
          <div className={styles.kvItem}>
            <dt className={styles.kvLabel}>
              {t("database.pg.maintenanceTimeout")}
            </dt>
            <dd className={`${styles.kvVal} tabular`}>
              {pg.maintenance_statement_timeout_ms != null
                ? `${pg.maintenance_statement_timeout_ms} ${t("units.ms")}`
                : "-"}
            </dd>
          </div>
        </dl>
      ) : null}

      {!isPg && sqlite ? (
        <dl className={styles.kvGrid}>
          <div className={styles.kvItem}>
            <dt className={styles.kvLabel}>{t("database.sqlite.dbSize")}</dt>
            <dd className={`${styles.kvVal} tabular`}>
              {formatBytes(sqlite.db_size_bytes)}
            </dd>
          </div>
          <div className={styles.kvItem}>
            <dt className={styles.kvLabel}>{t("database.sqlite.cacheSize")}</dt>
            <dd className={`${styles.kvVal} tabular`}>
              {sqlite.cache_size_mb != null
                ? `${sqlite.cache_size_mb} ${t("units.mb")}`
                : "-"}
            </dd>
          </div>
          <div className={styles.kvItem}>
            <dt className={styles.kvLabel}>
              {t("database.sqlite.freelistRatio")}
            </dt>
            <dd className={`${styles.kvVal} tabular`}>
              {freelistPct !== null ? `${freelistPct.toFixed(1)}%` : "-"}
            </dd>
          </div>
          <div className={styles.kvItem}>
            <dt className={styles.kvLabel}>
              {t("database.sqlite.autoVacuum")}
            </dt>
            <dd className={`${styles.kvVal} mono`}>
              {sqlite.auto_vacuum_mode ?? "-"}
            </dd>
          </div>
          <div className={styles.kvItem}>
            <dt className={styles.kvLabel}>
              {t("database.sqlite.lastVacuum")}
            </dt>
            <dd className={styles.kvVal}>
              {formatVacuumTime(sqlite.last_vacuum_at)}
            </dd>
          </div>
        </dl>
      ) : null}
    </section>
  );
}
