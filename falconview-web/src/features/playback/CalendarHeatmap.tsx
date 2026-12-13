/**
 * Calendar recording heatmap dialog:
 * - Multi-camera mode calls GET /api/recordings/summary (dot per recorded day).
 * - Single-camera / anchored mode calls GET /api/{cam}/recordings/summary with
 *   monthly quartiles, default "events" metric, and instant switch to "duration"
 *   without refetching.
 */
import { Check, ChevronLeft, ChevronRight, AlertCircle } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import controls from "@/components/controls.module.css";
import { Dialog } from "@/components/Dialog";
import { LoadingState } from "@/components/LoadingState";
import { Segmented } from "@/components/Segmented";
import {
  fetchCameraRecordingsSummary,
  fetchRecordingsSummary,
} from "./playbackApi";
import type {
  CalendarMetric,
  CameraRecordingsSummaryDay,
  RecordingsSummaryMap,
} from "./types";
import styles from "./Playback.module.css";

type CalendarHeatmapProps = {
  open: boolean;
  onClose: () => void;
  selectedTimestamp: number;
  cameras: readonly string[];
  anchorCamera: string | null;
  timezone?: string;
  onSelectDay: (dayStartEpochSeconds: number) => void;
};

type DayCell = {
  dateStr: string;
  dayNumber: number;
  dayStartEpoch: number;
  inMonth: boolean;
  isFuture: boolean;
  isToday: boolean;
};

