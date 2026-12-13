/**
 * Optional portal slot inside Topbar's `.tools` container so view pages like
 * Live wall can place glass controls directly beside the page title.
 */
import { createContext, useContext } from "react";

export const TopbarSlotContext = createContext<HTMLElement | null>(null);

export function useTopbarSlot(): HTMLElement | null {
  return useContext(TopbarSlotContext);
}
