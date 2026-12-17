/**
 * Inheritance status indicator for per-camera overrides (DESIGN.md section 6.8).
 * Displays "Inherited from global" vs "Overridden" (+ optional profile note),
 * global comparison value, and "Reset to global" staging undefined into the patch bar.
 */
import { Link2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { formatReadableValue } from "./configOps";
import styles from "./Settings.module.css";

type InheritanceChipProps = {
  state: "inherited" | "overridden" | "profile";
  globalValue: unknown;
  profileName?: string | null;
  onResetToGlobal?: () => void;
};

export function InheritanceChip({
  state,
  globalValue,
  profileName,
  onResetToGlobal,
}: InheritanceChipProps) {
  const { t } = useTranslation(["fv/settings"]);

  return (
    <div className={styles.inheritRow}>
      <span className={styles.inheritBadge} data-state={state}>
        <Link2 size={12} strokeWidth={1.75} aria-hidden />
        {state === "profile" && profileName
          ? t("inheritance.profile", { name: profileName })
          : state === "overridden"
            ? t("inheritance.overridden")
            : t("inheritance.inherited")}
      </span>
      <span className={styles.metaText}>
        {t("inheritance.globalValue", {
          value: formatReadableValue(globalValue, {
            trueLabel: t("common.enabled"),
            falseLabel: t("common.disabled"),
          }),
        })}
      </span>
      {state !== "inherited" && onResetToGlobal ? (
        <button
          type="button"
          className={styles.linkResetBtn}
          onClick={onResetToGlobal}
        >
          {t("inheritance.resetToGlobal")}
        </button>
      ) : null}
    </div>
  );
}
