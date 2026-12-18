/**
 * Unified Live Wall & Shared-Clock Playback workspace rendered by `/` (multi-cam)
 * and `/live/:camera` (solo detail). Handles wall packing, camera groups, drag-swap
 * and keyboard reorder, Organize Cameras, saved presets + shareable URL state,
 * tour rotation, Liquid Glass blur budget (<= 3 overlays), fullscreen fallback,
 * WS-backed solo PTZ/instant switches, 3-track TimelineDock, and EventInspector.
 */
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { useNavigate, useSearchParams } from "react-router-dom";
import useSWR from "swr";
import { REPLAY_CAMERA_PREFIX } from "@/auth/types";
import { useAuth } from "@/auth/useAuth";
import { useToast } from "@/components/toastContext";
import type { Recording } from "@/kernel/types/recording";
import { onShellChromeChange } from "@/shell/chrome";
import { isEditableTarget } from "@/shell/palette";
import { useTopbarSlot } from "@/shell/topbarSlot";
import { useUiStore } from "@/state/uiStore";
import { EventInspector } from "../playback/EventInspector";
import { PlaybackTile } from "../playback/PlaybackTile";
import { TimelineDock } from "../playback/TimelineDock";
import { fetchReviewEvents } from "../playback/playbackApi";
import { dayStartInTimeZone } from "../playback/timeFormat";
import type { ReviewSegment } from "../playback/types";
import {
  EVENT_LEAD_SECONDS,
  findAdjacentEvent,
  useWallClockStore,
  useWallClockTicker,
} from "../playback/wallClockStore";
import { BirdseyeTile } from "./BirdseyeTile";
import { LiveTile } from "./LiveTile";
import { LiveToolbar } from "./LiveToolbar";
import { OrganizeCamerasDialog } from "./OrganizeCamerasDialog";
import {
  DEFAULT_WALL_GAP,
  FULLSCREEN_WALL_GAP,
  mergeCameraOrder,
  moveCameraByStep,
  packWall,
  paginateCameras,
  resolveAccessibleGroups,
  resolveBigSetForPage,
  resolveVisibleCameras,
  swapCameraOrder,
} from "./packing";
import {
  buildWallSearchParams,
  parseWallSearchParams,
  readStoredOrder,
  readStoredPresets,
  readStreamPrefs,
  safeLocalStorage,
  writeStoredOrder,
  writeStoredPresets,
  writeStreamPrefs,
} from "./persistence";
import type {
  CameraPtzInfo,
  LiveProtocolSetting,
  StreamQualitySetting,
  TileStreamPreference,
  WallLayout,
  WallPreset,
} from "./types";
import { usePtzCommand } from "./wsHooks";
import styles from "./LiveWallView.module.css";

type LiveWallViewProps = {
  soloCamera?: string | null;
};

type DragState = {
  camera: string;
  startX: number;
  startY: number;
  x: number;
  y: number;
  active: boolean;
  targetCamera: string | null;
};

/** Lower bound for the wall's available height, in CSS pixels. */
const WALL_MIN_AVAIL_H = 220;
/** Gap between the wall grid and the timeline dock (.wallBox gap). */
const WALL_DOCK_GAP = 8;
/** Breathing room kept below the dock at the bottom of the viewport. */
const WALL_BOTTOM_PAD = 12;

