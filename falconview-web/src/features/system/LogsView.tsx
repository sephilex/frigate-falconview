/**
 * Service Logs tab (/system/logs): reads JSON { totalLines, lines } from
 * GET /api/logs/{service}, strips ANSI SGR codes, colors log severities,
 * supports search/level filters, pauses auto-follow when the user scrolls up,
 * and offers "Jump to latest" and raw download.
 */
import { ArrowDown, Download, Pause, Play } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import controls from "@/components/controls.module.css";
import { downloadServiceLogs, useServiceLogs } from "./api";
import { parseLogLine, redactStreamUrl } from "./format";
import type { LogServiceName, LogSeverity } from "./types";
import styles from "./System.module.css";

const SERVICES: readonly LogServiceName[] = ["frigate", "go2rtc", "nginx"];
const LEVELS: readonly LogSeverity[] = [
  "all",
  "error",
  "warning",
  "info",
  "debug",
];
const MAX_RENDERED_LINES = 500;

export function LogsView() {
  const { t } = useTranslation(["fv/system"]);
  const [service, setService] = useState<LogServiceName>("frigate");
  const [level, setLevel] = useState<LogSeverity>("all");
  const [query, setQuery] = useState("");
  const [autoFollow, setAutoFollow] = useState(true);
  const [tailCount, setTailCount] = useState(MAX_RENDERED_LINES);
  const viewportRef = useRef<HTMLDivElement>(null);

  const { data, error, isLoading } = useServiceLogs(service, autoFollow);

  const parsedLines = useMemo(() => {
    const rawLines = data?.lines ?? [];
    return rawLines.map((line, index) => parseLogLine(line, index));
  }, [data]);

  const filteredLines = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return parsedLines.filter((item) => {
      if (!item.raw) return false;
      if (level !== "all" && item.severity !== level) return false;
      if (needle && !item.raw.toLowerCase().includes(needle)) return false;
      return true;
    });
  }, [parsedLines, level, query]);

  const visibleLines = useMemo(() => {
    if (filteredLines.length <= tailCount) return filteredLines;
    return filteredLines.slice(filteredLines.length - tailCount);
  }, [filteredLines, tailCount]);

  useEffect(() => {
    if (!autoFollow) return;
    const el = viewportRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
  }, [visibleLines, autoFollow]);

  const handleScroll = () => {
    const el = viewportRef.current;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    if (distanceFromBottom > 36 && autoFollow) {
      setAutoFollow(false);
    }
  };

  const jumpToLatest = () => {
    setAutoFollow(true);
    const el = viewportRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  };

  const handleDownload = async () => {
    const content = await downloadServiceLogs(service);
    if (!content) return;
    const sanitized = content.split("\n").map(redactStreamUrl).join("\n");
    const blob = new Blob([sanitized], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${service}.log`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <section className={styles.card} aria-labelledby="sys-logs-heading">
      <div className={styles.cardHeader}>
        <h2 id="sys-logs-heading">{t("logs.heading")}</h2>
        <span className={styles.metaText}>
          {t("logs.totalLines", {
            shown: visibleLines.length,
            total: data?.totalLines ?? parsedLines.length,
          })}
        </span>
      </div>

      <div className={styles.logControls}>
        <div
          className={controls.segmented}
          role="group"
          aria-label={t("logs.heading")}
        >
          {SERVICES.map((svc) => (
            <button
              key={svc}
              type="button"
              className={controls.segment}
              aria-pressed={service === svc}
              data-testid={`log-svc-${svc}`}
              onClick={() => {
                setService(svc);
                setTailCount(MAX_RENDERED_LINES);
              }}
              style={
                service === svc
                  ? {
                      background: "var(--accent-soft)",
                      color: "var(--accent-text)",
                      fontWeight: 600,
                    }
                  : undefined
              }
            >
              {t(`logs.services.${svc}`)}
            </button>
          ))}
        </div>

        <select
          className={`${controls.select} ${styles.logSelect}`}
          aria-label={t("logs.levels.all")}
          value={level}
          onChange={(e) => setLevel(e.target.value as LogSeverity)}
        >
          {LEVELS.map((lv) => (
            <option key={lv} value={lv}>
              {t(`logs.levels.${lv}`)}
            </option>
          ))}
        </select>

        <input
          type="search"
          className={styles.searchInput}
          aria-label={t("logs.searchLabel")}
          placeholder={t("logs.searchPlaceholder")}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />

        <button
          type="button"
          className={controls.button}
          aria-pressed={autoFollow}
          onClick={() => {
            if (autoFollow) setAutoFollow(false);
            else jumpToLatest();
          }}
        >
          {autoFollow ? (
            <Pause size={15} strokeWidth={1.75} aria-hidden />
          ) : (
            <Play size={15} strokeWidth={1.75} aria-hidden />
          )}
          {autoFollow ? t("logs.pauseFollow") : t("logs.resumeFollow")}
        </button>

        <button
          type="button"
          className={controls.button}
          onClick={() => void handleDownload()}
        >
          <Download size={15} strokeWidth={1.75} aria-hidden />
          {t("logs.download")}
        </button>
      </div>

      {error ? (
        <div className={styles.notice} data-kind="danger" role="alert">
          <span>{t("logs.loadError", { service })}</span>
        </div>
      ) : (
        <div className={styles.logShell}>
          <div
            ref={viewportRef}
            className={styles.logViewport}
            data-testid="logs-viewport"
            onScroll={handleScroll}
          >
            {isLoading && visibleLines.length === 0 ? (
              <p className={styles.metaText}>{t("meta.loading")}</p>
            ) : visibleLines.length === 0 ? (
              <p className={styles.metaText}>{t("logs.empty")}</p>
            ) : (
              visibleLines.map((row) => (
                <div key={row.id} className={styles.logRow}>
                  <span className={styles.metaText}>
                    {row.timestamp || "-"}
                  </span>
                  <span className={styles.logLevel} data-level={row.severity}>
                    {row.severity.toUpperCase()}
                  </span>
                  <span>
                    {row.source ? (
                      <strong style={{ marginInlineEnd: "6px" }}>
                        {row.source}:
                      </strong>
                    ) : null}
                    {row.message}
                  </span>
                </div>
              ))
            )}
          </div>
          {!autoFollow ? (
            <button
              type="button"
              className={`${controls.button} ${controls.primary} ${styles.logJumpBtn}`}
              data-testid="jump-to-latest"
              onClick={jumpToLatest}
            >
              <ArrowDown size={15} strokeWidth={1.75} aria-hidden />
              {t("logs.jumpLatest")}
            </button>
          ) : null}
        </div>
      )}
    </section>
  );
}
