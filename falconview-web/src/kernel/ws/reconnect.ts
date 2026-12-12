/**
 * Kernel copy, taken over from the classic web UI.
 * @upstream web/src/api/WsProvider.tsx@6d19ca21fae234e3e564707b24dd5158e3c99716
 */

export const WS_RECONNECT_BASE_MS = 1000;
export const WS_RECONNECT_MAX_MS = 30000;

/** Delay before reconnect attempt `attempt` (0 based): 1 s doubling to 30 s. */
export function reconnectDelay(attempt: number): number {
  return Math.min(WS_RECONNECT_BASE_MS * 2 ** attempt, WS_RECONNECT_MAX_MS);
}
