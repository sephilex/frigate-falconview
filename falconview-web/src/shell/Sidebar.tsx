/**
 * Floating Liquid Glass sidebar (DESIGN.md sections 2.7 and 7.1). 208px or
 * a 64px icon rail (persisted); 1024 to 1199px always shows the rail and
 * below 640px it turns into a top bar. Collapsed labels stay in the DOM as
 * visually hidden text, so every link keeps its accessible name.
 */
import { useCallback, useEffect, useState } from "react";
import { PanelLeftClose, PanelLeftOpen } from "lucide-react";
import { Link, useLocation } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { getBasePath } from "@/api/baseUrl";
import { useAuth } from "@/auth/useAuth";
import { useUiStore } from "@/state/uiStore";
import { visibleNavGroups } from "./navigation";
import styles from "./Sidebar.module.css";

interface SidebarProps {
  navRef?: (el: HTMLElement | null) => void;
}

export function Sidebar({ navRef }: SidebarProps = {}) {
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

  // The mobile bar fades its trailing edge only while items remain hidden
  // past it, so the last item is not blurred once scrolled into view.
  const [navEl, setNavEl] = useState<HTMLElement | null>(null);
  const [overflowEnd, setOverflowEnd] = useState(false);
  const setRefs = useCallback(
    (el: HTMLElement | null) => {
      setNavEl(el);
      navRef?.(el);
    },
    [navRef],
  );
  useEffect(() => {
    if (!navEl) return;
    const update = () =>
      setOverflowEnd(
        navEl.scrollLeft + navEl.clientWidth < navEl.scrollWidth - 1,
      );
    update();
    navEl.addEventListener("scroll", update, { passive: true });
    window.addEventListener("resize", update);
    const observer =
      typeof ResizeObserver === "undefined" ? null : new ResizeObserver(update);
    observer?.observe(navEl);
    return () => {
      navEl.removeEventListener("scroll", update);
      window.removeEventListener("resize", update);
      observer?.disconnect();
    };
  }, [navEl, collapsed, groups.length]);

  return (
    <nav
      ref={setRefs}
      className={styles.sidebar}
      data-collapsed={collapsed ? "true" : "false"}
      data-overflow-end={overflowEnd ? "true" : undefined}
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
