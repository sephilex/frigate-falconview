/**
 * Main Liquid Glass shell: skip link, floating sidebar, global banners,
 * floating top tools, the page outlet and the command palette. Rendered
 * only outside safe_mode and after auth is ready.
 */
import { useCallback, useEffect, useState } from "react";
import { Outlet } from "react-router-dom";
import { useTranslation } from "react-i18next";
import styles from "./AppShell.module.css";
import {
  applyShellChrome,
  clearShellChrome,
  SHELL_CHROME_EVENT,
} from "./chrome";
import { CommandPalette } from "./CommandPalette";
import { GlobalBanners } from "./GlobalBanners";
import { usePaletteShortcut } from "./palette";
import { Sidebar } from "./Sidebar";
import { Topbar } from "./Topbar";
import { TopbarSlotContext } from "./topbarSlot";

export const MAIN_ID = "fv-main";

/** Matches the Sidebar.module.css breakpoint where the nav becomes a bar. */
const MOBILE_NAV_QUERY = "(max-width: 639.98px)";

export function AppShell() {
  const { t } = useTranslation();
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [toolsEl, setToolsEl] = useState<HTMLDivElement | null>(null);
  const [navEl, setNavEl] = useState<HTMLElement | null>(null);
  const [bannersEl, setBannersEl] = useState<HTMLDivElement | null>(null);
  const [topbarEl, setTopbarEl] = useState<HTMLElement | null>(null);
  const openPalette = useCallback(() => setPaletteOpen(true), []);
  usePaletteShortcut(openPalette);

  useEffect(() => {
    const root = document.documentElement;
    const mobile = window.matchMedia?.(MOBILE_NAV_QUERY);
    const update = () => {
      // Below 640px the nav is a sticky bar above the column, so the top
      // bar sticks under it and the page loses its height too.
      let navH = 0;
      if (navEl && mobile?.matches) {
        const style = getComputedStyle(navEl);
        navH =
          navEl.getBoundingClientRect().height +
          (parseFloat(style.marginBlockStart) || 0) +
          (parseFloat(style.marginBlockEnd) || 0);
      }
      const bannersH = bannersEl?.getBoundingClientRect().height ?? 0;
      const topbarH = topbarEl?.getBoundingClientRect().height ?? 0;
      const changed = applyShellChrome(root, {
        navH,
        topOffset: navH + bannersH + topbarH,
      });
      if (changed) window.dispatchEvent(new Event(SHELL_CHROME_EVENT));
    };
    update();
    mobile?.addEventListener?.("change", update);
    const observer =
      typeof ResizeObserver === "undefined" ? null : new ResizeObserver(update);
    for (const el of [navEl, bannersEl, topbarEl]) {
      if (el) observer?.observe(el);
    }
    return () => {
      observer?.disconnect();
      mobile?.removeEventListener?.("change", update);
      clearShellChrome(root);
    };
  }, [navEl, bannersEl, topbarEl]);

  return (
    <div className={styles.shell}>
      <a
        className={styles.skip}
        href={`#${MAIN_ID}`}
        onClick={(event) => {
          // a hash change would be read as an upstream "/#camera" link
          event.preventDefault();
          document.getElementById(MAIN_ID)?.focus();
        }}
      >
        {t("shell.skipToContent")}
      </a>
      <Sidebar navRef={setNavEl} />
      <div className={styles.column}>
        <div ref={setBannersEl}>
          <GlobalBanners />
        </div>
        <Topbar
          onOpenPalette={openPalette}
          toolsRef={setToolsEl}
          topbarRef={setTopbarEl}
        />
        <main id={MAIN_ID} className={styles.main} tabIndex={-1}>
          <TopbarSlotContext.Provider value={toolsEl}>
            <Outlet />
          </TopbarSlotContext.Provider>
        </main>
      </div>
      <CommandPalette
        open={paletteOpen}
        onClose={() => setPaletteOpen(false)}
      />
    </div>
  );
}
