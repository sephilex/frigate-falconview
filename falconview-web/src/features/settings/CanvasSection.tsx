/**
 * Visual Canvas Workbench (/settings/canvas, DESIGN.md section 10):
 *  - Zones, Motion Masks, Object Masks over camera snapshot
 *  - Normalized [0..1] pointer click/drag AND keyboard arrow-key vertex nudging
 *    plus exact numeric X/Y inputs for accessible editing
 *  - Motion Tuner & Object Filters
 *  - Semantic & Object Triggers
 */
import { Plus, Trash2 } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { getApiBase } from "@/api/baseUrl";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import {
  formatCoordinateString,
  hasPixelCoordinates,
  parseCoordinateString,
} from "./configOps";
import { EffectBadge } from "./EffectBadge";
import {
  ConfigNumberField,
  ConfigSwitchField,
  ConfigTagsField,
} from "./FieldRow";
import { useSettingsContext } from "./SettingsContext";
import type { CanvasPoint, CanvasTab } from "./types";
import styles from "./Settings.module.css";

function normalizeMaskMap(
  value: unknown,
): Record<
  string,
  { friendly_name?: string | null; enabled: boolean; coordinates: string }
> {
  if (!value || typeof value !== "object" || Array.isArray(value)) return {};
  const result: Record<
    string,
    { friendly_name?: string | null; enabled: boolean; coordinates: string }
  > = {};
  for (const [id, entry] of Object.entries(value as Record<string, unknown>)) {
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) continue;
    const obj = entry as {
      friendly_name?: unknown;
      enabled?: unknown;
      coordinates?: unknown;
    };
    const rawCoords = obj.coordinates;
    const coordinates = Array.isArray(rawCoords)
      ? rawCoords.filter((v): v is string => typeof v === "string").join(",")
      : typeof rawCoords === "string"
        ? rawCoords
        : "";
    result[id] = {
      friendly_name:
        typeof obj.friendly_name === "string" ? obj.friendly_name : null,
      enabled: obj.enabled !== false,
      coordinates,
    };
  }
  return result;
}

function nextShapeId(prefix: string, existingKeys: readonly string[]): string {
  let idx = existingKeys.length + 1;
  while (existingKeys.includes(`${prefix}_${idx}`)) {
    idx += 1;
  }
  return `${prefix}_${idx}`;
}

/** Arrow key to unit direction for keyboard vertex nudging. */
const VERTEX_KEY_DELTAS: Partial<Record<string, [number, number]>> = {
  ArrowLeft: [-1, 0],
  ArrowRight: [1, 0],
  ArrowUp: [0, -1],
  ArrowDown: [0, 1],
};

/** Pointer travel (CSS px) before a vertex press becomes a drag. */
const DRAG_THRESHOLD_PX = 3;
/** Tallest the drawing stage may get before its width shrinks to fit. */
const CANVAS_MAX_HEIGHT = "70dvh";

type VertexDrag = {
  idx: number;
  pointerId: number;
  startX: number;
  startY: number;
  /** Pointer minus vertex at press time, in normalized units. */
  grabDx: number;
  grabDy: number;
  moved: boolean;
  latest: CanvasPoint | null;
  raf: number;
};

const clamp01 = (value: number) => Math.min(1, Math.max(0, value));
const roundCoord = (value: number) => Number(value.toFixed(3));

