/**
 * Pure wall packing, pagination, group resolution, and camera reordering.
 * Implements the first-free-spot dense packing rule (DESIGN.md section 7.2).
 */
import type { ShellCameraGroupConfig } from "@/auth/types";
import type { CameraGroupOption, WallLayout } from "./types";

export const WALL_LAYOUTS: readonly WallLayout[] = [
  "auto",
  "1",
  "2x2",
  "1+5",
  "3x3",
  "4x4",
  "birdseye",
] as const;

export const PAGE_CAPACITY: Readonly<Record<WallLayout, number>> = {
  auto: Number.POSITIVE_INFINITY,
  "1": 1,
  "2x2": 4,
  "1+5": 6,
  "3x3": 9,
  "4x4": 16,
  birdseye: Number.POSITIVE_INFINITY,
};

export const DEFAULT_MIN_TILE_WIDTH = 200;
export const DEFAULT_WALL_GAP = 6;
export const FULLSCREEN_WALL_GAP = 2;
export const MAX_WALL_COLS = 8;
export const ROTATION_INTERVALS = [0, 10, 30, 60] as const;

export function isWallLayout(value: unknown): value is WallLayout {
  return (WALL_LAYOUTS as readonly unknown[]).includes(value);
}

/**
 * Resolves accessible camera groups from config.camera_groups.
 * Groups with zero authorized cameras are hidden so viewer roles never leak
 * restricted group names or camera counts (DESIGN.md section 6.4).
 */
export function resolveAccessibleGroups(
  allowedCameras: readonly string[],
  configGroups?: Record<string, ShellCameraGroupConfig> | null,
): CameraGroupOption[] {
  const allowedSet = new Set(allowedCameras);
  const allGroup: CameraGroupOption = {
    id: "all",
    isAll: true,
    cameras: [...allowedCameras],
    order: -1,
  };

  if (!configGroups) return [allGroup];

  const named = Object.entries(configGroups)
    .filter(([id]) => id !== "all")
    .sort(
      ([a, ga], [b, gb]) =>
        (ga?.order ?? 0) - (gb?.order ?? 0) || a.localeCompare(b),
    )
    .map(([id, group]) => ({
      id,
      isAll: false,
      cameras: (group?.cameras ?? []).filter((cam) => allowedSet.has(cam)),
      order: group?.order ?? 0,
    }))
    .filter((group) => group.cameras.length > 0);

  return [allGroup, ...named];
}

/**
 * Merges persisted custom order with the server's authorized camera list.
 * Unknown or unauthorized IDs are dropped; newly added cameras append in
 * their server order.
 */
export function mergeCameraOrder(
  allowedCameras: readonly string[],
  customOrder: readonly string[],
): string[] {
  const allowedSet = new Set(allowedCameras);
  const seen = new Set<string>();
  const result: string[] = [];

  for (const id of customOrder) {
    if (allowedSet.has(id) && !seen.has(id)) {
      seen.add(id);
      result.push(id);
    }
  }
  for (const id of allowedCameras) {
    if (!seen.has(id)) {
      seen.add(id);
      result.push(id);
    }
  }
  return result;
}

/** Cameras belonging to the active group in display order. */
export function resolveVisibleCameras(
  orderedCameras: readonly string[],
  groupId: string,
  groups: readonly CameraGroupOption[],
): string[] {
  const activeGroup = groups.find((g) => g.id === groupId) ?? groups[0];
  if (!activeGroup || activeGroup.isAll) return [...orderedCameras];
  const groupSet = new Set(activeGroup.cameras);
  return orderedCameras.filter((id) => groupSet.has(id));
}

export type PaginationResult = {
  page: number;
  totalPages: number;
  items: string[];
};

export function paginateCameras(
  cameras: readonly string[],
  layout: WallLayout,
  requestedPage: number,
): PaginationResult {
  const cap = PAGE_CAPACITY[layout];
  if (!Number.isFinite(cap) || cameras.length === 0) {
    return { page: 0, totalPages: 1, items: [...cameras] };
  }
  const totalPages = Math.max(1, Math.ceil(cameras.length / cap));
  const page = Math.min(Math.max(0, requestedPage), totalPages - 1);
  return {
    page,
    totalPages,
    items: cameras.slice(page * cap, (page + 1) * cap),
  };
}

/**
 * Resolves which visible tiles render at 2x2. A single tile on screen never
 * uses 2x2 span since it already fills the wall.
 */
export function resolveBigSetForPage(
  visibleItems: readonly string[],
  bigSet: ReadonlySet<string>,
): Set<string> {
  if (visibleItems.length <= 1) return new Set();
  const next = new Set<string>();
  for (const id of visibleItems) {
    if (bigSet.has(id)) next.add(id);
  }
  return next;
}

export type TilePlacement = {
  id: string;
  col: number;
  row: number;
  span: 1 | 2;
};

export type GridPlacementResult = {
  rows: number;
  placements: TilePlacement[];
};

/**
 * First-free-spot dense packing matching CSS `grid-auto-flow: row dense`
 * (DESIGN.md section 7.2).
 */
