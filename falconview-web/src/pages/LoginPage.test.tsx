import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resolvePostLoginUrl } from "@/api/authRedirect";
import { pageNavigation } from "@/api/navigation";
import LoginPage from "./LoginPage";
import {
  FakeWebSocket,
  installFakeApi,
  type FakeApi,
  type FakeRoute,
} from "@/test/fakeApi";
import { initTestI18n } from "@/test/i18n";
import {
  byRoleName,
  byTestId,
  cleanup,
  click,
  flush,
  render,
  typeInto,
} from "@/test/render";

let api: FakeApi;
let assign: ReturnType<typeof vi.spyOn>;

async function mountLogin(search = "", routes: Record<string, FakeRoute> = {}) {
  api = installFakeApi({
    "auth/first_time_login": {
      status: 200,
      data: { admin_first_time_login: false },
    },
    ...routes,
  });
  window.history.pushState({}, "", `/fv/login${search}`);
  const view = await render(<LoginPage />);
  await flush(5);
  return view;
}

beforeEach(async () => {
  await initTestI18n("en");
  localStorage.clear();
  FakeWebSocket.reset();
  vi.stubGlobal("WebSocket", FakeWebSocket);
  assign = vi.spyOn(pageNavigation, "assign").mockImplementation(() => {});
});

afterEach(async () => {
  await cleanup();
  api?.restore();
  vi.unstubAllGlobals();
  delete window.baseUrl;
});

describe("resolvePostLoginUrl", () => {
  it("allows same-origin /fv/ paths and rejects open redirects or loops", () => {
    expect(resolvePostLoginUrl("", "/", "https://nvr.local")).toBe("/fv/");
    expect(
      resolvePostLoginUrl(
        "?next=%2Ffv%2Freview%3Fid%3D42%23top",
        "/",
        "https://nvr.local",
      ),
    ).toBe("/fv/review?id=42#top");
    expect(
      resolvePostLoginUrl(
        "?next=%2Fapi%2Fhassio_ingress%2Ftok%2Ffv%2Fsearch%3Fq%3Dperson",
        "/api/hassio_ingress/tok/",
        "https://nvr.local",
      ),
    ).toBe("/api/hassio_ingress/tok/fv/search?q=person");

    for (const malicious of [
      "?next=https://evil.example/steal",
      "?next=//evil.example/steal",
      "?next=/\\evil.example",
      "?next=/config",
      "?next=/fv/login",
      "?next=/fv/login/",
      "?next=/fv/LOGIN",
      "?next=/fv/Login.HTML",
      "?next=/fv/login.html?foo=1",
      "?next=/fv/../config",
    ]) {
      expect(resolvePostLoginUrl(malicious, "/", "https://nvr.local")).toBe(
        "/fv/",
      );
    }
  });
});

