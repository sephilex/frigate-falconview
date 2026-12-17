import {
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  CircleAlert,
  CircleCheck,
  Clock,
  ExternalLink,
  MinusCircle,
  RotateCw,
} from "lucide-react";
import { useId, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { httpStatus } from "@/api/errors";
import { useAuth } from "@/auth/useAuth";
import { LoadingState } from "@/components/LoadingState";
import controls from "@/components/controls.module.css";
import { useToast } from "@/components/toastContext";
import {
  extractApiErrorMessage,
  formatDeliveryTimestamp,
  isConflictError,
  retryDelivery,
  useChannels,
  useDeliveryHistory,
  useRules,
} from "./api";
import { HISTORY_PAGE_SIZE } from "./constants";
import type { DeliveryRecord, DeliveryStatus } from "./types";
import styles from "./Alerts.module.css";

type HistoryViewProps = {
  offset: number;
  onOffsetChange: (offset: number) => void;
};

function statusTone(
  status: DeliveryStatus,
): "ok" | "info" | "danger" | "attention" {
  switch (status) {
    case "success":
      return "ok";
    case "queued":
      return "info";
    case "failed":
      return "danger";
    case "skipped":
      return "attention";
  }
}

export function HistoryView({ offset, onOffsetChange }: HistoryViewProps) {
  const { t } = useTranslation(["fv/alerts", "fv/common"]);
  const { cameraLabel, config } = useAuth();
  const toast = useToast();

  const [channelId, setChannelId] = useState("");
  const [ruleId, setRuleId] = useState("");
  const [statusFilter, setStatusFilter] = useState<DeliveryStatus | "">("");
  const [expandedErrors, setExpandedErrors] = useState<Record<string, boolean>>(
    {},
  );
  const [retryingId, setRetryingId] = useState<string | null>(null);

  const channelFilterId = useId();
  const ruleFilterId = useId();
  const statusFilterId = useId();

  const { data: channels } = useChannels();
  const { data: rules } = useRules();
  const {
    data: history,
    error,
    isLoading,
    mutate: mutateHistory,
  } = useDeliveryHistory({
    channel_id: channelId || undefined,
    rule_id: ruleId || undefined,
    status: statusFilter,
    limit: HISTORY_PAGE_SIZE,
    offset,
  });

  const channelNameMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const ch of channels ?? []) {
      map.set(ch.id, ch.name);
    }
    return map;
  }, [channels]);

  const timeZone = config?.ui?.timezone;
  const timeFormat = config?.ui?.time_format;
  const hasFilters = Boolean(statusFilter || channelId || ruleId);

  const handleClearAll = () => {
    setChannelId("");
    setRuleId("");
    setStatusFilter("");
    onOffsetChange(0);
  };

  const toggleError = (id: string) => {
    setExpandedErrors((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  const handleRetry = async (item: DeliveryRecord) => {
    if (retryingId !== null) return;
    setRetryingId(item.id);
    try {
      const result = await retryDelivery(item.id);
      await mutateHistory();
      if (result.success) {
        if (result.status === "queued") {
          toast.info(t("history.retryQueued", { ms: result.duration_ms }));
        } else if (result.http_status !== null) {
          toast.success(
            t("history.retrySuccessHttp", {
              status: result.http_status,
              ms: result.duration_ms,
            }),
          );
        } else {
          toast.success(t("history.retrySuccess", { ms: result.duration_ms }));
        }
      } else {
        toast.error(
          t("history.retryFailed", {
            reason: result.error_message ?? t("history.status.failed"),
          }),
        );
      }
    } catch (err) {
      if (isConflictError(err)) {
        toast.error(
          t("channels.testConflictToast", {
            name:
              item.channel_name ||
              channelNameMap.get(item.channel_id) ||
              item.channel_id,
          }),
        );
      } else {
        toast.error(
          t("history.retryFailed", {
            reason: extractApiErrorMessage(err, t("fv/common:actions.retry")),
          }),
        );
      }
    } finally {
      setRetryingId(null);
    }
  };

  const items = history?.items ?? [];
  const total = history?.total ?? 0;
  const limit = history?.limit ?? HISTORY_PAGE_SIZE;
  const currentOffset = history?.offset ?? offset;
  const from = total === 0 ? 0 : currentOffset + 1;
  const to = Math.min(currentOffset + items.length, total);
  const totalPages = Math.max(1, Math.ceil(total / limit));
  const currentPage = Math.floor(currentOffset / limit) + 1;
  const hasPrev = currentOffset > 0;
  const hasNext = currentOffset + limit < total;

  return (
    <>
      <p className={styles.lead}>{t("lead.history")}</p>

      <div className={styles.filterBar} data-testid="history-filter-bar">
        <div className={styles.filterField}>
          <label htmlFor={channelFilterId} className={styles.filterLabel}>
            {t("history.filterChannel")}
          </label>
          <select
            id={channelFilterId}
            className={`${controls.selectField} ${styles.select}`}
            value={channelId}
            onChange={(event) => {
              setChannelId(event.target.value);
              onOffsetChange(0);
            }}
          >
            <option value="">{t("history.filterAllChannels")}</option>
            {(channels ?? []).map((ch) => (
              <option key={ch.id} value={ch.id}>
                {ch.name}
              </option>
            ))}
          </select>
        </div>

        <div className={styles.filterField}>
          <label htmlFor={ruleFilterId} className={styles.filterLabel}>
            {t("history.filterRule")}
          </label>
          <select
            id={ruleFilterId}
            className={`${controls.selectField} ${styles.select}`}
            value={ruleId}
            onChange={(event) => {
              setRuleId(event.target.value);
              onOffsetChange(0);
            }}
          >
            <option value="">{t("history.filterAllRules")}</option>
            {(rules ?? []).map((rule) => (
              <option key={rule.id} value={rule.id}>
                {rule.name}
              </option>
            ))}
          </select>
        </div>

        <div className={styles.filterField}>
          <label htmlFor={statusFilterId} className={styles.filterLabel}>
            {t("topbar.statusFilterLabel")}
          </label>
          <select
            id={statusFilterId}
            aria-label={t("topbar.statusFilterLabel")}
            className={`${controls.selectField} ${styles.select}`}
            value={statusFilter}
            onChange={(event) => {
              setStatusFilter(event.target.value as DeliveryStatus | "");
              onOffsetChange(0);
            }}
          >
            <option value="">{t("topbar.statusAll")}</option>
            <option value="success">{t("history.status.success")}</option>
            <option value="queued">{t("history.status.queued")}</option>
            <option value="failed">{t("history.status.failed")}</option>
            <option value="skipped">{t("history.status.skipped")}</option>
          </select>
        </div>

        {hasFilters ? (
          <button
            type="button"
            className={`${controls.button} ${styles.compactBtn}`}
            onClick={handleClearAll}
          >
            {t("history.clearFilters")}
          </button>
        ) : null}
      </div>

      {isLoading && !history ? (
        <LoadingState />
      ) : error && !history ? (
        <section className={styles.emptyCard} role="alert">
          <span className={styles.emptyIcon} aria-hidden>
            <CircleAlert size={22} strokeWidth={1.75} />
          </span>
          <h2>{t("history.loadError")}</h2>
          {httpStatus(error) === 404 ? (
            <p className={styles.emptyBody}>
              {t("common.serviceUnavailableBody")}
            </p>
          ) : null}
          <button
            type="button"
            className={controls.button}
            onClick={() => void mutateHistory()}
          >
            {t("fv/common:actions.retry")}
          </button>
        </section>
      ) : items.length === 0 ? (
        <section className={styles.emptyCard} data-testid="history-empty">
          <span className={styles.emptyIcon} aria-hidden>
            <Clock size={22} strokeWidth={1.75} />
          </span>
          <h2>{t("history.emptyTitle")}</h2>
          <p className={styles.emptyBody}>
            {hasFilters
              ? t("history.emptyFilteredBody")
              : t("history.emptyBody")}
          </p>
          {hasFilters ? (
            <button
              type="button"
              className={controls.button}
              onClick={handleClearAll}
            >
              {t("history.clearFilters")}
            </button>
          ) : null}
        </section>
      ) : (
        <div className={styles.historyCard} data-testid="history-list">
          <div className={styles.historyList}>
            {items.map((item) => {
              const expanded = Boolean(expandedErrors[item.id]);
              const errorPanelId = `fv-err-${item.id}`;
              const channelLabel =
                item.channel_name || channelNameMap.get(item.channel_id) || "";
              const retrying = retryingId === item.id;

              return (
                <article
                  key={item.id}
                  className={styles.historyRow}
                  data-delivery-id={item.id}
                >
                  <div className={styles.historyTop}>
                    <span
                      className={styles.pill}
                      data-tone={statusTone(item.status)}
                    >
                      {item.status === "success" ? (
                        <CircleCheck size={12} strokeWidth={1.75} aria-hidden />
                      ) : item.status === "queued" ? (
                        <Clock size={12} strokeWidth={1.75} aria-hidden />
                      ) : item.status === "failed" ? (
                        <CircleAlert size={12} strokeWidth={1.75} aria-hidden />
                      ) : (
                        <MinusCircle size={12} strokeWidth={1.75} aria-hidden />
                      )}
                      <span>{t(`history.status.${item.status}`)}</span>
                    </span>

                    <span className={styles.historySummary}>
                      {item.summary}
                    </span>

                    <span className={`mono ${styles.monoNum}`}>
                      {formatDeliveryTimestamp(item.created_at, {
                        timeZone,
                        timeFormat,
                      })}
                    </span>
                  </div>

                  <div className={styles.historyMeta}>
                    {channelLabel ? (
                      <span className={styles.pill}>{channelLabel}</span>
                    ) : null}

                    {item.is_test ? (
                      <span className={styles.pill} data-tone="info">
                        {t("history.testBadge")}
                      </span>
                    ) : item.rule_name ? (
                      <span className={styles.pill}>{item.rule_name}</span>
                    ) : (
                      <span className={styles.pill}>
                        {t("history.ruleFallback")}
                      </span>
                    )}

                    {item.camera ? (
                      <span>{cameraLabel(item.camera)}</span>
                    ) : null}

                    {item.http_status !== null ? (
                      <span className={`mono ${styles.monoNum}`}>
                        {t("history.httpCode", { code: item.http_status })}
                      </span>
                    ) : null}

                    <span className={`mono ${styles.monoNum}`}>
                      {t("history.durationMs", { ms: item.duration_ms })}
                    </span>

                    <div className={styles.historyActions}>
                      {item.event_id ? (
                        <Link
                          to={`/review?id=${encodeURIComponent(item.event_id)}`}
                          className={`${controls.button} ${styles.compactBtn} ${styles.ghostBtn}`}
                        >
                          <ExternalLink
                            size={14}
                            strokeWidth={1.75}
                            aria-hidden
                          />
                          <span>{t("history.viewEvent")}</span>
                        </Link>
                      ) : null}

                      {item.error_message ? (
                        <button
                          type="button"
                          className={`${controls.button} ${styles.compactBtn} ${styles.ghostBtn}`}
                          aria-expanded={expanded}
                          aria-controls={errorPanelId}
                          onClick={() => toggleError(item.id)}
                        >
                          {expanded ? (
                            <ChevronUp
                              size={14}
                              strokeWidth={1.75}
                              aria-hidden
                            />
                          ) : (
                            <ChevronDown
                              size={14}
                              strokeWidth={1.75}
                              aria-hidden
                            />
                          )}
                          <span>
                            {expanded
                              ? t("history.hideError")
                              : t("history.showError")}
                          </span>
                        </button>
                      ) : null}

                      {item.status === "failed" ? (
                        <button
                          type="button"
                          className={`${controls.button} ${styles.compactBtn}`}
                          disabled={retryingId !== null}
                          aria-busy={retrying || undefined}
                          onClick={() => void handleRetry(item)}
                        >
                          <RotateCw size={14} strokeWidth={1.75} aria-hidden />
                          <span>
                            {retrying
                              ? t("history.retrying")
                              : t("history.retry")}
                          </span>
                        </button>
                      ) : null}
                    </div>
                  </div>

                  {item.error_message && expanded ? (
                    <pre id={errorPanelId} className={styles.historyErrorBox}>
                      {item.error_message}
                    </pre>
                  ) : null}
                </article>
              );
            })}
          </div>

          <div className={styles.paginationBar}>
            <span className={`mono ${styles.monoNum}`}>
              {t("history.showingRange", { from, to, total })}
            </span>

            <div className={styles.paginationControls}>
              <button
                type="button"
                className={`${controls.button} ${styles.compactBtn}`}
                disabled={!hasPrev}
                onClick={() =>
                  onOffsetChange(Math.max(0, currentOffset - limit))
                }
              >
                <ChevronLeft size={14} strokeWidth={1.75} aria-hidden />
                <span>{t("history.prevPage")}</span>
              </button>
              <span className={`mono ${styles.monoNum}`}>
                {t("history.pageIndicator", {
                  page: currentPage,
                  totalPages,
                })}
              </span>
              <button
                type="button"
                className={`${controls.button} ${styles.compactBtn}`}
                disabled={!hasNext}
                onClick={() => onOffsetChange(currentOffset + limit)}
              >
                <span>{t("history.nextPage")}</span>
                <ChevronRight size={14} strokeWidth={1.75} aria-hidden />
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
