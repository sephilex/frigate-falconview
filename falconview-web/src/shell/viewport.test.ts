import { afterEach, describe, expect, it } from "vitest";
import {
  applyViewport,
  DESKTOP_VIEWPORT,
  DEVICE_VIEWPORT,
  dismissPhoneNote,
  isPhoneNoteDismissed,
  isPhoneScreen,
  PHONE_NOTE_STORAGE_KEY,
} from "./viewport";

describe("phone viewport policy", () => {
  afterEach(() => {
    document.head.querySelector('meta[name="viewport"]')?.remove();
    localStorage.clear();
  });

  it("treats a screen whose longer side is below 1024px as a phone", () => {
    expect(isPhoneScreen({ width: 390, height: 844 })).toBe(true);
    expect(isPhoneScreen({ width: 1366, height: 1024 })).toBe(false);
    expect(isPhoneScreen({ width: 1023, height: 600 })).toBe(true);
    expect(isPhoneScreen({ width: 768, height: 1024 })).toBe(false);
  });

  it("pins phones to width=1024 except in safe mode", () => {
    const meta = document.createElement("meta");
    meta.name = "viewport";
    meta.content = DEVICE_VIEWPORT;
    document.head.appendChild(meta);

    applyViewport(document, true, false);
    expect(meta.content).toBe(DESKTOP_VIEWPORT);
    applyViewport(document, true, true);
    expect(meta.content).toBe(DEVICE_VIEWPORT);
    applyViewport(document, false, false);
    expect(meta.content).toBe(DEVICE_VIEWPORT);
  });

  it("remembers a dismissed phone note", () => {
    expect(isPhoneNoteDismissed(localStorage)).toBe(false);
    dismissPhoneNote(localStorage);
    expect(localStorage.getItem(PHONE_NOTE_STORAGE_KEY)).toBe("1");
    expect(isPhoneNoteDismissed(localStorage)).toBe(true);
    expect(isPhoneNoteDismissed(null)).toBe(false);
  });
});
