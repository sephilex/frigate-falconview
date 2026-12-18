import { act } from "react";
import { SWRConfig } from "swr";
import {
  afterEach,
  beforeAll,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";
import App from "@/App";
import { resetAuthRedirectForTest } from "@/api/authRedirect";
import { pageNavigation } from "@/api/navigation";
import { ADMIN_KEYS } from "@/shell/adminData";
import { NAV_COLLAPSED_STORAGE_KEY, useUiStore } from "@/state/uiStore";
import {
  FakeWebSocket,
  installFakeApi,
  type FakeApi,
  type FakeRoute,
} from "@/test/fakeApi";
import { apiRoutes, RESTART_PENDING, type PROFILES } from "@/test/fixtures";
import { initTestI18n } from "@/test/i18n";
import {
  byRoleName,
  byTestId,
  cleanup,
  click,
  flush,
  keyDown,
  render,
  typeInto,
} from "@/test/render";

let api: FakeApi;
let assign: ReturnType<typeof vi.spyOn>;
let replace: ReturnType<typeof vi.spyOn>;

async function renderApp(
  role: keyof typeof PROFILES,
  path = "/fv/",
  overrides: Record<string, FakeRoute> = {},
) {
  api = installFakeApi(apiRoutes(role, overrides));
  window.history.pushState({}, "", path);
  const view = await render(
    <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
      <App />
    </SWRConfig>,
  );
  await flush(10);
  return view;
}

const navIds = (root: ParentNode) =>
  Array.from(root.querySelectorAll("[data-nav]")).map((el) =>
    el.getAttribute("data-nav"),
  );

const adminRequests = () =>
  api.requests.filter((r) => (ADMIN_KEYS as readonly string[]).includes(r.url));

beforeAll(async () => {
  await initTestI18n("en");
});

beforeEach(() => {
  FakeWebSocket.reset();
  vi.stubGlobal("WebSocket", FakeWebSocket);
  localStorage.clear();
  resetAuthRedirectForTest();
  useUiStore.setState({ navCollapsed: false });
  assign = vi.spyOn(pageNavigation, "assign").mockImplementation(() => {});
  replace = vi.spyOn(pageNavigation, "replace").mockImplementation(() => {});
});

afterEach(async () => {
  await cleanup();
  api?.restore();
  vi.unstubAllGlobals();
  delete window.baseUrl;
  resetAuthRedirectForTest();
});

describe("role views", () => {
  it("admin sees both navigation groups, the engine badge and profiles", async () => {
    const { container } = await renderApp("admin");
    expect(navIds(container)).toEqual([
      "live",
      "review",
      "search",
      "exports",
      "alerts",
      "library",
      "system",
      "settings",
    ]);
    expect(byTestId(container, "db-badge")?.textContent).toBe("PG16");
    expect(byTestId(container, "db-badge")?.getAttribute("href")).toBe(
      "/fv/system/database",
    );
    expect(
      byRoleName(container, "button", "Scene mode: At home"),
    ).not.toBeNull();
    expect(
      adminRequests()
        .map((r) => r.url)
        .sort(),
    ).toEqual([...ADMIN_KEYS].sort());
    // the WebSocket opens only after auth is ready
    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(FakeWebSocket.latest()!.url.endsWith("/ws")).toBe(true);
  });

  it.each(["viewer", "custom"] as const)(
    "%s sees the view group only and sends no admin request",
    async (role) => {
      const { container } = await renderApp(role);
      expect(navIds(container)).toEqual([
        "live",
        "review",
        "search",
        "exports",
      ]);
      expect(byTestId(container, "db-badge")).toBeNull();
      expect(byRoleName(container, "button", /^Scene mode/)).toBeNull();
      expect(byTestId(container, "restart-banner")).toBeNull();
      await flush(10);
      expect(adminRequests()).toEqual([]);
    },
  );

  it("lists only the granted cameras on the live wall", async () => {
    const { container } = await renderApp("viewer");
    const cards = Array.from(container.querySelectorAll("[data-camera]"));
    expect(cards.map((c) => c.getAttribute("data-camera"))).toEqual([
      "front_door",
      "back_yard",
    ]);
    expect(cards[0].textContent).toContain("Front door");
    expect(cards[0].getAttribute("href")).toBe("/fv/live/front_door");
  });

  it("shows the empty state when no camera is shared", async () => {
    const { container } = await renderApp("custom", "/fv/", {
      profile: {
        status: 200,
        data: { username: "x", role: "nobody", allowed_cameras: [] },
      },
    });
    expect(container.textContent).toContain("No cameras yet");
    expect(byRoleName(container, "a", "Add camera")).toBeNull();
  });
});

describe("route guards", () => {
  it("sends a viewer from a camera outside its role to /unauthorized", async () => {
    const { container } = await renderApp("viewer", "/fv/live/garage");
    expect(window.location.pathname).toBe("/fv/unauthorized");
    expect(container.textContent).toContain(
      "You don't have access to this page",
    );
    expect(
      byRoleName(container, "a", "Back to Live")?.getAttribute("href"),
    ).toBe("/fv");
  });

  it("opens a granted camera", async () => {
    await renderApp("viewer", "/fv/live/front_door");
    expect(window.location.pathname).toBe("/fv/live/front_door");
    expect(document.querySelector("h1")?.textContent).toBe("Front door");
  });

  it("anonymous mode only opens configured cameras", async () => {
    await renderApp("anonymous", "/fv/live/attic");
    expect(window.location.pathname).toBe("/fv/unauthorized");
  });

  it("keeps admin areas for admins and defaults to the first section", async () => {
    const { container } = await renderApp("admin", "/fv/system");
    expect(window.location.pathname).toBe("/fv/system/overview");
    const tabs = container.querySelector('nav[aria-label="System sections"]');
    expect(tabs?.querySelectorAll("a")).toHaveLength(8);
    expect(tabs?.querySelector('[aria-current="page"]')?.textContent).toBe(
      "Overview",
    );
  });

  it.each([
    "/fv/system/logs",
    "/fv/settings/yaml",
    "/fv/alerts",
    "/fv/library/faces",
    "/fv/probe",
  ])("sends a viewer from %s to /unauthorized", async (path) => {
    await renderApp("viewer", path);
    expect(window.location.pathname).toBe("/fv/unauthorized");
  });

  it("allows an admin to access /fv/probe", async () => {
    await renderApp("admin", "/fv/probe");
    expect(window.location.pathname).toBe("/fv/probe");
  });

  it("401 on the profile redirects to login once and renders no shell", async () => {
    const { container } = await renderApp("admin", "/fv/", {
      profile: { status: 401, data: { message: "unauthorized" } },
      config: { status: 401, data: { message: "unauthorized" } },
    });
    expect(assign).toHaveBeenCalledTimes(1);
    expect(assign).toHaveBeenCalledWith("/fv/login");
    expect(container.querySelector("nav")).toBeNull();
    expect(FakeWebSocket.instances).toHaveLength(0);
    expect(container.querySelector('[role="status"]')).not.toBeNull();
  });

  it("403 never sends the user to login", async () => {
    const { container } = await renderApp("admin", "/fv/", {
      "falconview/system/restart-state": { status: 403, data: {} },
      "falconview/system/telemetry": { status: 403, data: {} },
    });
    expect(assign).not.toHaveBeenCalled();
    expect(navIds(container)).toContain("system");
  });
  it("renders standalone login page on /fv/login without profile, config, or WebSocket", async () => {
    const { container } = await renderApp("admin", "/fv/login", {
      "auth/first_time_login": {
        status: 200,
        data: { admin_first_time_login: false },
      },
    });
    await vi.waitFor(
      async () => {
        await flush(2);
        expect(byTestId(container, "login-page")).not.toBeNull();
      },
      { timeout: 5000 },
    );
    expect(container.querySelector("nav")).toBeNull();
    expect(FakeWebSocket.instances).toHaveLength(0);
    expect(api.calls("GET", "profile")).toHaveLength(0);
    expect(api.calls("GET", "config")).toHaveLength(0);
  });
});

describe("legacy links", () => {
  it("opens /explore?event_id= as a search for that object", async () => {
    const { container } = await renderApp("viewer", "/fv/explore?event_id=e42");
    expect(window.location.pathname).toBe("/fv/search");
    expect(window.location.search).toBe("?event=e42");
    expect(byTestId(container, "deep-link-params")?.textContent).toContain(
      "e42",
    );
  });

  it("opens /#camera on the camera and keeps /review?id=", async () => {
    await renderApp("admin", "/fv/#garage");
    expect(window.location.pathname).toBe("/fv/live/garage");
    expect(window.location.hash).toBe("");
    await cleanup();

    await renderApp("admin", "/fv/review?id=171.2-abc");
    expect(window.location.pathname).toBe("/fv/review");
    expect(window.location.search).toBe("?id=171.2-abc");
  });

  it("does not open a camera link outside the role", async () => {
    await renderApp("viewer", "/fv/#garage");
    expect(window.location.pathname).toBe("/fv/");
  });

  it("keeps admin protection for forwarded admin pages", async () => {
    await renderApp("viewer", "/fv/logs");
    expect(window.location.pathname).toBe("/fv/unauthorized");
    await cleanup();
    await renderApp("admin", "/fv/config");
    expect(window.location.pathname).toBe("/fv/settings/yaml");
  });
});

async function typeTextarea(textarea: HTMLTextAreaElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(
    HTMLTextAreaElement.prototype,
    "value",
  )!.set!;
  await act(async () => {
    setter.call(textarea, value);
    textarea.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await flush(2);
}

describe("safe mode", () => {
  it("renders native YAML recovery editor without shell, WebSocket, or admin polling", async () => {
    window.baseUrl = "/api/hassio_ingress/tok/";
    let saveAttempt = 0;
    let savedConfigPayload: unknown = null;
    let savedSaveOption: unknown = null;
    let savedContentType: unknown = null;

    const { container } = await renderApp(
      "admin",
      "/api/hassio_ingress/tok/fv/",
      {
        config: { status: 200, data: { safe_mode: true, cameras: {} } },
        "config/raw": { status: 200, data: "mqtt:\n  enabled: false\n" },
        "POST config/save": (reqConfig) => {
          saveAttempt += 1;
          savedConfigPayload = reqConfig.data;
          savedSaveOption = reqConfig.params?.save_option;
          savedContentType = reqConfig.headers.get("Content-Type");
          if (saveAttempt === 1) {
            return {
              status: 400,
              data: { success: false, message: "Line 2: invalid port" },
            };
          }
          return { status: 200, data: { success: true } };
        },
      },
    );

    expect(replace).not.toHaveBeenCalled();
    expect(byTestId(container, "safe-mode")).not.toBeNull();
    expect(container.querySelector("nav")).toBeNull();
    expect(container.querySelector("[data-nav]")).toBeNull();
    expect(FakeWebSocket.instances).toHaveLength(0);
    expect(adminRequests()).toEqual([]);
    expect(
      byRoleName(container, "button", "Open in classic UI"),
    ).not.toBeNull();

    const meta = document.querySelector('meta[name="viewport"]');
    if (meta) expect(meta.getAttribute("content")).toContain("device-width");

    const editor = byTestId<HTMLTextAreaElement>(container, "safe-mode-yaml")!;
    expect(editor.value).toBe("mqtt:\n  enabled: false\n");

    await typeTextarea(editor, "mqtt:\n  host: mqtt.local\n");
    await click(byTestId(container, "safe-mode-save-restart"));

    const errorEl = byTestId(container, "safe-mode-error")!;
    expect(errorEl).not.toBeNull();
    expect(errorEl.textContent).toContain("Line 2: invalid port");
    expect(editor.value).toBe("mqtt:\n  host: mqtt.local\n");

    await click(byTestId(container, "safe-mode-save-restart"));
    expect(savedSaveOption).toBe("restart");
    expect(savedContentType).toBe("text/plain");
    expect(savedConfigPayload).toBe("mqtt:\n  host: mqtt.local\n");
    expect(byTestId(container, "safe-mode-error")).toBeNull();
    expect(byTestId(container, "safe-mode-saved")).not.toBeNull();
    expect(byTestId(container, "safe-mode-reload")?.getAttribute("href")).toBe(
      "/api/hassio_ingress/tok/fv/",
    );

    // 500 error surfaces generic saveFailed rather than claiming validation failure
    await typeTextarea(editor, "mqtt:\n  host: retry.local\n");
    api.set("POST config/save", { status: 500, data: {} });
    await click(byTestId(container, "safe-mode-save-only"));
    expect(byTestId(container, "safe-mode-error")?.textContent).toContain(
      "Could not save config.yml",
    );

    // Dirty revert confirms before discarding edits
    await click(byTestId(container, "safe-mode-revert"));
    await click(byTestId(container, "safe-mode-revert-cancel"));
    expect(editor.value).toBe("mqtt:\n  host: retry.local\n");

    await click(byTestId(container, "safe-mode-revert"));
    await click(byTestId(container, "safe-mode-revert-confirm"));
    expect(editor.value).toBe("mqtt:\n  enabled: false\n");
  });
});

describe("pending restart banner", () => {
  it("takes no space when no restart is required", async () => {
    const { container } = await renderApp("admin");
    expect(byTestId(container, "restart-banner")).toBeNull();
    expect(container.querySelector('[role="alert"]')?.textContent ?? "").toBe(
      "",
    );
  });

  it("shows the count, the first keys, the details and confirms a restart", async () => {
    const { container } = await renderApp("admin", "/fv/", {
      "falconview/system/restart-state": { status: 200, data: RESTART_PENDING },
      "POST restart": { status: 200, data: { success: true } },
    });
    const banner = byTestId(container, "restart-banner")!;
    expect(banner).not.toBeNull();
    expect(banner.textContent).toContain("4 changes wait for a restart:");
    expect(banner.textContent).toContain(
      "mqtt.host, detectors.coral.type, database.engine",
    );
    expect(banner.textContent).not.toContain("logger.default");
    expect(banner.textContent).toContain("and more");

    await click(byRoleName(banner, "button", "View changes"));
    const dialog = document.querySelector("dialog[open]")!;
    expect(dialog).not.toBeNull();
    const items = byTestId(dialog, "pending-list")!.querySelectorAll("li");
    expect(items).toHaveLength(4);
    expect(items[3].textContent).toContain("logger.default");
    expect(byTestId(dialog, "external-note")).not.toBeNull();

    await click(byRoleName(dialog, "button", /Restart now/));
    const confirm = document.querySelector("dialog[open]")!;
    expect(confirm.textContent).toContain("Restart FalconView now?");
    // the default focus sits on cancel (DESIGN.md section 6.10)
    expect(document.activeElement?.textContent).toBe("Cancel");
    await click(byTestId(confirm, "confirm-restart"));
    expect(api.calls("POST", "restart")).toHaveLength(1);
    expect(document.body.textContent).toContain("Restarting.");
  });

  it("explains an outside edit without listing changes", async () => {
    const { container } = await renderApp("admin", "/fv/", {
      "falconview/system/restart-state": {
        status: 200,
        data: {
          ...RESTART_PENDING,
          pending_changes: [],
          external_config_modified: true,
        },
      },
    });
    expect(byTestId(container, "restart-banner")?.textContent).toContain(
      "edited outside FalconView",
    );
  });

  it("never shows to a viewer", async () => {
    const { container } = await renderApp("viewer", "/fv/", {
      "falconview/system/restart-state": { status: 200, data: RESTART_PENDING },
    });
    expect(byTestId(container, "restart-banner")).toBeNull();
    expect(adminRequests()).toEqual([]);
  });
});

describe("phone note", () => {
  it("shows a dismissable note on phone screens and remembers it", async () => {
    vi.spyOn(window.screen, "width", "get").mockReturnValue(390);
    vi.spyOn(window.screen, "height", "get").mockReturnValue(700);
    const { container } = await renderApp("viewer");
    expect(container.textContent).toContain("designed for desktops");
    await click(byRoleName(container, "button", "Don't show again"));
    expect(container.textContent).not.toContain("designed for desktops");
    expect(localStorage.getItem("fv-phone-note")).toBe("1");
  });
});

describe("WebSocket banner", () => {
  it("shows the disconnect alert and reconnects on demand", async () => {
    const { container } = await renderApp("viewer");
    const first = FakeWebSocket.latest()!;
    await act(async () => first.open());
    expect(container.querySelector('[role="alert"]')?.textContent ?? "").toBe(
      "",
    );

    await act(async () => first.close());
    await flush();
    const alert = Array.from(container.querySelectorAll('[role="alert"]')).find(
      (el) => el.textContent?.includes("Disconnected"),
    );
    expect(alert).toBeDefined();

    await click(byRoleName(alert!, "button", "Reconnect now"));
    expect(FakeWebSocket.instances).toHaveLength(2);
    await act(async () => FakeWebSocket.latest()!.open());
    await flush();
    expect(container.textContent).not.toContain("Disconnected");
  });
});

describe("command palette", () => {
  it("opens with Ctrl+K, filters, moves with arrows and runs with Enter", async () => {
    await renderApp("admin");
    const opener = byRoleName<HTMLButtonElement>(
      document,
      "button",
      /^Search cameras, pages and actions/,
    )!;
    opener.focus();
    await keyDown(document.body, { key: "k", ctrlKey: true });
    const dialog = document.querySelector("dialog[open]")!;
    expect(dialog).not.toBeNull();
    const input = dialog.querySelector<HTMLInputElement>('[role="combobox"]')!;
    expect(document.activeElement).toBe(input);

    await typeInto(input, "logs");
    const options = () =>
      Array.from(dialog.querySelectorAll('[role="option"]'));
    expect(options().map((o) => o.getAttribute("data-id"))).toEqual([
      "section:system/logs",
    ]);

    await typeInto(input, "garage");
    expect(options()[0].getAttribute("data-id")).toBe("camera:garage");
    await typeInto(input, "");
    await keyDown(input, { key: "ArrowDown" });
    expect(input.getAttribute("aria-activedescendant")).toBe(options()[1].id);
    await keyDown(input, { key: "ArrowUp" });
    await keyDown(input, { key: "Enter" });
    expect(window.location.pathname).toBe("/fv/live/front_door");
    expect(document.querySelector("dialog[open]")).toBeNull();
    expect(document.activeElement).toBe(opener);
  });

  it("closes on Escape and returns focus", async () => {
    await renderApp("admin");
    const opener = byRoleName<HTMLButtonElement>(
      document,
      "button",
      /^Search cameras, pages and actions/,
    )!;
    opener.focus();
    await click(opener);
    const dialog = document.querySelector("dialog[open]")!;
    await act(async () => {
      dialog.dispatchEvent(new Event("cancel", { cancelable: true }));
    });
    await flush();
    expect(document.querySelector("dialog[open]")).toBeNull();
    expect(document.activeElement).toBe(opener);
  });

  it("ignores Cmd/Ctrl+K while typing in a field", async () => {
    await renderApp("admin");
    for (const tag of ["input", "textarea", "select"] as const) {
      const field = document.createElement(tag);
      document.body.appendChild(field);
      field.focus();
      const event = await keyDown(field, { key: "k", metaKey: true });
      expect(event.defaultPrevented).toBe(false);
      expect(document.querySelector("dialog[open]")).toBeNull();
      field.remove();
    }
    const event = await keyDown(document.body, { key: "K", metaKey: true });
    expect(event.defaultPrevented).toBe(true);
    expect(document.querySelector("dialog[open]")).not.toBeNull();
  });

  it("only offers what the role may open", async () => {
    await renderApp("viewer");
    await keyDown(document.body, { key: "k", ctrlKey: true });
    const ids = Array.from(
      document.querySelectorAll('dialog[open] [role="option"]'),
    ).map((o) => o.getAttribute("data-id"));
    expect(ids).toContain("camera:front_door");
    expect(ids).not.toContain("camera:garage");
    expect(ids).toContain("page:review");
    expect(ids).not.toContain("page:system");
    expect(ids.some((id) => id?.startsWith("section:"))).toBe(false);
    // /probe is admin-only, so viewers must not be offered a dead end.
    expect(ids).not.toContain("action:probe");
    expect(ids).toContain("action:classic");
    expect(ids).toContain("theme:dark");
    expect(ids).toContain("language:zh-CN");
  });

  it("offers the probe to admins", async () => {
    await renderApp("admin");
    await keyDown(document.body, { key: "k", ctrlKey: true });
    const ids = Array.from(
      document.querySelectorAll('dialog[open] [role="option"]'),
    ).map((o) => o.getAttribute("data-id"));
    expect(ids).toContain("action:probe");
  });
});

describe("account menu", () => {
  async function openAccount() {
    await click(byRoleName(document, "button", "Account"));
    return document.querySelector<HTMLElement>(
      '[role="dialog"][aria-label="Account"]',
    )!;
  }

  it("shows user, role and sign out for a signed in user", async () => {
    await renderApp("viewer", "/fv/", {
      logout: { status: 200, data: {} },
    });
    const panel = await openAccount();
    expect(byTestId(panel, "account-user")?.textContent).toBe("zhoumy");
    expect(panel.textContent).toContain("Role: viewer");
    expect(byTestId(panel, "webpush-toggle")).not.toBeNull();
    expect(byRoleName(panel, "a", "Open the 9-stream probe")).toBeNull();
    expect(byRoleName(panel, "button", "Switch to classic UI")).not.toBeNull();
    await click(byTestId(panel, "logout"));
    expect(api.calls("GET", "logout")).toHaveLength(1);
    expect(assign).toHaveBeenCalledWith("/fv/login");
  });

  it("shows the probe link to admins", async () => {
    await renderApp("admin");
    const panel = await openAccount();
    expect(
      byRoleName(panel, "a", "Open the 9-stream probe")?.getAttribute("href"),
    ).toBe("/fv/probe");
  });

  it("hides sign out under Home Assistant Ingress", async () => {
    window.baseUrl = "/api/hassio_ingress/tok/";
    await renderApp("admin", "/api/hassio_ingress/tok/fv/");
    const panel = await openAccount();
    expect(byTestId(panel, "account-user")?.textContent).toBe("linxiao");
    expect(byTestId(panel, "logout")).toBeNull();
  });

  it("hides sign out when the server requires no login", async () => {
    await renderApp("anonymous");
    const panel = await openAccount();
    expect(byTestId(panel, "logout")).toBeNull();
    expect(panel.textContent).toContain("Sign in not required");
  });

  it("closes on Escape and returns focus to the trigger", async () => {
    await renderApp("admin");
    const trigger = byRoleName<HTMLButtonElement>(
      document,
      "button",
      "Account",
    )!;
    const panel = await openAccount();
    await keyDown(panel, { key: "Escape" });
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    expect(document.activeElement).toBe(trigger);
  });
});

describe("scene mode selector", () => {
  it("switches the profile through the API with a toast", async () => {
    await renderApp("admin", "/fv/", {
      "PUT camera/*/set/profile": { status: 200, data: { success: true } },
    });
    await click(byRoleName(document, "button", "Scene mode: At home"));
    const menu = document.querySelector('[role="menu"]')!;
    const items = Array.from(menu.querySelectorAll('[role="menuitemradio"]'));
    expect(items.map((i) => i.textContent)).toEqual([
      "At home",
      "Away",
      "No scene mode",
    ]);
    expect(items[0].getAttribute("aria-checked")).toBe("true");
    await click(items[1]);
    expect(api.calls("PUT", "camera/*/set/profile")[0].data).toEqual({
      value: "away",
    });
    expect(document.body.textContent).toContain("Switched to Away");
  });

  it("reports a failed switch", async () => {
    await renderApp("admin", "/fv/", {
      "PUT camera/*/set/profile": { status: 500, data: {} },
    });
    await click(byRoleName(document, "button", "Scene mode: At home"));
    await click(document.querySelectorAll('[role="menuitemradio"]')[1]);
    const alert = Array.from(document.querySelectorAll('[role="alert"]')).find(
      (el) => el.textContent?.includes("could not be switched"),
    );
    expect(alert).toBeDefined();
  });
});

describe("sidebar", () => {
  it("persists the collapsed state", async () => {
    const { container } = await renderApp("admin");
    const nav = container.querySelector('nav[aria-label="Main navigation"]')!;
    expect(nav.getAttribute("data-collapsed")).toBe("false");
    await click(byRoleName(nav, "button", "Collapse navigation"));
    expect(nav.getAttribute("data-collapsed")).toBe("true");
    expect(localStorage.getItem(NAV_COLLAPSED_STORAGE_KEY)).toBe("1");
    // labels stay available to assistive tech
    expect(nav.querySelector('[data-nav="system"]')?.textContent).toBe(
      "System",
    );
    await click(byRoleName(nav, "button", "Expand navigation"));
    expect(localStorage.getItem(NAV_COLLAPSED_STORAGE_KEY)).toBeNull();
  });

  it("marks live as current for the wall and camera pages", async () => {
    const { container } = await renderApp("admin", "/fv/live/garage");
    expect(
      container
        .querySelector('[data-nav="live"]')
        ?.getAttribute("aria-current"),
    ).toBe("page");
    expect(
      container
        .querySelector('[data-nav="review"]')
        ?.getAttribute("aria-current"),
    ).toBeNull();
  });

  it("has a skip link that focuses the main region", async () => {
    const { container } = await renderApp("viewer");
    await click(byRoleName(container, "a", "Skip to content"));
    expect(document.activeElement?.tagName).toBe("MAIN");
    expect(window.location.hash).toBe("");
  });
});
