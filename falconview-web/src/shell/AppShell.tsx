/**
 * Main Liquid Glass shell: skip link, floating sidebar, global banners,
 * floating top tools, the page outlet and the command palette. Rendered
 * only outside safe_mode and after auth is ready.
 */
import { useCallback, useEffect, useState } from "react";
import { Outlet } from "react-router-dom";
import { useTranslation } from "react-i18next";
import styles from "./AppShell.module.css";
import { CommandPalette } from "./CommandPalette";
import { GlobalBanners } from "./GlobalBanners";
import { usePaletteShortcut } from "./palette";
import { Sidebar } from "./Sidebar";
import { Topbar } from "./Topbar";
import { TopbarSlotContext } from "./topbarSlot";

export const MAIN_ID = "fv-main";

export function AppShell() {
  const { t } = useTranslation();
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [toolsEl, setToolsEl] = useState<HTMLDivElement | null>(null);
  const [columnEl, setColumnEl] = useState<HTMLDivElement | null>(null);
  const [bannersEl, setBannersEl] = useState<HTMLDivElement | null>(null);
  const [topbarEl, setTopbarEl] = useState<HTMLElement | null>(null);
  const openPalette = useCallback(() => setPaletteOpen(true), []);
  usePaletteShortcut(openPalette);

  useEffect(() => {
    if (!columnEl) return;
    const updateOffset = () => {
      const bannersH = bannersEl?.getBoundingClientRect().height ?? 0;
      const topbarH = topbarEl?.getBoundingClientRect().height ?? 0;
      const totalHeight = Math.round(bannersH + topbarH);
      if (totalHeight > 0) {
        columnEl.style.setProperty("--page-top-offset", `${totalHeight}px`);
      } else {
        columnEl.style.removeProperty("--page-top-offset");
      }
    };
    updateOffset();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(updateOffset);
    if (bannersEl) observer.observe(bannersEl);
    if (topbarEl) observer.observe(topbarEl);
    return () => observer.disconnect();
  }, [columnEl, bannersEl, topbarEl]);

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
      <Sidebar />
      <div ref={setColumnEl} className={styles.column}>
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
