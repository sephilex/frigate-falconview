import {
  AxiosError,
  AxiosHeaders,
  type InternalAxiosRequestConfig,
} from "axios";
import { afterEach, describe, expect, it, vi } from "vitest";
import { handleSwrError } from "./swrConfig";
import {
  getLoginUrl,
  isRedirectingToLogin,
  redirectToLogin,
  resetAuthRedirectForTest,
  setRedirectingToLogin,
} from "./authRedirect";
import { isHaIngress } from "./baseUrl";
import { pageNavigation } from "./navigation";

function httpError(status: number) {
  const config = { headers: new AxiosHeaders() } as InternalAxiosRequestConfig;
  return new AxiosError("failed", "ERR_BAD_REQUEST", config, null, {
    status,
    statusText: String(status),
    data: {},
    headers: {},
    config,
  });
}

describe("login redirect guard", () => {
  afterEach(() => {
    resetAuthRedirectForTest();
    delete window.baseUrl;
    window.history.replaceState({}, "", "/");
  });

  it("starts the full page login redirect only once", () => {
    const nav = { assign: vi.fn(), replace: vi.fn() };
    window.baseUrl = "/api/hassio_ingress/abc/";
    const results = [1, 2, 3, 4].map(() => redirectToLogin(nav));
    expect(results).toEqual([true, false, false, false]);
    expect(nav.assign).toHaveBeenCalledTimes(1);
    expect(nav.assign).toHaveBeenCalledWith("/api/hassio_ingress/abc/fv/login");
    expect(isRedirectingToLogin()).toBe(true);
  });

  it("resets for the next test and can be set manually", () => {
    setRedirectingToLogin(true);
    expect(isRedirectingToLogin()).toBe(true);
    resetAuthRedirectForTest();
    expect(isRedirectingToLogin()).toBe(false);
    expect(getLoginUrl()).toBe("/fv/login");
  });

  it("redirects concurrent SWR 401 errors once and ignores 403", () => {
    const assign = vi
      .spyOn(pageNavigation, "assign")
      .mockImplementation(() => {});
    handleSwrError(httpError(403));
    handleSwrError(new Error("network"));
    expect(assign).not.toHaveBeenCalled();
    expect(isRedirectingToLogin()).toBe(false);

    for (let i = 0; i < 5; i++) handleSwrError(httpError(401));
    expect(assign).toHaveBeenCalledTimes(1);
    expect(assign).toHaveBeenCalledWith("/fv/login");
  });

  it("preserves safe in-app deep link in ?next= on 401 redirect", () => {
    const nav = { assign: vi.fn(), replace: vi.fn() };
    window.history.pushState({}, "", "/fv/review?id=42#top");
    expect(redirectToLogin(nav)).toBe(true);
    expect(nav.assign).toHaveBeenCalledWith(
      "/fv/login?next=%2Ffv%2Freview%3Fid%3D42%23top",
    );
  });
});

describe("Home Assistant Ingress detection", () => {
  afterEach(() => {
    delete window.baseUrl;
  });

  it("recognizes both ingress prefixes", () => {
    expect(isHaIngress("/api/hassio_ingress/abc123/")).toBe(true);
    expect(isHaIngress("/hassio_ingress/abc123/")).toBe(true);
    window.baseUrl = "/api/hassio_ingress/tok/";
    expect(isHaIngress()).toBe(true);
  });

  it("is false for direct access and look-alike paths", () => {
    expect(isHaIngress("/")).toBe(false);
    expect(isHaIngress("/frigate/")).toBe(false);
    expect(isHaIngress("/my_hassio_ingress_mirror/")).toBe(false);
    expect(isHaIngress()).toBe(false);
  });
});
