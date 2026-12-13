/**
 * Floating Liquid Glass sidebar (DESIGN.md sections 2.7 and 7.1). 208px or
 * a 64px icon rail (persisted); 1024 to 1199px always shows the rail and
 * below 640px it turns into a top bar. Collapsed labels stay in the DOM as
 * visually hidden text, so every link keeps its accessible name.
 */
import { PanelLeftClose, PanelLeftOpen } from "lucide-react";
import { Link, useLocation } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { getBasePath } from "@/api/baseUrl";
import { useAuth } from "@/auth/useAuth";
import { useUiStore } from "@/state/uiStore";
import { visibleNavGroups } from "./navigation";
import styles from "./Sidebar.module.css";

export function Sidebar() {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const collapsed = useUiStore((s) => s.navCollapsed);
  const setCollapsed = useUiStore((s) => s.setNavCollapsed);
  const scheme = useUiStore((s) => s.resolvedScheme);
  const { pathname } = useLocation();
  const groups = visibleNavGroups(isAdmin);
  // "/" must not match every page, yet /live/:camera belongs to "live"
  const isActive = (id: string, path: string) =>
    id === "live"
      ? pathname === "/" || pathname.startsWith("/live/")
      : pathname === path || pathname.startsWith(`${path}/`);
  const toggleLabel = collapsed ? t("nav.expand") : t("nav.collapse");

  return (
    <nav
      className={styles.sidebar}
      data-collapsed={collapsed ? "true" : "false"}
      aria-label={t("nav.label")}
    >
      <div className={styles.brand}>
        <img
          src={`${getBasePath()}fv/assets/${scheme === "dark" ? "falcon-dark" : "falcon"}.png`}
          alt=""
          width={28}
          height={28}
          className={styles.logo}
        />
        <span className={styles.label}>{t("brand")}</span>
      </div>

      {groups.map((group) => (
        <div
          key={group.id}
          className={styles.group}
          role="group"
          aria-labelledby={`nav-group-${group.id}`}
        >
          <div id={`nav-group-${group.id}`} className={styles.groupTitle}>
            <span className={styles.label}>{t(`nav.groups.${group.id}`)}</span>
          </div>
          <ul className={styles.list}>
            {group.items.map(({ id, path, icon: Icon }) => (
              <li key={id}>
                <Link
                  to={path}
                  className={
                    isActive(id, path)
                      ? `${styles.item} ${styles.active}`
                      : styles.item
                  }
                  aria-current={isActive(id, path) ? "page" : undefined}
                  title={t(`nav.items.${id}`)}
                  data-nav={id}
                >
                  <Icon size={20} strokeWidth={1.75} aria-hidden />
                  <span className={styles.label}>{t(`nav.items.${id}`)}</span>
                </Link>
              </li>
            ))}
          </ul>
        </div>
      ))}

      <div className={styles.end}>
        <button
          type="button"
          className={`${styles.item} ${styles.toggle}`}
          aria-pressed={collapsed}
          aria-label={toggleLabel}
          title={toggleLabel}
          onClick={() => setCollapsed(!collapsed)}
        >
          {collapsed ? (
            <PanelLeftOpen size={20} strokeWidth={1.75} aria-hidden />
          ) : (
            <PanelLeftClose size={20} strokeWidth={1.75} aria-hidden />
          )}
          <span className={styles.label}>{t("nav.collapse")}</span>
        </button>
      </div>
    </nav>
  );
}