export function placeWallGrid(
  items: readonly { id: string; span: 1 | 2 }[],
  cols: number,
): GridPlacementResult {
  const safeCols = Math.max(1, Math.floor(cols));
  const used = new Set<string>();
  const placements: TilePlacement[] = [];
  let rows = 0;

  for (const item of items) {
    const span = Math.min(item.span, safeCols) as 1 | 2;
    let index = 0;
    while (true) {
      const col = index % safeCols;
      const row = Math.floor(index / safeCols);
      index++;
      if (col + span > safeCols) continue;

      let fits = true;
      for (let dy = 0; dy < span && fits; dy++) {
        for (let dx = 0; dx < span; dx++) {
          if (used.has(`${col + dx},${row + dy}`)) {
            fits = false;
            break;
          }
        }
      }
      if (!fits) continue;

      for (let dy = 0; dy < span; dy++) {
        for (let dx = 0; dx < span; dx++) {
          used.add(`${col + dx},${row + dy}`);
        }
      }
      placements.push({ id: item.id, col, row, span });
      rows = Math.max(rows, row + span);
      break;
    }
  }

  return { rows, placements };
}

export type WallPackingResult = {
  cols: number;
  rows: number;
  tileWidth: number;
  tileHeight: number;
  gap: number;
  oneCol: boolean;
  scrollable: boolean;
  placements: TilePlacement[];
};

export type PackWallOptions = {
  gap?: number;
  minTileWidth?: number;
  maxCols?: number;
};

/**
 * Computes optimal column count and 16:9 tile size to maximize tile area
 * inside the wall container without vertical overflow. Falls back to
 * scrollable rows when tile width would drop below minTileWidth (200px).
 */
export function packWall(
  items: readonly { id: string; big: boolean }[],
  containerWidth: number,
  containerHeight: number,
  options: PackWallOptions = {},
): WallPackingResult {
  const gap = options.gap ?? DEFAULT_WALL_GAP;
  const minTileWidth = options.minTileWidth ?? DEFAULT_MIN_TILE_WIDTH;
  const maxCols = options.maxCols ?? MAX_WALL_COLS;

  if (items.length === 0) {
    return {
      cols: 1,
      rows: 0,
      tileWidth: 0,
      tileHeight: 0,
      gap,
      oneCol: true,
      scrollable: false,
      placements: [],
    };
  }

  const normalized: { id: string; span: 1 | 2 }[] = items.map((item) => ({
    id: item.id,
    span: items.length > 1 && item.big ? 2 : 1,
  }));

  if (containerWidth <= 0 || containerHeight <= 0) {
    const fallbackCols = Math.min(
      Math.max(1, normalized.some((i) => i.span === 2) ? 3 : 2),
      Math.max(1, normalized.length),
    );
    const grid = placeWallGrid(normalized, fallbackCols);
    return {
      cols: fallbackCols,
      rows: grid.rows,
      tileWidth: 320,
      tileHeight: 180,
      gap,
      oneCol: fallbackCols < 2,
      scrollable: false,
      placements: grid.placements,
    };
  }

  const widest = normalized.some((item) => item.span === 2) ? 2 : 1;
  let bestCols = widest;
  let bestWidth = 0;
  let bestGrid = placeWallGrid(normalized, widest);

  const upperCols =
    normalized.length === 1
      ? 1
      : Math.max(widest, Math.min(maxCols, normalized.length * 2));

  for (let cols = widest; cols <= upperCols; cols++) {
    const grid = placeWallGrid(normalized, cols);
    const maxW = (containerWidth - gap * (cols - 1)) / cols;
    const maxH = (containerHeight - gap * (grid.rows - 1)) / grid.rows;
    const tw = Math.min(maxW, (maxH * 16) / 9);
    if (tw > bestWidth) {
      bestWidth = tw;
      bestCols = cols;
      bestGrid = grid;
    }
  }

  let scrollable = false;
  if (normalized.length > 1 && bestWidth < minTileWidth) {
    scrollable = true;
    bestCols = Math.max(
      1,
      Math.floor((containerWidth + gap) / (minTileWidth + gap)),
    );
    bestWidth = Math.max(
      minTileWidth,
      (containerWidth - gap * (bestCols - 1)) / bestCols,
    );
    bestGrid = placeWallGrid(normalized, bestCols);
  }

  const roundedWidth = Math.max(1, Math.floor(bestWidth * 100) / 100);
  const roundedHeight = Math.round(((roundedWidth * 9) / 16) * 100) / 100;

  return {
    cols: bestCols,
    rows: bestGrid.rows,
    tileWidth: roundedWidth,
    tileHeight: roundedHeight,
    gap,
    oneCol: bestCols < 2,
    scrollable,
    placements: bestGrid.placements,
  };
}

/** Chooses main vs sub stream based on actual rendered pixel width. */
export function pickAutoStreamQuality(
  tileWidth: number,
  devicePixelRatio = 1,
): "main" | "sub" {
  const effectiveDpr = Math.min(2, Math.max(1, devicePixelRatio));
  return tileWidth * effectiveDpr > 1000 ? "main" : "sub";
}

/** Swaps two cameras in an order array without mutating the input. */
export function swapCameraOrder(
  order: readonly string[],
  a: string,
  b: string,
): string[] {
  const i = order.indexOf(a);
  const j = order.indexOf(b);
  if (i < 0 || j < 0 || i === j) return [...order];
  const next = [...order];
  [next[i], next[j]] = [next[j], next[i]];
  return next;
}

/**
 * Moves a camera earlier (-1) or later (+1) relative to the currently visible
 * list by swapping it with its neighbor in the full order array.
 */
export function moveCameraByStep(
  order: readonly string[],
  visibleList: readonly string[],
  cameraId: string,
  delta: -1 | 1,
): string[] {
  const index = visibleList.indexOf(cameraId);
  if (index < 0) return [...order];
  const targetIndex = index + delta;
  if (targetIndex < 0 || targetIndex >= visibleList.length) return [...order];
  return swapCameraOrder(order, cameraId, visibleList[targetIndex]);
}
