/**
 * Navigation model (DESIGN.md section 7.1, 01 section 3): the "view" group
 * for every role and the "manage" group for admins only. Section names of
 * the admin areas follow DESIGN.md sections 7.6 and 7.7 and the prototype.
 */
import {
  Activity,
  Bell,
  Download,
  History,
  ScanFace,
  Search,
  Settings,
  Video,
  type LucideIcon,
} from "lucide-react";

export type NavItem = {
  id: string;
  path: string;
  icon: LucideIcon;
  adminOnly: boolean;
};

export type NavGroup = {
  id: "view" | "manage";
  adminOnly: boolean;
  items: NavItem[];
};

export const NAV_GROUPS: readonly NavGroup[] = [
  {
    id: "view",
    adminOnly: false,
    items: [
      { id: "live", path: "/", icon: Video, adminOnly: false },
      { id: "review", path: "/review", icon: History, adminOnly: false },
      { id: "search", path: "/search", icon: Search, adminOnly: false },
      { id: "exports", path: "/exports", icon: Download, adminOnly: false },
    ],
  },
  {
    id: "manage",
    adminOnly: true,
    items: [
      { id: "alerts", path: "/alerts", icon: Bell, adminOnly: true },
      { id: "library", path: "/library", icon: ScanFace, adminOnly: true },
      { id: "system", path: "/system", icon: Activity, adminOnly: true },
      { id: "settings", path: "/settings", icon: Settings, adminOnly: true },
    ],
  },
];

export type AdminArea = "alerts" | "library" | "system" | "settings";

/** Sections shown as segmented links in the top bar, first is the default. */
export const ADMIN_SECTIONS: Readonly<Record<AdminArea, readonly string[]>> = {
  alerts: ["channels", "rules", "history"],
  library: ["faces", "plates", "classify", "chat"],
  system: [
    "overview",
    "database",
    "storage",
    "memory",
    "detectors",
    "cameras",
    "logs",
    "debug",
  ],
  settings: [
    "cameras",
    "canvas",
    "record",
    "ai",
    "profiles",
    "users",
    "network",
    "advanced",
    "yaml",
  ],
};

/** Milestone that delivers each area (07 section 2), shown on placeholders. */
export const AREA_MILESTONES: Readonly<Record<string, string>> = {
  live: "F2",
  review: "F3",
  search: "F3",
  exports: "F3",
  library: "F3",
  alerts: "F4",
  system: "F5",
  settings: "F5",
};

export function isAdminArea(value: string): value is AdminArea {
  return value in ADMIN_SECTIONS;
}

/** Groups and items the given role may see. */
export function visibleNavGroups(isAdmin: boolean): NavGroup[] {
  return NAV_GROUPS.filter((group) => isAdmin || !group.adminOnly).map(
    (group) => ({
      ...group,
      items: group.items.filter((item) => isAdmin || !item.adminOnly),
    }),
  );
}

export type PageMeta = {
  /** i18n key of the page title, or null when the page has its own h1 */
  titleKey: string | null;
  /** top level area, for example "live" or "system" */
  area: string;
  /** camera of /live/:camera */
  camera?: string;
  /** admin area with sections in the top bar */
  sectionArea?: AdminArea;
  section?: string;
};

function decodeSegment(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

/** Title and top bar sections for a router pathname. */
export function resolvePageMeta(pathname: string): PageMeta {
  const [, first = "", second = ""] = pathname.split("/");

  if (first === "" || first === "live") {
    return second
      ? {
          titleKey: "nav.items.live",
          area: "live",
          camera: decodeSegment(second),
        }
      : { titleKey: "nav.items.live", area: "live" };
  }
  if (first === "probe") return { titleKey: null, area: "probe" };
  if (first === "unauthorized") {
    return { titleKey: "unauthorized.title", area: "unauthorized" };
  }
  if (isAdminArea(first)) {
    return {
      titleKey: `nav.items.${first}`,
      area: first,
      sectionArea: first,
      section: ADMIN_SECTIONS[first].includes(second)
        ? second
        : ADMIN_SECTIONS[first][0],
    };
  }
  if (["review", "search", "exports"].includes(first)) {
    return { titleKey: `nav.items.${first}`, area: first };
  }
  return { titleKey: "notFound.title", area: "notFound" };
}
