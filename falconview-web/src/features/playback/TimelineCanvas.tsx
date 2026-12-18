/**
 * 3-track horizontal timeline canvas on opaque --surface-1 dock:
 * - Track 1: Events (alerts full-height in --tl-alert, detections half-height in --tl-detection)
 * - Track 2: Motion activity density (--tl-motion) with inline retry overlay on load failure
 * - Track 3: Continuous recordings (--tl-recorded) + 45deg gap hatch
 * Supports pan drag, wheel zoom, hover thumbnail preview, accessible role="slider"
 * playhead, and draggable range export selection handles.
 */
import { RotateCw } from "lucide-react";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { useTranslation } from "react-i18next";
import { reviewThumbnailUrl } from "@/api/media";
import type { Recording } from "@/kernel/types/recording";
import { useUiStore } from "@/state/uiStore";
import {
  onCssColorEnvironmentChange,
  resolveCssColor,
  resolveCssFont,
} from "@/util/cssColor";
import { mergeRecordingIntervals } from "./playbackApi";
import { formatTimeHms, type TimeFormatSetting } from "./timeFormat";
import type {
  MotionActivityPoint,
  ReviewSegment,
  TimelineLayerKey,
} from "./types";
import { ZOOM_SPANS_SECONDS } from "./wallClockStore";
import styles from "./Playback.module.css";

type TimelineCanvasProps = {
  t: number;
  zoomLevel: number;
  visibleCameras: readonly string[];
  cameraLabel: (camera: string) => string;
  anchorCamera: string | null;
  layers: Record<TimelineLayerKey, boolean>;
  splitTracks: boolean;
  events: readonly ReviewSegment[];
  motionPoints: readonly MotionActivityPoint[];
  motionError: boolean;
  onRetryMotion: () => void;
  recordingsByCamera: Readonly<Record<string, readonly Recording[]>>;
  motionSearchMarks: readonly number[];
  selection: { active: boolean; start: number | null; end: number | null };
  timeZone?: string;
  timeFormat?: TimeFormatSetting;
  onSeek: (timestamp: number, scrubbing?: boolean) => void;
  onStepZoom: (delta: -1 | 1) => void;
  onSelectionRangeChange: (start: number, end: number) => void;
};

type HoverInfo = {
  clientX: number;
  clientY: number;
  time: number;
  thumbUrl: string | null;
  caption: string;
};

function formatHm(epochSeconds: number, timeZone?: string): string {
  const d = new Date(epochSeconds * 1000);
  try {
    return new Intl.DateTimeFormat("en-GB", {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
      ...(timeZone ? { timeZone } : {}),
    }).format(d);
  } catch {
    const pad = (n: number) => String(n).padStart(2, "0");
    return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }
}

function tickStepForSpan(span: number): number {
  if (span >= 86400) return 7200;
  if (span >= 43200) return 3600;
  if (span >= 21600) return 1800;
  if (span >= 3600) return 600;
  if (span >= 900) return 120;
  if (span >= 300) return 60;
  return 10;
}

const RULER_H = 22;
const EVENTS_H = 26;
const MOTION_H = 24;
const REC_H = 14;
const ROW_STRIDE = EVENTS_H + MOTION_H + REC_H + 10;

