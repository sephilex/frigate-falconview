/**
 * Minimal render helpers on react-dom and React act, so the tests need no
 * extra testing library.
 */
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";

declare global {
  var IS_REACT_ACT_ENVIRONMENT: boolean | undefined;
}
globalThis.IS_REACT_ACT_ENVIRONMENT = true;

export type Rendered = {
  container: HTMLElement;
  rerender: (ui: ReactNode) => Promise<void>;
  unmount: () => Promise<void>;
};

const mounted = new Set<{ root: Root; container: HTMLElement }>();

export async function render(ui: ReactNode): Promise<Rendered> {
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
  const entry = { root, container };
  mounted.add(entry);
  await act(async () => {
    root.render(ui);
  });
  await flush();
  return {
    container,
    rerender: async (next) => {
      await act(async () => root.render(next));
      await flush();
    },
    unmount: async () => {
      await act(async () => root.unmount());
      container.remove();
      mounted.delete(entry);
    },
  };
}

/** Unmounts everything rendered by the current test. */
export async function cleanup(): Promise<void> {
  for (const { root, container } of Array.from(mounted)) {
    await act(async () => root.unmount());
    container.remove();
  }
  mounted.clear();
  document.body.innerHTML = "";
}

/** Lets pending promises, SWR updates and effects settle. */
export async function flush(rounds = 5): Promise<void> {
  for (let i = 0; i < rounds; i++) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

export async function click(el: Element | null | undefined): Promise<void> {
  if (!el) throw new Error("click target not found");
  await act(async () => {
    (el as HTMLElement).click();
  });
  await flush();
}

export async function keyDown(
  target: EventTarget,
  init: KeyboardEventInit,
): Promise<KeyboardEvent> {
  const event = new KeyboardEvent("keydown", {
    bubbles: true,
    cancelable: true,
    ...init,
  });
  await act(async () => {
    target.dispatchEvent(event);
  });
  await flush(2);
  return event;
}

/** Sets an input value the way React notices it. */
export async function typeInto(
  input: HTMLInputElement,
  value: string,
): Promise<void> {
  const setter = Object.getOwnPropertyDescriptor(
    HTMLInputElement.prototype,
    "value",
  )!.set!;
  await act(async () => {
    setter.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await flush(2);
}

export function byTestId<T extends HTMLElement = HTMLElement>(
  root: ParentNode,
  id: string,
): T | null {
  return root.querySelector<T>(`[data-testid="${id}"]`);
}

/** Finds a button or link by its accessible text or aria-label. */
export function byRoleName<T extends HTMLElement = HTMLElement>(
  root: ParentNode,
  selector: string,
  name: string | RegExp,
): T | null {
  for (const el of Array.from(root.querySelectorAll<T>(selector))) {
    const label = el.getAttribute("aria-label") ?? el.textContent ?? "";
    if (typeof name === "string" ? label.trim() === name : name.test(label)) {
      return el;
    }
  }
  return null;
}