describe("LoginPage", () => {
  it("validates empty fields locally and focuses the first missing input without calling POST login", async () => {
    const { container } = await mountLogin();
    const userInput =
      container.querySelector<HTMLInputElement>("#fv-login-user")!;
    const passInput =
      container.querySelector<HTMLInputElement>("#fv-login-password")!;
    const submitBtn = byRoleName<HTMLButtonElement>(
      container,
      'button[type="submit"]',
      "Sign in",
    )!;

    await click(submitBtn);
    expect(document.activeElement).toBe(userInput);
    expect(container.textContent).toContain("Enter your username.");
    expect(api.calls("POST", "login")).toHaveLength(0);

    await typeInto(userInput, "alice");
    await click(submitBtn);
    expect(document.activeElement).toBe(passInput);
    expect(container.textContent).toContain("Enter your password.");
    expect(api.calls("POST", "login")).toHaveLength(0);
    expect(FakeWebSocket.instances).toHaveLength(0);
  });

  it("signs in successfully, trims username, keeps raw password, and redirects to safe target", async () => {
    window.baseUrl = "/api/hassio_ingress/tok/";
    const { container } = await mountLogin(
      "?next=%2Fapi%2Fhassio_ingress%2Ftok%2Ffv%2Flive%2Ffront_door",
      {
        "POST login": { status: 200, data: {} },
      },
    );

    const userInput =
      container.querySelector<HTMLInputElement>("#fv-login-user")!;
    const passInput =
      container.querySelector<HTMLInputElement>("#fv-login-password")!;
    await typeInto(userInput, "  admin ");
    await typeInto(passInput, "  secret  ");
    await click(container.querySelector('button[type="submit"]'));

    const loginCalls = api.calls("POST", "login");
    expect(loginCalls).toHaveLength(1);
    expect(loginCalls[0].data).toEqual({
      user: "admin",
      password: "  secret  ",
    });
    expect(assign).toHaveBeenCalledWith(
      "/api/hassio_ingress/tok/fv/live/front_door",
    );
    expect(FakeWebSocket.instances).toHaveLength(0);
  });

  it("handles 401, 429, 404, and 500 responses with proper input preservation", async () => {
    const { container } = await mountLogin("", {
      "POST login": { status: 401, data: { message: "Login failed" } },
    });
    const userInput =
      container.querySelector<HTMLInputElement>("#fv-login-user")!;
    const passInput =
      container.querySelector<HTMLInputElement>("#fv-login-password")!;

    await typeInto(userInput, "admin");
    await typeInto(passInput, "wrong");
    await click(container.querySelector('button[type="submit"]'));
    expect(userInput.value).toBe("admin");
    expect(passInput.value).toBe("");
    expect(document.activeElement).toBe(passInput);
    expect(byTestId(container, "login-form-error")?.textContent).toContain(
      "Incorrect username or password",
    );

    api.set("POST login", { status: 429, data: {} });
    await typeInto(passInput, "again");
    await click(container.querySelector('button[type="submit"]'));
    expect(passInput.value).toBe("");
    expect(byTestId(container, "login-form-error")?.textContent).toContain(
      "Too many failed sign-in attempts",
    );

    api.set("POST login", { status: 500, data: {} });
    await typeInto(passInput, "keep-me");
    await click(container.querySelector('button[type="submit"]'));
    expect(userInput.value).toBe("admin");
    expect(passInput.value).toBe("keep-me");
    expect(byTestId(container, "login-form-error")?.textContent).toContain(
      "Could not reach the server",
    );

    api.set("POST login", { status: 404, data: {} });
    await click(container.querySelector('button[type="submit"]'));
    const errBox = byTestId(container, "login-form-error")!;
    expect(errBox.textContent).toContain("Authentication is disabled");
    expect(errBox.querySelector("a")?.getAttribute("href")).toBe("/fv/");
  });

  it("renders onboarding card only when admin_first_time_login is true", async () => {
    const first = await mountLogin("", {
      "auth/first_time_login": {
        status: 200,
        data: { admin_first_time_login: true },
      },
    });
    const note = byTestId(first.container, "first-time-login-note");
    expect(note).not.toBeNull();
    expect(note?.querySelector("a")?.getAttribute("href")).toBe(
      "https://docs.frigate.video/configuration/authentication#onboarding",
    );
    await first.unmount();
    api.restore();

    const second = await mountLogin("", {
      "auth/first_time_login": { status: 500, data: {} },
    });
    expect(byTestId(second.container, "first-time-login-note")).toBeNull();
  });

  it("toggles password visibility and switches UI language cleanly", async () => {
    const { container } = await mountLogin();
    const passInput =
      container.querySelector<HTMLInputElement>("#fv-login-password")!;
    expect(passInput.type).toBe("password");

    const toggle = byRoleName(container, "button", "Show password")!;
    await click(toggle);
    expect(passInput.type).toBe("text");
    expect(
      byRoleName(container, "button", "Hide password")?.getAttribute(
        "aria-pressed",
      ),
    ).toBe("true");

    const zhBtn = byRoleName(container, "button", "简体中文")!;
    await click(zhBtn);
    await flush(3);
    expect(container.querySelector("h1")?.textContent).toBe("登录 FalconView");
  });
});