export function LiveWallView({ soloCamera = null }: LiveWallViewProps) {
  const { t } = useTranslation(["fv/live", "fv/common"]);
  const toast = useToast();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const topbarSlot = useTopbarSlot();

  const { allowedCameras, canAccessCamera, cameraLabel, isAdmin, config } =
    useAuth();
  const reducedBlur = useUiStore((s) => s.reducedVideoBlur);
  const setReducedBlur = useUiStore((s) => s.setReducedVideoBlur);

  const isSolo = Boolean(soloCamera);
  const storage = useMemo(() => safeLocalStorage(), []);

  // Derive config-defined default camera order merged with local custom order
  const serverOrderedCameras = useMemo(() => {
    const camCfg = config?.cameras ?? {};
    return [...allowedCameras].sort((a, b) => {
      const oa = camCfg[a]?.ui?.order ?? Number.MAX_SAFE_INTEGER;
      const ob = camCfg[b]?.ui?.order ?? Number.MAX_SAFE_INTEGER;
      return oa - ob || allowedCameras.indexOf(a) - allowedCameras.indexOf(b);
    });
  }, [allowedCameras, config?.cameras]);

  const [customOrder, setCustomOrder] = useState<string[]>(() =>
    readStoredOrder(storage),
  );
  const orderedCameras = useMemo(
    () => mergeCameraOrder(serverOrderedCameras, customOrder),
    [customOrder, serverOrderedCameras],
  );

  const groups = useMemo(
    () => resolveAccessibleGroups(orderedCameras, config?.camera_groups),
    [config?.camera_groups, orderedCameras],
  );

  // Wall layout & grouping state
  const [activeGroup, setActiveGroup] = useState<string>("all");
  const [layout, setLayout] = useState<WallLayout>("auto");
  const [page, setPage] = useState<number>(0);
  const [bigSet, setBigSet] = useState<Set<string>>(() => new Set());
  const [presets, setPresets] = useState<WallPreset[]>(() =>
    readStoredPresets(storage),
  );
  const [streamPrefs, setStreamPrefs] = useState<
    Record<string, TileStreamPreference>
  >(() => readStreamPrefs(storage));

  const [organizeOpen, setOrganizeOpen] = useState(false);
  const [inspectorOpen, setInspectorOpen] = useState(() => Boolean(soloCamera));
  const inspectorBeforeFsRef = useRef(false);

  // Fullscreen & 3s idle HUD timer
  const wallBoxRef = useRef<HTMLDivElement | null>(null);
  const wallGridWrapRef = useRef<HTMLDivElement | null>(null);
  const dockWrapRef = useRef<HTMLDivElement | null>(null);
  const [fullscreen, setFullscreen] = useState(false);
  const [fsIdle, setFsIdle] = useState(false);
  const fsTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(
    undefined,
  );

  // Tour rotation
  const [rotationInterval, setRotationInterval] = useState(0);
  const [rotationRemaining, setRotationRemaining] = useState(0);
  const [interactionPaused, setInteractionPaused] = useState(false);
  const interactionPauseTimerRef = useRef<
    ReturnType<typeof setTimeout> | undefined
  >(undefined);

  // Shared WallClock
  const mode = useWallClockStore((s) => s.mode);
  const clockTime = useWallClockStore((s) => s.t);
  const playing = useWallClockStore((s) => s.playing);
  const rate = useWallClockStore((s) => s.rate);
  const scrubbing = useWallClockStore((s) => s.scrubbing);
  const anchorCamera = useWallClockStore((s) => s.anchorCamera);
  const layers = useWallClockStore((s) => s.layers);
  const enterRecorded = useWallClockStore((s) => s.enterRecorded);
  const enterLive = useWallClockStore((s) => s.enterLive);
  const seek = useWallClockStore((s) => s.seek);
  const togglePlaying = useWallClockStore((s) => s.togglePlaying);
  const stepRate = useWallClockStore((s) => s.stepRate);
  const setAnchorCamera = useWallClockStore((s) => s.setAnchorCamera);
  const stepZoom = useWallClockStore((s) => s.stepZoom);
  const markInPoint = useWallClockStore((s) => s.markInPoint);
  const markOutPoint = useWallClockStore((s) => s.markOutPoint);

  // Solo Motion Search + PTZ + Two-Way Talk state
  const [motionSearchOpen, setMotionSearchOpen] = useState(false);
  const [motionSearchPoints, setMotionSearchPoints] = useState<number[][]>([]);
  const [micEnabled, setMicEnabled] = useState(false);
  const [clickMoveActive, setClickMoveActive] = useState(false);

  const { data: ptzInfo = null } = useSWR<CameraPtzInfo>(
    soloCamera ? `${encodeURIComponent(soloCamera)}/ptz/info` : null,
    { revalidateOnFocus: false, shouldRetryOnError: false },
  );

  // Apply URL query parameters when arriving on the view or changing solo camera
  const initialQueryAppliedRef = useRef<string | null>(null);
  const queryKey = `${soloCamera ?? "__wall__"}|${searchParams.toString()}`;
  useEffect(() => {
    const soloTag = soloCamera ?? "__wall__";
    if (initialQueryAppliedRef.current === soloTag) return;
    initialQueryAppliedRef.current = soloTag;

    const parsed = parseWallSearchParams(searchParams, {
      allowedCameras,
      availableGroups: groups.map((g) => g.id),
    });

    if (parsed.group) setActiveGroup(parsed.group);
    if (parsed.layout) setLayout(parsed.layout);
    if (parsed.big) setBigSet(new Set(parsed.big));
    if (parsed.anchor) setAnchorCamera(parsed.anchor);
    if (parsed.mode === "rec") {
      enterRecorded(parsed.t, Boolean(parsed.play));
      if (soloCamera && parsed.motionSearch) {
        setMotionSearchOpen(true);
      }
    } else if (parsed.mode === "live") {
      enterLive();
    } else if (!soloCamera && useWallClockStore.getState().anchorCamera) {
      setAnchorCamera(null);
    }
    setInspectorOpen(Boolean(soloCamera));
  }, [
    allowedCameras,
    enterLive,
    enterRecorded,
    groups,
    queryKey,
    searchParams,
    setAnchorCamera,
    soloCamera,
  ]);

  // Keep valid group if authorized groups change
  const resolvedGroup = useMemo(
    () =>
      groups.some((g) => g.id === activeGroup)
        ? activeGroup
        : (groups[0]?.id ?? "all"),
    [activeGroup, groups],
  );

  // Visible cameras on this view / current page
  const groupCameras = useMemo(
    () =>
      soloCamera
        ? [soloCamera]
        : resolveVisibleCameras(orderedCameras, resolvedGroup, groups),
    [groups, orderedCameras, resolvedGroup, soloCamera],
  );

  const paginated = useMemo(
    () =>
      soloCamera
        ? { page: 0, totalPages: 1, items: [soloCamera] }
        : paginateCameras(groupCameras, layout, page),
    [groupCameras, layout, page, soloCamera],
  );
  const visiblePageCameras = paginated.items;

  // Measure the wall for packWall(). The available height is the single
  // source of truth for both the column choice (JS) and the width clamp (CSS,
  // via --wall-avail-h): viewport below the wall minus the dock's real height,
  // so banners, a wrapped top bar and split timeline tracks are all counted
  // (shell chrome changes are announced by AppShell, see shell/chrome.ts).
  const [boxSize, setBoxSize] = useState({ width: 960, height: 540 });
  useEffect(() => {
    const el = wallGridWrapRef.current;
    if (!el) return;
    const measure = () => {
      const rect = el.getBoundingClientRect();
      if (rect.width <= 0) return;
      const dockH = dockWrapRef.current?.getBoundingClientRect().height ?? 0;
      // The fullscreen box is fixed, so its offsets are already viewport ones.
      const top = fullscreen ? rect.top : rect.top + window.scrollY;
      const availH = Math.max(
        WALL_MIN_AVAIL_H,
        Math.round(
          window.innerHeight - top - dockH - WALL_DOCK_GAP - WALL_BOTTOM_PAD,
        ),
      );
      setBoxSize((prev) =>
        prev.width === rect.width && prev.height === availH
          ? prev
          : { width: rect.width, height: availH },
      );
    };
    measure();
    window.addEventListener("resize", measure);
    // A banner appearing or the top bar wrapping moves the wall down without
    // resizing it, so the shell chrome change has to trigger a remeasure too.
    const offChrome = onShellChromeChange(measure);
    const observer =
      typeof ResizeObserver === "undefined"
        ? null
        : new ResizeObserver(measure);
    observer?.observe(el);
    if (dockWrapRef.current) observer?.observe(dockWrapRef.current);
    return () => {
      observer?.disconnect();
      offChrome();
      window.removeEventListener("resize", measure);
    };
  }, [fullscreen, inspectorOpen, mode]);

  const effectiveBigSet = useMemo(() => {
    const set = resolveBigSetForPage(visiblePageCameras, bigSet);
    if (layout === "1+5" && visiblePageCameras.length > 1 && set.size === 0) {
      set.add(visiblePageCameras[0]);
    }
    return set;
  }, [bigSet, layout, visiblePageCameras]);

  const wallGap = fullscreen ? FULLSCREEN_WALL_GAP : DEFAULT_WALL_GAP;
  const packing = useMemo(() => {
    const items = visiblePageCameras.map((id) => ({
      id,
      big: effectiveBigSet.has(id),
    }));
    return packWall(items, boxSize.width, boxSize.height, { gap: wallGap });
  }, [
    boxSize.height,
    boxSize.width,
    effectiveBigSet,
    visiblePageCameras,
    wallGap,
  ]);

  // WallClock rAF ticker
  useWallClockTicker(visiblePageCameras.length, () => {
    toast.info(t("playback.reachedLatest"));
  });

  // Reset transient solo talk/ROI state when changing solo camera
  useEffect(() => {
    setMicEnabled(false);
    setClickMoveActive(false);
    setMotionSearchOpen(false);
  }, [soloCamera]);

  const { send: sendPtz } = usePtzCommand(soloCamera ?? "");
  const handleClickMovePtz = useCallback(
    (pan: number, tilt: number) => {
      if (!soloCamera) return;
      sendPtz(`move_relative_${pan.toFixed(3)}_${tilt.toFixed(3)}`);
    },
    [sendPtz, soloCamera],
  );

  // Blur overlay cap (DESIGN.md 5.3): max 3 blurred panels over video (reserve 1 for live Time Capsule)
  const [blurHolders, setBlurHolders] = useState<string[]>([]);
  const handleBlurHoverChange = useCallback(
    (camera: string, active: boolean) => {
      setBlurHolders((prev) => {
        const exists = prev.includes(camera);
        if (active && exists) return prev;
        if (!active && !exists) return prev;
        if (active) return [...prev, camera];
        return prev.filter((c) => c !== camera);
      });
    },
    [],
  );
  const maxBlurredTiles = mode === "live" ? 2 : 3;

  // Drag-to-swap tiles (swaps strictly on drop, StrictMode-safe via ref)
  const [dragState, setDragState] = useState<DragState | null>(null);
  const dragStateRef = useRef<DragState | null>(null);
  dragStateRef.current = dragState;
  const wasDraggedRef = useRef(false);
  const dragClearTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(
    undefined,
  );
  const [flashedCamera, setFlashedCamera] = useState<string | null>(null);
  const [announcement, setAnnouncement] = useState("");

  const pauseTourOnInteraction = useCallback(() => {
    if (rotationInterval <= 0) return;
    setInteractionPaused(true);
    clearTimeout(interactionPauseTimerRef.current);
    interactionPauseTimerRef.current = setTimeout(() => {
      setInteractionPaused(false);
    }, 4000);
  }, [rotationInterval]);

  const handleTilePointerDown = useCallback(
    (camera: string, event: ReactPointerEvent<HTMLElement>) => {
      if (isSolo || event.button !== 0 || layout === "birdseye") return;
      const target = event.target as HTMLElement | null;
      if (
        target?.closest(
          "button, input, select, [role='menu'], [role='menuitem'], [role='menuitemradio']",
        )
      ) {
        return;
      }
      pauseTourOnInteraction();
      setDragState({
        camera,
        startX: event.clientX,
        startY: event.clientY,
        x: event.clientX,
        y: event.clientY,
        active: false,
        targetCamera: null,
      });
    },
    [isSolo, layout, pauseTourOnInteraction],
  );

  const dragging = Boolean(dragState);
  useEffect(() => {
    if (!dragging) return;
    const findCameraUnderPoint = (x: number, y: number): string | null => {
      const els =
        typeof document.elementsFromPoint === "function"
          ? document.elementsFromPoint(x, y)
          : [];
      for (const el of els) {
        const host = (el as HTMLElement).closest?.(
          "[data-tile-camera]",
        ) as HTMLElement | null;
        if (host) {
          return host.getAttribute("data-tile-camera");
        }
      }
      return null;
    };

    const onMove = (event: PointerEvent) => {
      const prev = dragStateRef.current;
      if (!prev) return;
      const dx = event.clientX - prev.startX;
      const dy = event.clientY - prev.startY;
      const movedEnough = prev.active || Math.hypot(dx, dy) >= 8;
      const hit = movedEnough
        ? findCameraUnderPoint(event.clientX, event.clientY)
        : null;
      const next: DragState = {
        ...prev,
        x: event.clientX,
        y: event.clientY,
        active: movedEnough,
        targetCamera: hit && hit !== prev.camera ? hit : null,
      };
      dragStateRef.current = next;
      setDragState(next);
    };

    const onUp = () => {
      const current = dragStateRef.current;
      dragStateRef.current = null;
      setDragState(null);
      if (!current?.active) return;

      wasDraggedRef.current = true;
      clearTimeout(dragClearTimerRef.current);
      dragClearTimerRef.current = setTimeout(() => {
        wasDraggedRef.current = false;
      }, 80);

      if (current.targetCamera && current.targetCamera !== current.camera) {
        const nextOrder = swapCameraOrder(
          mergeCameraOrder(serverOrderedCameras, customOrder),
          current.camera,
          current.targetCamera,
        );
        setCustomOrder(nextOrder);
        writeStoredOrder(storage, nextOrder);
        setFlashedCamera(current.targetCamera);
        setAnnouncement(
          t("tile.swappedAnnouncement", {
            a: cameraLabel(current.camera),
            b: cameraLabel(current.targetCamera),
          }),
        );
      }
    };

    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp, { once: true });
    return () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    };
  }, [cameraLabel, customOrder, dragging, serverOrderedCameras, storage, t]);

  useEffect(() => {
    if (!flashedCamera) return;
    const id = setTimeout(() => setFlashedCamera(null), 650);
    return () => clearTimeout(id);
  }, [flashedCamera]);

  const handleMoveStep = useCallback(
    (camera: string, delta: -1 | 1) => {
      const next = moveCameraByStep(
        orderedCameras,
        visiblePageCameras,
        camera,
        delta,
      );
      if (next.join(",") === orderedCameras.join(",")) return;
      const idx = visiblePageCameras.indexOf(camera);
      const partner = visiblePageCameras[idx + delta];
      setCustomOrder(next);
      writeStoredOrder(storage, next);
      if (partner) {
        setFlashedCamera(partner);
        setAnnouncement(
          t("tile.swappedAnnouncement", {
            a: cameraLabel(camera),
            b: cameraLabel(partner),
          }),
        );
      }
    },
    [cameraLabel, orderedCameras, storage, t, visiblePageCameras],
  );

  // Tour rotation timer (pauses on playback mode, interaction, drag, or document.hidden)
  const tourPaused =
    rotationInterval <= 0 ||
    isSolo ||
    layout === "birdseye" ||
    layout === "auto" ||
    paginated.totalPages <= 1 ||
    mode === "rec" ||
    interactionPaused ||
    Boolean(dragState?.active);

  useEffect(() => {
    setRotationRemaining(rotationInterval);
  }, [rotationInterval, paginated.totalPages, layout]);

  useEffect(() => {
    if (tourPaused || rotationInterval <= 0) return;
    const id = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      setRotationRemaining((prev) => {
        if (prev <= 1) {
          setPage((p) => (p + 1) % Math.max(1, paginated.totalPages));
          return rotationInterval;
        }
        return prev - 1;
      });
    }, 1000);
    return () => clearInterval(id);
  }, [paginated.totalPages, rotationInterval, tourPaused]);

  // Review events shared between PlaybackTile, TimelineDock, and EventInspector
  const [events, setEvents] = useState<ReviewSegment[]>([]);
  const [eventsLoading, setEventsLoading] = useState(false);
  const [eventsError, setEventsError] = useState(false);
  const [eventsRetrySeq, setEventsRetrySeq] = useState(0);
  const [recordingsByCamera, setRecordingsByCamera] = useState<
    Record<string, Recording[]>
  >({});

  const handleRecordingsChange = useCallback(
    (cam: string, recs: Recording[]) => {
      setRecordingsByCamera((prev) => ({ ...prev, [cam]: recs }));
    },
    [],
  );

  const eventScopeCsv = useMemo(
    () =>
      soloCamera
        ? soloCamera
        : visiblePageCameras.join(",") || orderedCameras.join(","),
    [orderedCameras, soloCamera, visiblePageCameras],
  );

  const uiTimeZone = config?.ui?.timezone;
  const uiTimeFormat = config?.ui?.time_format;
  const dayStartEpoch = dayStartInTimeZone(clockTime, uiTimeZone);

  useEffect(() => {
    if (!inspectorOpen && mode !== "rec") return;
    if (!eventScopeCsv) return;
    let cancelled = false;
    setEventsLoading(true);
    setEventsError(false);

    const after =
      mode === "rec" ? dayStartEpoch - 3600 : Date.now() / 1000 - 86400;
    const before =
      mode === "rec" ? dayStartEpoch + 90000 : Date.now() / 1000 + 60;

    fetchReviewEvents({
      cameras: eventScopeCsv,
      after,
      before,
      limit: 250,
    })
      .then((list) => {
        if (cancelled) return;
        setEvents(list);
        setEventsLoading(false);
      })
      .catch(() => {
        if (cancelled) return;
        setEventsError(true);
        setEventsLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [dayStartEpoch, eventScopeCsv, eventsRetrySeq, inspectorOpen, mode]);

  const handleRequestLatestEvents = useCallback(async () => {
    const now = Date.now() / 1000;
    const list = await fetchReviewEvents({
      cameras: eventScopeCsv,
      after: now - 86400,
      before: now + 60,
      limit: 50,
    });
    setEvents(list);
    return list;
  }, [eventScopeCsv]);

  // Fullscreen entry/exit + 3s HUD idle fade
  const enterFullscreen = useCallback(async () => {
    inspectorBeforeFsRef.current = inspectorOpen;
    setInspectorOpen(false);
    setFullscreen(true);
    setFsIdle(false);
    const el = wallBoxRef.current;
    if (el && typeof el.requestFullscreen === "function") {
      try {
        await el.requestFullscreen();
      } catch {
        toast.info(t("tile.fullscreenDenied"));
      }
    } else if (el) {
      toast.info(t("tile.fullscreenDenied"));
    }
  }, [inspectorOpen, t, toast]);

  const exitFullscreen = useCallback(async () => {
    if (document.fullscreenElement) {
      try {
        await document.exitFullscreen();
      } catch {
        // Ignore if document is no longer fullscreen.
      }
    }
    setFullscreen(false);
    setFsIdle(false);
    setInspectorOpen(inspectorBeforeFsRef.current);
  }, []);

  const toggleFullscreen = useCallback(() => {
    if (fullscreen) {
      void exitFullscreen();
    } else {
      void enterFullscreen();
    }
  }, [enterFullscreen, exitFullscreen, fullscreen]);

  useEffect(() => {
    const onFsChange = () => {
      if (!document.fullscreenElement && fullscreen) {
        setFullscreen(false);
        setFsIdle(false);
        setInspectorOpen(inspectorBeforeFsRef.current);
      }
    };
    document.addEventListener("fullscreenchange", onFsChange);
    return () => document.removeEventListener("fullscreenchange", onFsChange);
  }, [fullscreen]);

  const wakeFsHud = useCallback(() => {
    if (!fullscreen) return;
    setFsIdle(false);
    clearTimeout(fsTimerRef.current);
    fsTimerRef.current = setTimeout(() => {
      setFsIdle(true);
    }, 3000);
  }, [fullscreen]);

  useEffect(() => {
    if (!fullscreen) {
      clearTimeout(fsTimerRef.current);
      setFsIdle(false);
      return;
    }
    wakeFsHud();
    return () => clearTimeout(fsTimerRef.current);
  }, [fullscreen, wakeFsHud]);

  // Global keyboard shortcuts (suppressed inside inputs & open dialogs)
  const soloNeighbors = useMemo(() => {
    if (!soloCamera) return { prev: null, next: null };
    const idx = orderedCameras.indexOf(soloCamera);
    if (idx < 0 || orderedCameras.length <= 1)
      return { prev: null, next: null };
    return {
      prev: orderedCameras[
        (idx - 1 + orderedCameras.length) % orderedCameras.length
      ],
      next: orderedCameras[(idx + 1) % orderedCameras.length],
    };
  }, [orderedCameras, soloCamera]);

  const stepSoloCamera = useCallback(
    (delta: -1 | 1) => {
      const target = delta < 0 ? soloNeighbors.prev : soloNeighbors.next;
      if (!target) return;
      navigate(`/live/${encodeURIComponent(target)}`);
    },
    [navigate, soloNeighbors.next, soloNeighbors.prev],
  );

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (isEditableTarget(event.target)) return;
      if (document.querySelector("dialog[open]")) return;
      if (event.metaKey || event.ctrlKey || event.altKey) return;

      const key = event.key.toLowerCase();
      if (key === "v") {
        event.preventDefault();
        if (mode === "live") {
          enterRecorded(Date.now() / 1000 - 60, false);
        } else {
          enterLive();
        }
        return;
      }
      if (key === "e") {
        event.preventDefault();
        setInspectorOpen((v) => !v);
        return;
      }
      if (key === "f") {
        event.preventDefault();
        toggleFullscreen();
        return;
      }
      if (event.key === "Escape" && fullscreen) {
        if (event.defaultPrevented || document.querySelector('[role="menu"]')) {
          return;
        }
        event.preventDefault();
        void exitFullscreen();
        return;
      }
      if (event.key === "[") {
        event.preventDefault();
        if (isSolo) stepSoloCamera(-1);
        else if (paginated.totalPages > 1) {
          setPage((p) => (p - 1 + paginated.totalPages) % paginated.totalPages);
        }
        return;
      }
      if (event.key === "]") {
        event.preventDefault();
        if (isSolo) stepSoloCamera(1);
        else if (paginated.totalPages > 1) {
          setPage((p) => (p + 1) % paginated.totalPages);
        }
        return;
      }

      if (mode !== "rec") return;

      if (event.key === " " || key === "k") {
        event.preventDefault();
        togglePlaying();
      } else if (key === "j") {
        event.preventDefault();
        stepRate(-1);
      } else if (key === "l") {
        event.preventDefault();
        stepRate(1);
      } else if (event.key === "ArrowLeft") {
        event.preventDefault();
        if (event.shiftKey) {
          const ev = findAdjacentEvent(events, clockTime, -1, layers);
          if (ev) seek(ev.start_time - EVENT_LEAD_SECONDS, false);
        } else {
          seek(clockTime - 5, false);
        }
      } else if (event.key === "ArrowRight") {
        event.preventDefault();
        if (event.shiftKey) {
          const ev = findAdjacentEvent(events, clockTime, 1, layers);
          if (ev) seek(ev.start_time - EVENT_LEAD_SECONDS, false);
        } else {
          seek(clockTime + 5, false);
        }
      } else if (event.key === "+" || event.key === "=") {
        event.preventDefault();
        stepZoom(1);
      } else if (event.key === "-" || event.key === "_") {
        event.preventDefault();
        stepZoom(-1);
      } else if (key === "i") {
        event.preventDefault();
        markInPoint();
      } else if (key === "o") {
        event.preventDefault();
        markOutPoint();
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    clockTime,
    enterLive,
    enterRecorded,
    events,
    exitFullscreen,
    fullscreen,
    isSolo,
    layers,
    markInPoint,
    markOutPoint,
    mode,
    paginated.totalPages,
    seek,
    stepRate,
    stepSoloCamera,
    stepZoom,
    toggleFullscreen,
    togglePlaying,
  ]);

  // Shareable URL builder + preset handlers
  const buildShareUrl = useCallback(() => {
    const params = buildWallSearchParams({
      group: resolvedGroup,
      layout,
      big: bigSet,
      mode,
      t: mode === "rec" ? clockTime : null,
      anchor: anchorCamera,
    });
    const base = `${window.location.origin}${window.location.pathname}`;
    const qs = params.toString();
    return qs ? `${base}?${qs}` : base;
  }, [anchorCamera, bigSet, clockTime, layout, mode, resolvedGroup]);

  const handleSavePreset = useCallback(
    (name: string) => {
      const nextPreset: WallPreset = {
        id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
        name,
        group: resolvedGroup,
        layout,
        big: [...bigSet],
      };
      setPresets((prev) => {
        const next = [...prev, nextPreset];
        writeStoredPresets(storage, next);
        return next;
      });
    },
    [bigSet, layout, resolvedGroup, storage],
  );

  const handleApplyPreset = useCallback((preset: WallPreset) => {
    setActiveGroup(preset.group);
    setLayout(preset.layout);
    setBigSet(new Set(preset.big));
    setPage(0);
  }, []);

  const handleDeletePreset = useCallback(
    (id: string) => {
      setPresets((prev) => {
        const next = prev.filter((p) => p.id !== id);
        writeStoredPresets(storage, next);
        return next;
      });
    },
    [storage],
  );

  const updateStreamPref = useCallback(
    (
      camera: string,
      patch: Partial<{
        protocol: LiveProtocolSetting;
        quality: StreamQualitySetting;
      }>,
    ) => {
      setStreamPrefs((prev) => {
        const cur = prev[camera] ?? { protocol: "auto", quality: "auto" };
        const next = { ...prev, [camera]: { ...cur, ...patch } };
        writeStreamPrefs(storage, next);
        return next;
      });
    },
    [storage],
  );

  const handleModeToggle = useCallback(
    (nextMode: "live" | "rec") => {
      if (nextMode === "rec") {
        enterRecorded(Date.now() / 1000 - 60, false);
        setSearchParams(
          (prev) => {
            const p = new URLSearchParams(prev);
            p.set("mode", "rec");
            return p;
          },
          { replace: true },
        );
      } else {
        enterLive();
        setMotionSearchOpen(false);
        setSearchParams(
          (prev) => {
            const p = new URLSearchParams(prev);
            p.delete("mode");
            p.delete("t");
            p.delete("anchor");
            return p;
          },
          { replace: true },
        );
      }
    },
    [enterLive, enterRecorded, setSearchParams],
  );

  const toolbarNode = (
    <LiveToolbar
      solo={isSolo}
      groups={groups}
      activeGroup={resolvedGroup}
      onGroupChange={(groupId) => {
        setActiveGroup(groupId);
        setPage(0);
      }}
      mode={mode}
      onModeChange={handleModeToggle}
      layout={layout}
      onLayoutChange={(nextLayout) => {
        setLayout(nextLayout);
        setPage(0);
      }}
      page={paginated.page}
      totalPages={paginated.totalPages}
      onPageStep={(delta) =>
        setPage(
          (p) =>
            (p + delta + paginated.totalPages) %
            Math.max(1, paginated.totalPages),
        )
      }
      canStepCamera={orderedCameras.length > 1}
      onCameraStep={stepSoloCamera}
      rotationInterval={rotationInterval}
      rotationRemaining={rotationRemaining}
      rotationPaused={tourPaused}
      onRotationIntervalChange={setRotationInterval}
      presets={presets}
      onApplyPreset={handleApplyPreset}
      onSavePreset={handleSavePreset}
      onDeletePreset={handleDeletePreset}
      buildShareUrl={buildShareUrl}
      reducedBlur={reducedBlur}
      onReducedBlurChange={setReducedBlur}
      onOpenOrganize={() => setOrganizeOpen(true)}
      fullscreen={fullscreen}
      onToggleFullscreen={toggleFullscreen}
      inspectorOpen={inspectorOpen}
      onToggleInspector={() => setInspectorOpen((v) => !v)}
    />
  );

  const hasFullCameraAccess = useMemo(() => {
    const enabledCameras = Object.entries(config?.cameras ?? {})
      .filter(
        ([name, cam]) =>
          !name.startsWith(REPLAY_CAMERA_PREFIX) &&
          cam?.enabled !== false &&
          cam?.enabled_in_config !== false,
      )
      .map(([name]) => name);
    return enabledCameras.every((name) => canAccessCamera(name));
  }, [canAccessCamera, config?.cameras]);

  const showToolbarInSlot = Boolean(topbarSlot) && !fullscreen;

  return (
    <div className={styles.page}>
      {showToolbarInSlot && topbarSlot
        ? createPortal(toolbarNode, topbarSlot)
        : null}

      <div
        className={styles.stageSplit}
        data-inspector-open={inspectorOpen && !fullscreen ? "true" : "false"}
        data-solo={isSolo ? "true" : "false"}
      >
        <div className={styles.stageMain}>
          <div
            ref={wallBoxRef}
            className={fullscreen ? styles.wallBoxFs : styles.wallBox}
            data-fullscreen={fullscreen ? "true" : "false"}
            onPointerMove={fullscreen ? wakeFsHud : undefined}
            onFocusCapture={fullscreen ? wakeFsHud : undefined}
          >
            {!showToolbarInSlot && (
              <div
                className={fullscreen ? styles.fsHud : undefined}
                data-idle={fullscreen && fsIdle ? "true" : "false"}
              >
                {toolbarNode}
              </div>
            )}

            <div className={styles.wallGridWrap} ref={wallGridWrapRef}>
              {!isSolo && layout === "birdseye" ? (
                <BirdseyeTile
                  config={config ?? undefined}
                  canAccessCamera={canAccessCamera}
                  hasFullCameraAccess={hasFullCameraAccess}
                />
              ) : groupCameras.length === 0 ? (
                <div className={styles.emptyWall}>
                  <h2>{t("wall.emptyGroupTitle")}</h2>
                  <p>{t("wall.emptyGroupBody")}</p>
                </div>
              ) : (
                <div
                  className={[
                    styles.wallGrid,
                    packing.oneCol && styles.wallOneCol,
                    packing.oneCol && mode === "rec" && styles.wallOneColRec,
                  ]
                    .filter(Boolean)
                    .join(" ")}
                  style={
                    {
                      "--cols": packing.cols,
                      "--wall-cols": packing.cols,
                      "--wall-rows": Math.max(1, packing.rows),
                      "--wall-gap": `${wallGap}px`,
                      "--wall-avail-h": `${boxSize.height}px`,
                      gap: `${wallGap}px`,
                    } as React.CSSProperties
                  }
                  data-mode={mode}
                  data-scrollable={packing.scrollable ? "true" : undefined}
                  data-testid="live-wall-grid"
                >
                  {visiblePageCameras.map((camera, index) => {
                    const camCfg = config?.cameras?.[camera];
                    const label = cameraLabel(camera);
                    const pref = streamPrefs[camera] ?? {
                      protocol: "auto",
                      quality: "auto",
                    };
                    const blurIdx = blurHolders.indexOf(camera);
                    const canApplyBlur =
                      blurIdx >= 0
                        ? blurIdx < maxBlurredTiles
                        : blurHolders.length < maxBlurredTiles;
                    const big = effectiveBigSet.has(camera);

                    if (mode === "rec") {
                      return (
                        <PlaybackTile
                          key={camera}
                          camera={camera}
                          label={label}
                          t={clockTime}
                          playing={playing}
                          rate={rate}
                          scrubbing={scrubbing}
                          timeZone={uiTimeZone}
                          timeFormat={uiTimeFormat}
                          solo={isSolo}
                          big={big}
                          isAnchor={!isSolo && anchorCamera === camera}
                          reducedBlur={reducedBlur}
                          canApplyBlur={canApplyBlur}
                          onBlurHoverChange={handleBlurHoverChange}
                          activeEvents={events}
                          onToggleAnchor={
                            isSolo
                              ? undefined
                              : () => {
                                  const next =
                                    anchorCamera === camera ? null : camera;
                                  setAnchorCamera(next);
                                  toast.info(
                                    next
                                      ? t("tile.anchorSet", { name: label })
                                      : t("tile.anchorCleared"),
                                  );
                                }
                          }
                          onToggleBig={
                            isSolo || visiblePageCameras.length <= 1
                              ? undefined
                              : () =>
                                  setBigSet((prev) => {
                                    const next = new Set(prev);
                                    if (next.has(camera)) next.delete(camera);
                                    else next.add(camera);
                                    return next;
                                  })
                          }
                          onMoveStep={
                            isSolo
                              ? undefined
                              : (delta) => handleMoveStep(camera, delta)
                          }
                          canMoveEarlier={index > 0}
                          canMoveLater={index < visiblePageCameras.length - 1}
                          onRecordingsChange={handleRecordingsChange}
                          motionSearchSelecting={isSolo && motionSearchOpen}
                          motionSearchPoints={motionSearchPoints}
                          onMotionSearchPointsChange={setMotionSearchPoints}
                          onOpenMotionSearch={
                            isSolo ? () => setMotionSearchOpen(true) : undefined
                          }
                          onDragPointerDown={(e) =>
                            handleTilePointerDown(camera, e)
                          }
                          wasDraggedRef={wasDraggedRef}
                          dragActive={
                            Boolean(dragState?.active) &&
                            dragState?.camera === camera
                          }
                          dropTarget={
                            Boolean(dragState?.active) &&
                            dragState?.targetCamera === camera
                          }
                        />
                      );
                    }

                    return (
                      <LiveTile
                        key={camera}
                        camera={camera}
                        cameraConfig={camCfg}
                        config={config ?? undefined}
                        label={label}
                        timeZone={uiTimeZone}
                        timeFormat={uiTimeFormat}
                        solo={isSolo}
                        big={big}
                        tileWidth={packing.tileWidth}
                        isAdmin={isAdmin}
                        reducedBlur={reducedBlur}
                        canApplyBlur={canApplyBlur}
                        onBlurHoverChange={handleBlurHoverChange}
                        protocolSetting={pref.protocol}
                        qualitySetting={pref.quality}
                        onProtocolSettingChange={(protocol) =>
                          updateStreamPref(camera, { protocol })
                        }
                        onQualitySettingChange={(quality) =>
                          updateStreamPref(camera, { quality })
                        }
                        onToggleBig={
                          isSolo || visiblePageCameras.length <= 1
                            ? undefined
                            : () =>
                                setBigSet((prev) => {
                                  const next = new Set(prev);
                                  if (next.has(camera)) next.delete(camera);
                                  else next.add(camera);
                                  return next;
                                })
                        }
                        onMoveStep={
                          isSolo
                            ? undefined
                            : (delta) => handleMoveStep(camera, delta)
                        }
                        canMoveEarlier={index > 0}
                        canMoveLater={index < visiblePageCameras.length - 1}
                        onStartMotionSearch={
                          isSolo
                            ? () => {
                                enterRecorded(Date.now() / 1000 - 1800, false);
                                setMotionSearchOpen(true);
                              }
                            : undefined
                        }
                        onDragPointerDown={(e) =>
                          handleTilePointerDown(camera, e)
                        }
                        wasDraggedRef={wasDraggedRef}
                        dragActive={
                          Boolean(dragState?.active) &&
                          dragState?.camera === camera
                        }
                        dropTarget={
                          Boolean(dragState?.active) &&
                          dragState?.targetCamera === camera
                        }
                        micEnabled={isSolo && micEnabled}
                        clickMoveActive={
                          isSolo &&
                          clickMoveActive &&
                          Boolean(
                            ptzInfo?.features?.some(
                              (f) => f === "pt-r" || f === "pt-r-fov",
                            ),
                          )
                        }
                        onClickMovePtz={handleClickMovePtz}
                      />
                    );
                  })}
                </div>
              )}
            </div>

            {dragState?.active && (
              <div
                className={styles.dragTag}
                style={{ left: `${dragState.x}px`, top: `${dragState.y}px` }}
              >
                {t("wall.dragAnnouncement", {
                  name: cameraLabel(dragState.camera),
                })}
              </div>
            )}

            <div
              ref={dockWrapRef}
              className={fullscreen ? styles.fsDockWrap : undefined}
              data-idle={fullscreen && fsIdle ? "true" : "false"}
            >
              <TimelineDock
                visibleCameras={visiblePageCameras}
                soloCamera={soloCamera}
                cameraLabel={cameraLabel}
                events={events}
                recordingsByCamera={recordingsByCamera}
                reducedBlur={reducedBlur}
                timezone={uiTimeZone}
                timeFormat={uiTimeFormat}
                motionSearchOpen={motionSearchOpen}
                onMotionSearchOpenChange={setMotionSearchOpen}
                motionSearchPoints={motionSearchPoints}
                onMotionSearchPointsChange={setMotionSearchPoints}
                onRequestLatestEvents={handleRequestLatestEvents}
              />
            </div>
          </div>
        </div>

        {inspectorOpen && !fullscreen && (
          <div className={styles.inspectorSlot}>
            <EventInspector
              soloCamera={soloCamera}
              cameraConfig={
                soloCamera ? config?.cameras?.[soloCamera] : undefined
              }
              config={config ?? undefined}
              isAdmin={isAdmin}
              visibleCameras={visiblePageCameras}
              cameraLabel={cameraLabel}
              events={events}
              loading={eventsLoading}
              error={eventsError}
              onRetry={() => setEventsRetrySeq((s) => s + 1)}
              onClose={() => setInspectorOpen(false)}
              onSelectEvent={(ev) => {
                // Keep inspector open when jumping the wall to this event!
                enterRecorded(ev.start_time - EVENT_LEAD_SECONDS, false);
              }}
              micEnabled={micEnabled}
              onToggleMic={() => setMicEnabled((v) => !v)}
              clickMoveActive={clickMoveActive}
              onToggleClickMove={() => setClickMoveActive((v) => !v)}
            />
          </div>
        )}
      </div>

      <OrganizeCamerasDialog
        open={organizeOpen}
        onClose={() => setOrganizeOpen(false)}
        cameras={orderedCameras}
        cameraLabel={cameraLabel}
        isAdmin={isAdmin}
        onSaveLocalOrder={(nextOrder) => {
          setCustomOrder(nextOrder);
          writeStoredOrder(storage, nextOrder);
        }}
      />

      <div className="sr" aria-live="polite">
        {announcement}
      </div>
    </div>
  );
}
