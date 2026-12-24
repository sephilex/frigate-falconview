/**
 * Bottom playback & review dock:
 * - Live mode: Liquid Glass Time Capsule with jump-to-latest-event and drag/click to review.
 * - Recorded mode: opaque --surface-1 dock with transport controls, rate selector,
 *   calendar heatmap, anchor camera selector, timeline layers, zoom, 3-track canvas,
 *   range export dialog (with /exports toast link), and solo motion search workflow.
 */
import {
  Anchor,
  Calendar,
  Check,
  ChevronLeft,
  ChevronRight,
  Download,
  Gauge,
  Layers,
  Pause,
  Play,
  Radio,
  ScanSearch,
  Scissors,
  SkipBack,
  SkipForward,
  X,
  ZoomIn,
  ZoomOut,
  SlidersHorizontal,
} from "lucide-react";
import { useViewTranscode } from "@/api/transcode";
import { usePlaybackQualityStore } from "./playbackQuality";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { useTranslation } from "react-i18next";
import controls from "@/components/controls.module.css";
import { Dialog } from "@/components/Dialog";
import { useToast } from "@/components/toastContext";
import type { Recording } from "@/kernel/types/recording";
import { CalendarHeatmap } from "./CalendarHeatmap";
import { TimelineCanvas } from "./TimelineCanvas";
import {
  dayStartInTimeZone,
  formatTimeHms,
  type TimeFormatSetting,
} from "./timeFormat";
import {
  cancelMotionSearch,
  createExport,
  fetchMotionActivity,
  fetchRecordings,
  pollMotionSearch,
  startMotionSearch,
} from "./playbackApi";
import type {
  MotionActivityPoint,
  MotionSearchHit,
  ReviewSegment,
} from "./types";
import {
  EVENT_LEAD_SECONDS,
  ZOOM_SPANS_SECONDS,
  findAdjacentEvent,
  getSupportedPlaybackRates,
  useWallClockStore,
} from "./wallClockStore";
import styles from "./Playback.module.css";

type TimelineDockProps = {
  visibleCameras: readonly string[];
  soloCamera?: string | null;
  cameraLabel: (camera: string) => string;
  events: readonly ReviewSegment[];
  recordingsByCamera: Readonly<Record<string, readonly Recording[]>>;
  reducedBlur: boolean;
  timezone?: string;
  timeFormat?: TimeFormatSetting;
  motionSearchOpen: boolean;
  onMotionSearchOpenChange: (open: boolean) => void;
  motionSearchPoints: number[][];
  onMotionSearchPointsChange: (points: number[][]) => void;
  onRequestLatestEvents?: () => Promise<ReviewSegment[]>;
};

type DockMenuKind = "rate" | "quality" | "anchor" | "layers" | null;

