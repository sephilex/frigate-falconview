/** Minimal Liquid Glass shell: floating top capsules and the page outlet. */
import { Activity, House, Undo2 } from "lucide-react";
import { NavLink, Outlet } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { getBasePath } from "@/api/baseUrl";
import { useUiStore } from "@/state/uiStore";
import styles from "./AppShell.module.css";
import { switchToClassic } from "./classicUi";

export function AppShell() {
  const { t } = useTranslation();
  const base = getBasePath();
  // follows the manual theme too, unlike a prefers-color-scheme <source>
  const scheme = useUiStore((s) => s.resolvedScheme);

  return (
    <div className={styles.shell}>
      <header className={styles.topbar}>
        <div className={`${styles.capsule} ${styles.brand}`}>
          <img
            src={`${base}fv/assets/${scheme === "dark" ? "falcon-dark" : "falcon"}.png`}
            alt=""
            width={24}
            height={24}
            className={styles.logo}
          />
          <span>{t("brand")}</span>
        </div>

        <nav className={styles.capsule} aria-label={t("nav.label")}>
          <NavLink to="/" end className={({ isActive }) => navClass(isActive)}>
            <House size={16} strokeWidth={1.75} aria-hidden />
            {t("nav.home")}
          </NavLink>
          <NavLink to="/probe" className={({ isActive }) => navClass(isActive)}>
            <Activity size={16} strokeWidth={1.75} aria-hidden />
            {t("nav.probe")}
          </NavLink>
        </nav>

        <div className={styles.capsule}>
          <button
            type="button"
            className={styles.navItem}
            onClick={() => switchToClassic()}
          >
            <Undo2 size={16} strokeWidth={1.75} aria-hidden />
            {t("actions.switchToClassic")}
          </button>
        </div>
      </header>

      <main className={styles.main}>
        <Outlet />
      </main>
    </div>
  );
}

function navClass(active: boolean): string {
  return active ? `${styles.navItem} ${styles.navItemActive}` : styles.navItem;
}
