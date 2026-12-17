/**
 * Search Home: recent searches, suggested queries when empty, and grouped rows
 * by object label (up to 12 recent per label + "View all").
 */
import { ImageOff, RotateCw, ScanSearch } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { LoadingState } from "@/components/LoadingState";
import { eventThumbnailUrl } from "@/features/review/api";
import { formatTimestamp, isSameDayInTimeZone } from "@/features/review/time";
import type { ExtendedShellConfig } from "@/features/review/types";
import { useObjectLabel } from "@/i18n/objectLabel";
import { fetchEventsExplore } from "./api";
import type { BackendEventRecord } from "./types";
import styles from "./Search.module.css";

type SearchHomeProps = {
  recentSearches: readonly string[];
  onRunQuery: (query: string) => void;
  onClearRecent: () => void;
  onSelectLabel: (label: string) => void;
  onPickEvent: (event: BackendEventRecord) => void;
  cameraFilter: string;
};

export function SearchHome({
  recentSearches,
  onRunQuery,
  onClearRecent,
  onSelectLabel,
  onPickEvent,
  cameraFilter,
}: SearchHomeProps) {
  const { t, i18n } = useTranslation(["fv/events", "fv/common"]);
  const { cameraLabel, canAccessCamera, config } = useAuth();
  const objectLabel = useObjectLabel();
  const numberFmt = useMemo(
    () => new Intl.NumberFormat(i18n.language),
    [i18n.language],
  );
  const extConfig = config as ExtendedShellConfig | undefined;
  const timeZone = extConfig?.ui?.timezone;
  const timeFormat = extConfig?.ui?.time_format;

  const [events, setEvents] = useState<BackendEventRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [reloadTick, setReloadTick] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(false);

    fetchEventsExplore(12)
      .then((list) => {
        if (!cancelled) {
          setEvents(list);
          setLoading(false);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setError(true);
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [reloadTick]);

  const groupedByLabel = useMemo(() => {
    const groups = new Map<
      string,
      { label: string; totalCount: number; items: BackendEventRecord[] }
    >();

    for (const ev of events) {
      if (!canAccessCamera(ev.camera)) continue;
      if (cameraFilter && ev.camera !== cameraFilter) continue;
      const existing = groups.get(ev.label);
      if (existing) {
        if (existing.items.length < 12) {
          existing.items.push(ev);
        }
        if (typeof ev.event_count === "number") {
          existing.totalCount = Math.max(existing.totalCount, ev.event_count);
        } else {
          existing.totalCount += 1;
        }
      } else {
        groups.set(ev.label, {
          label: ev.label,
          totalCount: typeof ev.event_count === "number" ? ev.event_count : 1,
          items: [ev],
        });
      }
    }

    return [...groups.values()].sort(
      (a, b) => b.totalCount - a.totalCount || b.items.length - a.items.length,
    );
  }, [events, canAccessCamera, cameraFilter]);

  const suggestions = t("fv/events:search.suggestions", {
    returnObjects: true,
  }) as string[];
  const nowSec = Date.now() / 1000;

  return (
    <div className={styles.homePage} data-testid="search-home">
      <div className={styles.askSection}>
        <span className={styles.askLabel}>
          {recentSearches.length > 0
            ? t("fv/events:search.recentSearches")
            : t("fv/events:search.suggestedTitle")}
        </span>
        <div className={styles.chips}>
          {(recentSearches.length > 0 ? recentSearches : suggestions).map(
            (text) => (
              <button
                key={text}
                type="button"
                className={styles.chip}
                onClick={() => onRunQuery(text)}
              >
                {text}
              </button>
            ),
          )}
          {recentSearches.length > 0 ? (
            <button
              type="button"
              className={styles.viewAllBtn}
              onClick={onClearRecent}
            >
              {t("fv/events:search.clearRecent")}
            </button>
          ) : null}
        </div>
      </div>

      {error ? (
        <div className={styles.emptyCard} role="alert">
          <p>{t("fv/events:common.loadError")}</p>
          <button
            type="button"
            className={controls.button}
            onClick={() => setReloadTick((n) => n + 1)}
          >
            <RotateCw size={14} strokeWidth={1.75} aria-hidden />
            <span>{t("fv/common:actions.retry")}</span>
          </button>
        </div>
      ) : loading ? (
        <LoadingState label={t("fv/common:loading")} />
      ) : groupedByLabel.length === 0 ? (
        <div className={styles.emptyCard}>
          <ScanSearch size={28} strokeWidth={1.75} aria-hidden />
          <h2>{t("fv/events:search.homeEmptyTitle")}</h2>
          <p>{t("fv/events:search.homeEmptyBody")}</p>
        </div>
      ) : (
        groupedByLabel.map((group) => (
          <section
            key={group.label}
            className={styles.labelGroup}
            data-label-group={group.label}
          >
            <div className={styles.labelGroupHead}>
              <h2>{objectLabel(group.label)}</h2>
              <span className={styles.labelGroupCount}>
                {numberFmt.format(group.totalCount)}
              </span>
              <button
                type="button"
                className={styles.viewAllBtn}
                aria-label={t("fv/events:search.viewAllLabel", {
                  label: objectLabel(group.label),
                })}
                onClick={() => onSelectLabel(group.label)}
              >
                {t("fv/events:common.showAll")}
              </button>
            </div>

            <div className={styles.cardRow}>
              {group.items.map((ev) => (
                <HomeObjectCard
                  key={ev.id}
                  event={ev}
                  cameraName={cameraLabel(ev.camera)}
                  timeText={formatTimestamp(ev.start_time, {
                    timeZone,
                    timeFormat,
                    locale: i18n.language,
                    includeDate: !isSameDayInTimeZone(
                      ev.start_time,
                      nowSec,
                      timeZone,
                    ),
                  })}
                  onClick={() => onPickEvent(ev)}
                />
              ))}
            </div>
          </section>
        ))
      )}
    </div>
  );
}

function HomeObjectCard({
  event,
  cameraName,
  timeText,
  onClick,
}: {
  event: BackendEventRecord;
  cameraName: string;
  timeText: string;
  onClick: () => void;
}) {
  const [imgError, setImgError] = useState(false);
  const score = event.top_score ?? event.data?.top_score ?? event.data?.score;
  const title =
    event.sub_label || event.data?.recognized_license_plate || cameraName;

  return (
    <button type="button" className={styles.objCard} onClick={onClick}>
      <span className={styles.objThumb}>
        {!imgError ? (
          <img
            src={eventThumbnailUrl(event.id)}
            alt=""
            className={styles.objThumbImg}
            loading="lazy"
            onError={() => setImgError(true)}
          />
        ) : (
          <span className={styles.objThumbImg} aria-hidden>
            <ImageOff size={18} strokeWidth={1.75} />
          </span>
        )}
        {typeof score === "number" && Math.round(score * 100) > 0 ? (
          <span className={styles.objScore}>{Math.round(score * 100)}%</span>
        ) : null}
      </span>
      <span className={styles.objTitle}>{title}</span>
      <span className={styles.objSub}>
        {event.sub_label || event.data?.recognized_license_plate
          ? `${cameraName} · `
          : ""}
        <span className={styles.mono}>{timeText}</span>
      </span>
    </button>
  );
}
