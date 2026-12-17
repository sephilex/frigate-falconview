/**
 * Floating top tools (DESIGN.md section 7.1): no full width band. The title
 * sits on the content, the page sections and the global tools live in glass
 * capsules, and related buttons share one capsule.
 */
import { ChevronLeft, Search } from "lucide-react";
import { useLayoutEffect, useRef } from "react";
import { Link, useLocation } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/auth/useAuth";
import { AccountMenu } from "./AccountMenu";
import { DatabaseBadge } from "./DatabaseBadge";
import { ADMIN_SECTIONS, resolvePageMeta } from "./navigation";
import { ProfileSelector } from "./ProfileSelector";
import styles from "./Topbar.module.css";

type TopbarProps = {
  onOpenPalette: () => void;
  toolsRef?: (el: HTMLDivElement | null) => void;
  topbarRef?: (el: HTMLElement | null) => void;
};

export function Topbar({ onOpenPalette, toolsRef, topbarRef }: TopbarProps) {
  const { t } = useTranslation();
  const { pathname } = useLocation();
  const auth = useAuth();
  const meta = resolvePageMeta(pathname);
  const title = meta.camera
    ? auth.cameraLabel(meta.camera)
    : meta.titleKey
      ? t(meta.titleKey)
      : null;

  return (
    <header ref={topbarRef} className={styles.topbar}>
      <div className={styles.titleGroup}>
        {meta.camera ? (
          <Link
            to="/"
            className={styles.iconButton}
            aria-label={t("actions.backToLive")}
            title={t("actions.backToLive")}
          >
            <ChevronLeft size={20} strokeWidth={1.75} aria-hidden />
          </Link>
        ) : null}
        {title ? <h1 className={styles.title}>{title}</h1> : null}
      </div>

      <div className={styles.tools} ref={toolsRef}>
        {meta.sectionArea ? (
          <SectionTabs area={meta.sectionArea} current={meta.section} />
        ) : null}
      </div>

      <div className={styles.capsule}>
        <button
          type="button"
          className={styles.iconButton}
          aria-label={t("palette.open")}
          title={t("palette.open")}
          aria-keyshortcuts="Control+K Meta+K"
          onClick={onOpenPalette}
        >
          <Search size={18} strokeWidth={1.75} aria-hidden />
        </button>
        <DatabaseBadge />
        <ProfileSelector />
        <AccountMenu />
      </div>
    </header>
  );
}

function SectionTabs({
  area,
  current,
}: {
  area: keyof typeof ADMIN_SECTIONS;
  current: string | undefined;
}) {
  const { t } = useTranslation();
  const ref = useRef<HTMLElement>(null);

  // long section lists scroll inside the capsule; keep the current one shown
  useLayoutEffect(() => {
    const el = ref.current?.querySelector<HTMLElement>('[aria-current="page"]');
    el?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [current]);

  return (
    <nav
      ref={ref}
      className={`${styles.capsule} ${styles.sections}`}
      aria-label={t("sections.label", { area: t(`nav.items.${area}`) })}
    >
      {ADMIN_SECTIONS[area].map((section) => (
        <Link
          key={section}
          to={`/${area}/${section}`}
          className={
            section === current
              ? `${styles.segment} ${styles.segmentActive}`
              : styles.segment
          }
          aria-current={section === current ? "page" : undefined}
        >
          {t(`sections.${area}.${section}`)}
        </Link>
      ))}
    </nav>
  );
}
