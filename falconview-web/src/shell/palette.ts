/** Command palette model and its Ctrl/Cmd + K shortcut. */
import { useEffect, useRef } from "react";
import type { LucideIcon } from "lucide-react";

export type PaletteItem = {
  id: string;
  label: string;
  hint: string;
  icon: LucideIcon;
  /** extra search terms, for example the camera key */
  keywords?: string;
  run: () => void;
};

/** True for elements where typing must not trigger shortcuts. */
export function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  return ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName);
}

export function isPaletteShortcut(event: KeyboardEvent): boolean {
  return (
    (event.metaKey || event.ctrlKey) &&
    !event.altKey &&
    event.key.toLowerCase() === "k"
  );
}

/**
 * Opens the palette on Ctrl/Cmd + K, unless focus is in a text field or
 * another dialog is open.
 */
export function usePaletteShortcut(onOpen: () => void): void {
  const onOpenRef = useRef(onOpen);
  useEffect(() => {
    onOpenRef.current = onOpen;
  });

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (!isPaletteShortcut(event) || event.isComposing) return;
      if (isEditableTarget(event.target)) return;
      if (document.querySelector("dialog[open]")) return;
      event.preventDefault();
      onOpenRef.current();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);
}

export function filterPaletteItems(
  items: readonly PaletteItem[],
  query: string,
): PaletteItem[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return [...items];
  return items.filter((item) =>
    `${item.label} ${item.hint} ${item.keywords ?? ""}`
      .toLowerCase()
      .includes(needle),
  );
}