function formatYmd(date: Date): string {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, "0");
  const d = String(date.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function buildMonthGrid(year: number, monthIndex: number): DayCell[] {
  const now = new Date();
  const todayStart = new Date(
    now.getFullYear(),
    now.getMonth(),
    now.getDate(),
  ).getTime();

  const firstOfMonth = new Date(year, monthIndex, 1);
  // Monday = 0 .. Sunday = 6
  const startOffset = (firstOfMonth.getDay() + 6) % 7;
  const gridStart = new Date(year, monthIndex, 1 - startOffset);

  const cells: DayCell[] = [];
  for (let i = 0; i < 42; i++) {
    const d = new Date(
      gridStart.getFullYear(),
      gridStart.getMonth(),
      gridStart.getDate() + i,
    );
    const ms = d.getTime();
    cells.push({
      dateStr: formatYmd(d),
      dayNumber: d.getDate(),
      dayStartEpoch: ms / 1000,
      inMonth: d.getMonth() === monthIndex,
      isFuture: ms > todayStart,
      isToday: ms === todayStart,
    });
  }
  return cells;
}

function quartileColor(
  value: number,
  q1: number,
  q2: number,
  q3: number,
): string {
  if (value <= 0) return "var(--surface-2)";
  if (value <= q1) return "var(--heat-1)";
  if (value <= q2) return "var(--heat-2)";
  if (value <= q3) return "var(--heat-3)";
  return "var(--heat-4)";
}

export function CalendarHeatmap({
  open,
  onClose,
  selectedTimestamp,
  cameras,
  anchorCamera,
  timezone,
  onSelectDay,
}: CalendarHeatmapProps) {
  const { t, i18n } = useTranslation(["fv/live", "fv/common"]);
  const resolvedTimezone = useMemo(
    () => timezone || Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
    [timezone],
  );

  const selectedDateStr = useMemo(
    () => formatYmd(new Date(selectedTimestamp * 1000)),
    [selectedTimestamp],
  );

  const [viewMonth, setViewMonth] = useState<{ year: number; month: number }>(
    () => {
      const d = new Date(selectedTimestamp * 1000);
      return { year: d.getFullYear(), month: d.getMonth() };
    },
  );

  useEffect(() => {
    if (!open) return;
    const d = new Date(selectedTimestamp * 1000);
    setViewMonth({ year: d.getFullYear(), month: d.getMonth() });
  }, [open, selectedTimestamp]);

  const [metric, setMetric] = useState<CalendarMetric>("events");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  const [multiSummary, setMultiSummary] = useState<RecordingsSummaryMap>({});
  const [cameraSummary, setCameraSummary] = useState<
    CameraRecordingsSummaryDay[]
  >([]);

  const cameraParam = cameras.join(",");

  const loadSummary = useCallback(async () => {
    if (!open) return;
    setLoading(true);
    setError(false);
    try {
      if (anchorCamera) {
        const data = await fetchCameraRecordingsSummary(
          anchorCamera,
          resolvedTimezone,
        );
        setCameraSummary(data);
      } else {
        const map = await fetchRecordingsSummary(cameraParam, resolvedTimezone);
        setMultiSummary(map);
      }
    } catch {
      setError(true);
    } finally {
      setLoading(false);
    }
  }, [anchorCamera, cameraParam, open, resolvedTimezone]);

  useEffect(() => {
    void loadSummary();
  }, [loadSummary]);

  const cameraDayMap = useMemo(() => {
    const map = new Map<string, { events: number; durationHours: number }>();
    for (const item of cameraSummary) {
      const hourEvents = (item.hours ?? []).reduce(
        (acc, h) => acc + (h.events ?? 0),
        0,
      );
      const events = item.events > 0 ? item.events : hourEvents;
      const durationSeconds = (item.hours ?? []).reduce(
        (acc, h) => acc + (h.duration ?? 0),
        0,
      );
      map.set(item.day, {
        events,
        durationHours: durationSeconds / 3600,
      });
    }
    return map;
  }, [cameraSummary]);

  const cells = useMemo(
    () => buildMonthGrid(viewMonth.year, viewMonth.month),
    [viewMonth.month, viewMonth.year],
  );

  const quartiles = useMemo(() => {
    if (!anchorCamera) return { q1: 0, q2: 0, q3: 0 };
    const values: number[] = [];
    for (const cell of cells) {
      if (!cell.inMonth) continue;
      const entry = cameraDayMap.get(cell.dateStr);
      if (!entry) continue;
      const val = metric === "events" ? entry.events : entry.durationHours;
      if (val > 0) values.push(val);
    }
    values.sort((a, b) => a - b);
    if (values.length === 0) return { q1: 0, q2: 0, q3: 0 };
    const at = (p: number) =>
      values[Math.min(values.length - 1, Math.floor(p * (values.length - 1)))];
    return {
      q1: at(0.25),
      q2: at(0.5),
      q3: at(0.75),
    };
  }, [anchorCamera, cameraDayMap, cells, metric]);

  const monthTitle = useMemo(() => {
    const d = new Date(viewMonth.year, viewMonth.month, 1);
    try {
      return new Intl.DateTimeFormat(i18n.language || "en", {
        year: "numeric",
        month: "long",
      }).format(d);
    } catch {
      return `${viewMonth.year}-${String(viewMonth.month + 1).padStart(2, "0")}`;
    }
  }, [i18n.language, viewMonth.month, viewMonth.year]);

  const weekdays = t("calendar.weekdays", {
    returnObjects: true,
  }) as string[];

  const shiftMonth = (delta: number) => {
    setViewMonth((prev) => {
      const next = new Date(prev.year, prev.month + delta, 1);
      return { year: next.getFullYear(), month: next.getMonth() };
    });
  };

  const now = new Date();
  const isAtCurrentMonth =
    viewMonth.year > now.getFullYear() ||
    (viewMonth.year === now.getFullYear() && viewMonth.month >= now.getMonth());

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={t("calendar.title")}
      size="form"
    >
      <div className={styles.calendar}>
        <div className={styles.calHeader}>
          <button
            type="button"
            className={styles.ghostBtn}
            aria-label={t("calendar.prevMonth")}
            onClick={() => shiftMonth(-1)}
          >
            <ChevronLeft size={18} aria-hidden="true" />
          </button>
          <span className={styles.calTitle}>{monthTitle}</span>
          <button
            type="button"
            className={styles.ghostBtn}
            aria-label={t("calendar.nextMonth")}
            disabled={isAtCurrentMonth}
            onClick={() => shiftMonth(1)}
          >
            <ChevronRight size={18} aria-hidden="true" />
          </button>
        </div>

        <div className={styles.calMeta}>
          {anchorCamera ? (
            <Segmented<CalendarMetric>
              legend={t("calendar.metricLegend")}
              hideLegend
              value={metric}
              onChange={setMetric}
              options={[
                { value: "events", label: t("calendar.metricEvents") },
                { value: "duration", label: t("calendar.metricDuration") },
              ]}
            />
          ) : (
            <p className={styles.calNote}>{t("calendar.multiNote")}</p>
          )}
        </div>

        {error ? (
          <div className={styles.calError} role="alert">
            <AlertCircle size={16} aria-hidden="true" />
            <span>{t("calendar.loadError")}</span>
            <button
              type="button"
              className={controls.button}
              onClick={() => void loadSummary()}
            >
              {t("fv/common:actions.retry")}
            </button>
          </div>
        ) : loading ? (
          <LoadingState label={t("fv/common:loading")} />
        ) : (
          <>
            <div className={styles.calGrid} role="grid">
              {Array.isArray(weekdays) &&
                weekdays.map((dayName) => (
                  <div key={dayName} className={styles.calWeekday}>
                    {dayName}
                  </div>
                ))}

              {cells.map((cell) => {
                const isSelected = cell.dateStr === selectedDateStr;
                const singleEntry = anchorCamera
                  ? cameraDayMap.get(cell.dateStr)
                  : undefined;
                const hasRecording = anchorCamera
                  ? Boolean(singleEntry)
                  : Boolean(multiSummary[cell.dateStr]);
                const disabled =
                  !cell.inMonth || cell.isFuture || !hasRecording;

                let bgStyle: string | undefined;
                if (
                  anchorCamera &&
                  cell.inMonth &&
                  !cell.isFuture &&
                  singleEntry
                ) {
                  const val =
                    metric === "events"
                      ? singleEntry.events
                      : singleEntry.durationHours;
                  bgStyle = quartileColor(
                    val,
                    quartiles.q1,
                    quartiles.q2,
                    quartiles.q3,
                  );
                }

                let ariaLabel: string;
                if (cell.isFuture) {
                  ariaLabel = t("calendar.dayFuture", { date: cell.dateStr });
                } else if (!hasRecording) {
                  ariaLabel = t("calendar.dayNoRec", { date: cell.dateStr });
                } else if (anchorCamera && singleEntry) {
                  ariaLabel =
                    metric === "events"
                      ? t("calendar.dayEvents", {
                          date: cell.dateStr,
                          count: singleEntry.events,
                        })
                      : t("calendar.dayDuration", {
                          date: cell.dateStr,
                          hours: singleEntry.durationHours.toFixed(1),
                        });
                } else {
                  ariaLabel = t("calendar.dayHasRec", { date: cell.dateStr });
                }

                if (isSelected) {
                  ariaLabel += t("calendar.selectedSuffix");
                }

                const dayClasses = [
                  styles.calDay,
                  !anchorCamera &&
                    hasRecording &&
                    cell.inMonth &&
                    styles.calDayHasDot,
                  cell.isToday && styles.calDayToday,
                  isSelected && styles.calDaySelected,
                ]
                  .filter(Boolean)
                  .join(" ");

                return (
                  <button
                    key={cell.dateStr}
                    type="button"
                    className={dayClasses}
                    style={{
                      backgroundColor: bgStyle,
                      opacity: cell.inMonth ? 1 : 0.35,
                    }}
                    disabled={disabled}
                    aria-disabled={disabled ? "true" : undefined}
                    aria-label={ariaLabel}
                    data-day={cell.dateStr}
                    data-metric={anchorCamera ? metric : "summary"}
                    onClick={() => {
                      if (disabled) return;
                      onSelectDay(cell.dayStartEpoch);
                      onClose();
                    }}
                  >
                    {cell.dayNumber}
                    {isSelected && (
                      <Check
                        size={11}
                        className={styles.calCheck}
                        aria-hidden="true"
                      />
                    )}
                  </button>
                );
              })}
            </div>

            <div className={styles.calLegend}>
              {anchorCamera ? (
                <>
                  <span>
                    {metric === "events"
                      ? t("calendar.eventsLegendTitle")
                      : t("calendar.durationLegendTitle")}
                  </span>
                  <span className={styles.calLegendItem}>
                    <span
                      className={styles.calSwatch}
                      style={{ backgroundColor: "var(--surface-2)" }}
                    />
                    {t("calendar.zeroRecorded")}
                  </span>
                  <span className={styles.calLegendItem}>
                    <span
                      className={styles.calSwatch}
                      style={{ backgroundColor: "var(--heat-1)" }}
                    />
                    1
                  </span>
                  <span className={styles.calLegendItem}>
                    <span
                      className={styles.calSwatch}
                      style={{ backgroundColor: "var(--heat-2)" }}
                    />
                    2
                  </span>
                  <span className={styles.calLegendItem}>
                    <span
                      className={styles.calSwatch}
                      style={{ backgroundColor: "var(--heat-3)" }}
                    />
                    3
                  </span>
                  <span className={styles.calLegendItem}>
                    <span
                      className={styles.calSwatch}
                      style={{ backgroundColor: "var(--heat-4)" }}
                    />
                    4
                  </span>
                </>
              ) : (
                <span className={styles.calLegendItem}>
                  <span className={styles.calDotSwatch} />
                  {t("calendar.hasRecordingLegend")}
                </span>
              )}
            </div>
          </>
        )}
      </div>
    </Dialog>
  );
}
