/**
 * Shared 3-column EventDesk used by Review, Search Results, and Cross-Camera
 * Trajectory (DESIGN.md sections 7.3 and 7.4).
 *
 * - Review mode: shows unread indicators, Read toggle (R), Pin toggle (P),
 *   and runs the 2-second continuous playback auto-read timer.
 * - Search & Trajectory modes: hide unread state and never auto-mark viewed.
 */
import {
  BellRing,
  Camera,
  ChevronDown,
  ChevronUp,
  Circle,
  CircleCheck,
  Copy,
  Download,
  Ellipsis,
  Expand,
  Eye,
  Film,
  ImageOff,
  LayoutGrid,
  Minimize,
  Pause,
  Pin,
  Play,
  Route,
  ScanSearch,
  Sparkles,
  Trash2,
  Volume2,
  VolumeX,
} from "lucide-react";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { getRouterBasename } from "@/api/baseUrl";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { Dialog } from "@/components/Dialog";
import { Popover } from "@/components/Popover";
import { useToast } from "@/components/toastContext";
import { useObjectLabel } from "@/i18n/objectLabel";
import { HlsPlayer } from "@/kernel/players/HlsPlayer";
import { isEditableTarget } from "@/shell/palette";
import {
  createClipExport,
  extractApiError,
  fetchTimeline,
  vodClipMasterUrl,
} from "./api";
import {
  clampNumber,
  computeClipWindow,
  formatDeskItemLabel,
  formatTimelineStepLabel,
  PLAYBACK_RATES,
  shouldHandleSpaceShortcut,
} from "./deskHelpers";
import {
  formatDurationCompact,
  formatStopwatch,
  formatTimeHms,
  formatTimestamp,
  isSameDayInTimeZone,
} from "./time";
import type {
  EventDeskItem,
  EventDeskMode,
  ExtendedShellConfig,
  ReviewPlaybackRate,
  TimelineEntry,
} from "./types";
import styles from "./EventDesk.module.css";

export type EventDeskProps = {
  mode: EventDeskMode;
  items: readonly EventDeskItem[];
  selectedId: string | null;
  onSelectId: (id: string, autoplay?: boolean) => void;
  autoplayToken?: number;
  startPlaying?: boolean;
  /** Render the left feed body (groups, rows, empty states, batch bar). */
  renderListContent: (ctx: {
    selectedId: string | null;
    selectItem: (id: string) => void;
    selectionMode: boolean;
    selectedIds: ReadonlySet<string>;
    toggleSelection: (id: string, shiftKey?: boolean) => void;
  }) => ReactNode;
  listHeader?: ReactNode;
  listFooter?: ReactNode;
  selectionMode?: boolean;
  selectedIds?: ReadonlySet<string>;
  onToggleSelection?: (id: string, shiftKey?: boolean) => void;
  /** Review-only callbacks */
  pinnedIds?: readonly string[];
  keptUnreadIds?: ReadonlySet<string>;
  onAutoMarkViewed?: (id: string) => void;
  onToggleRead?: (item: EventDeskItem) => void;
  onTogglePin?: (item: EventDeskItem) => void;
  onDeleteItem?: (item: EventDeskItem) => void;
  directLinkPath?: (item: EventDeskItem) => string;
};

