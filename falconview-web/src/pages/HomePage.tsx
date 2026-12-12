/** /fv/ landing page: preview notice, appearance, probe and classic entry. */
import { Activity, Undo2 } from "lucide-react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Segmented } from "@/components/Segmented";
import controls from "@/components/controls.module.css";
import { switchToClassic } from "@/shell/classicUi";
import { THEME_PREFERENCES, type ThemePreference } from "@/state/theme";
import { useUiStore } from "@/state/uiStore";
import styles from "./pages.module.css";

export default function HomePage() {
  const { t } = useTranslation();
  const theme = useUiStore((s) => s.theme);
  const resolved = useUiStore((s) => s.resolvedScheme);
  const setTheme = useUiStore((s) => s.setTheme);

  const themeLabel = (value: ThemePreference) =>
    value === "system"
      ? t("theme.systemResolved", { scheme: t(`theme.scheme.${resolved}`) })
      : t(`theme.${value}`);

  return (
    <div className={styles.page}>
      <header className={styles.header}>
        <h1>{t("home.title")}</h1>
        <p className={styles.lead}>{t("home.intro")}</p>
      </header>

      <div className={styles.cards}>
        <section className={styles.card}>
          <h2>{t("home.probeTitle")}</h2>
          <p className={styles.body}>{t("home.probeBody")}</p>
          <Link
            to="/probe"
            className={`${controls.button} ${controls.primary}`}
          >
            <Activity size={16} strokeWidth={1.75} aria-hidden />
            {t("actions.openProbe")}
          </Link>
        </section>

        <section className={styles.card}>
          <Segmented<ThemePreference>
            legend={t("theme.legend")}
            value={theme}
            options={THEME_PREFERENCES.map((value) => ({
              value,
              label: themeLabel(value),
            }))}
            onChange={setTheme}
          />
        </section>

        <section className={styles.card}>
          <h2>{t("home.classicTitle")}</h2>
          <p className={styles.body}>{t("home.classicBody")}</p>
          <button
            type="button"
            className={controls.button}
            onClick={() => switchToClassic()}
          >
            <Undo2 size={16} strokeWidth={1.75} aria-hidden />
            {t("actions.switchToClassic")}
          </button>
        </section>
      </div>
    </div>
  );
}
