/**
 * Minimal pure-SVG sparkline for F5a performance history.
 * Per DESIGN.md section 6.12: never draw synthetic zeros or fake curves
 * when fewer than 2 valid data points exist.
 */
import { useId } from "react";
import styles from "./System.module.css";

type SparklineProps = {
  label: string;
  unit: string;
  values: number[];
  windowLabel?: string;
  tone?: "accent" | "ok" | "attention";
  height?: number;
};

export function Sparkline({
  label,
  unit,
  values,
  windowLabel,
  tone = "accent",
  height = 56,
}: SparklineProps) {
  const id = useId();
  const valid = values.filter(
    (v) => typeof v === "number" && Number.isFinite(v),
  );

  if (valid.length < 2) {
    return (
      <div className={styles.sparkCard}>
        <div className={styles.sparkHead}>
          <span className={styles.sparkTitle}>{label}</span>
          <span className={styles.metaText}>-</span>
        </div>
        <p className={styles.metaText}>--</p>
      </div>
    );
  }

  const width = 260;
  const pad = 4;
  const min = Math.min(...valid);
  const max = Math.max(...valid);
  const span = max - min || 1;

  const points = valid.map((val, idx) => {
    const x = pad + (idx / (valid.length - 1)) * (width - pad * 2);
    const y =
      height - pad - ((val - min) / span) * Math.max(8, height - pad * 2);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });

  const polylinePoints = points.join(" ");
  const areaPoints = `${pad},${height - pad} ${polylinePoints} ${width - pad},${height - pad}`;
  const latest = valid[valid.length - 1];
  const formatValue = (v: number) =>
    unit === "%" ? `${v.toFixed(1)}%` : `${v.toFixed(1)} ${unit}`;

  return (
    <div className={styles.sparkCard}>
      <div className={styles.sparkHead}>
        <span className={styles.sparkTitle}>{label}</span>
        <strong className={`${styles.sparkValue} tabular`}>
          {formatValue(latest)}
        </strong>
      </div>
      <svg
        viewBox={`0 0 ${width} ${height}`}
        preserveAspectRatio="none"
        className={styles.sparkSvg}
        data-tone={tone}
        role="img"
        aria-labelledby={id}
      >
        <title id={id}>
          {`${label}: ${formatValue(latest)} (${min.toFixed(1)} - ${max.toFixed(1)})`}
        </title>
        <polygon points={areaPoints} className={styles.sparkArea} />
        <polyline
          points={polylinePoints}
          fill="none"
          vectorEffect="non-scaling-stroke"
          className={styles.sparkLine}
        />
      </svg>
      <div className={styles.sparkFoot}>
        <span className="tabular">
          {min.toFixed(1)} - {formatValue(max)}
        </span>
        {windowLabel ? <span>{windowLabel}</span> : null}
      </div>
    </div>
  );
}
