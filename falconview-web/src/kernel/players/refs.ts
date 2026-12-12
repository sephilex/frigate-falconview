/** Ref helpers shared by the player kernel. */
import { useCallback, type MutableRefObject, type Ref } from "react";

export function assignRef<T>(ref: Ref<T> | undefined, value: T | null): void {
  if (!ref) return;
  if (typeof ref === "function") {
    ref(value);
  } else {
    (ref as MutableRefObject<T | null>).current = value;
  }
}

/**
 * Returns a callback ref that keeps an internal ref and forwards the element
 * to an optional caller ref (so callers can read the <video> element).
 */
export function useForwardedRef<T>(
  internal: MutableRefObject<T | null>,
  external: Ref<T> | undefined,
): (node: T | null) => void {
  return useCallback(
    (node: T | null) => {
      internal.current = node;
      assignRef(external, node);
    },
    [internal, external],
  );
}