export function EventDesk({
  mode,
  items,
  selectedId,
  onSelectId,
  autoplayToken = 0,
  startPlaying = false,
  renderListContent,
  listHeader,
  listFooter,
  selectionMode = false,
  selectedIds = new Set<string>(),
  onToggleSelection,
  pinnedIds = [],
  keptUnreadIds = new Set<string>(),
  onAutoMarkViewed,
  onToggleRead,
  onTogglePin,
  onDeleteItem,
  directLinkPath,
}: EventDeskProps) {
  const { t, i18n } = useTranslation(["fv/events", "fv/common"]);
  const toast = useToast();
  const navigate = useNavigate();
  const { cameraLabel, isAdmin, config } = useAuth();
  const objectLabel = useObjectLabel();
  const extConfig = config as ExtendedShellConfig | undefined;
  const timeZone = extConfig?.ui?.timezone;
  const timeFormat = extConfig?.ui?.time_format;

  const selectedItem = useMemo(
    () => items.find((item) => item.id === selectedId) ?? null,
    [items, selectedId],
  );

  // Quantize ongoing clip end to 60s buckets so playback ticks do not churn the HLS playlist URL.
  const selectedStart = selectedItem?.startTime ?? null;
  const selectedEnd = selectedItem?.endTime ?? null;
  const liveBucketSeconds =
    selectedEnd === null && selectedStart !== null
      ? Math.ceil(Date.now() / 60_000) * 60
      : 0;

  const clipBounds = useMemo(() => {
    if (selectedStart === null) {
      return { clipStart: 0, clipEnd: 10, eventEnd: 10 };
    }
    const anchorNow =
      selectedEnd === null ? liveBucketSeconds : selectedEnd + 3;
    return computeClipWindow(selectedStart, selectedEnd, anchorNow);
  }, [selectedStart, selectedEnd, liveBucketSeconds]);

  const [playing, setPlaying] = useState(startPlaying);
  const [rate, setRate] = useState<ReviewPlaybackRate>(1);
  const [muted, setMuted] = useState(true);
  const [autoAdvance, setAutoAdvance] = useState(true);
  const [currentTs, setCurrentTs] = useState(clipBounds.clipStart);
  const [hlsFailed, setHlsFailed] = useState(false);
  const [mp4Failed, setMp4Failed] = useState(false);
  const [fullscreen, setFullscreen] = useState(false);
  const [linkDialogUrl, setLinkDialogUrl] = useState<string | null>(null);
  const [timelineSteps, setTimelineSteps] = useState<TimelineEntry[]>([]);

  const videoRef = useRef<HTMLVideoElement | null>(null);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const listPanelRef = useRef<HTMLElement | null>(null);
  const lastMediaTimeUpdateMsRef = useRef(0);

  // Reset player state when switching selected item or triggering chain autoplay
  const prevSelectionKeyRef = useRef<string>("");
  useEffect(() => {
    const key = `${selectedItem?.id ?? ""}#${autoplayToken}`;
    if (prevSelectionKeyRef.current === key) return;
    prevSelectionKeyRef.current = key;
    setHlsFailed(false);
    setMp4Failed(false);
    lastMediaTimeUpdateMsRef.current = 0;
    if (selectedItem) {
      const bounds = computeClipWindow(
        selectedItem.startTime,
        selectedItem.endTime,
      );
      setCurrentTs(bounds.clipStart);
      if (autoplayToken > 0 || startPlaying) {
        setPlaying(true);
      }
    } else {
      setPlaying(false);
      setCurrentTs(0);
    }
  }, [selectedItem, autoplayToken, startPlaying]);

  // Fetch lifecycle steps from GET /timeline
  useEffect(() => {
    if (!selectedItem || selectedItem.eventIds.length === 0) {
      setTimelineSteps([]);
      return;
    }
    let cancelled = false;
    fetchTimeline(selectedItem.eventIds, selectedItem.camera)
      .then((entries) => {
        if (!cancelled) setTimelineSteps(entries);
      })
      .catch(() => {
        if (!cancelled) setTimelineSteps([]);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedItem]);

  // Continuous 2-second playback auto-read timer (Review mode ONLY).
  // Cancels cleanly on pause, item switch, or unmount.
  const autoMarkRef = useRef(onAutoMarkViewed);
  useEffect(() => {
    autoMarkRef.current = onAutoMarkViewed;
  }, [onAutoMarkViewed]);

  useEffect(() => {
    if (mode !== "review") return;
    if (!playing || !selectedItem) return;
    if (selectedItem.hasBeenReviewed) return;
    if (keptUnreadIds.has(selectedItem.id)) return;

    const timer = window.setTimeout(() => {
      autoMarkRef.current?.(selectedItem.id);
    }, 2000);
    return () => {
      window.clearTimeout(timer);
    };
  }, [mode, playing, selectedItem, keptUnreadIds]);

  const advanceTo = useCallback(
    (delta: -1 | 1, autoplay = true) => {
      if (items.length === 0) return;
      const idx = selectedItem
        ? items.findIndex((item) => item.id === selectedItem.id)
        : -1;
      const nextIdx =
        idx < 0
          ? 0
          : clampNumber(idx + delta, 0, Math.max(0, items.length - 1));
      const nextItem = items[nextIdx];
      if (!nextItem || nextItem.id === selectedItem?.id) return;
      onSelectId(nextItem.id, autoplay);
      setPlaying(autoplay);
    },
    [items, selectedItem, onSelectId],
  );

  // Synchronize HTMLVideoElement play/pause and playbackRate
  useEffect(() => {
    const video = videoRef.current;
    if (!video) return;
    try {
      video.playbackRate = rate;
    } catch {
      // ignore unsupported rates
    }
    if (playing) {
      const p = video.play?.();
      if (p && typeof p.catch === "function") {
        p.catch(() => {
          // autoplay may be blocked; fallback ticker still advances
        });
      }
    } else {
      video.pause?.();
    }
  }, [playing, rate, selectedItem?.id, hlsFailed, mp4Failed]);

  // Fallback progression timer when snapshot fallback is active or video timeupdate is inactive
  useEffect(() => {
    if (!playing || !selectedItem) return;
    const stepMs = 250;
    const id = window.setInterval(() => {
      if (Date.now() - lastMediaTimeUpdateMsRef.current < 450) {
        return;
      }
      setCurrentTs((prev) => {
        const next = prev + (stepMs / 1000) * rate;
        if (next >= clipBounds.clipEnd) {
          const idx = items.findIndex((item) => item.id === selectedItem.id);
          if (autoAdvance && idx >= 0 && idx + 1 < items.length) {
            window.setTimeout(() => advanceTo(1, true), 0);
          } else {
            window.setTimeout(() => setPlaying(false), 0);
          }
          return clipBounds.clipEnd;
        }
        return next;
      });
    }, stepMs);
    return () => window.clearInterval(id);
  }, [
    playing,
    selectedItem,
    rate,
    clipBounds.clipEnd,
    autoAdvance,
    items,
    advanceTo,
  ]);

  const seekTo = useCallback(
    (targetTs: number) => {
      const clamped = clampNumber(
        targetTs,
        clipBounds.clipStart,
        clipBounds.clipEnd,
      );
      setCurrentTs(clamped);
      const video = videoRef.current;
      if (video && Number.isFinite(clamped - clipBounds.clipStart)) {
        try {
          video.currentTime = Math.max(0, clamped - clipBounds.clipStart);
        } catch {
          // ignore unready media seek
        }
      }
    },
    [clipBounds.clipStart, clipBounds.clipEnd],
  );

  const togglePlay = useCallback(() => {
    if (!selectedItem) return;
    setPlaying((prev) => {
      const next = !prev;
      if (next && currentTs >= clipBounds.clipEnd - 0.25) {
        seekTo(clipBounds.clipStart);
      }
      return next;
    });
  }, [
    selectedItem,
    currentTs,
    clipBounds.clipEnd,
    clipBounds.clipStart,
    seekTo,
  ]);

  const toggleFullscreen = useCallback(() => {
    const el = stageRef.current;
    if (!el) return;
    if (document.fullscreenElement === el) {
      document.exitFullscreen?.().catch(() => {});
      setFullscreen(false);
      return;
    }
    if (fullscreen) {
      setFullscreen(false);
      return;
    }
    if (typeof el.requestFullscreen === "function") {
      el.requestFullscreen()
        .then(() => setFullscreen(true))
        .catch(() => setFullscreen(true));
    } else {
      setFullscreen(true);
    }
  }, [fullscreen]);

  useEffect(() => {
    const onFsChange = () => {
      if (!document.fullscreenElement) {
        setFullscreen(false);
      }
    };
    document.addEventListener("fullscreenchange", onFsChange);
    return () => document.removeEventListener("fullscreenchange", onFsChange);
  }, []);

  // Scroll selected list item into view when selectedId changes
  useEffect(() => {
    if (!selectedId || !listPanelRef.current) return;
    const rows = listPanelRef.current.querySelectorAll<HTMLElement>(
      "[data-desk-item-id]",
    );
    for (const row of rows) {
      if (row.dataset.deskItemId === selectedId) {
        row.scrollIntoView?.({ block: "nearest" });
        break;
      }
    }
  }, [selectedId]);

  // Keyboard shortcuts: ArrowUp/ArrowDown, Space, ArrowLeft/ArrowRight, R, P, F
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.isComposing || event.ctrlKey || event.metaKey || event.altKey) {
        return;
      }
      if (isEditableTarget(event.target)) return;
      if (document.querySelector("dialog[open]")) return;

      const key = event.key;
      const lower = key.toLowerCase();

      if (key === "Escape" && fullscreen) {
        event.preventDefault();
        setFullscreen(false);
        return;
      }
      if (key === "ArrowUp") {
        event.preventDefault();
        advanceTo(-1, true);
        return;
      }
      if (key === "ArrowDown") {
        event.preventDefault();
        advanceTo(1, true);
        return;
      }
      if (key === "ArrowLeft") {
        event.preventDefault();
        seekTo(currentTs - 5);
        return;
      }
      if (key === "ArrowRight") {
        event.preventDefault();
        seekTo(currentTs + 5);
        return;
      }
      if (key === " ") {
        if (!shouldHandleSpaceShortcut(event.target, selectionMode)) return;
        event.preventDefault();
        togglePlay();
        return;
      }
      if (lower === "r" && mode === "review" && selectedItem && onToggleRead) {
        event.preventDefault();
        onToggleRead(selectedItem);
        return;
      }
      if (lower === "p" && mode === "review" && selectedItem && onTogglePin) {
        event.preventDefault();
        onTogglePin(selectedItem);
        return;
      }
      if (lower === "f" && selectedItem) {
        event.preventDefault();
        toggleFullscreen();
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    advanceTo,
    currentTs,
    fullscreen,
    mode,
    onTogglePin,
    onToggleRead,
    seekTo,
    selectedItem,
    selectionMode,
    toggleFullscreen,
    togglePlay,
  ]);

  const handleSaveSnapshot = useCallback(() => {
    if (!selectedItem?.snapshotUrl) return;
    const anchor = document.createElement("a");
    anchor.href = selectedItem.snapshotUrl;
    anchor.download = `${selectedItem.camera}-${Math.floor(selectedItem.startTime)}.jpg`;
    anchor.click();
    toast.success(t("fv/events:player.snapshotSaved"));
  }, [selectedItem, t, toast]);

  const handleExportItem = useCallback(async () => {
    if (!selectedItem) return;
    try {
      await createClipExport(
        selectedItem.camera,
        clipBounds.clipStart,
        clipBounds.clipEnd,
        `${cameraLabel(selectedItem.camera)} ${formatDeskItemLabel(selectedItem, objectLabel)}`,
      );
      toast.success(t("fv/events:common.exportCreated"), {
        action: {
          label: t("fv/events:common.viewExports"),
          to: "/exports",
        },
      });
    } catch (err) {
      toast.error(
        t("fv/events:common.exportFailed", {
          reason: extractApiError(err, t("fv/events:common.loadError")),
        }),
      );
    }
  }, [selectedItem, clipBounds, cameraLabel, objectLabel, t, toast]);

  const handleCopyLink = useCallback(async () => {
    if (!selectedItem) return;
    const relPath = directLinkPath
      ? directLinkPath(selectedItem)
      : mode === "review"
        ? `/review?id=${encodeURIComponent(selectedItem.id)}`
        : `/search?event=${encodeURIComponent(selectedItem.primaryEventId ?? selectedItem.id)}`;
    const base = getRouterBasename().replace(/\/+$/, "");
    const fullUrl = `${window.location.origin}${base}${relPath}`;
    try {
      await navigator.clipboard.writeText(fullUrl);
      toast.success(t("fv/events:common.linkCopied"));
    } catch {
      setLinkDialogUrl(fullUrl);
    }
  }, [selectedItem, directLinkPath, mode, t, toast]);

  const totalClipSeconds = Math.max(
    1,
    clipBounds.clipEnd - clipBounds.clipStart,
  );
  const elapsedClipSeconds = clampNumber(
    currentTs - clipBounds.clipStart,
    0,
    totalClipSeconds,
  );
  const eventSpanLeftPct = selectedItem
    ? ((selectedItem.startTime - clipBounds.clipStart) / totalClipSeconds) * 100
    : 0;
  const eventSpanRightPct = selectedItem
    ? ((clipBounds.clipEnd - clipBounds.eventEnd) / totalClipSeconds) * 100
    : 0;

  const isPinned = selectedItem ? pinnedIds.includes(selectedItem.id) : false;
  const showVideoHls = Boolean(selectedItem?.hasClip && !hlsFailed);
  const showVideoMp4 = Boolean(
    selectedItem && hlsFailed && !mp4Failed && selectedItem.clipUrl,
  );

  const currentIdx = selectedItem
    ? items.findIndex((item) => item.id === selectedItem.id)
    : -1;
  const hasPrev = currentIdx > 0;
  const hasNext = currentIdx >= 0 && currentIdx + 1 < items.length;

  const selectedCamera = selectedItem?.camera ?? null;
  const hlsSource = useMemo(() => {
    if (!selectedCamera) return null;
    return {
      playlist: vodClipMasterUrl(
        selectedCamera,
        clipBounds.clipStart,
        clipBounds.clipEnd,
      ),
      startPosition: 0,
    };
  }, [selectedCamera, clipBounds.clipStart, clipBounds.clipEnd]);

  const currentStepIndex = useMemo(() => {
    let active = -1;
    timelineSteps.forEach((step, idx) => {
      if (step.timestamp <= currentTs + 0.1) active = idx;
    });
    return active;
  }, [timelineSteps, currentTs]);

  return (
    <div className={styles.desk} data-testid={`desk-${mode}`}>
      {/* Column 1: List */}
      <section
        ref={listPanelRef}
        className={styles.listPanel}
        aria-label={t(
          `fv/common:nav.items.${mode === "review" ? "review" : "search"}`,
        )}
      >
        {listHeader ? (
          <div className={styles.listHeader}>{listHeader}</div>
        ) : null}
        <div className={styles.listScroll}>
          {renderListContent({
            selectedId,
            selectItem: (id) => {
              onSelectId(id, true);
              setPlaying(true);
            },
            selectionMode,
            selectedIds,
            toggleSelection: (id, shiftKey) =>
              onToggleSelection?.(id, shiftKey),
          })}
        </div>
        {listFooter}
      </section>

      {/* Column 2: Player */}
      <section
        className={styles.playPanel}
        aria-label={t("fv/events:player.seekAria")}
      >
        {!selectedItem ? (
          <div className={styles.emptyCenter}>
            <Film size={28} strokeWidth={1.75} aria-hidden />
            <h3>{t("fv/events:player.noSelectionTitle")}</h3>
            <p>{t("fv/events:player.noSelectionBody")}</p>
          </div>
        ) : (
          <>
            <div
              ref={stageRef}
              className={
                fullscreen
                  ? `${styles.stage} ${styles.stageFullscreenFallback}`
                  : styles.stage
              }
            >
              {showVideoHls && hlsSource ? (
                <HlsPlayer
                  source={hlsSource}
                  className={styles.stageMedia}
                  videoRef={videoRef}
                  muted={muted}
                  onTimeUpdate={(videoTime) => {
                    lastMediaTimeUpdateMsRef.current = Date.now();
                    setCurrentTs(
                      clampNumber(
                        clipBounds.clipStart + videoTime,
                        clipBounds.clipStart,
                        clipBounds.clipEnd,
                      ),
                    );
                  }}
                  onClipEnded={() => {
                    if (autoAdvance && hasNext) {
                      advanceTo(1, true);
                    } else {
                      setPlaying(false);
                    }
                  }}
                  onError={() => {
                    setHlsFailed(true);
                  }}
                />
              ) : showVideoMp4 ? (
                <video
                  ref={videoRef}
                  src={selectedItem.clipUrl}
                  className={styles.stageMedia}
                  muted={muted}
                  playsInline
                  preload="metadata"
                  onTimeUpdate={(e) => {
                    lastMediaTimeUpdateMsRef.current = Date.now();
                    setCurrentTs(
                      clampNumber(
                        clipBounds.clipStart + e.currentTarget.currentTime,
                        clipBounds.clipStart,
                        clipBounds.clipEnd,
                      ),
                    );
                  }}
                  onEnded={() => {
                    if (autoAdvance && hasNext) {
                      advanceTo(1, true);
                    } else {
                      setPlaying(false);
                    }
                  }}
                  onError={() => setMp4Failed(true)}
                />
              ) : selectedItem.snapshotUrl || selectedItem.thumbUrl ? (
                <img
                  src={selectedItem.snapshotUrl || selectedItem.thumbUrl}
                  alt={formatDeskItemLabel(selectedItem, objectLabel)}
                  className={styles.stageMedia}
                />
              ) : (
                <div className={styles.thumbFallback}>
                  <ImageOff size={28} strokeWidth={1.75} aria-hidden />
                </div>
              )}

              <button
                type="button"
                data-desk-stage="true"
                className={styles.stageOverlayBtn}
                aria-label={
                  playing
                    ? t("fv/events:player.pause")
                    : t("fv/events:player.play")
                }
                onClick={togglePlay}
              />

              <div className={styles.stagePill}>
                <span>{cameraLabel(selectedItem.camera)}</span>
                <span className={styles.mono}>
                  {formatTimeHms(currentTs, { timeZone, timeFormat })}
                </span>
              </div>

              {!showVideoHls && !showVideoMp4 ? (
                <div className={styles.stageNotice}>
                  <Film size={14} strokeWidth={1.75} aria-hidden />
                  <span>
                    {selectedItem.hasClip
                      ? t("fv/events:common.snapshotFallback")
                      : t("fv/events:common.noRecording")}
                  </span>
                </div>
              ) : null}
            </div>

            <div className={styles.playerBar}>
              <div className={styles.trackWrap}>
                <div className={styles.trackBase} />
                <div
                  className={styles.trackSpan}
                  style={{
                    insetInlineStart: `${clampNumber(eventSpanLeftPct, 0, 100)}%`,
                    insetInlineEnd: `${clampNumber(eventSpanRightPct, 0, 100)}%`,
                  }}
                />
                {timelineSteps.map((step, idx) => {
                  const pct = clampNumber(
                    ((step.timestamp - clipBounds.clipStart) /
                      totalClipSeconds) *
                      100,
                    0,
                    100,
                  );
                  return (
                    <span
                      key={`${step.source_id}-${step.timestamp}-${idx}`}
                      className={styles.trackTick}
                      style={{ insetInlineStart: `${pct}%` }}
                    />
                  );
                })}
                <input
                  type="range"
                  className={styles.trackRange}
                  aria-label={t("fv/events:player.seekAria")}
                  min={clipBounds.clipStart}
                  max={clipBounds.clipEnd}
                  step={0.1}
                  value={clampNumber(
                    currentTs,
                    clipBounds.clipStart,
                    clipBounds.clipEnd,
                  )}
                  onChange={(e) => seekTo(Number(e.target.value))}
                />
              </div>

              <div className={styles.playerControls}>
                <button
                  type="button"
                  className={styles.iconBtn}
                  disabled={!hasPrev}
                  aria-label={t("fv/events:player.prevItem")}
                  title={t("fv/events:player.prevItem")}
                  onClick={() => advanceTo(-1, true)}
                >
                  <ChevronUp size={18} strokeWidth={1.75} aria-hidden />
                </button>
                <button
                  type="button"
                  className={`${controls.button} ${controls.primary}`}
                  aria-label={
                    playing
                      ? t("fv/events:player.pause")
                      : t("fv/events:player.play")
                  }
                  title={
                    playing
                      ? t("fv/events:player.pause")
                      : t("fv/events:player.play")
                  }
                  data-testid="desk-play-toggle"
                  onClick={togglePlay}
                >
                  {playing ? (
                    <Pause size={16} strokeWidth={1.75} aria-hidden />
                  ) : (
                    <Play size={16} strokeWidth={1.75} aria-hidden />
                  )}
                </button>
                <button
                  type="button"
                  className={styles.iconBtn}
                  disabled={!hasNext}
                  aria-label={t("fv/events:player.nextItem")}
                  title={t("fv/events:player.nextItem")}
                  onClick={() => advanceTo(1, true)}
                >
                  <ChevronDown size={18} strokeWidth={1.75} aria-hidden />
                </button>

                <Popover
                  kind="menu"
                  label={t("fv/events:player.speedAria", { rate })}
                  triggerClassName={styles.iconBtn}
                  trigger={<span className={styles.mono}>{rate}x</span>}
                >
                  {(close) => (
                    <div className={styles.menuList}>
                      {PLAYBACK_RATES.map((option) => (
                        <button
                          key={option}
                          type="button"
                          role="menuitemradio"
                          aria-checked={rate === option}
                          className={styles.menuItem}
                          onClick={() => {
                            setRate(option);
                            close();
                          }}
                        >
                          <span className={styles.mono}>{option}x</span>
                        </button>
                      ))}
                    </div>
                  )}
                </Popover>

                <span className={styles.mono} data-testid="desk-player-time">
                  {formatStopwatch(elapsedClipSeconds)} /{" "}
                  {formatStopwatch(totalClipSeconds)}
                </span>

                <div className={styles.toolbarSpacer} />

                <label className={styles.toggleLabel}>
                  <input
                    type="checkbox"
                    checked={autoAdvance}
                    onChange={(e) => setAutoAdvance(e.target.checked)}
                  />
                  <span>{t("fv/events:player.autoAdvance")}</span>
                </label>

                <button
                  type="button"
                  className={styles.iconBtn}
                  aria-label={
                    muted
                      ? t("fv/events:player.unmute")
                      : t("fv/events:player.mute")
                  }
                  title={
                    muted
                      ? t("fv/events:player.unmute")
                      : t("fv/events:player.mute")
                  }
                  aria-pressed={!muted}
                  onClick={() => setMuted((m) => !m)}
                >
                  {muted ? (
                    <VolumeX size={16} strokeWidth={1.75} aria-hidden />
                  ) : (
                    <Volume2 size={16} strokeWidth={1.75} aria-hidden />
                  )}
                </button>

                <button
                  type="button"
                  className={styles.iconBtn}
                  aria-label={t("fv/events:player.snapshot")}
                  title={t("fv/events:player.snapshot")}
                  onClick={handleSaveSnapshot}
                >
                  <Camera size={16} strokeWidth={1.75} aria-hidden />
                </button>

                <button
                  type="button"
                  className={styles.iconBtn}
                  aria-label={
                    fullscreen
                      ? t("fv/events:player.exitFullscreen")
                      : t("fv/events:player.fullscreen")
                  }
                  title={
                    fullscreen
                      ? t("fv/events:player.exitFullscreen")
                      : t("fv/events:player.fullscreen")
                  }
                  aria-pressed={fullscreen}
                  onClick={toggleFullscreen}
                >
                  {fullscreen ? (
                    <Minimize size={16} strokeWidth={1.75} aria-hidden />
                  ) : (
                    <Expand size={16} strokeWidth={1.75} aria-hidden />
                  )}
                </button>
              </div>
            </div>
          </>
        )}
      </section>

      {/* Column 3: Details & Actions */}
      <aside
        className={styles.infoPanel}
        aria-label={
          selectedItem
            ? formatDeskItemLabel(selectedItem, objectLabel)
            : undefined
        }
      >
        {selectedItem ? (
          <>
            <header className={styles.infoHead}>
              <div className={styles.infoTitleRow}>
                <h2 className={styles.infoTitle}>
                  {formatDeskItemLabel(selectedItem, objectLabel)}
                </h2>
                {mode === "review" && onToggleRead ? (
                  <button
                    type="button"
                    className={styles.iconBtn}
                    aria-label={t("fv/events:review.actions.toggleRead")}
                    title={t("fv/events:review.actions.toggleRead")}
                    aria-pressed={Boolean(selectedItem.hasBeenReviewed)}
                    data-testid="desk-read-toggle"
                    onClick={() => onToggleRead(selectedItem)}
                  >
                    {selectedItem.hasBeenReviewed ? (
                      <CircleCheck size={18} strokeWidth={1.75} aria-hidden />
                    ) : (
                      <Circle size={18} strokeWidth={1.75} aria-hidden />
                    )}
                  </button>
                ) : null}
                {mode === "review" && onTogglePin ? (
                  <button
                    type="button"
                    className={styles.iconBtn}
                    aria-label={
                      isPinned
                        ? t("fv/events:review.actions.unpin")
                        : t("fv/events:review.actions.pin")
                    }
                    title={
                      isPinned
                        ? t("fv/events:review.actions.unpin")
                        : t("fv/events:review.actions.pin")
                    }
                    aria-pressed={isPinned}
                    data-testid="desk-pin-toggle"
                    onClick={() => onTogglePin(selectedItem)}
                  >
                    <Pin size={18} strokeWidth={1.75} aria-hidden />
                  </button>
                ) : null}
                <Popover
                  kind="menu"
                  label={t("fv/events:review.actions.moreActions")}
                  triggerClassName={styles.iconBtn}
                  trigger={
                    <Ellipsis size={18} strokeWidth={1.75} aria-hidden />
                  }
                >
                  {(close) => (
                    <div className={styles.menuList}>
                      <button
                        type="button"
                        role="menuitem"
                        className={styles.menuItem}
                        onClick={() => {
                          close();
                          void handleExportItem();
                        }}
                      >
                        <Download size={16} strokeWidth={1.75} aria-hidden />
                        <span>{t("fv/events:common.exportClip")}</span>
                      </button>
                      <button
                        type="button"
                        role="menuitem"
                        className={styles.menuItem}
                        onClick={() => {
                          close();
                          void handleCopyLink();
                        }}
                      >
                        <Copy size={16} strokeWidth={1.75} aria-hidden />
                        <span>{t("fv/events:common.copyLink")}</span>
                      </button>
                      {mode === "review" && isAdmin && onDeleteItem ? (
                        <button
                          type="button"
                          role="menuitem"
                          className={`${styles.menuItem} ${styles.menuItemDanger}`}
                          onClick={() => {
                            close();
                            onDeleteItem(selectedItem);
                          }}
                        >
                          <Trash2 size={16} strokeWidth={1.75} aria-hidden />
                          <span>{t("fv/events:common.delete")}</span>
                        </button>
                      ) : null}
                    </div>
                  )}
                </Popover>
              </div>

              <div className={styles.badges}>
                <span
                  className={`${styles.tag} ${
                    selectedItem.severity === "alert"
                      ? styles.tagAlert
                      : styles.tagDetection
                  }`}
                >
                  {selectedItem.severity === "alert" ? (
                    <BellRing size={12} strokeWidth={1.75} aria-hidden />
                  ) : (
                    <Eye size={12} strokeWidth={1.75} aria-hidden />
                  )}
                  <span>
                    {selectedItem.severity === "alert"
                      ? t("fv/events:review.badges.alert")
                      : t("fv/events:review.badges.detection")}
                  </span>
                </span>
                {mode === "review" ? (
                  <span
                    className={`${styles.tag} ${
                      !selectedItem.hasBeenReviewed ? styles.tagAccent : ""
                    }`}
                    data-testid="desk-read-badge"
                  >
                    {selectedItem.hasBeenReviewed
                      ? t("fv/events:review.badges.reviewed")
                      : t("fv/events:review.badges.unread")}
                  </span>
                ) : null}
                {selectedItem.isSeed ? (
                  <span className={`${styles.tag} ${styles.tagAccent}`}>
                    {t("fv/events:search.trajectory.seedBadge")}
                  </span>
                ) : null}
                {selectedItem.similarity != null ? (
                  <span className={`${styles.tag} ${styles.mono}`}>
                    {t("fv/events:common.similarity")}{" "}
                    {Math.round(selectedItem.similarity * 100)}%
                  </span>
                ) : null}
              </div>

              {selectedItem.description ? (
                <p className={styles.description}>{selectedItem.description}</p>
              ) : null}
            </header>

            <div className={styles.actionStack}>
              <button
                type="button"
                className={`${controls.button} ${controls.primary}`}
                onClick={() =>
                  navigate(
                    `/live/${encodeURIComponent(selectedItem.camera)}?t=${Math.floor(currentTs)}&play=1`,
                  )
                }
              >
                <span>{t("fv/events:common.viewInTimeline")}</span>
              </button>
              <button
                type="button"
                className={controls.button}
                onClick={() =>
                  navigate(
                    `/?t=${Math.floor(currentTs)}&anchor=${encodeURIComponent(selectedItem.camera)}&play=1`,
                  )
                }
              >
                <LayoutGrid size={16} strokeWidth={1.75} aria-hidden />
                <span>{t("fv/events:common.checkOtherCameras")}</span>
              </button>

              {selectedItem.primaryEventId ? (
                <div className={styles.actionRow}>
                  <button
                    type="button"
                    className={controls.button}
                    onClick={() =>
                      navigate(
                        `/search?like=${encodeURIComponent(selectedItem.primaryEventId!)}`,
                      )
                    }
                  >
                    <Sparkles size={15} strokeWidth={1.75} aria-hidden />
                    <span>{t("fv/events:common.findSimilar")}</span>
                  </button>
                  <button
                    type="button"
                    className={controls.button}
                    onClick={() =>
                      navigate(
                        `/search?mode=trajectory&event=${encodeURIComponent(selectedItem.primaryEventId!)}`,
                      )
                    }
                  >
                    <Route size={15} strokeWidth={1.75} aria-hidden />
                    <span>{t("fv/events:common.trackTrajectory")}</span>
                  </button>
                </div>
              ) : null}
            </div>

            <dl className={styles.kv}>
              <dt>{t("fv/events:common.camera")}</dt>
              <dd>{cameraLabel(selectedItem.camera)}</dd>
              {selectedItem.zones.length > 0 ? (
                <>
                  <dt>{t("fv/events:common.zones")}</dt>
                  <dd>{selectedItem.zones.join(", ")}</dd>
                </>
              ) : null}
              <dt>{t("fv/events:common.startTime")}</dt>
              <dd className={styles.mono}>
                {formatTimestamp(selectedItem.startTime, {
                  timeZone,
                  timeFormat,
                  locale: i18n.language,
                  includeDate: !isSameDayInTimeZone(
                    selectedItem.startTime,
                    Date.now() / 1000,
                    timeZone,
                  ),
                })}
              </dd>
              <dt>{t("fv/events:common.duration")}</dt>
              <dd className={styles.mono}>
                {selectedItem.endTime !== null
                  ? formatDurationCompact(
                      selectedItem.endTime - selectedItem.startTime,
                      t,
                    )
                  : t("fv/events:common.inProgress")}
              </dd>
              {selectedItem.topScore != null ? (
                <>
                  <dt>{t("fv/events:common.confidence")}</dt>
                  <dd className={styles.mono}>
                    {Math.round(selectedItem.topScore * 100)}%
                  </dd>
                </>
              ) : null}
              {selectedItem.subLabel ? (
                <>
                  <dt>{t("fv/events:library.faces.registeredHeading")}</dt>
                  <dd>{selectedItem.subLabel}</dd>
                </>
              ) : null}
              {selectedItem.plate ? (
                <>
                  <dt>{t("fv/common:sections.library.plates")}</dt>
                  <dd className={styles.mono}>{selectedItem.plate}</dd>
                </>
              ) : null}
            </dl>

            <section className={styles.infoHead}>
              <h3>{t("fv/events:review.lifecycle.title")}</h3>
              {timelineSteps.length === 0 ? (
                <p className={styles.description}>
                  {t("fv/events:review.lifecycle.empty")}
                </p>
              ) : (
                <ol className={styles.lifecycleList}>
                  {timelineSteps.map((step, idx) => {
                    const stepLabel = formatTimelineStepLabel(
                      step,
                      t,
                      objectLabel,
                    );
                    const timeStr = formatTimeHms(step.timestamp, {
                      timeZone,
                      timeFormat,
                    });
                    return (
                      <li key={`${step.source_id}-${step.timestamp}-${idx}`}>
                        <button
                          type="button"
                          className={styles.lifecycleStep}
                          aria-current={
                            idx === currentStepIndex ? "step" : undefined
                          }
                          aria-label={t(
                            "fv/events:review.lifecycle.jumpToStep",
                            { step: stepLabel, time: timeStr },
                          )}
                          onClick={() => {
                            seekTo(step.timestamp);
                            setPlaying(true);
                          }}
                        >
                          <ScanSearch
                            size={14}
                            strokeWidth={1.75}
                            aria-hidden
                          />
                          <span className={styles.lifecycleLabel}>
                            {stepLabel}
                          </span>
                          <span className={styles.mono}>{timeStr}</span>
                        </button>
                      </li>
                    );
                  })}
                </ol>
              )}
            </section>
          </>
        ) : null}
      </aside>

      <Dialog
        open={linkDialogUrl !== null}
        title={t("fv/events:common.linkDialogTitle")}
        size="confirm"
        onClose={() => setLinkDialogUrl(null)}
        footer={
          <button
            type="button"
            className={`${controls.button} ${controls.primary}`}
            onClick={() => setLinkDialogUrl(null)}
          >
            {t("fv/common:actions.close")}
          </button>
        }
      >
        <div className={styles.fieldGroup}>
          <label className={styles.fieldLabel} htmlFor="desk-copy-link">
            {t("fv/events:common.linkFieldLabel")}
          </label>
          <input
            id="desk-copy-link"
            className={`${styles.fieldInput} ${styles.mono}`}
            readOnly
            value={linkDialogUrl ?? ""}
            onFocus={(e) => e.currentTarget.select()}
          />
        </div>
      </Dialog>
    </div>
  );
}

/** Shared thumbnail helper for list rows inside EventDesk. */
export function DeskThumbnail({
  src,
  alt = "",
  durationSeconds,
  inProgress = false,
}: {
  src: string;
  alt?: string;
  durationSeconds?: number | null;
  inProgress?: boolean;
}) {
  const { t } = useTranslation(["fv/events"]);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setFailed(false);
  }, [src]);

  return (
    <span className={styles.thumbWrap}>
      {src && !failed ? (
        <img
          src={src}
          alt={alt}
          className={styles.thumbImg}
          loading="lazy"
          onError={() => setFailed(true)}
        />
      ) : (
        <span className={styles.thumbFallback}>
          <ImageOff size={18} strokeWidth={1.75} aria-hidden />
        </span>
      )}
      {inProgress ? (
        <span className={styles.durBadge}>
          {t("fv/events:common.inProgress")}
        </span>
      ) : durationSeconds != null && durationSeconds >= 0 ? (
        <span className={styles.durBadge}>
          {formatDurationCompact(durationSeconds, t)}
        </span>
      ) : null}
    </span>
  );
}
