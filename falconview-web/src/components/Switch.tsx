/** Accessible toggle switch with external label and decorative SwitchTrack. */
import { useId, type ReactNode } from "react";
import styles from "./Switch.module.css";

type SwitchSize = "sm" | "md";

type SwitchTrackProps = {
  checked: boolean;
  size?: SwitchSize;
};

export function SwitchTrack({ checked, size = "md" }: SwitchTrackProps) {
  return (
    <span
      className={styles.track}
      data-checked={checked ? "true" : "false"}
      data-size={size}
      aria-hidden="true"
    >
      <span className={styles.thumb} />
    </span>
  );
}

type SwitchProps = {
  checked: boolean;
  onChange: () => void;
  disabled?: boolean;
  /** Marks the switch as waiting for its change to apply (aria-busy). */
  busy?: boolean;
  label?: ReactNode;
  labelPosition?: "start" | "end";
  statusText?: string;
  ariaLabel?: string;
  id?: string;
  size?: SwitchSize;
  className?: string;
};

export function Switch({
  checked,
  onChange,
  disabled = false,
  busy = false,
  label,
  labelPosition = "start",
  statusText,
  ariaLabel,
  id,
  size = "md",
  className,
}: SwitchProps) {
  const autoId = useId();
  const buttonId = id ?? autoId;
  const labelId = `${buttonId}-label`;
  const hasVisibleLabel = label !== undefined && label !== null;

  const labelEl = hasVisibleLabel ? (
    <label id={labelId} htmlFor={buttonId} className={styles.label}>
      {label}
    </label>
  ) : null;

  const buttonEl = (
    <button
      id={buttonId}
      type="button"
      role="switch"
      aria-checked={checked}
      aria-disabled={disabled || undefined}
      aria-busy={busy || undefined}
      aria-labelledby={hasVisibleLabel ? labelId : undefined}
      aria-label={!hasVisibleLabel ? ariaLabel : undefined}
      className={styles.switch}
      onClick={() => {
        if (disabled) return;
        onChange();
      }}
    >
      <SwitchTrack checked={checked} size={size} />
    </button>
  );

  return (
    <div
      className={className ? `${styles.root} ${className}` : styles.root}
      data-disabled={disabled ? "true" : undefined}
    >
      {labelPosition === "start" ? labelEl : null}
      {buttonEl}
      {labelPosition === "end" ? labelEl : null}
      {statusText ? <span className={styles.status}>{statusText}</span> : null}
    </div>
  );
}
