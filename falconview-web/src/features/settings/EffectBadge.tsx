/**
 * Three-tier effect badge (DESIGN.md section 6.7).
 * "immediate" stays neutral while idle and turns green for 4s after saving.
 */
import { Check, RotateCw, Unplug, Zap } from "lucide-react";
import { useTranslation } from "react-i18next";
import { classifyEffect, summarizeEffects } from "./effectMeta";
import type { EffectTier } from "./types";
import styles from "./Settings.module.css";

export function EffectBadge({
  path,
  tier: explicitTier,
  recentlySaved = false,
}: {
  path?: string;
  tier?: EffectTier;
  recentlySaved?: boolean;
}) {
  const { t } = useTranslation(["fv/settings"]);
  const tier = explicitTier ?? (path ? classifyEffect(path) : "immediate");

  if (tier === "immediate" && recentlySaved) {
    return (
      <span
        className={styles.effectBadge}
        data-tier="immediate"
        data-saved="true"
      >
        <Check size={12} strokeWidth={2} aria-hidden />
        {t("effect.appliedNow")}
      </span>
    );
  }

  const Icon =
    tier === "restart" ? RotateCw : tier === "reconnect" ? Unplug : Zap;

  return (
    <span className={styles.effectBadge} data-tier={tier}>
      <Icon size={12} strokeWidth={1.75} aria-hidden />
      {t(`effect.${tier}`)}
    </span>
  );
}

/** Summarizes the heaviest reload impact for a card or section header. */
export function SectionEffectSummary({ paths }: { paths: readonly string[] }) {
  const { t } = useTranslation(["fv/settings"]);
  const summary = summarizeEffects(paths);

  if (summary.heaviest === "restart") {
    return (
      <span className={styles.effectBadge} data-tier="restart">
        <RotateCw size={12} strokeWidth={1.75} aria-hidden />
        {t("effect.sectionSummaryRestart", { count: summary.restartCount })}
      </span>
    );
  }

  if (summary.heaviest === "reconnect") {
    return (
      <span className={styles.effectBadge} data-tier="reconnect">
        <Unplug size={12} strokeWidth={1.75} aria-hidden />
        {t("effect.sectionSummaryReconnect")}
      </span>
    );
  }

  return (
    <span className={styles.effectBadge} data-tier="immediate">
      <Zap size={12} strokeWidth={1.75} aria-hidden />
      {t("effect.sectionSummaryImmediate")}
    </span>
  );
}
