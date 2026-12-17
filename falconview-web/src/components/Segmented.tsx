/** Segmented control built on native radio inputs (keyboard and AT ready). */
import { useId } from "react";
import styles from "./controls.module.css";

export type SegmentedOption<T extends string | number> = {
  value: T;
  label: string;
};

type SegmentedProps<T extends string | number> = {
  legend: string;
  value: T;
  options: readonly SegmentedOption<T>[];
  onChange: (value: T) => void;
  /** Visually hides the legend while keeping it for assistive tech. */
  hideLegend?: boolean;
  /** Stretches segments evenly across the full container width. */
  block?: boolean;
};

export function Segmented<T extends string | number>({
  legend,
  value,
  options,
  onChange,
  hideLegend = false,
  block = false,
}: SegmentedProps<T>) {
  const name = useId();
  return (
    <fieldset className={styles.segmentedField}>
      <legend className={hideLegend ? "sr" : styles.legend}>{legend}</legend>
      <div
        className={
          block
            ? `${styles.segmented} ${styles.segmentedBlock}`
            : styles.segmented
        }
      >
        {options.map((option) => (
          <label key={String(option.value)} className={styles.segment}>
            <input
              type="radio"
              name={name}
              className={styles.segmentInput}
              checked={option.value === value}
              onChange={() => onChange(option.value)}
            />
            <span>{option.label}</span>
          </label>
        ))}
      </div>
    </fieldset>
  );
}
