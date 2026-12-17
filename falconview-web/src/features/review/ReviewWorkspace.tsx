/**
 * Review feed workspace (`/review`):
 * - 3-column desktop EventDesk (filters rail/toolbar, feed, player & details)
 * - Alerts vs Detections toggle, unread/reviewed/all filter, camera/zone/label/date filters
 * - Snapshot list stability (background updates or marking reviewed do not jump order)
 * - Continuous 2-second playback auto-read via EventDesk -> POST /reviews/viewed
 * - Local pin persistence in localStorage, batch select/mark viewed/export/delete (admin)
 * - Deep-link support for /review?id=<reviewId>
 */
import {
  Check,
  CheckCheck,
  Download,
  Filter,
  Pin,
  RotateCw,
  SquareCheckBig,
  Trash2,
} from "lucide-react";
import {
  Fragment,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { useSearchParams } from "react-router-dom";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { Dialog } from "@/components/Dialog";
import { LoadingState } from "@/components/LoadingState";
import { Segmented } from "@/components/Segmented";
import { useToast } from "@/components/toastContext";
import { useLiveReviewsTopic } from "@/features/live/wsHooks";
import { useObjectLabel } from "@/i18n/objectLabel";
import { useTopbarSlot } from "@/shell/topbarSlot";
import {
  createClipExport,
  deleteReviewItems,
  extractApiError,
  fetchAvailableLabels,
  fetchReviewById,
  fetchReviewFeed,
  fetchReviewSummary,
  getApiErrorStatus,
  markReviewsViewed,
  reviewToDeskItem,
} from "./api";
import { DeskThumbnail, EventDesk } from "./EventDesk";
import {
  readPinnedReviewIds,
  safeStorage,
  togglePinnedId,
  writePinnedReviewIds,
} from "./pins";
import {
  dayStartInTimeZone,
  formatDayHeading,
  formatTimestamp,
  isSameDayInTimeZone,
  resolveUiTimeZone,
} from "./time";
import type {
  EventDeskItem,
  ExtendedShellConfig,
  ReviewFilterState,
  ReviewSegmentRecord,
  ReviewSeenFilter,
  ReviewSummaryResponse,
  ReviewTimeRangeKey,
} from "./types";
import styles from "./EventDesk.module.css";

const TIME_RANGE_SECONDS: Record<ReviewTimeRangeKey, number> = {
  "24h": 24 * 3600,
  "3d": 3 * 24 * 3600,
  "7d": 7 * 24 * 3600,
  "30d": 30 * 24 * 3600,
};

export function ReviewWorkspace() {
  const { t, i18n } = useTranslation(["fv/events", "fv/common"]);
  const toast = useToast();
  const topbarSlot = useTopbarSlot();
  const [searchParams, setSearchParams] = useSearchParams();
  const { allowedCameras, canAccessCamera, cameraLabel, isAdmin, config } =
    useAuth();
  const objectLabel = useObjectLabel();
  const numberFormat = useMemo(
    () => new Intl.NumberFormat(i18n.language),
    [i18n.language],
  );
  const extConfig = config as ExtendedShellConfig | undefined;
  const timeZone = extConfig?.ui?.timezone;
  const timeFormat = extConfig?.ui?.time_format;
  const storage = useMemo(() => safeStorage(), []);

  const [filters, setFilters] = useState<ReviewFilterState>({
    severity: "alert",
    seen: "unread",
    timeRange: "24h",
    camera: "",
    zone: "",
    label: "",
  });

  const [pinnedIds, setPinnedIds] = useState<string[]>(() =>
    readPinnedReviewIds(storage),
  );
  const pinnedIdsRef = useRef(pinnedIds);
  useEffect(() => {
    pinnedIdsRef.current = pinnedIds;
  }, [pinnedIds]);

  const [pinnedRecords, setPinnedRecords] = useState<ReviewSegmentRecord[]>([]);
  const [feedRecords, setFeedRecords] = useState<ReviewSegmentRecord[]>([]);
  const [summary, setSummary] = useState<ReviewSummaryResponse | null>(null);
  const [labels, setLabels] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [refreshTick, setRefreshTick] = useState(0);
  const [hasNewUpdates, setHasNewUpdates] = useState(false);

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [autoplayToken, setAutoplayToken] = useState(0);
  const [keptUnreadIds, setKeptUnreadIds] = useState<Set<string>>(
    () => new Set(),
  );

  // Batch selection & dialogs
  const [selectionMode, setSelectionMode] = useState(false);
  const [selectedBatchIds, setSelectedBatchIds] = useState<Set<string>>(
    () => new Set(),
  );
  const lastClickedBatchIdRef = useRef<string | null>(null);
  const [filterDialogOpen, setFilterDialogOpen] = useState(false);
  const [deleteConfirmIds, setDeleteConfirmIds] = useState<string[] | null>(
    null,
  );
  const [deleting, setDeleting] = useState(false);
  const cancelDeleteBtnRef = useRef<HTMLButtonElement | null>(null);

  const deepLinkId = searchParams.get("id");
  const handledDeepLinkRef = useRef<string | null>(null);
  const allRecordsRef = useRef<ReviewSegmentRecord[]>([]);
  useEffect(() => {
    allRecordsRef.current = [...pinnedRecords, ...feedRecords];
  }, [pinnedRecords, feedRecords]);
  const toastRef = useRef(toast);
  useEffect(() => {
    toastRef.current = toast;
  }, [toast]);

  // Available zones from config cameras filtered to allowedCameras
  const availableZones = useMemo(() => {
    const scope = filters.camera ? [filters.camera] : allowedCameras;
    const set = new Set<string>();
    for (const cam of scope) {
      const zones = extConfig?.cameras?.[cam]?.zones;
      if (!zones) continue;
      for (const zoneName of Object.keys(zones)) {
        set.add(zoneName);
      }
    }
    return [...set].sort();
  }, [allowedCameras, extConfig?.cameras, filters.camera]);

  // Available labels from /labels API
  useEffect(() => {
    let cancelled = false;
    fetchAvailableLabels(filters.camera)
      .then((res) => {
        if (!cancelled) setLabels(res);
      })
      .catch(() => {
        if (!cancelled) setLabels([]);
      });
    return () => {
      cancelled = true;
    };
  }, [filters.camera]);

  // Listen to live WS review updates without mutating snapshot list
  const liveReview = useLiveReviewsTopic();
  const seenWsMountRef = useRef(false);
  useEffect(() => {
    if (!liveReview) return;
    if (!seenWsMountRef.current) {
      seenWsMountRef.current = true;
      return;
    }
    if (canAccessCamera(liveReview.after?.camera)) {
      setHasNewUpdates(true);
    }
  }, [liveReview, canAccessCamera]);

  // Load snapshot feed, summary, and pinned items
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setLoadError(false);
    setHasNewUpdates(false);

    const nowSec = Math.floor(Date.now() / 1000);
    const afterSec = nowSec - TIME_RANGE_SECONDS[filters.timeRange];
    const camerasParam = filters.camera || "all";
    const labelsParam = filters.label || "all";
    const zonesParam = filters.zone || "all";
    const reviewedParam =
      filters.seen === "unread"
        ? 0
        : filters.seen === "reviewed"
          ? 1
          : undefined;

    const loadSnapshot = async () => {
      try {
        const [items, summaryData] = await Promise.all([
          fetchReviewFeed({
            cameras: camerasParam,
            labels: labelsParam,
            zones: zonesParam,
            severity: filters.severity,
            reviewed: reviewedParam,
            after: afterSec,
            before: nowSec + 60,
            limit: 200,
          }),
          fetchReviewSummary({
            cameras: camerasParam,
            labels: labelsParam,
            zones: zonesParam,
            timezone: resolveUiTimeZone(timeZone),
          }).catch(() => null),
        ]);

        if (cancelled) return;

        // Resolve any pinned items not already in the fetched list individually
        // so one expired pin returning 404 never fails the batch.
        const currentPins = pinnedIdsRef.current;
        const itemMap = new Map(items.map((item) => [item.id, item]));
        const missingPinIds = currentPins.filter((id) => !itemMap.has(id));
        const resolvedPins: ReviewSegmentRecord[] = [];
        const expiredPinIds = new Set<string>();

        if (missingPinIds.length > 0) {
          const settled = await Promise.allSettled(
            missingPinIds.map((id) => fetchReviewById(id)),
          );
          if (cancelled) return;
          settled.forEach((result, index) => {
            const pinId = missingPinIds[index];
            if (result.status === "fulfilled") {
              if (canAccessCamera(result.value.camera)) {
                resolvedPins.push(result.value);
              }
            } else if (getApiErrorStatus(result.reason) === 404) {
              expiredPinIds.add(pinId);
            }
          });
        }

        if (expiredPinIds.size > 0) {
          const pruned = currentPins.filter((id) => !expiredPinIds.has(id));
          writePinnedReviewIds(storage, pruned);
          setPinnedIds(pruned);
        }

        const resolvedPinMap = new Map(resolvedPins.map((p) => [p.id, p]));
        const orderedPins: ReviewSegmentRecord[] = [];
        for (const pinId of currentPins) {
          if (expiredPinIds.has(pinId)) continue;
          const rec = itemMap.get(pinId) ?? resolvedPinMap.get(pinId);
          if (rec && canAccessCamera(rec.camera)) {
            orderedPins.push(rec);
          }
        }

        const pinIdSet = new Set(orderedPins.map((p) => p.id));
        const rest = items.filter((item) => !pinIdSet.has(item.id));

        setPinnedRecords(orderedPins);
        setFeedRecords(rest);
        setSummary(summaryData);
        setLoading(false);

        const combined = [...orderedPins, ...rest];
        setSelectedId((prev) => {
          if (prev && combined.some((item) => item.id === prev)) return prev;
          return combined[0]?.id ?? null;
        });
      } catch {
        if (!cancelled) {
          setLoadError(true);
          setLoading(false);
        }
      }
    };

    void loadSnapshot();
    return () => {
      cancelled = true;
    };
  }, [
    filters.camera,
    filters.label,
    filters.seen,
    filters.severity,
    filters.timeRange,
    filters.zone,
    refreshTick,
    timeZone,
    canAccessCamera,
    storage,
  ]);

  // Handle deep-link /review?id=<reviewId> without stripping the query param
  useEffect(() => {
    if (!deepLinkId) {
      handledDeepLinkRef.current = null;
      return;
    }
    if (loading) return;
    if (handledDeepLinkRef.current === deepLinkId) return;

    const existing = allRecordsRef.current.find((r) => r.id === deepLinkId);
    if (existing) {
      handledDeepLinkRef.current = deepLinkId;
      setSelectedId(existing.id);
      setAutoplayToken((n) => n + 1);
      return;
    }

    let cancelled = false;
    fetchReviewById(deepLinkId)
      .then((rec) => {
        if (cancelled) return;
        handledDeepLinkRef.current = deepLinkId;
        if (!canAccessCamera(rec.camera)) {
          toastRef.current.error(t("fv/events:review.toasts.deepLinkDenied"));
          return;
        }
        // Prepend into snapshot so list remains visible and item is selected
        setFeedRecords((prev) =>
          prev.some((item) => item.id === rec.id) ? prev : [rec, ...prev],
        );
        setSelectedId(rec.id);
        setAutoplayToken((n) => n + 1);
      })
      .catch((err) => {
        if (cancelled) return;
        handledDeepLinkRef.current = deepLinkId;
        const status = getApiErrorStatus(err);
        if (status === 403) {
          toastRef.current.error(t("fv/events:review.toasts.deepLinkDenied"));
        } else {
          toastRef.current.info(t("fv/events:review.toasts.deepLinkMissing"));
        }
      });

    return () => {
      cancelled = true;
    };
  }, [deepLinkId, loading, canAccessCamera, t]);

  const allOrderedRecords = useMemo(
    () => [...pinnedRecords, ...feedRecords],
    [pinnedRecords, feedRecords],
  );

  const deskItems = useMemo<EventDeskItem[]>(
    () => allOrderedRecords.map(reviewToDeskItem),
    [allOrderedRecords],
  );

  const pinnedItems = useMemo(
    () => pinnedRecords.map(reviewToDeskItem),
    [pinnedRecords],
  );

  const feedItems = useMemo(
    () => feedRecords.map(reviewToDeskItem),
    [feedRecords],
  );

  // Update has_been_reviewed in place without moving/removing rows (snapshot stability)
  const updateReviewedInPlace = useCallback(
    (ids: readonly string[], reviewed: boolean) => {
      const idSet = new Set(ids);
      setPinnedRecords((prev) =>
        prev.map((rec) =>
          idSet.has(rec.id) ? { ...rec, has_been_reviewed: reviewed } : rec,
        ),
      );
      setFeedRecords((prev) =>
        prev.map((rec) =>
          idSet.has(rec.id) ? { ...rec, has_been_reviewed: reviewed } : rec,
        ),
      );
    },
    [],
  );

  const handleAutoMarkViewed = useCallback(
    async (id: string) => {
      updateReviewedInPlace([id], true);
      try {
        await markReviewsViewed([id], true);
      } catch {
        updateReviewedInPlace([id], false);
        toast.error(t("fv/events:review.toasts.viewUpdateFailed"));
      }
    },
    [t, toast, updateReviewedInPlace],
  );

  const handleToggleRead = useCallback(
    async (item: EventDeskItem) => {
      const nextReviewed = !item.hasBeenReviewed;
      // If manually marked unread, prevent continuous playback from auto-marking it back
      setKeptUnreadIds((prev) => {
        const next = new Set(prev);
        if (nextReviewed) next.delete(item.id);
        else next.add(item.id);
        return next;
      });
      updateReviewedInPlace([item.id], nextReviewed);
      try {
        await markReviewsViewed([item.id], nextReviewed);
        if (!nextReviewed) {
          toast.info(t("fv/events:review.toasts.markedUnviewed"));
        }
      } catch {
        updateReviewedInPlace([item.id], !nextReviewed);
        toast.error(t("fv/events:review.toasts.viewUpdateFailed"));
      }
    },
    [t, toast, updateReviewedInPlace],
  );

  const handleTogglePin = useCallback(
    (item: EventDeskItem) => {
      const { next, pinned } = togglePinnedId(pinnedIdsRef.current, item.id);
      writePinnedReviewIds(storage, next);
      setPinnedIds(next);
      toast.success(
        pinned
          ? t("fv/events:review.toasts.pinned")
          : t("fv/events:review.toasts.unpinned"),
      );
    },
    [storage, t, toast],
  );

  const handleMarkBatchViewed = useCallback(
    async (ids: readonly string[]) => {
      if (ids.length === 0) return;
      updateReviewedInPlace(ids, true);
      try {
        await markReviewsViewed(ids, true);
        setSelectionMode(false);
        setSelectedBatchIds(new Set());
        toast.success(
          t("fv/events:review.toasts.markedViewed", { count: ids.length }),
        );
      } catch {
        updateReviewedInPlace(ids, false);
        toast.error(t("fv/events:review.toasts.viewUpdateFailed"));
      }
    },
    [t, toast, updateReviewedInPlace],
  );

  const handleMarkAllViewed = useCallback(async () => {
    const targetIds = allOrderedRecords
      .filter((rec) => !rec.has_been_reviewed)
      .map((rec) => rec.id);
    if (targetIds.length === 0) return;

    updateReviewedInPlace(targetIds, true);
    try {
      await markReviewsViewed(targetIds, true);
      toast.success(
        t("fv/events:review.toasts.markedViewed", { count: targetIds.length }),
        {
          action: {
            label: t("fv/events:common.undo"),
            onClick: () => {
              updateReviewedInPlace(targetIds, false);
              void markReviewsViewed(targetIds, false).catch(() => {
                toast.error(t("fv/events:review.toasts.viewUpdateFailed"));
              });
            },
          },
        },
      );
    } catch {
      updateReviewedInPlace(targetIds, false);
      toast.error(t("fv/events:review.toasts.viewUpdateFailed"));
    }
  }, [allOrderedRecords, t, toast, updateReviewedInPlace]);

  const handleBatchExport = useCallback(async () => {
    const selected = deskItems.filter((item) => selectedBatchIds.has(item.id));
    if (selected.length === 0) return;
    setSelectionMode(false);
    setSelectedBatchIds(new Set());

    const results = await Promise.allSettled(
      selected.map((item) =>
        createClipExport(
          item.camera,
          Math.max(0, item.startTime - 3),
          (item.endTime ?? item.startTime + 15) + 3,
          `${cameraLabel(item.camera)} ${objectLabel(item.label)}`,
        ),
      ),
    );
    const succeeded = results.filter((r) => r.status === "fulfilled").length;
    if (succeeded > 0) {
      toast.success(t("fv/events:common.exportCreated"), {
        action: {
          label: t("fv/events:common.viewExports"),
          to: "/exports",
        },
      });
    } else {
      toast.error(
        t("fv/events:common.exportFailed", {
          reason: t("fv/events:common.loadError"),
        }),
      );
    }
  }, [cameraLabel, deskItems, objectLabel, selectedBatchIds, t, toast]);

  const handleConfirmDelete = useCallback(async () => {
    if (!deleteConfirmIds || deleteConfirmIds.length === 0 || deleting) return;
    setDeleting(true);
    try {
      await deleteReviewItems(deleteConfirmIds);
      const deletedSet = new Set(deleteConfirmIds);
      setPinnedRecords((prev) => prev.filter((r) => !deletedSet.has(r.id)));
      setFeedRecords((prev) => prev.filter((r) => !deletedSet.has(r.id)));

      // Clean up local pins for deleted items
      const nextPins = pinnedIdsRef.current.filter((id) => !deletedSet.has(id));
      if (nextPins.length !== pinnedIdsRef.current.length) {
        writePinnedReviewIds(storage, nextPins);
        setPinnedIds(nextPins);
      }

      setSelectedId((prev) => {
        if (prev && !deletedSet.has(prev)) return prev;
        const remaining = allOrderedRecords.filter(
          (r) => !deletedSet.has(r.id),
        );
        return remaining[0]?.id ?? null;
      });
      setSelectionMode(false);
      setSelectedBatchIds(new Set());
      setDeleteConfirmIds(null);
      toast.success(
        t("fv/events:review.toasts.deleted", {
          count: deleteConfirmIds.length,
        }),
      );
    } catch (err) {
      toast.error(
        t("fv/events:review.toasts.deleteFailed", {
          reason: extractApiError(err, t("fv/events:common.loadError")),
        }),
      );
    } finally {
      setDeleting(false);
    }
  }, [allOrderedRecords, deleteConfirmIds, deleting, storage, t, toast]);

  const toggleBatchItem = useCallback(
    (id: string, shiftKey = false) => {
      const orderedIds = deskItems.map((item) => item.id);
      setSelectedBatchIds((prev) => {
        const next = new Set(prev);
        if (shiftKey && lastClickedBatchIdRef.current) {
          const a = orderedIds.indexOf(lastClickedBatchIdRef.current);
          const b = orderedIds.indexOf(id);
          if (a >= 0 && b >= 0) {
            const [start, end] = a <= b ? [a, b] : [b, a];
            for (let i = start; i <= end; i++) {
              next.add(orderedIds[i]);
            }
            return next;
          }
        }
        if (next.has(id)) next.delete(id);
        else next.add(id);
        return next;
      });
      lastClickedBatchIdRef.current = id;
    },
    [deskItems],
  );

  const activeExtraFilterCount =
    (filters.camera ? 1 : 0) + (filters.zone ? 1 : 0) + (filters.label ? 1 : 0);

  const alertUnreadCount = summary?.last24Hours
    ? Math.max(
        0,
        summary.last24Hours.total_alert - summary.last24Hours.reviewed_alert,
      )
    : feedRecords.filter((r) => r.severity === "alert" && !r.has_been_reviewed)
        .length;
  const detectionUnreadCount = summary?.last24Hours
    ? Math.max(
        0,
        summary.last24Hours.total_detection -
          summary.last24Hours.reviewed_detection,
      )
    : feedRecords.filter(
        (r) => r.severity === "detection" && !r.has_been_reviewed,
      ).length;

  const hasUnreadInList = allOrderedRecords.some((r) => !r.has_been_reviewed);

  const toolbarNode = (
    <div className={styles.toolbar}>
      <Segmented<"alert" | "detection">
        legend={t("fv/events:review.severity.legend")}
        hideLegend
        value={filters.severity}
        onChange={(severity) => {
          setFilters((f) => ({ ...f, severity }));
        }}
        options={[
          {
            value: "alert",
            label: t("fv/events:review.severity.alertCount", {
              count: numberFormat.format(alertUnreadCount) as unknown as number,
            }),
          },
          {
            value: "detection",
            label: t("fv/events:review.severity.detectionCount", {
              count: numberFormat.format(
                detectionUnreadCount,
              ) as unknown as number,
            }),
          },
        ]}
      />

      <select
        className={controls.select}
        aria-label={t("fv/events:review.filters.statusLegend")}
        value={filters.seen}
        onChange={(e) =>
          setFilters((f) => ({
            ...f,
            seen: e.target.value as ReviewSeenFilter,
          }))
        }
      >
        <option value="unread">{t("fv/events:review.filters.unread")}</option>
        <option value="reviewed">
          {t("fv/events:review.filters.reviewed")}
        </option>
        <option value="all">{t("fv/events:review.filters.all")}</option>
      </select>

      <select
        className={controls.select}
        aria-label={t("fv/events:review.filters.timeRange")}
        value={filters.timeRange}
        onChange={(e) =>
          setFilters((f) => ({
            ...f,
            timeRange: e.target.value as ReviewTimeRangeKey,
          }))
        }
      >
        <option value="24h">{t("fv/events:review.filters.last24h")}</option>
        <option value="3d">{t("fv/events:review.filters.last3d")}</option>
        <option value="7d">{t("fv/events:review.filters.last7d")}</option>
        <option value="30d">{t("fv/events:review.filters.last30d")}</option>
      </select>

      <button
        type="button"
        className={styles.capsuleBtn}
        aria-pressed={activeExtraFilterCount > 0}
        onClick={() => setFilterDialogOpen(true)}
      >
        <Filter size={15} strokeWidth={1.75} aria-hidden />
        <span>
          {activeExtraFilterCount > 0
            ? t("fv/events:review.filters.buttonActive", {
                count: activeExtraFilterCount,
              })
            : t("fv/events:review.filters.button")}
        </span>
      </button>

      <div className={styles.toolbarSpacer} />

      <div className={styles.glassCapsule}>
        <button
          type="button"
          className={styles.capsuleBtn}
          aria-pressed={selectionMode}
          onClick={() => {
            setSelectionMode((prev) => !prev);
            setSelectedBatchIds(new Set());
            lastClickedBatchIdRef.current = null;
          }}
        >
          <SquareCheckBig size={15} strokeWidth={1.75} aria-hidden />
          <span>
            {selectionMode
              ? t("fv/events:review.actions.exitSelect")
              : t("fv/events:review.actions.multiSelect")}
          </span>
        </button>

        <button
          type="button"
          className={styles.capsuleBtn}
          disabled={!hasUnreadInList}
          aria-label={t("fv/events:review.actions.markAllViewed")}
          title={t("fv/events:review.actions.markAllViewed")}
          onClick={() => void handleMarkAllViewed()}
        >
          <CheckCheck size={15} strokeWidth={1.75} aria-hidden />
          <span>{t("fv/events:review.actions.markAllViewed")}</span>
        </button>
      </div>
    </div>
  );

  const nowSec = Date.now() / 1000;

  const renderRow = (
    item: EventDeskItem,
    ctx: {
      selectedId: string | null;
      selectItem: (id: string) => void;
      selectionMode: boolean;
      selectedIds: ReadonlySet<string>;
      toggleSelection: (id: string, shiftKey?: boolean) => void;
    },
  ) => {
    const isSelected = ctx.selectedId === item.id;
    const isChecked = ctx.selectedIds.has(item.id);
    const isUnread = !item.hasBeenReviewed;
    const isPinned = pinnedIds.includes(item.id);
    const timeStr = formatTimestamp(item.startTime, {
      timeZone,
      timeFormat,
      locale: i18n.language,
      includeDate: !isSameDayInTimeZone(item.startTime, nowSec, timeZone),
    });
    const dur = item.endTime !== null ? item.endTime - item.startTime : null;

    return (
      <button
        key={item.id}
        type="button"
        data-desk-row="true"
        data-desk-item-id={item.id}
        data-unread={isUnread ? "true" : "false"}
        className={styles.rowBtn}
        aria-current={isSelected ? "true" : undefined}
        aria-pressed={ctx.selectionMode ? isChecked : undefined}
        aria-label={t("fv/events:review.rowAria", {
          label: objectLabel(item.label),
          camera: cameraLabel(item.camera),
          time: timeStr,
          severity:
            item.severity === "alert"
              ? t("fv/events:review.badges.alert")
              : t("fv/events:review.badges.detection"),
          state: isUnread
            ? t("fv/events:review.badges.unread")
            : t("fv/events:review.badges.reviewed"),
        })}
        onClick={(e) => {
          if (ctx.selectionMode) {
            ctx.toggleSelection(item.id, e.shiftKey);
            return;
          }
          ctx.selectItem(item.id);
          if (deepLinkId) {
            setSearchParams({ id: item.id }, { replace: true });
          }
        }}
      >
        {ctx.selectionMode ? (
          <span className={styles.checkBox} aria-hidden>
            <Check size={13} strokeWidth={2.2} />
          </span>
        ) : null}

        <DeskThumbnail
          src={item.thumbUrl}
          durationSeconds={dur}
          inProgress={item.endTime === null}
        />

        <span className={styles.rowBody}>
          <span className={styles.rowTitleLine}>
            {isUnread ? (
              <span className={styles.unreadDot} aria-hidden />
            ) : null}
            <span className={styles.rowTitle}>{objectLabel(item.label)}</span>
            {isPinned ? <Pin size={13} strokeWidth={1.75} aria-hidden /> : null}
          </span>
          <span className={styles.rowSub}>
            {cameraLabel(item.camera)}
            {item.zones.length > 0 ? ` · ${item.zones.join(", ")}` : ""}
          </span>
          <span className={styles.rowMetaLine}>
            <span className={styles.mono}>{timeStr}</span>
          </span>
        </span>
      </button>
    );
  };

  return (
    <div className={styles.workspace} data-testid="review-workspace">
      {topbarSlot ? createPortal(toolbarNode, topbarSlot) : toolbarNode}

      <EventDesk
        mode="review"
        items={deskItems}
        selectedId={selectedId}
        onSelectId={(id) => {
          setSelectedId(id);
          if (deepLinkId) {
            setSearchParams({ id }, { replace: true });
          }
        }}
        autoplayToken={autoplayToken}
        selectionMode={selectionMode}
        selectedIds={selectedBatchIds}
        onToggleSelection={toggleBatchItem}
        pinnedIds={pinnedIds}
        keptUnreadIds={keptUnreadIds}
        onAutoMarkViewed={(id) => void handleAutoMarkViewed(id)}
        onToggleRead={(item) => void handleToggleRead(item)}
        onTogglePin={handleTogglePin}
        onDeleteItem={(item) => setDeleteConfirmIds([item.id])}
        directLinkPath={(item) => `/review?id=${encodeURIComponent(item.id)}`}
        listHeader={
          hasNewUpdates ? (
            <div className={styles.refreshBanner} role="status">
              <span>{t("fv/events:review.toasts.newUpdatesAvailable")}</span>
              <button
                type="button"
                className={controls.button}
                onClick={() => setRefreshTick((n) => n + 1)}
              >
                <RotateCw size={13} strokeWidth={1.75} aria-hidden />
                <span>{t("fv/events:common.refresh")}</span>
              </button>
            </div>
          ) : undefined
        }
        renderListContent={(ctx) => {
          if (loadError) {
            return (
              <div className={styles.emptyCenter} role="alert">
                <p>{t("fv/events:common.loadError")}</p>
                <button
                  type="button"
                  className={controls.button}
                  onClick={() => setRefreshTick((n) => n + 1)}
                >
                  <RotateCw size={14} strokeWidth={1.75} aria-hidden />
                  <span>{t("fv/common:actions.retry")}</span>
                </button>
              </div>
            );
          }

          if (loading) {
            return <LoadingState label={t("fv/common:loading")} />;
          }

          if (deskItems.length === 0) {
            const hasActiveFilter =
              activeExtraFilterCount > 0 || filters.seen === "reviewed";
            return (
              <div className={styles.emptyCenter}>
                <h3>
                  {hasActiveFilter
                    ? t("fv/events:review.empty.filteredTitle")
                    : t("fv/events:review.empty.unreviewedTitle")}
                </h3>
                <p>
                  {hasActiveFilter
                    ? t("fv/events:review.empty.filteredBody")
                    : t("fv/events:review.empty.unreviewedBody")}
                </p>
                {hasActiveFilter ? (
                  <button
                    type="button"
                    className={controls.button}
                    onClick={() =>
                      setFilters((f) => ({
                        ...f,
                        camera: "",
                        zone: "",
                        label: "",
                        seen: f.seen === "reviewed" ? "all" : f.seen,
                      }))
                    }
                  >
                    {t("fv/events:common.clearFilters")}
                  </button>
                ) : filters.seen === "unread" ? (
                  <button
                    type="button"
                    className={controls.button}
                    onClick={() => setFilters((f) => ({ ...f, seen: "all" }))}
                  >
                    {t("fv/events:common.showAll")}
                  </button>
                ) : null}
              </div>
            );
          }

          let lastDayKey: number | null = null;
          return (
            <>
              {pinnedItems.length > 0 ? (
                <>
                  <h2 className={styles.groupHeading}>
                    {t("fv/events:review.groups.pinned")}
                  </h2>
                  {pinnedItems.map((item) => renderRow(item, ctx))}
                </>
              ) : null}

              {feedItems.map((item) => {
                const dayKey = dayStartInTimeZone(item.startTime, timeZone);
                const showHeading = dayKey !== lastDayKey;
                lastDayKey = dayKey;
                return (
                  <Fragment key={item.id}>
                    {showHeading ? (
                      <h2 className={styles.groupHeading}>
                        {formatDayHeading(
                          item.startTime,
                          nowSec,
                          t,
                          timeZone,
                          i18n.language,
                        )}
                      </h2>
                    ) : null}
                    {renderRow(item, ctx)}
                  </Fragment>
                );
              })}
            </>
          );
        }}
        listFooter={
          selectionMode ? (
            <div
              className={styles.batchBar}
              role="region"
              aria-label={t("fv/events:review.actions.multiSelect")}
            >
              <span className={styles.batchCount}>
                {t("fv/events:common.selectedCount", {
                  count: selectedBatchIds.size,
                })}
              </span>
              <button
                type="button"
                className={styles.capsuleBtn}
                onClick={() =>
                  setSelectedBatchIds(new Set(deskItems.map((i) => i.id)))
                }
              >
                {t("fv/events:common.selectAll")}
              </button>
              <button
                type="button"
                className={styles.capsuleBtn}
                disabled={selectedBatchIds.size === 0}
                aria-label={t("fv/events:review.actions.markViewed")}
                onClick={() =>
                  void handleMarkBatchViewed([...selectedBatchIds])
                }
              >
                <CheckCheck size={15} strokeWidth={1.75} aria-hidden />
              </button>
              <button
                type="button"
                className={styles.capsuleBtn}
                disabled={selectedBatchIds.size === 0}
                aria-label={t("fv/events:common.exportClip")}
                onClick={() => void handleBatchExport()}
              >
                <Download size={15} strokeWidth={1.75} aria-hidden />
              </button>
              {isAdmin ? (
                <button
                  type="button"
                  className={styles.capsuleBtn}
                  disabled={selectedBatchIds.size === 0}
                  aria-label={t("fv/events:review.actions.deleteSelected")}
                  data-testid="review-batch-delete"
                  onClick={() => setDeleteConfirmIds([...selectedBatchIds])}
                >
                  <Trash2 size={15} strokeWidth={1.75} aria-hidden />
                </button>
              ) : null}
            </div>
          ) : null
        }
      />

      {/* Filter Dialog */}
      <Dialog
        open={filterDialogOpen}
        title={t("fv/events:review.filters.title")}
        size="form"
        onClose={() => setFilterDialogOpen(false)}
        footer={
          <>
            <button
              type="button"
              className={controls.button}
              onClick={() =>
                setFilters((f) => ({
                  ...f,
                  camera: "",
                  zone: "",
                  label: "",
                }))
              }
            >
              {t("fv/events:common.clearFilters")}
            </button>
            <button
              type="button"
              className={`${controls.button} ${controls.primary}`}
              onClick={() => setFilterDialogOpen(false)}
            >
              {t("fv/common:actions.close")}
            </button>
          </>
        }
      >
        <div className={styles.dialogStack}>
          <div className={styles.fieldGroup}>
            <label className={styles.fieldLabel} htmlFor="rv-filter-cam">
              {t("fv/events:review.filters.camera")}
            </label>
            <select
              id="rv-filter-cam"
              className={controls.selectField}
              value={filters.camera}
              onChange={(e) =>
                setFilters((f) => ({
                  ...f,
                  camera: e.target.value,
                  zone: "",
                }))
              }
            >
              <option value="">{t("fv/events:common.allCameras")}</option>
              {allowedCameras.map((cam) => (
                <option key={cam} value={cam}>
                  {cameraLabel(cam)}
                </option>
              ))}
            </select>
          </div>

          <div className={styles.fieldGroup}>
            <label className={styles.fieldLabel} htmlFor="rv-filter-zone">
              {t("fv/events:review.filters.zone")}
            </label>
            <select
              id="rv-filter-zone"
              className={controls.selectField}
              value={filters.zone}
              onChange={(e) =>
                setFilters((f) => ({ ...f, zone: e.target.value }))
              }
            >
              <option value="">{t("fv/events:common.allZones")}</option>
              {availableZones.map((zone) => (
                <option key={zone} value={zone}>
                  {zone}
                </option>
              ))}
            </select>
          </div>

          <div className={styles.fieldGroup}>
            <label className={styles.fieldLabel} htmlFor="rv-filter-label">
              {t("fv/events:review.filters.label")}
            </label>
            <select
              id="rv-filter-label"
              className={controls.selectField}
              value={filters.label}
              onChange={(e) =>
                setFilters((f) => ({ ...f, label: e.target.value }))
              }
            >
              <option value="">{t("fv/events:common.allLabels")}</option>
              {labels.map((lbl) => (
                <option key={lbl} value={lbl}>
                  {objectLabel(lbl)}
                </option>
              ))}
            </select>
          </div>
        </div>
      </Dialog>

      {/* Delete Confirmation Dialog (Admin only, default focus on Cancel) */}
      <Dialog
        open={deleteConfirmIds !== null}
        title={t("fv/events:review.confirmDelete.title", {
          count: deleteConfirmIds?.length ?? 0,
        })}
        size="confirm"
        initialFocus={() => cancelDeleteBtnRef.current}
        onClose={() => {
          if (!deleting) setDeleteConfirmIds(null);
        }}
        footer={
          <>
            <button
              ref={cancelDeleteBtnRef}
              type="button"
              className={controls.button}
              disabled={deleting}
              onClick={() => setDeleteConfirmIds(null)}
            >
              {t("fv/common:actions.cancel")}
            </button>
            <button
              type="button"
              className={`${controls.button} ${controls.danger}`}
              aria-busy={deleting}
              disabled={deleting}
              data-testid="review-confirm-delete"
              onClick={() => void handleConfirmDelete()}
            >
              {t("fv/events:review.confirmDelete.confirm")}
            </button>
          </>
        }
      >
        <p className={styles.description}>
          {t("fv/events:review.confirmDelete.body")}
        </p>
      </Dialog>
    </div>
  );
}
