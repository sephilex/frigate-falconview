/**
 * Solo playback ROI drawing overlay for Motion Search: supports either
 * click-to-add normalized polygon vertices or pointer drag-to-box selection.
 */
import {
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { useTranslation } from "react-i18next";
import styles from "./Playback.module.css";

type MotionSearchOverlayProps = {
  points: number[][];
  onChange: (points: number[][]) => void;
};

type DragOrigin = {
  x: number;
  y: number;
  moved: boolean;
  priorPoints: number[][];
};

function clamp01(value: number): number {
  return Math.min(1, Math.max(0, Math.round(value * 1000) / 1000));
}

function toNormalized(
  el: HTMLElement,
  clientX: number,
  clientY: number,
): [number, number] {
  const rect = el.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) return [0.5, 0.5];
  return [
    clamp01((clientX - rect.left) / rect.width),
    clamp01((clientY - rect.top) / rect.height),
  ];
}

export function MotionSearchOverlay({
  points,
  onChange,
}: MotionSearchOverlayProps) {
  const { t } = useTranslation(["fv/live"]);
  const dragRef = useRef<DragOrigin | null>(null);
  const [drawingBox, setDrawingBox] = useState(false);

  const handlePointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    const [x, y] = toNormalized(
      event.currentTarget,
      event.clientX,
      event.clientY,
    );
    dragRef.current = { x, y, moved: false, priorPoints: points };
    if (typeof event.currentTarget.setPointerCapture === "function") {
      try {
        event.currentTarget.setPointerCapture(event.pointerId);
      } catch {
        // Synthetic pointer events in unit tests may lack active capture state.
      }
    }
  };

  const handlePointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    if (!drag) return;
    const [x, y] = toNormalized(
      event.currentTarget,
      event.clientX,
      event.clientY,
    );
    if (!drag.moved && Math.hypot(x - drag.x, y - drag.y) < 0.015) {
      return;
    }
    drag.moved = true;
    setDrawingBox(true);
    const minX = Math.min(drag.x, x);
    const maxX = Math.max(drag.x, x);
    const minY = Math.min(drag.y, y);
    const maxY = Math.max(drag.y, y);
    onChange([
      [minX, minY],
      [maxX, minY],
      [maxX, maxY],
      [minX, maxY],
    ]);
  };

  const handlePointerUp = (event: ReactPointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    dragRef.current = null;
    setDrawingBox(false);
    if (!drag) return;
    if (!drag.moved) {
      const [x, y] = toNormalized(
        event.currentTarget,
        event.clientX,
        event.clientY,
      );
      onChange([...drag.priorPoints, [x, y]]);
    }
  };

  const svgPoints = points.map(([x, y]) => `${x},${y}`).join(" ");

  return (
    <div
      className={styles.msOverlay}
      role="application"
      aria-label={t("motionSearch.drawAria")}
      data-testid="motion-search-overlay"
      data-drawing-box={drawingBox ? "true" : "false"}
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={handlePointerUp}
      onPointerCancel={() => {
        dragRef.current = null;
        setDrawingBox(false);
      }}
    >
      <svg
        className={styles.msSvg}
        viewBox="0 0 1 1"
        preserveAspectRatio="none"
      >
        {points.length >= 3 && (
          <polygon className={styles.msPolygon} points={svgPoints} />
        )}
        {points.length === 2 && (
          <polyline className={styles.msPolygon} points={svgPoints} />
        )}
        {points.map(([x, y], index) => (
          <circle
            key={`${x}-${y}-${index}`}
            className={styles.msPoint}
            cx={x}
            cy={y}
            r={0.014}
          />
        ))}
      </svg>
    </div>
  );
}
