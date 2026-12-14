/**
 * Visual Canvas Workbench (/settings/canvas, DESIGN.md section 10):
 *  - Zones, Motion Masks, Object Masks over camera snapshot
 *  - Normalized [0..1] pointer click/drag AND keyboard arrow-key vertex nudging
 *    plus exact numeric X/Y inputs for accessible editing
 *  - Motion Tuner & Object Filters
 *  - Semantic & Object Triggers
 */
import { Plus, Trash2 } from "lucide-react";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { getApiBase } from "@/api/baseUrl";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { formatCoordinateString, parseCoordinateString } from "./configOps";
import { EffectBadge } from "./EffectBadge";
import {
  ConfigNumberField,
  ConfigSwitchField,
  ConfigTagsField,
} from "./FieldRow";
import { useSettingsContext } from "./SettingsContext";
import type { CanvasPoint, CanvasTab } from "./types";
import styles from "./Settings.module.css";

function normalizeMaskArray(value: unknown): string[] {
  if (Array.isArray(value))
    return value.filter((v): v is string => typeof v === "string");
  if (typeof value === "string" && value.trim()) return [value];
  return [];
}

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
  const svgRef = useRef<SVGSVGElement>(null);

  const zones =
    getValue<
      Record<
        string,
        { coordinates?: string; objects?: string[]; inertia?: number }
      >
    >(`cameras.${activeCam}.zones`, {}) ?? {};
  const zoneNames = Object.keys(zones);

  const motionMasks = normalizeMaskArray(
    getValue(`cameras.${activeCam}.motion.mask`, []),
  );
  const objectMasks = normalizeMaskArray(
    getValue(`cameras.${activeCam}.objects.mask`, []),
  );

  // Resolve currently active polygon string + updater based on active sub-tab
  const polygonMode =
    tab === "zones" || tab === "motionMasks" || tab === "objectMasks";

  const resolvedZoneKey = zoneNames.includes(activeKey)
    ? activeKey
    : (zoneNames[0] ?? "");
  const resolvedMaskIdx = (() => {
    const n = Number(activeKey);
    const list = tab === "motionMasks" ? motionMasks : objectMasks;
    return Number.isInteger(n) && n >= 0 && n < list.length ? n : 0;
  })();

  const activeCoords = (() => {
    if (!activeCam) return "";
    if (tab === "zones") {
      return resolvedZoneKey ? (zones[resolvedZoneKey]?.coordinates ?? "") : "";
    }
    if (tab === "motionMasks") {
      return motionMasks[resolvedMaskIdx] ?? "";
    }
    if (tab === "objectMasks") {
      return objectMasks[resolvedMaskIdx] ?? "";
    }
    return "";
  })();

  const activePoints = parseCoordinateString(activeCoords);

  const commitPoints = (points: CanvasPoint[]) => {
    const serialized = formatCoordinateString(points);
    if (tab === "zones" && resolvedZoneKey) {
      stagePatch(
        `cameras.${activeCam}.zones.${resolvedZoneKey}.coordinates`,
        serialized,
      );
    } else if (tab === "motionMasks") {
      const next = [...motionMasks];
      next[resolvedMaskIdx] = serialized;
      stagePatch(`cameras.${activeCam}.motion.mask`, next);
    } else if (tab === "objectMasks") {
      const next = [...objectMasks];
      next[resolvedMaskIdx] = serialized;
      stagePatch(`cameras.${activeCam}.objects.mask`, next);
    }
  };

  const handleSvgClick = (e: React.MouseEvent<SVGSVGElement>) => {
    if (!polygonMode) return;
    if (tab === "zones" && !resolvedZoneKey) return;
    if (tab === "motionMasks" && motionMasks.length === 0) return;
    if (tab === "objectMasks" && objectMasks.length === 0) return;
    const svg = svgRef.current;
    if (!svg) return;
    const rect = svg.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const x = Math.min(1, Math.max(0, (e.clientX - rect.left) / rect.width));
    const y = Math.min(1, Math.max(0, (e.clientY - rect.top) / rect.height));
    const next = [
      ...activePoints,
      [Number(x.toFixed(3)), Number(y.toFixed(3))] as CanvasPoint,
    ];
    setSelectedVertex(next.length - 1);
    commitPoints(next);
  };

  const nudgeVertex = (dx: number, dy: number) => {
    const pt = activePoints[selectedVertex];
    if (!pt) return;
    const next = activePoints.map((item, idx) =>
      idx === selectedVertex
        ? ([
            Number(Math.min(1, Math.max(0, item[0] + dx)).toFixed(3)),
            Number(Math.min(1, Math.max(0, item[1] + dy)).toFixed(3)),
          ] as CanvasPoint)
        : item,
    );
    commitPoints(next);
  };

  const handleVertexKeyDown = (e: React.KeyboardEvent, idx: number) => {
    const step = e.shiftKey ? 0.02 : 0.005;
    if (e.key === "ArrowLeft") {
      e.preventDefault();
      setSelectedVertex(idx);
      nudgeVertex(-step, 0);
    } else if (e.key === "ArrowRight") {
      e.preventDefault();
      setSelectedVertex(idx);
      nudgeVertex(step, 0);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setSelectedVertex(idx);
      nudgeVertex(0, -step);
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      setSelectedVertex(idx);
      nudgeVertex(0, step);
    } else if (e.key === "Delete" || e.key === "Backspace") {
      e.preventDefault();
      const next = activePoints.filter((_, i) => i !== idx);
      setSelectedVertex(Math.max(0, idx - 1));
      commitPoints(next);
    }
  };

  const addShape = () => {
    const defaultCoords = "0.200,0.200,0.800,0.200,0.800,0.800,0.200,0.800";
    if (tab === "zones") {
      const name = `zone_${zoneNames.length + 1}`;
      stagePatch(`cameras.${activeCam}.zones.${name}`, {
        coordinates: defaultCoords,
        inertia: 3,
      });
      setActiveKey(name);
    } else if (tab === "motionMasks") {
      const next = [...motionMasks, defaultCoords];
      stagePatch(`cameras.${activeCam}.motion.mask`, next);
      setActiveKey(String(next.length - 1));
    } else if (tab === "objectMasks") {
      const next = [...objectMasks, defaultCoords];
      stagePatch(`cameras.${activeCam}.objects.mask`, next);
      setActiveKey(String(next.length - 1));
    }
  };

  const deleteActiveShape = () => {
    if (tab === "zones" && resolvedZoneKey) {
      stagePatch(`cameras.${activeCam}.zones.${resolvedZoneKey}`, null);
      setActiveKey("");
    } else if (tab === "motionMasks" && motionMasks.length > 0) {
      stagePatch(
        `cameras.${activeCam}.motion.mask`,
        motionMasks.filter((_, i) => i !== resolvedMaskIdx),
      );
      setActiveKey("0");
    } else if (tab === "objectMasks" && objectMasks.length > 0) {
      stagePatch(
        `cameras.${activeCam}.objects.mask`,
        objectMasks.filter((_, i) => i !== resolvedMaskIdx),
      );
      setActiveKey("0");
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
            className={styles.select}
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
            <div className={styles.canvasStage}>
              <img
                src={`${getApiBase()}${encodeURIComponent(activeCam)}/latest.jpg?h=720`}
                alt={cameraLabel(activeCam)}
                className={styles.canvasImage}
              />
              <svg
                ref={svgRef}
                viewBox="0 0 1 1"
                preserveAspectRatio="none"
                className={styles.canvasSvg}
                data-testid="canvas-svg"
                onClick={handleSvgClick}
              >
                {activePoints.length >= 2 ? (
                  <polygon
                    points={activePoints.map(([x, y]) => `${x},${y}`).join(" ")}
                    fill="rgba(29, 100, 216, 0.25)"
                    stroke="#5e9beb"
                    strokeWidth="0.005"
                  />
                ) : null}
                {activePoints.map(([x, y], idx) => (
                  <circle
                    key={idx}
                    cx={x}
                    cy={y}
                    r={idx === selectedVertex ? 0.018 : 0.013}
                    fill={idx === selectedVertex ? "#f5a524" : "#ffffff"}
                    stroke="#14181f"
                    strokeWidth="0.004"
                    tabIndex={0}
                    role="slider"
                    aria-label={`${t("canvas.vertices")} #${idx + 1}`}
                    aria-valuetext={`${x}, ${y}`}
                    onClick={(ev) => {
                      ev.stopPropagation();
                      setSelectedVertex(idx);
                    }}
                    onKeyDown={(ev) => handleVertexKeyDown(ev, idx)}
                  />
                ))}
              </svg>
            </div>
            <p className={styles.metaText}>{t("canvas.clickHint")}</p>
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
                  className={styles.select}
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

            {tab === "motionMasks" && motionMasks.length > 0 ? (
              <select
                className={styles.select}
                value={String(resolvedMaskIdx)}
                onChange={(e) => setActiveKey(e.target.value)}
              >
                {motionMasks.map((_, i) => (
                  <option key={i} value={String(i)}>
                    Mask #{i + 1}
                  </option>
                ))}
              </select>
            ) : null}

            {tab === "objectMasks" && objectMasks.length > 0 ? (
              <select
                className={styles.select}
                value={String(resolvedMaskIdx)}
                onChange={(e) => setActiveKey(e.target.value)}
              >
                {objectMasks.map((_, i) => (
                  <option key={i} value={String(i)}>
                    Mask #{i + 1}
                  </option>
                ))}
              </select>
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
                      onChange={(e) => {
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
                      onChange={(e) => {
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
            label={t("cameras.fields.enabled")}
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
