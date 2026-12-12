import { afterEach, describe, expect, it, vi } from "vitest";
import { setUiPreference, switchToClassic } from "./classicUi";

describe("classic UI switch", () => {
  afterEach(() => {
    delete window.baseUrl;
    document.cookie = "fv_ui=; path=/; max-age=0";
  });

  it("writes the fv_ui cookie nginx reads", () => {
    setUiPreference(document, "classic");
    expect(document.cookie).toContain("fv_ui=classic");
  });

  it("stores the preference and opens the classic base url", () => {
    window.baseUrl = "/api/hassio_ingress/t/";
    const assign = vi.fn();
    const win = { document, location: { assign } } as unknown as Window;
    switchToClassic("", win);
    expect(document.cookie).toContain("fv_ui=classic");
    expect(assign).toHaveBeenCalledWith("/api/hassio_ingress/t/");
    switchToClassic("/review?id=1", win);
    expect(assign).toHaveBeenLastCalledWith(
      "/api/hassio_ingress/t/review?id=1",
    );
  });
});
