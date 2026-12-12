/**
 * Kernel copy, taken over from the classic web UI.
 * @upstream web/src/api/wsContext.ts@6d19ca21fae234e3e564707b24dd5158e3c99716
 */
import { createContext } from "react";
import type { WsSend } from "../types/ws";

export const WsSendContext = createContext<WsSend | null>(null);