export function TimelineCanvas({
  t: clockTime,
  zoomLevel,
  visibleCameras,
  cameraLabel,
  anchorCamera,
  layers,
  splitTracks,
  events,
  motionPoints,
  motionError,
  onRetryMotion,
  recordingsByCamera,
  motionSearchMarks,
  selection,
  timeZone,
  timeFormat,
  onSeek,
  onStepZoom,
  onSelectionRangeChange,
}: TimelineCanvasProps) {
  const { t } = useTranslation(["fv/live", "fv/common"]);
  const resolvedScheme = useUiStore((s) => s.resolvedScheme);

  const scrollRef = useRef<HTMLDivElement | null>(null);
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [width, setWidth] = useState(800);
  const [panning, setPanning] = useState(false);
  const [hoverInfo, setHoverInfo] = useState<HoverInfo | null>(null);

  const spanSeconds = ZOOM_SPANS_SECONDS[zoomLevel] ?? ZOOM_SPANS_SECONDS[3];
  const labelGutterWidth = splitTracks ? 88 : 0;
  const plotWidth = Math.max(200, width - labelGutterWidth);
  const pxPerSec = plotWidth / spanSeconds;
  const viewStart = clockTime - spanSeconds / 2;
  const viewEnd = clockTime + spanSeconds / 2;

  const activeCameras = useMemo(
    () => (anchorCamera ? [anchorCamera] : [...visibleCameras]),
    [anchorCamera, visibleCameras],
  );

  const rowList = useMemo(
    () => (splitTracks ? activeCameras : ["__merged__"]),
    [activeCameras, splitTracks],
  );

  const totalHeight = RULER_H + rowList.length * ROW_STRIDE + 8;

  useEffect(() => {
    const wrap = wrapRef.current;
    if (!wrap) return;
    const measure = () => {
      const rect = wrap.getBoundingClientRect();
      if (rect.width > 0) setWidth(rect.width);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(wrap);
    return () => observer.disconnect();
  }, []);

  const timeToX = useCallback(
    (time: number) => labelGutterWidth + (time - viewStart) * pxPerSec,
    [labelGutterWidth, pxPerSec, viewStart],
  );

  const xToTime = useCallback(
    (clientX: number) => {
      const wrap = wrapRef.current;
      if (!wrap) return clockTime;
      const rect = wrap.getBoundingClientRect();
      const localX = clientX - rect.left - labelGutterWidth;
      return viewStart + localX / Math.max(0.0001, pxPerSec);
    },
    [clockTime, labelGutterWidth, pxPerSec, viewStart],
  );

  // Canvas text does not reflow when a web font arrives and canvas colors do
  // not follow a contrast change, so both bump a counter that forces a redraw.
  const [paintEpoch, setPaintEpoch] = useState(0);
  useEffect(() => {
    let alive = true;
    const repaint = () => {
      if (alive) setPaintEpoch((n) => n + 1);
    };
    void document.fonts?.ready.then(repaint);
    const offEnv = onCssColorEnvironmentChange(repaint);
    return () => {
      alive = false;
      offEnv();
    };
  }, []);

  // Render canvas tracks
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.max(1, Math.round(width * dpr));
    canvas.height = Math.max(1, Math.round(totalHeight * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const isDark = resolvedScheme === "dark";
    const colTextSecondary = resolveCssColor(
      "--text-secondary",
      isDark ? "#9aa3af" : "#5b6472",
      canvas,
      resolvedScheme,
    );
    const colBorder = resolveCssColor(
      "--border-hairline",
      isDark ? "#ffffff14" : "#0f172a1a",
      canvas,
      resolvedScheme,
    );
    const colSurface2 = resolveCssColor(
      "--surface-2",
      isDark ? "#181c23" : "#eceff3",
      canvas,
      resolvedScheme,
    );
    const colRecorded = resolveCssColor(
      "--tl-recorded",
      isDark ? "#5c6778" : "#858f9e",
      canvas,
      resolvedScheme,
    );
    const colMotion = resolveCssColor(
      "--tl-motion",
      isDark ? "#8c96a4" : "#5b6472",
      canvas,
      resolvedScheme,
    );
    const colAlert = resolveCssColor(
      "--tl-alert",
      isDark ? "#f5a524" : "#b26a00",
      canvas,
      resolvedScheme,
    );
    const colDetection = resolveCssColor(
      "--tl-detection",
      isDark ? "#38bdf8" : "#0a7caf",
      canvas,
      resolvedScheme,
    );
    const colAccent = resolveCssColor(
      "--accent",
      isDark ? "#5e9beb" : "#1d64d8",
      canvas,
      resolvedScheme,
    );
    const colSelection = resolveCssColor(
      "--tl-selection",
      isDark ? "#5e9beb33" : "#1d64d826",
      canvas,
      resolvedScheme,
    );
    const monoFont = resolveCssFont("--font-mono", "monospace", canvas);
    const uiFont = resolveCssFont("--font-ui", "sans-serif", canvas);

    ctx.clearRect(0, 0, width, totalHeight);

    // Ruler ticks
    ctx.fillStyle = colTextSecondary;
    ctx.strokeStyle = colBorder;
    ctx.lineWidth = 1;
    ctx.font = `11px ${monoFont}`;
    const step = tickStepForSpan(spanSeconds);
    const firstTick = Math.ceil(viewStart / step) * step;
    for (let tick = firstTick; tick <= viewEnd; tick += step) {
      const x = Math.round(timeToX(tick)) + 0.5;
      if (x < labelGutterWidth || x > width) continue;
      ctx.beginPath();
      ctx.moveTo(x, 14);
      ctx.lineTo(x, RULER_H);
      ctx.stroke();
      ctx.fillText(formatHm(tick, timeZone), x + 4, 13);
    }

    // Future shading
    const nowSec = Date.now() / 1000;
    if (viewEnd > nowSec) {
      const nowX = Math.max(labelGutterWidth, timeToX(nowSec));
      ctx.fillStyle = colSurface2;
      ctx.globalAlpha = 0.55;
      ctx.fillRect(nowX, RULER_H, width - nowX, totalHeight - RULER_H);
      ctx.globalAlpha = 1;
    }

    // Track rows
    rowList.forEach((rowKey, idx) => {
      const top = RULER_H + idx * ROW_STRIDE;
      const cams = rowKey === "__merged__" ? activeCameras : [rowKey];

      if (splitTracks) {
        ctx.fillStyle = colTextSecondary;
        ctx.font = `11px ${uiFont}`;
        ctx.fillText(cameraLabel(rowKey).slice(0, 12), 8, top + 20);
      }

      const eventsTop = top + 2;
      const motionTop = eventsTop + EVENTS_H + 2;
      const recTop = motionTop + MOTION_H + 2;

      // Track baselines
      ctx.fillStyle = colSurface2;
      ctx.fillRect(labelGutterWidth, recTop, plotWidth, REC_H);

      // Diagonal 45deg gap hatch inside continuous recording track
      ctx.strokeStyle = colBorder;
      ctx.beginPath();
      for (let hx = labelGutterWidth - REC_H; hx < width + REC_H; hx += 8) {
        ctx.moveTo(hx, recTop + REC_H);
        ctx.lineTo(hx + REC_H, recTop);
      }
      ctx.stroke();

      // Solid recorded segments
      const rowRecordings = cams.flatMap((c) => recordingsByCamera[c] ?? []);
      const intervals = mergeRecordingIntervals(rowRecordings);
      ctx.fillStyle = colRecorded;
      for (const [rStart, rEnd] of intervals) {
        if (rEnd < viewStart || rStart > viewEnd) continue;
        const sx = Math.max(labelGutterWidth, timeToX(rStart));
        const ex = Math.min(width, timeToX(rEnd));
        if (ex > sx) {
          ctx.fillRect(sx, recTop + 2, Math.max(2, ex - sx), REC_H - 4);
        }
      }

      // Motion activity bars
      if (layers.motion) {
        const rowMotion = motionPoints.filter((m) => cams.includes(m.camera));
        ctx.fillStyle = colMotion;
        const maxVal = Math.max(1, ...rowMotion.map((m) => m.motion || 0));
        for (const pt of rowMotion) {
          if (pt.start_time < viewStart || pt.start_time > viewEnd) continue;
          const x = timeToX(pt.start_time);
          if (x < labelGutterWidth) continue;
          const h = Math.max(
            2,
            Math.round(((pt.motion || 0) / maxVal) * (MOTION_H - 4)),
          );
          ctx.fillRect(
            x,
            motionTop + MOTION_H - h,
            Math.max(2, pxPerSec * 8),
            h,
          );
        }
      }

      // Event bars
      for (const ev of events) {
        if (!cams.includes(ev.camera)) continue;
        if (ev.severity === "alert" && !layers.alert) continue;
        if (ev.severity === "detection" && !layers.detection) continue;
        const evEnd = ev.end_time ?? ev.start_time + 15;
        if (evEnd < viewStart || ev.start_time > viewEnd) continue;
        const sx = Math.max(labelGutterWidth, timeToX(ev.start_time));
        const ex = Math.min(width, timeToX(evEnd));
        const isAlert = ev.severity === "alert";
        ctx.fillStyle = isAlert ? colAlert : colDetection;
        const barH = isAlert ? EVENTS_H - 2 : Math.round((EVENTS_H - 2) * 0.55);
        const barY = eventsTop + EVENTS_H - barH;
        ctx.fillRect(sx, barY, Math.max(4, ex - sx), barH);
      }

      // Motion search hit markers
      ctx.fillStyle = colAccent;
      for (const mark of motionSearchMarks) {
        if (mark < viewStart || mark > viewEnd) continue;
        const mx = timeToX(mark);
        if (mx < labelGutterWidth) continue;
        ctx.beginPath();
        ctx.moveTo(mx, eventsTop);
        ctx.lineTo(mx + 5, eventsTop + 6);
        ctx.lineTo(mx, eventsTop + 12);
        ctx.lineTo(mx - 5, eventsTop + 6);
        ctx.closePath();
        ctx.fill();
      }
    });

    // Selection overlay rectangle
    if (
      selection.active &&
      selection.start !== null &&
      selection.end !== null
    ) {
      const sx = Math.max(labelGutterWidth, timeToX(selection.start));
      const ex = Math.min(width, timeToX(selection.end));
      if (ex > sx) {
        ctx.fillStyle = colSelection;
        ctx.fillRect(sx, RULER_H, ex - sx, totalHeight - RULER_H);
      }
    }
  }, [
    activeCameras,
    cameraLabel,
    events,
    labelGutterWidth,
    layers.alert,
    layers.detection,
    layers.motion,
    motionPoints,
    motionSearchMarks,
    paintEpoch,
    plotWidth,
    pxPerSec,
    recordingsByCamera,
    resolvedScheme,
    rowList,
    selection.active,
    selection.end,
    selection.start,
    spanSeconds,
    splitTracks,
    timeToX,
    timeZone,
    totalHeight,
    viewEnd,
    viewStart,
    width,
  ]);

  // Pointer drag pan / click seek
  const panDragRef = useRef<{
    startX: number;
    startT: number;
    moved: boolean;
  } | null>(null);

  const handleWrapPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    const target = event.target as HTMLElement;
    if (target.closest("[data-handle]")) return;
    event.preventDefault();
    panDragRef.current = {
      startX: event.clientX,
      startT: clockTime,
      moved: false,
    };
    setPanning(true);
    if (typeof event.currentTarget.setPointerCapture === "function") {
      try {
        event.currentTarget.setPointerCapture(event.pointerId);
      } catch {
        // Synthetic events ignore capture
      }
    }
  };

  const handleWrapPointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    const pan = panDragRef.current;
    if (pan) {
      const dx = event.clientX - pan.startX;
      if (!pan.moved && Math.abs(dx) >= 4) {
        pan.moved = true;
      }
      if (pan.moved) {
        const nextT = pan.startT - dx / Math.max(0.0001, pxPerSec);
        onSeek(nextT, true);
      }
      return;
    }

    // Hover preview metadata
    const hTime = xToTime(event.clientX);
    const nowSec = Date.now() / 1000;
    const nearEvent = events.find(
      (ev) =>
        ev.start_time <= hTime + 15 &&
        (ev.end_time ?? ev.start_time + 15) >= hTime - 15 &&
        activeCameras.includes(ev.camera),
    );
    const allRecs = activeCameras.flatMap((c) => recordingsByCamera[c] ?? []);
    const hasRec = allRecs.some(
      (r) => r.start_time <= hTime && r.end_time >= hTime,
    );
    let caption = formatTimeHms(hTime, { timeZone, timeFormat });
    if (hTime > nowSec) {
      caption = `${caption} ${t("playback.notReached")}`;
    } else if (!hasRec) {
      caption = `${caption} ${t("playback.noPreview")}`;
    } else if (nearEvent?.data?.objects?.[0]) {
      caption = `${caption} ${nearEvent.data.objects[0]}`;
    }
    setHoverInfo({
      clientX: event.clientX,
      clientY: event.clientY,
      time: hTime,
      thumbUrl: nearEvent?.thumb_path
        ? reviewThumbnailUrl(nearEvent.thumb_path)
        : null,
      caption,
    });
  };

  const handleWrapPointerUp = (event: ReactPointerEvent<HTMLDivElement>) => {
    const pan = panDragRef.current;
    panDragRef.current = null;
    setPanning(false);
    if (!pan) return;
    if (pan.moved) {
      const dx = event.clientX - pan.startX;
      onSeek(pan.startT - dx / Math.max(0.0001, pxPerSec), false);
    } else {
      onSeek(xToTime(event.clientX), false);
    }
  };

  // Attach non-passive native wheel listener so zoom scrolling never scrolls the outer page
  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const onWheel = (event: WheelEvent) => {
      if (Math.abs(event.deltaY) >= Math.abs(event.deltaX) && !event.shiftKey) {
        event.preventDefault();
        onStepZoom(event.deltaY < 0 ? 1 : -1);
      } else {
        const deltaPx =
          Math.abs(event.deltaX) > Math.abs(event.deltaY)
            ? event.deltaX
            : event.deltaY;
        onSeek(clockTime + deltaPx / Math.max(0.0001, pxPerSec), false);
      }
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [clockTime, onSeek, onStepZoom, pxPerSec]);

  const startHandleDrag = (
    which: "start" | "end",
    event: ReactPointerEvent<HTMLDivElement>,
  ) => {
    event.stopPropagation();
    event.preventDefault();
    const move = (ev: PointerEvent) => {
      const targetTime = xToTime(ev.clientX);
      const curStart = selection.start ?? clockTime - 30;
      const curEnd = selection.end ?? clockTime + 30;
      if (which === "start") {
        onSelectionRangeChange(Math.min(targetTime, curEnd - 1), curEnd);
      } else {
        onSelectionRangeChange(curStart, Math.max(targetTime, curStart + 1));
      }
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up, { once: true });
  };

  const handlePlayheadKey = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    const step = event.shiftKey ? 30 : 5;
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      onSeek(clockTime - step, false);
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      onSeek(clockTime + step, false);
    }
  };

  const handleRangeKey = (
    which: "start" | "end",
    event: ReactKeyboardEvent<HTMLDivElement>,
  ) => {
    if (selection.start === null || selection.end === null) return;
    const step = event.shiftKey ? 15 : 1;
    let delta = 0;
    if (event.key === "ArrowLeft") delta = -step;
    else if (event.key === "ArrowRight") delta = step;
    if (delta === 0) return;
    event.preventDefault();
    if (which === "start") {
      onSelectionRangeChange(
        Math.min(selection.start + delta, selection.end - 1),
        selection.end,
      );
    } else {
      onSelectionRangeChange(
        selection.start,
        Math.max(selection.end + delta, selection.start + 1),
      );
    }
  };

  const playheadX = timeToX(clockTime);
  const startHandleX =
    selection.active && selection.start !== null
      ? timeToX(selection.start)
      : null;
  const endHandleX =
    selection.active && selection.end !== null ? timeToX(selection.end) : null;

  const playheadFormatted = formatTimeHms(clockTime, { timeZone, timeFormat });
  const rangeStartFormatted =
    selection.start !== null
      ? formatTimeHms(selection.start, { timeZone, timeFormat })
      : "";
  const rangeEndFormatted =
    selection.end !== null
      ? formatTimeHms(selection.end, { timeZone, timeFormat })
      : "";

  return (
    <div
      ref={scrollRef}
      className={styles.tlScroll}
      aria-label={t("playback.timelineAria")}
    >
      <div
        ref={wrapRef}
        className={[
          styles.tlWrap,
          panning && styles.tlWrapPanning,
          selection.active && styles.tlWrapSelecting,
        ]
          .filter(Boolean)
          .join(" ")}
        style={{ height: `${totalHeight}px` }}
        data-testid="timeline-canvas-wrap"
        onPointerDown={handleWrapPointerDown}
        onPointerMove={handleWrapPointerMove}
        onPointerUp={handleWrapPointerUp}
        onPointerLeave={() => setHoverInfo(null)}
        onPointerCancel={() => {
          panDragRef.current = null;
          setPanning(false);
        }}
      >
        <canvas
          ref={canvasRef}
          className={styles.tlCanvas}
          style={{ height: `${totalHeight}px` }}
        />

        {motionError && (
          <div
            className={styles.tlRetry}
            style={{ top: `${RULER_H + EVENTS_H + 2}px` }}
            role="status"
          >
            <span>{t("playback.motionFailed")}</span>
            <button
              type="button"
              className={styles.chipBtn}
              onClick={(e) => {
                e.stopPropagation();
                onRetryMotion();
              }}
            >
              <RotateCw size={12} aria-hidden="true" />
              <span>{t("fv/common:actions.retry")}</span>
            </button>
          </div>
        )}

        <div
          className={styles.tlPlayhead}
          style={{ left: `${playheadX}px` }}
          role="slider"
          tabIndex={0}
          aria-label={t("playback.playheadAria")}
          aria-valuemin={Math.floor(viewStart)}
          aria-valuemax={Math.floor(viewEnd)}
          aria-valuenow={Math.floor(clockTime)}
          aria-valuetext={playheadFormatted}
          onKeyDown={handlePlayheadKey}
        >
          <span className={styles.tlPlayheadBadge}>{playheadFormatted}</span>
        </div>

        {startHandleX !== null && selection.start !== null && (
          <div
            data-handle="start"
            className={styles.tlHandle}
            style={{ left: `${startHandleX}px` }}
            role="slider"
            tabIndex={0}
            aria-label={t("playback.rangeStartAria")}
            aria-valuemin={Math.floor(viewStart)}
            aria-valuemax={Math.floor(selection.end ?? viewEnd)}
            aria-valuenow={Math.floor(selection.start)}
            aria-valuetext={rangeStartFormatted}
            onPointerDown={(e) => startHandleDrag("start", e)}
            onKeyDown={(e) => handleRangeKey("start", e)}
          />
        )}

        {endHandleX !== null && selection.end !== null && (
          <div
            data-handle="end"
            className={styles.tlHandle}
            style={{ left: `${endHandleX}px` }}
            role="slider"
            tabIndex={0}
            aria-label={t("playback.rangeEndAria")}
            aria-valuemin={Math.floor(selection.start ?? viewStart)}
            aria-valuemax={Math.floor(viewEnd)}
            aria-valuenow={Math.floor(selection.end)}
            aria-valuetext={rangeEndFormatted}
            onPointerDown={(e) => startHandleDrag("end", e)}
            onKeyDown={(e) => handleRangeKey("end", e)}
          />
        )}

        {hoverInfo && !panning && (
          <div
            className={styles.tlPreviewPop}
            style={{
              left: `${Math.max(8, Math.min(hoverInfo.clientX - 104, (typeof window !== "undefined" ? window.innerWidth : 1024) - 220))}px`,
              top: `${Math.max(8, hoverInfo.clientY - 148)}px`,
            }}
          >
            {hoverInfo.thumbUrl && (
              <img
                className={styles.tlPreviewThumb}
                src={hoverInfo.thumbUrl}
                alt={hoverInfo.caption}
              />
            )}
            <div className={styles.tlPreviewMeta}>
              <span className="mono">{hoverInfo.caption}</span>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