export function TimelineDock({
  visibleCameras,
  soloCamera = null,
  cameraLabel,
  events,
  recordingsByCamera,
  reducedBlur,
  timezone,
  timeFormat,
  motionSearchOpen,
  onMotionSearchOpenChange,
  motionSearchPoints,
  onMotionSearchPointsChange,
  onRequestLatestEvents,
}: TimelineDockProps) {
  const { t } = useTranslation(["fv/live", "fv/common"]);
  const toast = useToast();

  const mode = useWallClockStore((s) => s.mode);
  const clockTime = useWallClockStore((s) => s.t);
  const playing = useWallClockStore((s) => s.playing);
  const rate = useWallClockStore((s) => s.rate);
  const anchorCamera = useWallClockStore((s) => s.anchorCamera);
  const layers = useWallClockStore((s) => s.layers);
  const splitTracks = useWallClockStore((s) => s.splitTracks);
  const zoomLevel = useWallClockStore((s) => s.zoomLevel);
  const selection = useWallClockStore((s) => s.selection);
  const motionSearchMarks = useWallClockStore((s) => s.motionSearchMarks);

  const enterRecorded = useWallClockStore((s) => s.enterRecorded);
  const enterLive = useWallClockStore((s) => s.enterLive);
  const seek = useWallClockStore((s) => s.seek);
  const togglePlaying = useWallClockStore((s) => s.togglePlaying);
  const setRate = useWallClockStore((s) => s.setRate);
  const setAnchorCamera = useWallClockStore((s) => s.setAnchorCamera);
  const toggleLayer = useWallClockStore((s) => s.toggleLayer);
  const setSplitTracks = useWallClockStore((s) => s.setSplitTracks);
  const stepZoom = useWallClockStore((s) => s.stepZoom);
  const setSelectionActive = useWallClockStore((s) => s.setSelectionActive);
  const setSelectionRange = useWallClockStore((s) => s.setSelectionRange);
  const setMotionSearchMarks = useWallClockStore((s) => s.setMotionSearchMarks);

  const supportedRates = useMemo(() => getSupportedPlaybackRates(), []);
  const effectiveAnchor = soloCamera ?? anchorCamera;

  // Live clock display updates once per second only when showing live capsule.
  const [liveEpoch, setLiveEpoch] = useState(() =>
    Math.floor(Date.now() / 1000),
  );
  useEffect(() => {
    if (mode !== "live") return;
    const id = setInterval(() => {
      setLiveEpoch(Math.floor(Date.now() / 1000));
    }, 1000);
    return () => clearInterval(id);
  }, [mode]);

  const [openMenu, setOpenMenu] = useState<DockMenuKind>(null);
  const { recordingQualities } = useViewTranscode();
  const savedQuality = usePlaybackQualityStore((s) => s.quality);
  const setQuality = usePlaybackQualityStore((s) => s.setQuality);
  // a saved quality that is no longer offered falls back to the original
  const quality = recordingQualities.some((item) => item.id === savedQuality)
    ? savedQuality
    : "original";
  const [calendarOpen, setCalendarOpen] = useState(false);
  const [exportDialogOpen, setExportDialogOpen] = useState(false);
  const menuContainerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!openMenu) return;
    const onPointerDown = (event: PointerEvent) => {
      if (
        menuContainerRef.current &&
        event.target instanceof Node &&
        !menuContainerRef.current.contains(event.target)
      ) {
        setOpenMenu(null);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        setOpenMenu(null);
      }
    };
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [openMenu]);

  // Fetch motion density for active timeline view
  const [motionPoints, setMotionPoints] = useState<MotionActivityPoint[]>([]);
  const [motionError, setMotionError] = useState(false);
  const [motionRetrySeq, setMotionRetrySeq] = useState(0);

  const spanSeconds = ZOOM_SPANS_SECONDS[zoomLevel] ?? ZOOM_SPANS_SECONDS[3];
  const fetchBucket = Math.floor(clockTime / 300) * 300;
  const activeCamList = useMemo(
    () => (effectiveAnchor ? [effectiveAnchor] : [...visibleCameras]),
    [effectiveAnchor, visibleCameras],
  );
  const activeCamCsv = activeCamList.join(",");

  useEffect(() => {
    if (mode !== "rec" || !layers.motion || !activeCamCsv) {
      setMotionPoints([]);
      setMotionError(false);
      return;
    }
    let cancelled = false;
    const after = Math.floor(fetchBucket - spanSeconds / 2 - 300);
    const before = Math.ceil(fetchBucket + spanSeconds / 2 + 300);
    const scale = Math.max(15, Math.round(spanSeconds / 180));

    fetchMotionActivity({
      cameras: activeCamCsv,
      after,
      before,
      scale,
    })
      .then((pts) => {
        if (cancelled) return;
        setMotionPoints(pts);
        setMotionError(false);
      })
      .catch(() => {
        if (cancelled) return;
        setMotionError(true);
      });

    return () => {
      cancelled = true;
    };
  }, [
    activeCamCsv,
    fetchBucket,
    layers.motion,
    mode,
    motionRetrySeq,
    spanSeconds,
  ]);

  // Export modal state
  const [exportCamChecks, setExportCamChecks] = useState<
    Record<string, boolean>
  >({});
  const [exportCamHasRecs, setExportCamHasRecs] = useState<
    Record<string, boolean>
  >({});
  const [exportName, setExportName] = useState("");
  const [exportSubmitting, setExportSubmitting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);

  const openExportModal = useCallback(async () => {
    if (selection.start === null || selection.end === null) return;
    const rangeStart = selection.start;
    const rangeEnd = selection.end;
    setExportError(null);
    setExportName("");
    setExportDialogOpen(true);

    const recMap: Record<string, boolean> = {};
    const checkMap: Record<string, boolean> = {};
    await Promise.all(
      visibleCameras.map(async (cam) => {
        let recs = recordingsByCamera[cam];
        if (!recs || recs.length === 0) {
          recs = await fetchRecordings(cam, {
            after: rangeStart,
            before: rangeEnd,
          }).catch(() => []);
        }
        const hasRec = recs.some(
          (r) => r.end_time >= rangeStart && r.start_time <= rangeEnd,
        );
        recMap[cam] = hasRec;
        checkMap[cam] =
          hasRec && (effectiveAnchor ? cam === effectiveAnchor : true);
      }),
    );
    setExportCamHasRecs(recMap);
    setExportCamChecks(checkMap);
  }, [
    effectiveAnchor,
    recordingsByCamera,
    selection.end,
    selection.start,
    visibleCameras,
  ]);

  const formatClock = useCallback(
    (epochSeconds: number) =>
      formatTimeHms(epochSeconds, { timeZone: timezone, timeFormat }),
    [timeFormat, timezone],
  );

  const formatDurationLabel = useCallback(
    (seconds: number) => {
      const rounded = Math.max(1, Math.round(seconds));
      const min = Math.floor(rounded / 60);
      const sec = rounded % 60;
      return min > 0
        ? t("playback.durationMinSec", { min, sec })
        : t("playback.durationSec", { sec });
    },
    [t],
  );

  const handleConfirmExport = async () => {
    if (selection.start === null || selection.end === null) return;
    const selectedCams = visibleCameras.filter((c) => exportCamChecks[c]);
    if (selectedCams.length === 0) {
      setExportError(t("playback.exportPickOne"));
      return;
    }
    setExportSubmitting(true);
    setExportError(null);
    const start = selection.start;
    const end = selection.end;
    const customName = exportName.trim() || undefined;

    const settled = await Promise.allSettled(
      selectedCams.map((cam) => createExport(cam, start, end, customName)),
    );

    const succeeded: string[] = [];
    const failed: Array<{ camera: string; reason: string }> = [];
    settled.forEach((result, index) => {
      const cam = selectedCams[index];
      if (result.status === "fulfilled") {
        succeeded.push(cam);
      } else {
        const err = result.reason as {
          message?: string;
          response?: { data?: { message?: string } };
        };
        const reason =
          err?.response?.data?.message ||
          err?.message ||
          t("fv/common:actions.retry");
        failed.push({ camera: cam, reason });
      }
    });

    setExportSubmitting(false);

    if (failed.length === 0) {
      setExportDialogOpen(false);
      setSelectionActive(false);
      const msg =
        succeeded.length === 1
          ? t("playback.exportCreated")
          : t("playback.exportCreatedMany", { count: succeeded.length });
      toast.info(msg, {
        action: {
          label: t("playback.exportViewLink"),
          to: "/exports",
        },
      });
      return;
    }

    // Preserve only failed cameras checked so retry never duplicates succeeded exports
    const nextChecks: Record<string, boolean> = {};
    for (const item of failed) {
      nextChecks[item.camera] = true;
    }
    setExportCamChecks(nextChecks);

    if (succeeded.length > 0) {
      toast.info(
        succeeded.length === 1
          ? t("playback.exportCreated")
          : t("playback.exportCreatedMany", { count: succeeded.length }),
        {
          action: {
            label: t("playback.exportViewLink"),
            to: "/exports",
          },
        },
      );
      setExportError(
        t("playback.exportPartialFailed", {
          succeeded: succeeded.length,
          failed: failed.map((f) => cameraLabel(f.camera)).join(", "),
          reason: failed.map((f) => f.reason).join("; "),
        }),
      );
    } else {
      setExportError(
        t("playback.exportFailed", {
          reason: failed.map((f) => f.reason).join("; "),
        }),
      );
    }
  };

  // Motion Search workflow (solo mode)
  const [msJobId, setMsJobId] = useState<string | null>(null);
  const [msStatus, setMsStatus] = useState<
    "idle" | "running" | "success" | "failed" | "cancelled"
  >("idle");
  const [msProgress, setMsProgress] = useState(0);
  const [msResults, setMsResults] = useState<MotionSearchHit[]>([]);
  const [msError, setMsError] = useState<string | null>(null);
  const activeJobRef = useRef<{ camera: string; jobId: string } | null>(null);

  const cancelActiveSearch = useCallback(async () => {
    const job = activeJobRef.current;
    if (!job) return;
    activeJobRef.current = null;
    try {
      await cancelMotionSearch(job.camera, job.jobId);
    } catch {
      // Cancellation best-effort when leaving search.
    }
  }, []);

  useEffect(() => {
    const job = activeJobRef.current;
    if (job && job.camera !== soloCamera) {
      void cancelActiveSearch();
      setMsJobId(null);
      setMsStatus("idle");
      setMsProgress(0);
      setMsResults([]);
      setMsError(null);
      setMotionSearchMarks([]);
    }
  }, [cancelActiveSearch, setMotionSearchMarks, soloCamera]);

  useEffect(() => {
    return () => {
      void cancelActiveSearch();
    };
  }, [cancelActiveSearch]);

  useEffect(() => {
    const job = activeJobRef.current;
    if (!msJobId || msStatus !== "running" || !job) return;
    const jobCamera = job.camera;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const scheduleNext = () => {
      if (cancelled) return;
      timer = setTimeout(() => {
        void pollOnce();
      }, 1000);
    };

    const pollOnce = async () => {
      try {
        const res = await pollMotionSearch(jobCamera, msJobId);
        if (cancelled) return;
        setMsProgress(Math.round((res.progress ?? 0) * 100));
        if (res.status === "success") {
          activeJobRef.current = null;
          setMsStatus("success");
          const hits = res.results ?? [];
          setMsResults(hits);
          setMotionSearchMarks(hits.map((h) => h.timestamp));
        } else if (res.status === "failed") {
          activeJobRef.current = null;
          setMsStatus("failed");
          setMsError(res.error_message || res.message);
        } else if (res.status === "cancelled") {
          activeJobRef.current = null;
          setMsStatus("cancelled");
        } else {
          scheduleNext();
        }
      } catch (err) {
        if (cancelled) return;
        activeJobRef.current = null;
        setMsStatus("failed");
        setMsError(
          err instanceof Error ? err.message : t("fv/common:actions.retry"),
        );
      }
    };

    scheduleNext();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [msJobId, msStatus, setMotionSearchMarks, t]);

  const msRange = useMemo(() => {
    const nowSec = Math.floor(Date.now() / 1000);
    if (
      selection.active &&
      selection.start !== null &&
      selection.end !== null
    ) {
      return {
        start: Math.floor(selection.start),
        end: Math.min(nowSec, Math.ceil(selection.end)),
      };
    }
    const end = Math.min(nowSec, Math.floor(clockTime + 900));
    return {
      start: Math.max(0, end - 1800),
      end,
    };
  }, [clockTime, selection.active, selection.end, selection.start]);

  const handleStartMotionSearch = async () => {
    if (!soloCamera) return;
    if (motionSearchPoints.length < 3) {
      setMsError(t("motionSearch.polygonTooSmall"));
      return;
    }
    setMsError(null);
    setMsResults([]);
    setMotionSearchMarks([]);
    setMsProgress(0);

    try {
      const started = await startMotionSearch(soloCamera, {
        start_time: msRange.start,
        end_time: msRange.end,
        polygon_points: motionSearchPoints,
      });
      activeJobRef.current = { camera: soloCamera, jobId: started.job_id };
      setMsJobId(started.job_id);
      setMsStatus("running");
    } catch (err) {
      setMsStatus("failed");
      setMsError(
        err instanceof Error ? err.message : t("fv/common:actions.retry"),
      );
    }
  };

  const handleCancelMotionSearch = async () => {
    await cancelActiveSearch();
    setMsStatus("cancelled");
    setMsJobId(null);
    toast.info(t("motionSearch.cancelled"));
  };

  // Time capsule drag-right / click handler (live mode)
  const capsuleDragRef = useRef<{ startX: number; moved: boolean } | null>(
    null,
  );
  const wasCapsuleDraggedRef = useRef(false);

  const handleCapsulePointerDown = (
    event: ReactPointerEvent<HTMLButtonElement>,
  ) => {
    if (event.button !== 0) return;
    wasCapsuleDraggedRef.current = false;
    capsuleDragRef.current = { startX: event.clientX, moved: false };
    if (typeof event.currentTarget.setPointerCapture === "function") {
      try {
        event.currentTarget.setPointerCapture(event.pointerId);
      } catch {
        // Ignore in synthetic test environments
      }
    }
  };

  const handleCapsulePointerMove = (
    event: ReactPointerEvent<HTMLButtonElement>,
  ) => {
    const drag = capsuleDragRef.current;
    if (!drag) return;
    const dx = event.clientX - drag.startX;
    if (!drag.moved && Math.abs(dx) >= 16) {
      drag.moved = true;
      wasCapsuleDraggedRef.current = true;
      enterRecorded(Date.now() / 1000 - Math.max(15, Math.abs(dx) * 2), false);
    }
  };

  const handleCapsulePointerUp = () => {
    capsuleDragRef.current = null;
  };

  const handleCapsuleClick = () => {
    if (wasCapsuleDraggedRef.current) {
      wasCapsuleDraggedRef.current = false;
      return;
    }
    enterRecorded(Date.now() / 1000 - 60, false);
  };

  const handleJumpLatestEvent = async () => {
    let list = [...events];
    if (list.length === 0 && onRequestLatestEvents) {
      list = await onRequestLatestEvents().catch(() => []);
    }
    const filtered = list
      .filter((ev) => activeCamList.includes(ev.camera))
      .sort((a, b) => b.start_time - a.start_time);
    if (filtered.length > 0) {
      enterRecorded(filtered[0].start_time - EVENT_LEAD_SECONDS, false);
    } else {
      toast.info(t("playback.noEventsToday"));
      enterRecorded(Date.now() / 1000 - 60, false);
    }
  };

  const handleJumpEvent = (direction: -1 | 1) => {
    const scopedEvents = effectiveAnchor
      ? events.filter((ev) => ev.camera === effectiveAnchor)
      : events.filter((ev) => visibleCameras.includes(ev.camera));
    const found = findAdjacentEvent(scopedEvents, clockTime, direction, layers);
    if (!found) {
      toast.info(
        direction < 0 ? t("playback.noMoreBefore") : t("playback.noMoreAfter"),
      );
      return;
    }
    seek(found.start_time - EVENT_LEAD_SECONDS, false);
  };

  const todayStart = dayStartInTimeZone(Date.now() / 1000, timezone);
  const currentDayStart = dayStartInTimeZone(clockTime, timezone);
  const isTodayOrFuture = currentDayStart >= todayStart;

  if (mode === "live") {
    return (
      <div className={styles.dockLive} data-testid="timeline-dock-live">
        <div
          className={styles.timeCapsule}
          data-reduced-blur={reducedBlur ? "true" : "false"}
        >
          <button
            type="button"
            className={styles.capsuleIconBtn}
            aria-label={t("playback.capsuleLastEvent")}
            title={t("playback.capsuleLastEvent")}
            onClick={() => void handleJumpLatestEvent()}
          >
            <SkipBack size={16} aria-hidden="true" />
          </button>
          <button
            type="button"
            className={styles.capsuleButton}
            aria-label={t("playback.capsuleBackAria")}
            onPointerDown={handleCapsulePointerDown}
            onPointerMove={handleCapsulePointerMove}
            onPointerUp={handleCapsulePointerUp}
            onClick={handleCapsuleClick}
          >
            <span className={styles.capsuleDot} aria-hidden="true" />
            <span className={`mono ${styles.capsuleTime}`}>
              {formatClock(liveEpoch)}
            </span>
            <span className={styles.capsuleHint}>
              {t("playback.capsuleDragHint")}
            </span>
          </button>
        </div>
      </div>
    );
  }

  return (
    <section
      className={styles.dock}
      data-testid="timeline-dock-rec"
      ref={menuContainerRef}
    >
      <div className={styles.dockBar}>
        <button type="button" className={styles.ghostBtn} onClick={enterLive}>
          <Radio size={15} aria-hidden="true" />
          <span>{t("playback.backToLive")}</span>
        </button>

        <div className={styles.transportGroup}>
          <button
            type="button"
            className={styles.transportBtn}
            aria-label={t("playback.prevEvent")}
            title={t("playback.prevEvent")}
            onClick={() => handleJumpEvent(-1)}
          >
            <SkipBack size={15} aria-hidden="true" />
          </button>
          <button
            type="button"
            className={`${styles.transportBtn} ${styles.transportBtnPrimary}`}
            aria-label={playing ? t("playback.pause") : t("playback.play")}
            title={playing ? t("playback.pause") : t("playback.play")}
            onClick={togglePlaying}
          >
            {playing ? (
              <Pause size={15} aria-hidden="true" />
            ) : (
              <Play size={15} aria-hidden="true" />
            )}
          </button>
          <button
            type="button"
            className={styles.transportBtn}
            aria-label={t("playback.nextEvent")}
            title={t("playback.nextEvent")}
            onClick={() => handleJumpEvent(1)}
          >
            <SkipForward size={15} aria-hidden="true" />
          </button>
        </div>

        <div className={styles.menuHost}>
          <button
            type="button"
            className={`${styles.ghostBtn} ${styles.rateButton}`}
            aria-haspopup="menu"
            aria-expanded={openMenu === "rate"}
            aria-label={t("playback.rateAria")}
            title={t("playback.rateHint")}
            onClick={() => setOpenMenu((m) => (m === "rate" ? null : "rate"))}
          >
            <Gauge size={14} aria-hidden="true" />
            <span className="mono">{rate}x</span>
          </button>
          {openMenu === "rate" && (
            <div className={styles.menuPanel} role="menu">
              <div className={styles.menuHead}>
                {t("playback.rateMenuTitle")}
              </div>
              {supportedRates.map((r) => (
                <button
                  key={r}
                  type="button"
                  role="menuitemradio"
                  aria-checked={rate === r}
                  className={styles.menuItem}
                  onClick={() => {
                    setRate(r);
                    setOpenMenu(null);
                  }}
                >
                  <span className={`mono ${styles.menuLabel}`}>{r}x</span>
                  {rate === r && <Check size={14} aria-hidden="true" />}
                </button>
              ))}
              {supportedRates.length <= 3 && (
                <div className={styles.menuHead}>
                  {t("playback.rateSupportedMenu")}
                </div>
              )}
            </div>
          )}
        </div>

        {recordingQualities.length > 0 && (
          <div className={styles.menuHost}>
            <button
              type="button"
              className={`${styles.ghostBtn} ${styles.rateButton}`}
              aria-haspopup="menu"
              aria-expanded={openMenu === "quality"}
              aria-label={`${t("transcode.menuTitle")}: ${quality === "original" ? t("transcode.original") : quality}`}
              title={t("transcode.menuTitle")}
              onClick={() =>
                setOpenMenu((m) => (m === "quality" ? null : "quality"))
              }
            >
              <SlidersHorizontal size={14} aria-hidden="true" />
              <span>
                {quality === "original" ? t("transcode.original") : quality}
              </span>
            </button>
            {openMenu === "quality" && (
              <div
                className={`${styles.menuPanel} ${styles.menuPanelStart}`}
                role="menu"
              >
                <div className={styles.menuHead}>
                  {t("transcode.menuTitle")}
                </div>
                {[{ id: "original" as const }, ...recordingQualities].map(
                  (item) => (
                    <button
                      key={item.id}
                      type="button"
                      role="menuitemradio"
                      aria-checked={quality === item.id}
                      className={styles.menuItem}
                      onClick={() => {
                        setQuality(item.id);
                        setOpenMenu(null);
                      }}
                    >
                      <span className={styles.menuLabel}>
                        {item.id === "original"
                          ? t("transcode.original")
                          : item.id}
                      </span>
                      {"bitrate" in item && (
                        <span className={`mono ${styles.menuHint}`}>
                          {t("transcode.bitrate", { value: item.bitrate })}
                        </span>
                      )}
                      {quality === item.id && (
                        <Check size={14} aria-hidden="true" />
                      )}
                    </button>
                  ),
                )}
              </div>
            )}
          </div>
        )}

        <span className={`mono ${styles.clockReadout}`}>
          {formatClock(clockTime)}
        </span>

        <div className={styles.dateNav}>
          <button
            type="button"
            className={`${styles.ghostBtn} ${styles.ghostIconBtn}`}
            aria-label={t("playback.prevDay")}
            title={t("playback.prevDay")}
            onClick={() => seek(clockTime - 86400, false)}
          >
            <ChevronLeft size={16} aria-hidden="true" />
          </button>
          <button
            type="button"
            className={styles.ghostBtn}
            aria-label={t("playback.pickDate")}
            onClick={() => setCalendarOpen(true)}
          >
            <Calendar size={15} aria-hidden="true" />
            <span>
              {new Date(clockTime * 1000).toLocaleDateString(undefined, {
                month: "short",
                day: "numeric",
              })}
            </span>
          </button>
          <button
            type="button"
            className={`${styles.ghostBtn} ${styles.ghostIconBtn}`}
            aria-label={t("playback.nextDay")}
            title={t("playback.nextDay")}
            disabled={isTodayOrFuture}
            onClick={() => seek(clockTime + 86400, false)}
          >
            <ChevronRight size={16} aria-hidden="true" />
          </button>
        </div>

        <div className={styles.dockSpacer} />

        {!soloCamera && (
          <div className={styles.menuHost}>
            <button
              type="button"
              className={styles.ghostBtn}
              aria-haspopup="menu"
              aria-expanded={openMenu === "anchor"}
              aria-pressed={anchorCamera !== null}
              onClick={() =>
                setOpenMenu((m) => (m === "anchor" ? null : "anchor"))
              }
            >
              <Anchor size={14} aria-hidden="true" />
              <span>
                {anchorCamera
                  ? cameraLabel(anchorCamera)
                  : t("playback.anchorAll")}
              </span>
            </button>
            {openMenu === "anchor" && (
              <div className={styles.menuPanel} role="menu">
                <div className={styles.menuHead}>
                  {t("playback.anchorMenuTitle")}
                </div>
                <button
                  type="button"
                  role="menuitemradio"
                  aria-checked={anchorCamera === null}
                  className={styles.menuItem}
                  onClick={() => {
                    setAnchorCamera(null);
                    setOpenMenu(null);
                  }}
                >
                  <span className={styles.menuLabel}>
                    {t("playback.anchorAll")}
                  </span>
                  {anchorCamera === null && (
                    <Check size={14} aria-hidden="true" />
                  )}
                </button>
                {visibleCameras.map((cam) => (
                  <button
                    key={cam}
                    type="button"
                    role="menuitemradio"
                    aria-checked={anchorCamera === cam}
                    className={styles.menuItem}
                    onClick={() => {
                      setAnchorCamera(cam);
                      setOpenMenu(null);
                    }}
                  >
                    <span className={styles.menuLabel}>{cameraLabel(cam)}</span>
                    {anchorCamera === cam && (
                      <Check size={14} aria-hidden="true" />
                    )}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        <div className={styles.menuHost}>
          <button
            type="button"
            className={styles.ghostBtn}
            aria-haspopup="menu"
            aria-expanded={openMenu === "layers"}
            onClick={() =>
              setOpenMenu((m) => (m === "layers" ? null : "layers"))
            }
          >
            <Layers size={14} aria-hidden="true" />
            <span>{t("playback.layersButton")}</span>
          </button>
          {openMenu === "layers" && (
            <div className={styles.menuPanel} role="menu">
              <div className={styles.menuHead}>{t("playback.layersTitle")}</div>
              <button
                type="button"
                role="menuitemcheckbox"
                aria-checked={layers.alert}
                className={styles.menuItem}
                onClick={() => toggleLayer("alert")}
              >
                <span className={styles.menuLabel}>
                  {t("playback.layerAlert")}
                </span>
                {layers.alert && <Check size={14} aria-hidden="true" />}
              </button>
              <button
                type="button"
                role="menuitemcheckbox"
                aria-checked={layers.detection}
                className={styles.menuItem}
                onClick={() => toggleLayer("detection")}
              >
                <span className={styles.menuLabel}>
                  {t("playback.layerDetection")}
                </span>
                {layers.detection && <Check size={14} aria-hidden="true" />}
              </button>
              <button
                type="button"
                role="menuitemcheckbox"
                aria-checked={layers.motion}
                className={styles.menuItem}
                onClick={() => toggleLayer("motion")}
              >
                <span className={styles.menuLabel}>
                  {t("playback.layerMotion")}
                </span>
                {layers.motion && <Check size={14} aria-hidden="true" />}
              </button>
              {!soloCamera && (
                <>
                  <div className={styles.menuDivider} />
                  <div className={styles.menuHead}>
                    {t("playback.tracksTitle")}
                  </div>
                  <button
                    type="button"
                    role="menuitemradio"
                    aria-checked={!splitTracks}
                    className={styles.menuItem}
                    onClick={() => setSplitTracks(false)}
                  >
                    <span className={styles.menuLabel}>
                      {t("playback.tracksMerged")}
                    </span>
                    {!splitTracks && <Check size={14} aria-hidden="true" />}
                  </button>
                  <button
                    type="button"
                    role="menuitemradio"
                    aria-checked={splitTracks}
                    className={styles.menuItem}
                    onClick={() => setSplitTracks(true)}
                  >
                    <span className={styles.menuLabel}>
                      {t("playback.tracksEach")}
                    </span>
                    {splitTracks && <Check size={14} aria-hidden="true" />}
                  </button>
                </>
              )}
            </div>
          )}
        </div>

        <div className={styles.zoomRow}>
          <button
            type="button"
            className={`${styles.ghostBtn} ${styles.ghostIconBtn}`}
            aria-label={t("playback.zoomOut")}
            disabled={zoomLevel <= 0}
            onClick={() => stepZoom(-1)}
          >
            <ZoomOut size={15} aria-hidden="true" />
          </button>
          <span className={`mono ${styles.zoomLabel}`}>
            {t(`playback.zoomLevels.${spanSeconds}`)}
          </span>
          <button
            type="button"
            className={`${styles.ghostBtn} ${styles.ghostIconBtn}`}
            aria-label={t("playback.zoomIn")}
            disabled={zoomLevel >= ZOOM_SPANS_SECONDS.length - 1}
            onClick={() => stepZoom(1)}
          >
            <ZoomIn size={15} aria-hidden="true" />
          </button>
        </div>

        <button
          type="button"
          className={styles.ghostBtn}
          aria-pressed={selection.active}
          onClick={() => {
            if (!selection.active) {
              setSelectionRange(clockTime - 60, clockTime + 60);
            } else {
              setSelectionActive(false);
            }
          }}
        >
          <Scissors size={14} aria-hidden="true" />
          <span>{t("playback.selectRange")}</span>
        </button>

        {soloCamera && (
          <button
            type="button"
            className={styles.ghostBtn}
            aria-pressed={motionSearchOpen}
            onClick={() => {
              const next = !motionSearchOpen;
              if (!next) {
                void cancelActiveSearch();
                setMsStatus("idle");
                setMsJobId(null);
              }
              onMotionSearchOpenChange(next);
            }}
          >
            <ScanSearch size={14} aria-hidden="true" />
            <span>{t("motionSearch.button")}</span>
          </button>
        )}
      </div>

      <TimelineCanvas
        t={clockTime}
        zoomLevel={zoomLevel}
        visibleCameras={visibleCameras}
        cameraLabel={cameraLabel}
        anchorCamera={effectiveAnchor}
        layers={layers}
        splitTracks={!soloCamera && splitTracks}
        events={events}
        motionPoints={motionPoints}
        motionError={motionError}
        onRetryMotion={() => setMotionRetrySeq((s) => s + 1)}
        recordingsByCamera={recordingsByCamera}
        motionSearchMarks={motionSearchMarks}
        selection={selection}
        timeZone={timezone}
        timeFormat={timeFormat}
        onSeek={seek}
        onStepZoom={stepZoom}
        onSelectionRangeChange={setSelectionRange}
      />

      {selection.active && (
        <div className={styles.dockFoot} data-testid="export-selection-bar">
          <span>
            {selection.start !== null && selection.end !== null
              ? t("playback.rangeSelected", {
                  start: formatClock(selection.start),
                  end: formatClock(selection.end),
                  duration: formatDurationLabel(
                    selection.end - selection.start,
                  ),
                })
              : t("playback.rangeInstructions")}
          </span>
          <button
            type="button"
            className={styles.chipBtn}
            onClick={() => setSelectionRange(clockTime - 60, clockTime + 60)}
          >
            {t("playback.quickTwoMin")}
          </button>
          <div className={styles.dockSpacer} />
          <button
            type="button"
            className={controls.primary}
            disabled={selection.start === null || selection.end === null}
            onClick={() => void openExportModal()}
          >
            <Download size={14} aria-hidden="true" />
            <span>{t("playback.createExport")}</span>
          </button>
          <button
            type="button"
            className={controls.button}
            onClick={() => setSelectionActive(false)}
          >
            <X size={14} aria-hidden="true" />
            <span>{t("fv/common:actions.cancel")}</span>
          </button>
        </div>
      )}

      {soloCamera && motionSearchOpen && (
        <div className={styles.dockFoot} data-testid="motion-search-bar">
          <span>
            {t("motionSearch.instruction", {
              start: formatClock(msRange.start),
              end: formatClock(msRange.end),
            })}
          </span>
          <div className={styles.presetChips}>
            <button
              type="button"
              className={styles.chipBtn}
              onClick={() =>
                onMotionSearchPointsChange([
                  [0, 0],
                  [0.45, 0],
                  [0.45, 1],
                  [0, 1],
                ])
              }
            >
              {t("motionSearch.presetLeft")}
            </button>
            <button
              type="button"
              className={styles.chipBtn}
              onClick={() =>
                onMotionSearchPointsChange([
                  [0.25, 0.15],
                  [0.75, 0.15],
                  [0.75, 0.85],
                  [0.25, 0.85],
                ])
              }
            >
              {t("motionSearch.presetCenter")}
            </button>
            <button
              type="button"
              className={styles.chipBtn}
              onClick={() =>
                onMotionSearchPointsChange([
                  [0.55, 0],
                  [1, 0],
                  [1, 1],
                  [0.55, 1],
                ])
              }
            >
              {t("motionSearch.presetRight")}
            </button>
            <button
              type="button"
              className={styles.chipBtn}
              onClick={() =>
                onMotionSearchPointsChange([
                  [0, 0],
                  [1, 0],
                  [1, 1],
                  [0, 1],
                ])
              }
            >
              {t("motionSearch.presetFull")}
            </button>
            <button
              type="button"
              className={styles.chipBtn}
              onClick={() => onMotionSearchPointsChange([])}
            >
              {t("motionSearch.clear")}
            </button>
          </div>

          {msStatus === "running" ? (
            <>
              <div
                className={styles.meter}
                role="progressbar"
                aria-valuenow={msProgress}
              >
                <span
                  className={styles.meterFill}
                  style={{ width: `${msProgress}%` }}
                />
              </div>
              <span>
                {t("motionSearch.running", {
                  camera: cameraLabel(soloCamera),
                  pct: msProgress,
                })}
              </span>
              <button
                type="button"
                className={controls.button}
                onClick={() => void handleCancelMotionSearch()}
              >
                {t("motionSearch.cancel")}
              </button>
            </>
          ) : (
            <button
              type="button"
              className={controls.primary}
              onClick={() => void handleStartMotionSearch()}
            >
              {t("motionSearch.start")}
            </button>
          )}

          {msError && (
            <span role="alert" style={{ color: "var(--status-danger-text)" }}>
              {t("motionSearch.failed", { reason: msError })}
            </span>
          )}

          {msStatus === "success" && (
            <div className={styles.presetChips}>
              <span>
                {msResults.length > 0
                  ? t("motionSearch.resultsFound", { count: msResults.length })
                  : t("motionSearch.noResults")}
              </span>
              {msResults.slice(0, 10).map((hit, idx) => (
                <button
                  key={`${hit.timestamp}-${idx}`}
                  type="button"
                  className={styles.chipBtn}
                  onClick={() => seek(hit.timestamp, false)}
                >
                  {formatClock(hit.timestamp)} (
                  {Math.round(hit.change_percentage)}%)
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      <CalendarHeatmap
        open={calendarOpen}
        onClose={() => setCalendarOpen(false)}
        selectedTimestamp={clockTime}
        cameras={visibleCameras}
        anchorCamera={effectiveAnchor}
        timezone={timezone}
        onSelectDay={(dayStart) => {
          const prevOffset =
            clockTime - dayStartInTimeZone(clockTime, timezone);
          seek(dayStart + Math.max(60, Math.min(86340, prevOffset)), false);
        }}
      />

      <Dialog
        open={exportDialogOpen}
        onClose={() => setExportDialogOpen(false)}
        title={t("playback.exportDialogTitle")}
        size="form"
        footer={
          <>
            <button
              type="button"
              className={controls.button}
              onClick={() => setExportDialogOpen(false)}
            >
              {t("fv/common:actions.cancel")}
            </button>
            <button
              type="button"
              className={controls.primary}
              disabled={exportSubmitting}
              onClick={() => void handleConfirmExport()}
            >
              {exportSubmitting
                ? t("playback.exportSubmitting")
                : t("playback.createExport")}
            </button>
          </>
        }
      >
        {selection.start !== null && selection.end !== null && (
          <p>
            {t("playback.rangeSelected", {
              start: formatClock(selection.start),
              end: formatClock(selection.end),
              duration: formatDurationLabel(selection.end - selection.start),
            })}
          </p>
        )}
        <p>{t("playback.exportChooseCameras")}</p>
        <div className={styles.exportCamList}>
          {visibleCameras.map((cam) => {
            const hasRec = exportCamHasRecs[cam] ?? false;
            const hasEv =
              selection.start !== null &&
              selection.end !== null &&
              events.some(
                (ev) =>
                  ev.camera === cam &&
                  ev.start_time <= selection.end! &&
                  (ev.end_time ?? ev.start_time) >= selection.start!,
              );
            return (
              <label
                key={cam}
                className={styles.exportCamRow}
                data-disabled={!hasRec ? "true" : undefined}
              >
                <input
                  type="checkbox"
                  checked={Boolean(exportCamChecks[cam])}
                  disabled={!hasRec}
                  onChange={(e) =>
                    setExportCamChecks((prev) => ({
                      ...prev,
                      [cam]: e.target.checked,
                    }))
                  }
                />
                <span>{cameraLabel(cam)}</span>
                {!hasRec && <span>{t("playback.exportNoCamRec")}</span>}
                {hasRec && hasEv && (
                  <span>{t("playback.exportHasEvents")}</span>
                )}
              </label>
            );
          })}
        </div>
        <input
          type="text"
          value={exportName}
          onChange={(e) => setExportName(e.target.value)}
          placeholder={t("playback.exportDialogTitle")}
          style={{ width: "100%" }}
        />
        {exportError && (
          <p role="alert" style={{ color: "var(--status-danger-text)" }}>
            {exportError}
          </p>
        )}
      </Dialog>
    </section>
  );
}