export function CanvasSection() {
  const { t } = useTranslation(["fv/settings"]);
  const { cameraLabel } = useAuth();
  const { config, getValue, stagePatch } = useSettingsContext();

  const cameraNames = Object.keys(config?.cameras ?? {}).filter(
    (name) => !name.startsWith("_replay_"),
  );
  const [selectedCam, setSelectedCam] = useState(() => cameraNames[0] ?? "");
  const activeCam = cameraNames.includes(selectedCam)
    ? selectedCam
    : (cameraNames[0] ?? "");

  const [tab, setTab] = useState<CanvasTab>("zones");
  const [activeKey, setActiveKey] = useState<string>("");
  const [selectedVertex, setSelectedVertex] = useState<number>(0);
  const vertexHintId = useId();
  const [loadedAspect, setLoadedAspect] = useState<{
    cam: string;
    ratio: number;
  } | null>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const dragRef = useRef<VertexDrag | null>(null);
  // Live drag position; committed to the staged config once on pointerup.
  const [dragPreview, setDragPreview] = useState<{
    idx: number;
    point: CanvasPoint;
  } | null>(null);
  useEffect(
    () => () => {
      if (dragRef.current?.raf) cancelAnimationFrame(dragRef.current.raf);
    },
    [],
  );

  const zones =
    getValue<
      Record<
        string,
        { coordinates?: string; objects?: string[]; inertia?: number }
      >
    >(`cameras.${activeCam}.zones`, {}) ?? {};
  const zoneNames = Object.keys(zones);

  const motionMasks = normalizeMaskMap(
    getValue(`cameras.${activeCam}.motion.mask`, {}),
  );
  const motionMaskKeys = Object.keys(motionMasks);

  const objectMasks = normalizeMaskMap(
    getValue(`cameras.${activeCam}.objects.mask`, {}),
  );
  const objectMaskKeys = Object.keys(objectMasks);

  // Resolve currently active polygon string + updater based on active sub-tab
  const polygonMode =
    tab === "zones" || tab === "motionMasks" || tab === "objectMasks";

  const resolvedZoneKey = zoneNames.includes(activeKey)
    ? activeKey
    : (zoneNames[0] ?? "");
  const resolvedMotionKey = motionMaskKeys.includes(activeKey)
    ? activeKey
    : (motionMaskKeys[0] ?? "");
  const resolvedObjectKey = objectMaskKeys.includes(activeKey)
    ? activeKey
    : (objectMaskKeys[0] ?? "");

  const activeCoords = (() => {
    if (!activeCam) return "";
    if (tab === "zones") {
      return resolvedZoneKey ? (zones[resolvedZoneKey]?.coordinates ?? "") : "";
    }
    if (tab === "motionMasks") {
      return resolvedMotionKey
        ? (motionMasks[resolvedMotionKey]?.coordinates ?? "")
        : "";
    }
    if (tab === "objectMasks") {
      return resolvedObjectKey
        ? (objectMasks[resolvedObjectKey]?.coordinates ?? "")
        : "";
    }
    return "";
  })();

  const detectWidth =
    getValue<number>(`cameras.${activeCam}.detect.width`) ??
    getValue<number>("detect.width");
  const detectHeight =
    getValue<number>(`cameras.${activeCam}.detect.height`) ??
    getValue<number>("detect.height");
  const isLegacyPixelCoords = hasPixelCoordinates(activeCoords);
  const canNormalizePixelCoords =
    typeof detectWidth === "number" &&
    detectWidth > 0 &&
    typeof detectHeight === "number" &&
    detectHeight > 0;
  const stageAspectRatio =
    loadedAspect && loadedAspect.cam === activeCam
      ? loadedAspect.ratio
      : canNormalizePixelCoords
        ? detectWidth / detectHeight
        : 16 / 9;
  const coordsReadOnly = isLegacyPixelCoords && !canNormalizePixelCoords;

  const activePoints = parseCoordinateString(
    activeCoords,
    canNormalizePixelCoords
      ? { width: detectWidth, height: detectHeight }
      : undefined,
  );
  const displayPoints =
    dragPreview && dragPreview.idx < activePoints.length
      ? activePoints.map((item, i) =>
          i === dragPreview.idx ? dragPreview.point : item,
        )
      : activePoints;

  const commitPoints = (points: CanvasPoint[]) => {
    if (coordsReadOnly) return;
    const serialized = formatCoordinateString(points);
    if (tab === "zones" && resolvedZoneKey) {
      stagePatch(
        `cameras.${activeCam}.zones.${resolvedZoneKey}.coordinates`,
        serialized,
      );
    } else if (tab === "motionMasks" && resolvedMotionKey) {
      stagePatch(
        `cameras.${activeCam}.motion.mask.${resolvedMotionKey}.coordinates`,
        serialized,
      );
    } else if (tab === "objectMasks" && resolvedObjectKey) {
      stagePatch(
        `cameras.${activeCam}.objects.mask.${resolvedObjectKey}.coordinates`,
        serialized,
      );
    }
  };

  /** Maps a pointer to [0, 1] coordinates on the drawing box (the svg). */
  const pointerToNorm = (
    clientX: number,
    clientY: number,
  ): [number, number] | null => {
    const rect = svgRef.current?.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return null;
    return [
      (clientX - rect.left) / rect.width,
      (clientY - rect.top) / rect.height,
    ];
  };

  const handleSvgClick = (e: React.MouseEvent<SVGSVGElement>) => {
    if (!polygonMode || coordsReadOnly) return;
    if (tab === "zones" && !resolvedZoneKey) return;
    if (tab === "motionMasks" && !resolvedMotionKey) return;
    if (tab === "objectMasks" && !resolvedObjectKey) return;
    const norm = pointerToNorm(e.clientX, e.clientY);
    if (!norm) return;
    const x = clamp01(norm[0]);
    const y = clamp01(norm[1]);
    const next = [
      ...activePoints,
      [Number(x.toFixed(3)), Number(y.toFixed(3))] as CanvasPoint,
    ];
    setSelectedVertex(next.length - 1);
    commitPoints(next);
  };

  // A vertex moves on two axes, which a single-value slider cannot report,
  // so keyboard moves are announced through a polite live region instead.
  const [vertexAnnouncement, setVertexAnnouncement] = useState("");

  const nudgeVertex = (idx: number, dx: number, dy: number) => {
    if (coordsReadOnly) return;
    const pt = activePoints[idx];
    if (!pt) return;
    const moved: CanvasPoint = [
      Number(Math.min(1, Math.max(0, pt[0] + dx)).toFixed(3)),
      Number(Math.min(1, Math.max(0, pt[1] + dy)).toFixed(3)),
    ];
    commitPoints(activePoints.map((item, i) => (i === idx ? moved : item)));
    setVertexAnnouncement(
      t("canvas.vertexMoved", {
        index: idx + 1,
        x: Math.round(moved[0] * 100),
        y: Math.round(moved[1] * 100),
      }),
    );
  };

  const handleVertexKeyDown = (e: React.KeyboardEvent, idx: number) => {
    if (coordsReadOnly) return;
    const step = e.shiftKey ? 0.02 : 0.005;
    const delta = VERTEX_KEY_DELTAS[e.key];
    if (delta) {
      e.preventDefault();
      setSelectedVertex(idx);
      nudgeVertex(idx, delta[0] * step, delta[1] * step);
    } else if (e.key === "Delete" || e.key === "Backspace") {
      e.preventDefault();
      const next = activePoints.filter((_, i) => i !== idx);
      setSelectedVertex(Math.max(0, idx - 1));
      commitPoints(next);
      setVertexAnnouncement(t("canvas.vertexRemoved", { index: idx + 1 }));
    }
  };

  const addShape = () => {
    const defaultCoords = "0.200,0.200,0.800,0.200,0.800,0.800,0.200,0.800";
    if (tab === "zones") {
      const name = nextShapeId("zone", zoneNames);
      stagePatch(`cameras.${activeCam}.zones.${name}`, {
        coordinates: defaultCoords,
        inertia: 3,
      });
      setActiveKey(name);
    } else if (tab === "motionMasks") {
      const id = nextShapeId("motion_mask", motionMaskKeys);
      stagePatch(`cameras.${activeCam}.motion.mask.${id}`, {
        coordinates: defaultCoords,
        enabled: true,
      });
      setActiveKey(id);
    } else if (tab === "objectMasks") {
      const id = nextShapeId("object_mask", objectMaskKeys);
      stagePatch(`cameras.${activeCam}.objects.mask.${id}`, {
        coordinates: defaultCoords,
        enabled: true,
      });
      setActiveKey(id);
    }
  };

  const deleteActiveShape = () => {
    if (tab === "zones" && resolvedZoneKey) {
      stagePatch(`cameras.${activeCam}.zones.${resolvedZoneKey}`, null);
      setActiveKey("");
    } else if (tab === "motionMasks" && resolvedMotionKey) {
      stagePatch(`cameras.${activeCam}.motion.mask.${resolvedMotionKey}`, null);
      setActiveKey("");
    } else if (tab === "objectMasks" && resolvedObjectKey) {
      stagePatch(
        `cameras.${activeCam}.objects.mask.${resolvedObjectKey}`,
        null,
      );
      setActiveKey("");
    }
  };

  const triggers =
    getValue<
      Record<
        string,
        {
          enabled?: boolean;
          type?: string;
          data?: string;
          threshold?: number;
          friendly_name?: string;
        }
      >
    >(`cameras.${activeCam}.semantic_search.triggers`, {}) ?? {};

  return (
    <div className={styles.fieldList}>
      <div className={styles.sectionLead}>
        <h2>{t("canvas.heading")}</h2>
        <label className={styles.btnGroup}>
          <span className={styles.metaText}>{t("canvas.cameraLabel")}</span>
          <select
            className={controls.select}
            value={activeCam}
            onChange={(e) => {
              setSelectedCam(e.target.value);
              setActiveKey("");
            }}
            style={{ inlineSize: "auto" }}
          >
            {cameraNames.map((name) => (
              <option key={name} value={name}>
                {cameraLabel(name)}
              </option>
            ))}
          </select>
        </label>
      </div>

      <div className={controls.segmented} role="tablist">
        {(
          ["zones", "motionMasks", "objectMasks", "tuner", "triggers"] as const
        ).map((key) => (
          <button
            key={key}
            type="button"
            role="tab"
            aria-selected={tab === key}
            className={controls.segment}
            onClick={() => {
              setTab(key);
              setActiveKey("");
            }}
            style={
              tab === key
                ? {
                    background: "var(--accent-soft)",
                    color: "var(--accent-text)",
                    fontWeight: 600,
                  }
                : undefined
            }
          >
            {t(`canvas.tabs.${key}`)}
          </button>
        ))}
      </div>

      {!activeCam ? (
        <div className={styles.card}>
          <p className={styles.metaText}>{t("cameras.noCameras")}</p>
        </div>
      ) : polygonMode ? (
        <div className={styles.canvasGrid}>
          <div className={styles.card}>
            <div
              className={styles.canvasStage}
              data-testid="canvas-stage"
              style={{
                aspectRatio: String(stageAspectRatio),
                // Width follows the height cap, so tall (portrait) cameras
                // stay on screen without breaking the aspect ratio.
                inlineSize: `min(100%, calc(${CANVAS_MAX_HEIGHT} * ${stageAspectRatio}))`,
              }}
            >
              <div className={styles.canvasImageClip}>
                <img
                  src={`${getApiBase()}${encodeURIComponent(activeCam)}/latest.jpg?h=720`}
                  alt={cameraLabel(activeCam)}
                  className={styles.canvasImage}
                  onLoad={(e) => {
                    const img = e.currentTarget;
                    if (img.naturalWidth > 0 && img.naturalHeight > 0) {
                      setLoadedAspect({
                        cam: activeCam,
                        ratio: img.naturalWidth / img.naturalHeight,
                      });
                    }
                  }}
                />
              </div>
              <svg
                ref={svgRef}
                viewBox="0 0 1 1"
                preserveAspectRatio="none"
                className={styles.canvasSvg}
                data-testid="canvas-svg"
                onClick={handleSvgClick}
              >
                {displayPoints.length >= 2 ? (
                  <polygon
                    points={displayPoints
                      .map(([x, y]) => `${x},${y}`)
                      .join(" ")}
                    fill="rgba(29, 100, 216, 0.25)"
                    stroke="#5e9beb"
                    strokeWidth="2"
                    vectorEffect="non-scaling-stroke"
                  />
                ) : null}
              </svg>
              <div
                className={styles.canvasOverlay}
                role="group"
                aria-label={t("canvas.vertices")}
              >
                {displayPoints.map(([x, y], idx) => (
                  <button
                    key={idx}
                    type="button"
                    data-selected={idx === selectedVertex ? "true" : undefined}
                    data-testid={`canvas-vertex-${idx}`}
                    className={styles.canvasVertex}
                    aria-roledescription={t("canvas.vertexRole")}
                    aria-label={t("canvas.vertexLabel", {
                      index: idx + 1,
                      x: Math.round(x * 100),
                      y: Math.round(y * 100),
                    })}
                    aria-describedby={coordsReadOnly ? undefined : vertexHintId}
                    style={{
                      left: `${x * 100}%`,
                      top: `${y * 100}%`,
                      transform: "translate(-50%, -50%)",
                    }}
                    onClick={(ev) => {
                      ev.stopPropagation();
                      setSelectedVertex(idx);
                    }}
                    onPointerDown={(ev) => {
                      if (coordsReadOnly) return;
                      ev.stopPropagation();
                      setSelectedVertex(idx);
                      const norm = pointerToNorm(ev.clientX, ev.clientY);
                      if (!norm) return;
                      // Keep the grab offset so the vertex does not jump to
                      // the pointer, and wait for a small move before dragging.
                      dragRef.current = {
                        idx,
                        pointerId: ev.pointerId,
                        startX: ev.clientX,
                        startY: ev.clientY,
                        grabDx: norm[0] - x,
                        grabDy: norm[1] - y,
                        moved: false,
                        latest: null,
                        raf: 0,
                      };
                      ev.currentTarget.setPointerCapture?.(ev.pointerId);
                    }}
                    onPointerMove={(ev) => {
                      const drag = dragRef.current;
                      if (
                        !drag ||
                        drag.idx !== idx ||
                        drag.pointerId !== ev.pointerId ||
                        coordsReadOnly
                      ) {
                        return;
                      }
                      if (
                        !drag.moved &&
                        Math.hypot(
                          ev.clientX - drag.startX,
                          ev.clientY - drag.startY,
                        ) < DRAG_THRESHOLD_PX
                      ) {
                        return;
                      }
                      const norm = pointerToNorm(ev.clientX, ev.clientY);
                      if (!norm) return;
                      drag.moved = true;
                      drag.latest = [
                        roundCoord(clamp01(norm[0] - drag.grabDx)),
                        roundCoord(clamp01(norm[1] - drag.grabDy)),
                      ];
                      if (!drag.raf) {
                        drag.raf = requestAnimationFrame(() => {
                          const current = dragRef.current;
                          if (!current) return;
                          current.raf = 0;
                          if (current.latest) {
                            setDragPreview({
                              idx: current.idx,
                              point: current.latest,
                            });
                          }
                        });
                      }
                    }}
                    onPointerUp={(ev) => {
                      const drag = dragRef.current;
                      if (drag?.pointerId !== ev.pointerId) return;
                      if (drag.raf) cancelAnimationFrame(drag.raf);
                      dragRef.current = null;
                      setDragPreview(null);
                      if (ev.currentTarget.hasPointerCapture?.(ev.pointerId)) {
                        ev.currentTarget.releasePointerCapture?.(ev.pointerId);
                      }
                      if (drag.moved && drag.latest) {
                        const point = drag.latest;
                        commitPoints(
                          activePoints.map((item, i) =>
                            i === drag.idx ? point : item,
                          ),
                        );
                      }
                    }}
                    onPointerCancel={(ev) => {
                      const drag = dragRef.current;
                      if (drag?.pointerId !== ev.pointerId) return;
                      if (drag.raf) cancelAnimationFrame(drag.raf);
                      dragRef.current = null;
                      setDragPreview(null);
                    }}
                    onKeyDown={(ev) => handleVertexKeyDown(ev, idx)}
                  />
                ))}
              </div>
            </div>
            <p id={vertexHintId} className={styles.metaText}>
              {t("canvas.clickHint")}
            </p>
            <span className="sr" role="status" aria-live="polite">
              {vertexAnnouncement}
            </span>
          </div>

          <div className={styles.card}>
            <div className={styles.cardHeader}>
              <EffectBadge
                path={
                  tab === "zones"
                    ? `cameras.${activeCam}.zones`
                    : tab === "motionMasks"
                      ? `cameras.${activeCam}.motion.mask`
                      : `cameras.${activeCam}.objects.mask`
                }
              />
              <button
                type="button"
                className={controls.button}
                onClick={addShape}
              >
                <Plus size={14} strokeWidth={1.75} aria-hidden />
                {t("canvas.addPolygon")}
              </button>
            </div>

            {tab === "zones" && zoneNames.length > 0 ? (
              <div className={styles.fieldList}>
                <select
                  className={`${controls.selectField} ${styles.selectFull}`}
                  value={resolvedZoneKey}
                  onChange={(e) => setActiveKey(e.target.value)}
                >
                  {zoneNames.map((zn) => (
                    <option key={zn} value={zn}>
                      {zn}
                    </option>
                  ))}
                </select>
                <ConfigTagsField
                  path={`cameras.${activeCam}.zones.${resolvedZoneKey}.objects`}
                  label={t("canvas.objectsLabel")}
                />
                <ConfigNumberField
                  path={`cameras.${activeCam}.zones.${resolvedZoneKey}.inertia`}
                  label={t("canvas.inertiaLabel")}
                  fallback={3}
                />
              </div>
            ) : null}

            {tab === "motionMasks" && motionMaskKeys.length > 0 ? (
              <div className={styles.fieldList}>
                <select
                  className={`${controls.selectField} ${styles.selectFull}`}
                  aria-label={t("canvas.polygonName")}
                  value={resolvedMotionKey}
                  onChange={(e) => setActiveKey(e.target.value)}
                >
                  {motionMaskKeys.map((id) => (
                    <option key={id} value={id}>
                      {motionMasks[id]?.friendly_name || id}
                    </option>
                  ))}
                </select>
                <ConfigSwitchField
                  path={`cameras.${activeCam}.motion.mask.${resolvedMotionKey}.enabled`}
                  label={t("common.enabled")}
                  fallback
                />
              </div>
            ) : null}

            {tab === "objectMasks" && objectMaskKeys.length > 0 ? (
              <div className={styles.fieldList}>
                <select
                  className={`${controls.selectField} ${styles.selectFull}`}
                  aria-label={t("canvas.polygonName")}
                  value={resolvedObjectKey}
                  onChange={(e) => setActiveKey(e.target.value)}
                >
                  {objectMaskKeys.map((id) => (
                    <option key={id} value={id}>
                      {objectMasks[id]?.friendly_name || id}
                    </option>
                  ))}
                </select>
                <ConfigSwitchField
                  path={`cameras.${activeCam}.objects.mask.${resolvedObjectKey}.enabled`}
                  label={t("common.enabled")}
                  fallback
                />
              </div>
            ) : null}

            {coordsReadOnly ? (
              <p className={styles.fieldError} role="alert">
                {t("canvas.pixelCoordsReadOnly")}
              </p>
            ) : isLegacyPixelCoords && canNormalizePixelCoords ? (
              <p className={styles.notice} role="status">
                {t("canvas.pixelCoordsNormalizedHint", {
                  width: detectWidth,
                  height: detectHeight,
                })}
              </p>
            ) : null}

            {activePoints.length > 0 ? (
              <div className={styles.fieldList}>
                <span className={styles.metaText}>
                  {t("canvas.nudgeHint", { index: selectedVertex + 1 })}
                </span>
                {activePoints.map(([px, py], idx) => (
                  <div key={idx} className={styles.coordRow}>
                    <span className={`${styles.metaText} mono`}>
                      #{idx + 1}
                    </span>
                    <input
                      type="number"
                      step="0.005"
                      min={0}
                      max={1}
                      aria-label={`#${idx + 1} X`}
                      className={`${styles.input} tabular`}
                      value={px}
                      disabled={coordsReadOnly}
                      onChange={(e) => {
                        if (coordsReadOnly) return;
                        const v = Number(e.target.value);
                        if (!Number.isFinite(v)) return;
                        const next = activePoints.map((item, i) =>
                          i === idx ? ([v, item[1]] as CanvasPoint) : item,
                        );
                        commitPoints(next);
                      }}
                    />
                    <input
                      type="number"
                      step="0.005"
                      min={0}
                      max={1}
                      aria-label={`#${idx + 1} Y`}
                      className={`${styles.input} tabular`}
                      value={py}
                      disabled={coordsReadOnly}
                      onChange={(e) => {
                        if (coordsReadOnly) return;
                        const v = Number(e.target.value);
                        if (!Number.isFinite(v)) return;
                        const next = activePoints.map((item, i) =>
                          i === idx ? ([item[0], v] as CanvasPoint) : item,
                        );
                        commitPoints(next);
                      }}
                    />
                    <button
                      type="button"
                      className={controls.button}
                      aria-label={`${t("canvas.deletePolygon")} #${idx + 1}`}
                      disabled={coordsReadOnly}
                      onClick={() =>
                        commitPoints(activePoints.filter((_, i) => i !== idx))
                      }
                    >
                      <Trash2 size={14} strokeWidth={1.75} aria-hidden />
                    </button>
                  </div>
                ))}
                <button
                  type="button"
                  className={controls.button}
                  onClick={deleteActiveShape}
                >
                  <Trash2 size={14} strokeWidth={1.75} aria-hidden />
                  {t("canvas.deletePolygon")}
                </button>
              </div>
            ) : null}
          </div>
        </div>
      ) : tab === "tuner" ? (
        <div className={styles.card}>
          <ConfigSwitchField
            path={`cameras.${activeCam}.motion.enabled`}
            globalPath="motion.enabled"
            label={t("canvas.motionEnabled")}
            fallback
          />
          <ConfigNumberField
            path={`cameras.${activeCam}.motion.threshold`}
            globalPath="motion.threshold"
            label={t("canvas.motionThreshold")}
            fallback={30}
          />
          <ConfigNumberField
            path={`cameras.${activeCam}.motion.contour_area`}
            globalPath="motion.contour_area"
            label={t("canvas.motionContourArea")}
            fallback={10}
          />
          <ConfigSwitchField
            path={`cameras.${activeCam}.motion.improve_contrast`}
            globalPath="motion.improve_contrast"
            label={t("canvas.motionImproveContrast")}
          />
          <ConfigNumberField
            path={`cameras.${activeCam}.motion.frame_alpha`}
            globalPath="motion.frame_alpha"
            step="0.01"
            label={t("canvas.motionFrameAlpha")}
            fallback={0.1}
          />
          <ConfigNumberField
            path={`cameras.${activeCam}.motion.frame_height`}
            globalPath="motion.frame_height"
            label={t("canvas.motionFrameHeight")}
            fallback={100}
          />
          <ConfigTagsField
            path={`cameras.${activeCam}.objects.track`}
            globalPath="objects.track"
            label={t("canvas.trackObjects")}
          />
        </div>
      ) : (
        <div className={styles.card}>
          <div className={styles.cardHeader}>
            <h3>{t("canvas.tabs.triggers")}</h3>
            <button
              type="button"
              className={controls.button}
              onClick={() => {
                const name = `trigger_${Object.keys(triggers).length + 1}`;
                stagePatch(
                  `cameras.${activeCam}.semantic_search.triggers.${name}`,
                  {
                    enabled: true,
                    type: "description",
                    data: "delivery driver",
                    threshold: 0.5,
                  },
                );
              }}
            >
              <Plus size={14} strokeWidth={1.75} aria-hidden />
              {t("canvas.addTrigger")}
            </button>
          </div>
          {Object.keys(triggers).length === 0 ? (
            <p className={styles.metaText}>{t("canvas.triggersEmpty")}</p>
          ) : (
            <div className={styles.fieldList}>
              {Object.entries(triggers).map(([key, trig]) => (
                <div key={key} className={styles.card}>
                  <div className={styles.cardHeader}>
                    <strong className="mono">
                      {trig.friendly_name || key}
                    </strong>
                    <div className={styles.btnGroup}>
                      <EffectBadge
                        path={`cameras.${activeCam}.semantic_search.triggers.${key}`}
                      />
                      <button
                        type="button"
                        className={controls.button}
                        onClick={() =>
                          stagePatch(
                            `cameras.${activeCam}.semantic_search.triggers.${key}`,
                            null,
                          )
                        }
                      >
                        <Trash2 size={14} strokeWidth={1.75} aria-hidden />
                      </button>
                    </div>
                  </div>
                  <div className={styles.inlineGrid}>
                    <label className={styles.fieldControlWrap}>
                      <span className={styles.fieldLabel}>
                        {t("canvas.triggerData")}
                      </span>
                      <input
                        type="text"
                        className={styles.input}
                        value={trig.data ?? ""}
                        onChange={(e) =>
                          stagePatch(
                            `cameras.${activeCam}.semantic_search.triggers.${key}.data`,
                            e.target.value,
                          )
                        }
                      />
                    </label>
                    <label className={styles.fieldControlWrap}>
                      <span className={styles.fieldLabel}>
                        {t("canvas.triggerThreshold")}
                      </span>
                      <input
                        type="number"
                        step="0.05"
                        min={0}
                        max={1}
                        className={styles.input}
                        value={trig.threshold ?? 0.5}
                        onChange={(e) =>
                          stagePatch(
                            `cameras.${activeCam}.semantic_search.triggers.${key}.threshold`,
                            Number(e.target.value),
                          )
                        }
                      />
                    </label>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
