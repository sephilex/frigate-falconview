/**
 * Command palette (Ctrl/Cmd + K, DESIGN.md section 6.10): cameras the user
 * may see, the pages of its role, theme, language, the probe and the classic
 * UI. Results follow the role, arrow keys move, Enter runs, Escape closes and
 * focus returns to the opener.
 */
import {
  Activity,
  Languages,
  Monitor,
  Moon,
  Search,
  Sun,
  Undo2,
  Video,
  X,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/auth/useAuth";
import { Dialog } from "@/components/Dialog";
import { FV_LANGUAGES, setLanguage } from "@/i18n";
import type { ThemePreference } from "@/state/theme";
import { useUiStore } from "@/state/uiStore";
import { switchToClassic } from "./classicUi";
import { ADMIN_SECTIONS, visibleNavGroups } from "./navigation";
import { filterPaletteItems, type PaletteItem } from "./palette";
import styles from "./CommandPalette.module.css";

const THEME_ICONS: Record<ThemePreference, LucideIcon> = {
  system: Monitor,
  light: Sun,
  dark: Moon,
};

function usePaletteItems(): PaletteItem[] {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const auth = useAuth();
  const setTheme = useUiStore((s) => s.setTheme);

  return useMemo(() => {
    const cameras = auth.allowedCameras.map<PaletteItem>((camera) => ({
      id: `camera:${camera}`,
      label: auth.cameraLabel(camera),
      hint: t("palette.kind.camera"),
      icon: Video,
      keywords: camera,
      run: () => navigate(`/live/${encodeURIComponent(camera)}`),
    }));

    const pages = visibleNavGroups(auth.isAdmin).flatMap((group) =>
      group.items.map<PaletteItem>((item) => ({
        id: `page:${item.id}`,
        label: t(`nav.items.${item.id}`),
        hint: t("palette.kind.page"),
        icon: item.icon,
        keywords: item.id,
        run: () => navigate(item.path),
      })),
    );

    const sections = auth.isAdmin
      ? Object.entries(ADMIN_SECTIONS).flatMap(([area, list]) =>
          list.map<PaletteItem>((section) => ({
            id: `section:${area}/${section}`,
            label: t(`sections.${area}.${section}`),
            hint: t(`nav.items.${area}`),
            icon:
              visibleNavGroups(true)
                .flatMap((g) => g.items)
                .find((i) => i.id === area)?.icon ?? Search,
            keywords: `${area} ${section}`,
            run: () => navigate(`/${area}/${section}`),
          })),
        )
      : [];

    const themes = (["system", "light", "dark"] as const).map<PaletteItem>(
      (value) => ({
        id: `theme:${value}`,
        label: t("palette.theme", { theme: t(`theme.${value}`) }),
        hint: t("palette.kind.action"),
        icon: THEME_ICONS[value],
        keywords: `theme ${value}`,
        run: () => setTheme(value),
      }),
    );

    const languages = FV_LANGUAGES.map<PaletteItem>((lng) => ({
      id: `language:${lng}`,
      label: t("palette.language", { language: t(`language.${lng}`) }),
      hint: t("palette.kind.action"),
      icon: Languages,
      keywords: `language ${lng}`,
      run: () => void setLanguage(lng),
    }));

    // The probe route is admin-only, like its account-menu entry.
    const probeAction: PaletteItem[] = auth.isAdmin
      ? [
          {
            id: "action:probe",
            label: t("actions.openProbe"),
            hint: t("palette.kind.action"),
            icon: Activity,
            keywords: "probe",
            run: () => navigate("/probe"),
          },
        ]
      : [];

    const actions: PaletteItem[] = [
      ...probeAction,
      {
        id: "action:classic",
        label: t("actions.switchToClassic"),
        hint: t("palette.kind.action"),
        icon: Undo2,
        keywords: "classic",
        run: () => switchToClassic(),
      },
    ];

    return [
      ...cameras,
      ...pages,
      ...sections,
      ...actions,
      ...themes,
      ...languages,
    ];
  }, [auth, navigate, setTheme, t]);
}

type CommandPaletteProps = {
  open: boolean;
  onClose: () => void;
};

export function CommandPalette({ open, onClose }: CommandPaletteProps) {
  const { t } = useTranslation();
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={t("palette.title")}
      headerless
      size="palette"
    >
      {open ? <PaletteBody onClose={onClose} /> : null}
    </Dialog>
  );
}

function PaletteBody({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation();
  const items = usePaletteItems();
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const listId = useId();
  const listRef = useRef<HTMLUListElement>(null);
  const hits = useMemo(() => filterPaletteItems(items, query), [items, query]);
  const index = Math.min(active, Math.max(0, hits.length - 1));
  const activeId = hits.length ? `${listId}-${index}` : undefined;

  useEffect(() => {
    if (!activeId) return;
    document.getElementById(activeId)?.scrollIntoView?.({ block: "nearest" });
  }, [activeId]);

  const runItem = (item: PaletteItem | undefined) => {
    if (!item) return;
    onClose();
    item.run();
  };

  return (
    <div className={styles.palette}>
      <div className={styles.field}>
        <Search size={18} strokeWidth={1.75} aria-hidden />
        <input
          className={styles.input}
          data-autofocus
          role="combobox"
          aria-expanded="true"
          aria-controls={listId}
          aria-activedescendant={activeId}
          aria-autocomplete="list"
          aria-label={t("palette.inputLabel")}
          placeholder={t("palette.placeholder")}
          autoComplete="off"
          spellCheck={false}
          value={query}
          onChange={(event) => {
            setQuery(event.target.value);
            setActive(0);
          }}
          onKeyDown={(event) => {
            if (event.key === "ArrowDown" || event.key === "ArrowUp") {
              event.preventDefault();
              if (!hits.length) return;
              const step = event.key === "ArrowDown" ? 1 : -1;
              setActive((index + step + hits.length) % hits.length);
            } else if (
              event.key === "Enter" &&
              !event.nativeEvent.isComposing
            ) {
              event.preventDefault();
              runItem(hits[index]);
            }
          }}
        />
        <button
          type="button"
          className={styles.close}
          data-close
          aria-label={t("actions.close")}
          title={t("actions.close")}
          onClick={onClose}
        >
          <X size={18} strokeWidth={1.75} aria-hidden />
        </button>
      </div>
      <ul
        ref={listRef}
        id={listId}
        role="listbox"
        aria-label={t("palette.results")}
        className={styles.list}
      >
        {hits.length === 0 ? (
          <li
            role="option"
            aria-disabled="true"
            aria-selected="false"
            className={styles.empty}
          >
            {t("palette.empty")}
          </li>
        ) : (
          hits.map((item, i) => {
            const Icon = item.icon;
            return (
              <li
                key={item.id}
                id={`${listId}-${i}`}
                role="option"
                aria-selected={i === index}
                className={styles.option}
                data-id={item.id}
                onMouseMove={() => i !== index && setActive(i)}
                onClick={() => runItem(item)}
              >
                <Icon size={16} strokeWidth={1.75} aria-hidden />
                <span className={styles.label}>{item.label}</span>
                <span className={styles.hint}>{item.hint}</span>
              </li>
            );
          })
        )}
      </ul>
    </div>
  );
}
