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
import { useUiStore } from "@/state/uiStore";
import {
  FakeWebSocket,
  installFakeApi,
  type FakeApi,
  type FakeRoute,
} from "@/test/fakeApi";
import { CONFIG, PROFILES, RESTART_IDLE } from "@/test/fixtures";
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
import { REDACTED_CREDENTIAL_SENTINEL } from "./constants";
import type {
  DeliveryRecord,
  MuteSnapshot,
  NotifyChannel,
  NotifyRule,
} from "./types";

let api: FakeApi;

const CONFIG_WITH_ZONES = {
  ...CONFIG,
  ui: { timezone: "UTC", time_format: "24hour" as const },
  cameras: {
    ...CONFIG.cameras,
    front_door: {
      ...CONFIG.cameras!.front_door,
      zones: { porch: {}, walkway: {} },
    },
    garage: {
      ...CONFIG.cameras!.garage,
      zones: { driveway: {} },
    },
  },
};

const UNMUTED: MuteSnapshot = {
  muted_all: false,
  global_muted_until: null,
  cameras: {},
  mutes: [],
};

function makeRoutes(
  role: keyof typeof PROFILES,
  overrides: Record<string, FakeRoute> = {},
): Record<string, FakeRoute> {
  return {
    profile: { status: 200, data: PROFILES[role] },
    config: { status: 200, data: CONFIG_WITH_ZONES },
    "falconview/system/restart-state": { status: 200, data: RESTART_IDLE },
    "falconview/system/telemetry": {
      status: 200,
      data: { database: { engine: "postgresql" } },
    },
    profiles: {
      status: 200,
      data: {
        profiles: [
          { name: "home", friendly_name: "At home" },
          { name: "away", friendly_name: "Away" },
        ],
        active_profile: "home",
        last_activated: {},
      },
    },
    "profile/active": { status: 200, data: { active_profile: "home" } },
    labels: { status: 200, data: ["person", "car", "dog"] },
    "falconview/notifications/channels": { status: 200, data: [] },
    "falconview/notifications/rules": { status: 200, data: [] },
    "falconview/notifications/mute": { status: 200, data: UNMUTED },
    "falconview/notifications/history": {
      status: 200,
      data: { items: [], total: 0, limit: 50, offset: 0 },
    },
    ...overrides,
  };
}

async function renderAlertsApp(
  role: keyof typeof PROFILES = "admin",
  path = "/fv/alerts/channels",
  overrides: Record<string, FakeRoute> = {},
) {
  api = installFakeApi(makeRoutes(role, overrides));
  window.history.pushState({}, "", path);
  const view = await render(
    <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
      <App />
    </SWRConfig>,
  );
  await flush(12);
  return view;
}

async function selectValue(select: HTMLSelectElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(
    HTMLSelectElement.prototype,
    "value",
  )!.set!;
  await act(async () => {
    setter.call(select, value);
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
  await flush(4);
}

beforeAll(async () => {
  await initTestI18n("en");
});

beforeEach(() => {
  FakeWebSocket.reset();
  vi.stubGlobal("WebSocket", FakeWebSocket);
  localStorage.clear();
  resetAuthRedirectForTest();
  useUiStore.setState({ navCollapsed: false });
});

afterEach(async () => {
  await cleanup();
  api?.restore();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  delete window.baseUrl;
  resetAuthRedirectForTest();
});

describe("Alerts RBAC and Topbar layout", () => {
  it("blocks viewers from /alerts/* without making notification API calls", async () => {
    for (const path of [
      "/fv/alerts",
      "/fv/alerts/channels",
      "/fv/alerts/rules",
      "/fv/alerts/history",
    ]) {
      await renderAlertsApp("viewer", path);
      expect(window.location.pathname).toBe("/fv/unauthorized");
      const notifyCalls = api.requests.filter((r) =>
        r.url.startsWith("falconview/notifications"),
      );
      expect(notifyCalls).toEqual([]);
      await cleanup();
      api.restore();
    }
  });

  it("redirects /alerts to /alerts/channels and places tools in Topbar without repeating page title", async () => {
    const { container } = await renderAlertsApp("admin", "/fv/alerts");
    expect(window.location.pathname).toBe("/fv/alerts/channels");
    expect(container.querySelectorAll("h1")).toHaveLength(1);
    expect(container.querySelector("h1")?.textContent).toBe("Notifications");
    const tools = byTestId(container, "alerts-topbar-tools")!;
    expect(tools).not.toBeNull();
    expect(byRoleName(tools, "button", "Add channel")).not.toBeNull();
    expect(byRoleName(tools, "button", "Quick mute")).not.toBeNull();
    // Mute banner takes zero space when unmuted
    expect(byTestId(container, "active-mute-banner")).toBeNull();
  });
});

describe("Quick Mute and ActiveMuteBanner", () => {
  it("creates a camera mute via popover, renders banner across all sections, and clears scopes", async () => {
    let muteState: MuteSnapshot = { ...UNMUTED };
    const { container } = await renderAlertsApp(
      "admin",
      "/fv/alerts/channels",
      {
        "falconview/notifications/mute": () => ({
          status: 200,
          data: muteState,
        }),
        "POST falconview/notifications/mute": (cfg) => {
          const body = JSON.parse(String(cfg.data)) as {
            camera?: string;
            duration_minutes: number;
          };
          const until = Date.UTC(2026, 5, 1, 12, 30, 0) / 1000;
          if (body.camera) {
            muteState = {
              ...muteState,
              cameras: { ...muteState.cameras, [body.camera]: until },
              mutes: [{ camera: body.camera, muted_until: until }],
            };
          } else {
            muteState = {
              ...muteState,
              muted_all: true,
              global_muted_until: until,
              mutes: [{ camera: null, muted_until: until }],
            };
          }
          return {
            status: 200,
            data: {
              success: true,
              camera: body.camera ?? null,
              duration_minutes: body.duration_minutes,
              muted_until: until,
              ...muteState,
            },
          };
        },
        "DELETE falconview/notifications/mute": (cfg) => {
          const cam = (cfg.params as { camera?: string } | undefined)?.camera;
          if (cam) {
            const nextCams = { ...muteState.cameras };
            delete nextCams[cam];
            muteState = {
              ...muteState,
              cameras: nextCams,
              mutes: muteState.muted_all
                ? [{ camera: null, muted_until: muteState.global_muted_until! }]
                : [],
            };
          } else {
            muteState = { ...UNMUTED };
          }
          return {
            status: 200,
            data: {
              success: true,
              camera: cam ?? null,
              cleared: 1,
              ...muteState,
            },
          };
        },
      },
    );

    const muteBtn = byRoleName(container, "button", /^Quick mute/)!;
    await click(muteBtn);
    const popover = container.querySelector<HTMLElement>(
      '[role="dialog"][aria-label="Quick mute"]',
    )!;
    expect(popover).not.toBeNull();

    // Select Front door and click 15m preset
    const scopeSelect = popover.querySelector<HTMLSelectElement>("select")!;
    await selectValue(scopeSelect, "front_door");
    await click(byRoleName(popover, "button", "15m")!);

    expect(api.calls("POST", "falconview/notifications/mute")[0].data).toEqual({
      camera: "front_door",
      duration_minutes: 15,
    });

    const banner = byTestId(container, "active-mute-banner")!;
    expect(banner).not.toBeNull();
    expect(banner.textContent).toContain("Front door");

    // Navigate to Rules and History: banner remains visible
    await click(byRoleName(container, "a", "Rules")!);
    expect(byTestId(container, "active-mute-banner")).not.toBeNull();
    await click(byRoleName(container, "a", "Delivery history")!);
    expect(byTestId(container, "active-mute-banner")).not.toBeNull();

    // Also add global mute via custom minutes and verify validation
    await click(byRoleName(container, "button", /^Quick mute/)!);
    const popover2 = container.querySelector<HTMLElement>(
      '[role="dialog"][aria-label="Quick mute"]',
    )!;
    const customInput = popover2.querySelector<HTMLInputElement>(
      'input[type="number"]',
    )!;
    await typeInto(customInput, "10081");
    await click(byRoleName(popover2, "button", "Mute")!);
    expect(popover2.textContent).toContain("1 and 10080");

    await typeInto(customInput, "90");
    await click(byRoleName(popover2, "button", "Mute")!);
    expect(api.calls("POST", "falconview/notifications/mute")[1].data).toEqual({
      duration_minutes: 90,
    });

    // Resume front_door only, leaving global mute active
    const resumeFront = byRoleName(
      container,
      "button",
      "Resume notifications for Front door",
    )!;
    await click(resumeFront);
    expect(
      byTestId(container, "active-mute-banner")!.textContent,
    ).not.toContain("Front door");
    expect(byTestId(container, "active-mute-banner")!.textContent).toContain(
      "All cameras",
    );

    // Resume all clears banner completely
    await click(byRoleName(container, "button", "Resume all")!);
    expect(byTestId(container, "active-mute-banner")).toBeNull();
  });
});

describe("Channels CRUD, secrets, test, optimistic toggle, and WebPush", () => {
  it("supports creating email/webhook/webpush channels, editing redacted secrets, 409 recovery, optimistic toggle rollback, test, and delete", async () => {
    const storedChannels: NotifyChannel[] = [
      {
        id: "ch-wh",
        name: "Ops Hook",
        channel_type: "webhook",
        enabled: true,
        config: {
          url: "https://hooks.example/alert",
          headers: { "X-Env": "prod" },
          secret: REDACTED_CREDENTIAL_SENTINEL,
          auth_header: null,
        },
        has_secrets: true,
        created_at: 100,
        updated_at: 100,
      },
      {
        id: "ch-wp",
        name: "Browser Push",
        channel_type: "webpush",
        enabled: true,
        config: { target_users: ["linxiao"] },
        has_secrets: false,
        created_at: 110,
        updated_at: 110,
      },
    ];
    const storedRules: NotifyRule[] = [
      {
        id: "r1",
        name: "Front Person",
        enabled: true,
        cameras: ["front_door"],
        zones: [],
        labels: ["person"],
        severity: "alert",
        days: [0, 1, 2, 3, 4, 5, 6],
        time_from: "00:00",
        time_to: "24:00",
        quiet_enabled: false,
        quiet_from: "23:00",
        quiet_to: "06:30",
        profiles: [],
        channel_ids: ["ch-wh"],
        cooldown_seconds: 60,
        media_mode: "snapshot",
        created_at: 100,
        updated_at: 100,
      },
    ];
    let failToggle = true;
    let simulate409 = true;

    const { container } = await renderAlertsApp(
      "admin",
      "/fv/alerts/channels",
      {
        "falconview/notifications/channels": () => ({
          status: 200,
          data: [...storedChannels],
        }),
        "falconview/notifications/rules": () => ({
          status: 200,
          data: [...storedRules],
        }),
        "POST falconview/notifications/channels": (cfg) => {
          const body = JSON.parse(String(cfg.data)) as {
            name: string;
            channel_type: NotifyChannel["channel_type"];
            enabled: boolean;
            config: Record<string, unknown>;
          };
          const created: NotifyChannel = {
            id: `ch-${storedChannels.length + 1}`,
            name: body.name,
            channel_type: body.channel_type,
            enabled: body.enabled,
            config: { ...body.config, password: REDACTED_CREDENTIAL_SENTINEL },
            has_secrets: true,
            created_at: 200,
            updated_at: 200,
          };
          storedChannels.push(created);
          return { status: 201, data: created };
        },
        "PUT falconview/notifications/channels/ch-wh": (cfg) => {
          const body = JSON.parse(String(cfg.data)) as {
            name?: string;
            enabled?: boolean;
            config?: Record<string, unknown>;
          };
          if (body.enabled !== undefined && failToggle) {
            return { status: 500, data: { message: "Database busy" } };
          }
          if (body.config && simulate409) {
            if (
              body.config.secret === undefined ||
              body.config.auth_header === undefined
            ) {
              return {
                status: 409,
                data: {
                  success: false,
                  message:
                    "The saved secrets of this channel can't be decrypted, submit every secret field again",
                },
              };
            }
            simulate409 = false;
          }
          const target = storedChannels.find((c) => c.id === "ch-wh")!;
          if (body.name !== undefined) target.name = body.name;
          if (body.enabled !== undefined) target.enabled = body.enabled;
          if (body.config) {
            target.config = {
              ...target.config,
              ...body.config,
              secret: body.config.secret ? REDACTED_CREDENTIAL_SENTINEL : null,
              auth_header: body.config.auth_header
                ? REDACTED_CREDENTIAL_SENTINEL
                : null,
            };
          }
          return { status: 200, data: { ...target } };
        },
        "POST falconview/notifications/channels/ch-wh/test": (() => {
          let count = 0;
          return () => {
            count += 1;
            if (count === 1) {
              return {
                status: 200,
                data: {
                  success: true,
                  delivery_id: "del-test-1",
                  status: "success",
                  http_status: 200,
                  duration_ms: 42,
                  error_message: null,
                },
              };
            }
            return {
              status: 409,
              data: { message: "Cannot decrypt secrets" },
            };
          };
        })(),
        "DELETE falconview/notifications/channels/ch-wh": () => {
          const idx = storedChannels.findIndex((c) => c.id === "ch-wh");
          if (idx >= 0) storedChannels.splice(idx, 1);
          return {
            status: 200,
            data: { success: true, id: "ch-wh", updated_rules: 1 },
          };
        },
      },
    );

    // Embedded WebPush status panel renders on webpush channel card
    expect(byTestId(container, "webpush-channel-panel")).not.toBeNull();

    // Toggle ch-wh fails -> rolls back & shows toast
    const toggleWh = byRoleName(container, "button", "Enable Ops Hook")!;
    expect(toggleWh.getAttribute("aria-checked")).toBe("true");
    await click(toggleWh);
    expect(toggleWh.getAttribute("aria-checked")).toBe("true");
    expect(document.body.textContent).toContain("Database busy");

    failToggle = false;
    await click(toggleWh);
    expect(toggleWh.getAttribute("aria-checked")).toBe("false");

    // Send test renders inline latency & HTTP code; second test handles 409 conflict cleanly
    const whCard = container.querySelector('[data-channel-id="ch-wh"]')!;
    await click(byRoleName(whCard, "button", "Send test")!);
    const statusBox = byTestId(whCard, "channel-test-status-ch-wh")!;
    expect(statusBox.textContent).toContain("Delivered");
    expect(statusBox.textContent).toContain("HTTP 200");
    expect(statusBox.textContent).toContain("42 ms");

    await click(byRoleName(whCard, "button", "Send test")!);
    expect(statusBox.textContent).toContain("Failed");
    expect(statusBox.textContent).toContain("re-submit all secret fields");

    // Edit ch-wh: shows saved credential with Replace/Clear, NEVER Reveal/Show
    await click(byRoleName(whCard, "button", "Edit")!);
    const editDlg = document.querySelector<HTMLDialogElement>("dialog[open]")!;
    expect(editDlg.textContent).toContain("Saved credential");
    expect(byRoleName(editDlg, "button", /Reveal|Show/i)).toBeNull();
    expect(byRoleName(editDlg, "button", "Replace")).not.toBeNull();
    expect(byRoleName(editDlg, "button", "Clear")).not.toBeNull();

    // Submit triggers 409 decryption prompt -> all secret fields switch to edit
    const urlInput =
      editDlg.querySelector<HTMLInputElement>('input[type="url"]')!;
    await typeInto(urlInput, "https://hooks.example/v2");
    await click(byRoleName(editDlg, "button", "Save channel")!);
    expect(byTestId(editDlg, "channel-form-error")?.textContent).toContain(
      "decrypted",
    );

    // Resubmit secret (leave optional auth_header blank -> sent as "")
    const pwdInputs = editDlg.querySelectorAll<HTMLInputElement>(
      'input[type="password"]',
    );
    expect(pwdInputs).toHaveLength(2);
    await typeInto(pwdInputs[0], "new-signing-secret");
    await click(byRoleName(editDlg, "button", "Save channel")!);
    const putCalls = api.calls(
      "PUT",
      "falconview/notifications/channels/ch-wh",
    );
    const lastPut = putCalls[putCalls.length - 1].data as {
      config: Record<string, unknown>;
    };
    expect(lastPut.config.secret).toBe("new-signing-secret");
    expect(lastPut.config.auth_header).toBe("");

    // Create an Email channel via Add channel
    await click(byRoleName(container, "button", "Add channel")!);
    const createDlg =
      document.querySelector<HTMLDialogElement>("dialog[open]")!;
    await click(byRoleName(createDlg, "button", "Email")!);
    await typeInto(
      createDlg.querySelector<HTMLInputElement>(
        'input[placeholder*="Webhook"]',
      )!,
      "Family Mail",
    );
    await typeInto(
      createDlg.querySelector<HTMLInputElement>(
        'input[placeholder="smtp.example.com"]',
      )!,
      "smtp.home.lan",
    );
    await typeInto(
      createDlg.querySelector<HTMLInputElement>(
        'input[placeholder="alerts@example.com"]',
      )!,
      "nvr@home.lan",
    );
    await typeInto(
      createDlg.querySelector<HTMLInputElement>('input[type="password"]')!,
      "smtp-secret",
    );
    await typeInto(
      createDlg.querySelector<HTMLInputElement>(
        'input[placeholder="family@example.com"]',
      )!,
      "family@home.lan",
    );
    await click(byRoleName(createDlg, "button", "Add channel")!);

    const createPayload = api.calls(
      "POST",
      "falconview/notifications/channels",
    )[0].data as {
      channel_type: string;
      config: Record<string, unknown>;
    };
    expect(createPayload.channel_type).toBe("email");
    expect(createPayload.config.smtp_port).toBe(465);
    expect(createPayload.config.use_tls).toBe(true);
    expect(createPayload.config.to_addrs).toEqual(["family@home.lan"]);

    // Delete Ops Hook warns about 1 affected rule and shows updated_rules toast
    const updatedWhCard = container.querySelector('[data-channel-id="ch-wh"]')!;
    await click(byRoleName(updatedWhCard, "button", "Delete Ops Hook")!);
    const confirmDlg =
      document.querySelector<HTMLDialogElement>("dialog[open]")!;
    expect(confirmDlg.textContent).toContain(
      "1 rule currently uses this channel",
    );
    expect(document.activeElement?.textContent).toBe("Cancel");
    await click(byTestId(confirmDlg, "confirm-delete-channel")!);
    expect(document.body.textContent).toContain("1 rule updated");
  });
});

describe("Rules visual cards, Sun..Sat days, zones/labels/profiles, and 422 mapping", () => {
  it("renders rule cards, creates/duplicates rules with Sun=0..Sat=6, and maps Pydantic 422 errors onto fields", async () => {
    const channels: NotifyChannel[] = [
      {
        id: "ch-1",
        name: "Telegram Ops",
        channel_type: "telegram",
        enabled: true,
        config: { chat_id: "-1001", bot_token: REDACTED_CREDENTIAL_SENTINEL },
        has_secrets: true,
        created_at: 100,
        updated_at: 100,
      },
    ];
    const rules: NotifyRule[] = [
      {
        id: "rule-1",
        name: "Door Watch",
        enabled: true,
        cameras: ["front_door"],
        zones: ["porch"],
        labels: ["person"],
        severity: "alert",
        days: [0, 6],
        time_from: "08:00",
        time_to: "20:00",
        quiet_enabled: false,
        quiet_from: "23:00",
        quiet_to: "06:30",
        profiles: ["away"],
        channel_ids: ["ch-1"],
        cooldown_seconds: 120,
        media_mode: "snapshot",
        created_at: 100,
        updated_at: 100,
      },
    ];
    let rejectFirstCreate = true;

    const { container } = await renderAlertsApp("admin", "/fv/alerts/rules", {
      "falconview/notifications/channels": () => ({
        status: 200,
        data: channels,
      }),
      "falconview/notifications/rules": () => ({
        status: 200,
        data: [...rules],
      }),
      "POST falconview/notifications/rules": (cfg) => {
        if (rejectFirstCreate) {
          rejectFirstCreate = false;
          return {
            status: 422,
            data: {
              detail: [
                {
                  type: "value_error",
                  loc: ["body", "time_from"],
                  msg: "Server rejected start time",
                },
              ],
            },
          };
        }
        const body = JSON.parse(String(cfg.data)) as Omit<
          NotifyRule,
          "id" | "created_at" | "updated_at"
        >;
        const created: NotifyRule = {
          ...body,
          id: `rule-${rules.length + 1}`,
          created_at: 300,
          updated_at: 300,
        };
        rules.push(created);
        return { status: 201, data: created };
      },
    });

    const card = container.querySelector('[data-rule-id="rule-1"]')!;
    expect(card.textContent).toContain("Door Watch");
    expect(card.textContent).toContain("Weekends");
    expect(card.textContent).toContain("Telegram Ops");
    expect(card.textContent).toContain("120s cooldown");

    // Open New rule
    await click(byRoleName(container, "button", "New rule")!);
    const dlg = document.querySelector<HTMLDialogElement>("dialog[open]")!;

    // Verify weekday chips map 0->Sun .. 6->Sat accurately
    expect(dlg.querySelector('[data-day="0"]')?.textContent).toBe("Sun");
    expect(dlg.querySelector('[data-day="1"]')?.textContent).toBe("Mon");
    expect(dlg.querySelector('[data-day="6"]')?.textContent).toBe("Sat");

    // Enter name, select front_door (shows porch & walkway zones), custom label, cooldown, channel
    await typeInto(
      dlg.querySelector<HTMLInputElement>('input[placeholder*="Person"]')!,
      "Night Package",
    );
    await click(byRoleName(dlg, "button", "Front door")!);
    expect(byRoleName(dlg, "button", "porch")).not.toBeNull();
    expect(byRoleName(dlg, "button", "walkway")).not.toBeNull();
    await click(byRoleName(dlg, "button", "porch")!);

    // Switch to garage only -> porch zone is pruned; switch back to Front door and pick walkway
    await click(byRoleName(dlg, "button", "garage")!);
    await click(byRoleName(dlg, "button", "Front door")!);
    expect(byRoleName(dlg, "button", "porch")).toBeNull();
    expect(byRoleName(dlg, "button", "driveway")).not.toBeNull();
    await click(byRoleName(dlg, "button", "Front door")!);
    await click(byRoleName(dlg, "button", "garage")!);
    await click(byRoleName(dlg, "button", "walkway")!);

    // Custom label
    await typeInto(
      dlg.querySelector<HTMLInputElement>(
        'input[placeholder*="custom label"]',
      )!,
      "package",
    );
    await click(byRoleName(dlg, "button", "Add label")!);
    expect(
      byRoleName(dlg, "button", "package")?.getAttribute("aria-pressed"),
    ).toBe("true");

    // Select channel & profile
    await click(byRoleName(dlg, "button", "Telegram Ops")!);
    await click(byRoleName(dlg, "button", "Away")!);

    // Cooldown numeric input
    const cdBox = dlg.querySelector<HTMLInputElement>(
      'input[aria-label="Cooldown seconds"]',
    )!;
    await typeInto(cdBox, "90");

    // Enable quiet hours and verify overnight schedule bar updates
    const quietCheckbox = Array.from(
      dlg.querySelectorAll<HTMLInputElement>('input[type="checkbox"]'),
    )[1];
    await click(quietCheckbox);
    const timeFromInput = dlg.querySelector<HTMLInputElement>(
      'input[placeholder="00:00"]',
    )!;
    const timeToInput = dlg.querySelector<HTMLInputElement>(
      'input[placeholder="24:00"]',
    )!;
    await typeInto(timeFromInput, "22:00");
    await typeInto(timeToInput, "06:00");
    const scheduleImg = dlg.querySelector('[role="img"]')!;
    expect(scheduleImg.getAttribute("aria-label")).toContain(
      "Active 22:00 to 06:00, quiet 23:00 to 06:30",
    );

    // Submit -> server returns 422 on time_from -> mapped inline onto time_from input
    await click(byRoleName(dlg, "button", "Create rule")!);
    expect(timeFromInput.getAttribute("aria-invalid")).toBe("true");
    expect(dlg.textContent).toContain("Server rejected start time");

    // Retry submit -> succeeds
    await click(byRoleName(dlg, "button", "Create rule")!);
    const sent = api.calls("POST", "falconview/notifications/rules")[1]
      .data as Record<string, unknown>;
    expect(sent.cameras).toEqual(["front_door"]);
    expect(sent.zones).toEqual(["walkway"]);
    expect(sent.labels).toEqual(["package"]);
    expect(sent.profiles).toEqual(["away"]);
    expect(sent.channel_ids).toEqual(["ch-1"]);
    expect(sent.cooldown_seconds).toBe(90);

    // Duplicate existing rule opens prefilled dialog with Copy suffix
    await click(byRoleName(card, "button", "Duplicate")!);
    const dupDlg = document.querySelector<HTMLDialogElement>("dialog[open]")!;
    const nameField = dupDlg.querySelector<HTMLInputElement>(
      'input[placeholder*="Person"]',
    )!;
    expect(nameField.value).toBe("Door Watch (Copy)");
  });
});

describe("Delivery History, filters, pagination, deep link, and retry", () => {
  it("filters history, expands errors, paginates, links to review, and retries failed deliveries", async () => {
    const channels: NotifyChannel[] = [
      {
        id: "ch-1",
        name: "Ops Hook",
        channel_type: "webhook",
        enabled: true,
        config: { url: "https://hooks.example/alert", headers: {} },
        has_secrets: false,
        created_at: 100,
        updated_at: 100,
      },
    ];
    const items: DeliveryRecord[] = [
      {
        id: "d-fail",
        channel_id: "ch-1",
        channel_name: "Ops Hook",
        rule_id: "r-1",
        rule_name: "Door Watch",
        event_id: "ev-42",
        camera: "front_door",
        summary: "Person detected on Front door",
        status: "failed",
        http_status: 503,
        duration_ms: 812,
        error_message: "HTTP 503 Service Unavailable at upstream gateway",
        is_test: false,
        created_at: Date.UTC(2026, 5, 1, 14, 5, 9) / 1000,
      },
      {
        id: "d-ok",
        channel_id: "ch-1",
        channel_name: "Ops Hook",
        rule_id: null,
        rule_name: "",
        event_id: null,
        camera: null,
        summary: "Test notification",
        status: "success",
        http_status: 200,
        duration_ms: 34,
        error_message: null,
        is_test: true,
        created_at: Date.UTC(2026, 5, 1, 13, 0, 0) / 1000,
      },
    ];

    const requestedOffsets: number[] = [];
    const { container } = await renderAlertsApp("admin", "/fv/alerts/history", {
      "falconview/notifications/channels": () => ({
        status: 200,
        data: channels,
      }),
      "falconview/notifications/history": (cfg) => {
        const params = (cfg.params ?? {}) as {
          status?: string;
          offset?: number;
          limit?: number;
        };
        requestedOffsets.push(params.offset ?? 0);
        const filtered = params.status
          ? items.filter((it) => it.status === params.status)
          : items;
        if (params.offset === 50) {
          return {
            status: 200,
            data: { items: [], total: 60, limit: 50, offset: 50 },
          };
        }
        return {
          status: 200,
          data: {
            items: filtered,
            total: params.status ? filtered.length : 60,
            limit: 50,
            offset: params.offset ?? 0,
          },
        };
      },
      "POST falconview/notifications/history/d-fail/retry": () => {
        items.unshift({
          id: "d-retry-ok",
          channel_id: "ch-1",
          channel_name: "Ops Hook",
          rule_id: "r-1",
          rule_name: "Door Watch",
          event_id: "ev-42",
          camera: "front_door",
          summary: "Person detected on Front door",
          status: "success",
          http_status: 202,
          duration_ms: 19,
          error_message: null,
          is_test: false,
          created_at: Date.UTC(2026, 5, 1, 14, 10, 0) / 1000,
        });
        return {
          status: 200,
          data: {
            success: true,
            delivery_id: "d-retry-ok",
            status: "success",
            http_status: 202,
            duration_ms: 19,
            error_message: null,
          },
        };
      },
    });

    const failRow = container.querySelector('[data-delivery-id="d-fail"]')!;
    const okRow = container.querySelector('[data-delivery-id="d-ok"]')!;

    // Deep link for event_id
    const viewEventLink = byRoleName(failRow, "a", "View event")!;
    expect(viewEventLink.getAttribute("href")).toBe("/fv/review?id=ev-42");

    // Expandable error message
    expect(failRow.textContent).not.toContain("Service Unavailable");
    await click(byRoleName(failRow, "button", "Error details")!);
    expect(failRow.textContent).toContain(
      "HTTP 503 Service Unavailable at upstream gateway",
    );

    // Retry button present ONLY on failed delivery
    expect(byRoleName(okRow, "button", "Retry")).toBeNull();
    await click(byRoleName(failRow, "button", "Retry")!);
    expect(
      api.calls("POST", "falconview/notifications/history/d-fail/retry"),
    ).toHaveLength(1);
    expect(document.body.textContent).toContain("HTTP 202");
    expect(
      container.querySelector('[data-delivery-id="d-retry-ok"]'),
    ).not.toBeNull();

    // Pagination Next button requests offset=50
    await click(byRoleName(container, "button", "Next")!);
    expect(requestedOffsets).toContain(50);

    // Body filter bar status filter resets offset to 0 and filters to failed
    const statusSelect = byRoleName<HTMLSelectElement>(
      container,
      "select",
      "Delivery status",
    )!;
    expect(
      container
        .querySelector('[data-testid="history-filter-bar"]')
        ?.contains(statusSelect),
    ).toBe(true);
    await selectValue(statusSelect, "failed");
    expect(container.querySelector('[data-delivery-id="d-ok"]')).toBeNull();
    expect(
      container.querySelector('[data-delivery-id="d-fail"]'),
    ).not.toBeNull();

    // Channel filter + Clear filters restores unfiltered list
    const channelLabel = Array.from(container.querySelectorAll("label")).find(
      (el) => el.textContent?.trim() === "Channel",
    )!;
    const channelSelect = document.getElementById(
      channelLabel.getAttribute("for")!,
    ) as HTMLSelectElement;
    await selectValue(channelSelect, "ch-1");
    await click(byRoleName(container, "button", "Clear filters")!);
    expect(container.querySelector('[data-delivery-id="d-ok"]')).not.toBeNull();
  });
});

describe("Additional channel types, rule toggles/delete, and zh-CN rendering", () => {
  it("supports creating feishu/telegram/bark channels and toggling/deleting rules", async () => {
    const channels: NotifyChannel[] = [
      {
        id: "ch-feishu",
        name: "Feishu Ops",
        channel_type: "feishu",
        enabled: true,
        config: {
          url: REDACTED_CREDENTIAL_SENTINEL,
          secret: REDACTED_CREDENTIAL_SENTINEL,
        },
        has_secrets: true,
        created_at: 100,
        updated_at: 100,
      },
    ];
    const rules: NotifyRule[] = [
      {
        id: "r-toggle",
        name: "Garage Alert",
        enabled: true,
        cameras: ["garage"],
        zones: [],
        labels: [],
        severity: "all",
        days: [1, 2, 3, 4, 5],
        time_from: "09:00",
        time_to: "18:00",
        quiet_enabled: true,
        quiet_from: "23:00",
        quiet_to: "06:30",
        profiles: [],
        channel_ids: ["ch-feishu"],
        cooldown_seconds: 30,
        media_mode: "none",
        created_at: 100,
        updated_at: 100,
      },
    ];

    const { container } = await renderAlertsApp(
      "admin",
      "/fv/alerts/channels",
      {
        "falconview/notifications/channels": () => ({
          status: 200,
          data: [...channels],
        }),
        "falconview/notifications/rules": () => ({
          status: 200,
          data: [...rules],
        }),
        "POST falconview/notifications/channels": (cfg) => {
          const body = JSON.parse(String(cfg.data)) as {
            name: string;
            channel_type: NotifyChannel["channel_type"];
            enabled: boolean;
            config: Record<string, unknown>;
          };
          const created: NotifyChannel = {
            id: `ch-${channels.length + 1}`,
            name: body.name,
            channel_type: body.channel_type,
            enabled: body.enabled,
            config: body.config,
            has_secrets: true,
            created_at: 200,
            updated_at: 200,
          };
          channels.push(created);
          return { status: 201, data: created };
        },
        "PUT falconview/notifications/channels/ch-feishu": (cfg) => {
          const body = JSON.parse(String(cfg.data)) as {
            config?: Record<string, unknown>;
          };
          const target = channels[0];
          if (body.config) {
            target.config = {
              url: REDACTED_CREDENTIAL_SENTINEL,
              secret:
                body.config.secret === null
                  ? null
                  : REDACTED_CREDENTIAL_SENTINEL,
            };
          }
          return { status: 200, data: { ...target } };
        },
        "PUT falconview/notifications/rules/r-toggle": (cfg) => {
          const body = JSON.parse(String(cfg.data)) as { enabled?: boolean };
          rules[0] = { ...rules[0], enabled: Boolean(body.enabled) };
          return { status: 200, data: { ...rules[0] } };
        },
        "DELETE falconview/notifications/rules/r-toggle": () => {
          rules.splice(0, 1);
          return { status: 200, data: { success: true, id: "r-toggle" } };
        },
      },
    );

    // Edit Feishu: required URL has Replace (no Clear), optional secret has Replace & Clear
    await click(byRoleName(container, "button", "Edit")!);
    const feishuDlg =
      document.querySelector<HTMLDialogElement>("dialog[open]")!;
    expect(feishuDlg.querySelectorAll("button")).toBeDefined();
    const clearButtons = Array.from(
      feishuDlg.querySelectorAll("button"),
    ).filter((btn) => btn.textContent?.trim() === "Clear");
    expect(clearButtons).toHaveLength(1);
    await click(clearButtons[0]);
    await click(byRoleName(feishuDlg, "button", "Save channel")!);
    expect(
      (
        api.calls("PUT", "falconview/notifications/channels/ch-feishu")[0]
          .data as { config: Record<string, unknown> }
      ).config,
    ).toEqual({ secret: null });

    // Create Telegram & Bark channels
    await click(byRoleName(container, "button", "Add channel")!);
    const tgDlg = document.querySelector<HTMLDialogElement>("dialog[open]")!;
    await click(byRoleName(tgDlg, "button", "Telegram")!);
    await typeInto(
      tgDlg.querySelector<HTMLInputElement>('input[placeholder*="Webhook"]')!,
      "TG Bot",
    );
    await typeInto(
      tgDlg.querySelector<HTMLInputElement>('input[type="password"]')!,
      "123:tok",
    );
    await typeInto(
      tgDlg.querySelector<HTMLInputElement>(
        'input[placeholder="-1001234567890"]',
      )!,
      "-1009",
    );
    await click(byRoleName(tgDlg, "button", "Add channel")!);

    await click(byRoleName(container, "button", "Add channel")!);
    const barkDlg = document.querySelector<HTMLDialogElement>("dialog[open]")!;
    await click(byRoleName(barkDlg, "button", "Bark")!);
    await typeInto(
      barkDlg.querySelector<HTMLInputElement>('input[placeholder*="Webhook"]')!,
      "iPhone Bark",
    );
    await typeInto(
      barkDlg.querySelector<HTMLInputElement>('input[type="password"]')!,
      "dev-key",
    );
    await click(byRoleName(barkDlg, "button", "Add channel")!);
    expect(
      api.calls("POST", "falconview/notifications/channels")[1].data,
    ).toMatchObject({
      channel_type: "bark",
      config: { server_url: "https://api.day.app", device_key: "dev-key" },
    });

    // Create WeCom & WebPush channels + check embedded WebPushStatusPanel in dialog
    await click(byRoleName(container, "button", "Add channel")!);
    const wecomDlg = document.querySelector<HTMLDialogElement>("dialog[open]")!;
    await click(byRoleName(wecomDlg, "button", "WeCom")!);
    await typeInto(
      wecomDlg.querySelector<HTMLInputElement>(
        'input[placeholder*="Webhook"]',
      )!,
      "WeCom Alert",
    );
    await typeInto(
      wecomDlg.querySelector<HTMLInputElement>('input[type="url"]')!,
      "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc",
    );
    await click(byRoleName(wecomDlg, "button", "Add channel")!);

    await click(byRoleName(container, "button", "Add channel")!);
    const wpDlg = document.querySelector<HTMLDialogElement>("dialog[open]")!;
    await click(byRoleName(wpDlg, "button", "WebPush")!);
    expect(byTestId(wpDlg, "webpush-channel-panel")).not.toBeNull();
    await typeInto(
      wpDlg.querySelector<HTMLInputElement>('input[placeholder*="Webhook"]')!,
      "Admins Push",
    );
    await typeInto(
      wpDlg.querySelector<HTMLInputElement>('input[placeholder="Username"]')!,
      "linxiao",
    );
    await click(byRoleName(wpDlg, "button", "Add channel")!);
    const wpPayload = api.calls("POST", "falconview/notifications/channels")[3]
      .data as { channel_type: string; config: { target_users: string[] } };
    expect(wpPayload.channel_type).toBe("webpush");
    expect(wpPayload.config.target_users).toEqual(["linxiao"]);

    // Navigate to Rules: toggle rule and delete it
    await click(byRoleName(container, "a", "Rules")!);
    const ruleSwitch = byRoleName(
      container,
      "button",
      "Enable rule Garage Alert",
    )!;
    await click(ruleSwitch);
    expect(ruleSwitch.getAttribute("aria-checked")).toBe("false");

    await click(byRoleName(container, "button", "Delete rule Garage Alert")!);
    const delDlg = document.querySelector<HTMLDialogElement>("dialog[open]")!;
    expect(document.activeElement?.textContent).toBe("Cancel");
    await click(byTestId(delDlg, "confirm-delete-rule")!);
    expect(byTestId(container, "rules-empty")).not.toBeNull();
  });

  it("renders cleanly in zh-CN locale", async () => {
    await initTestI18n("zh-CN");
    try {
      const { container } = await renderAlertsApp(
        "admin",
        "/fv/alerts/channels",
      );
      expect(container.querySelector("h1")?.textContent).toBe("通知");
      expect(byRoleName(container, "button", "添加渠道")).not.toBeNull();
      expect(byRoleName(container, "button", /^快速静音/)).not.toBeNull();
    } finally {
      await cleanup();
      await initTestI18n("en");
    }
  });

  it("disables primary create actions and shows unavailable explanation when alerts API returns 404", async () => {
    const unavailableOverrides: Record<string, FakeRoute> = {
      "falconview/notifications/channels": { status: 404, data: {} },
      "falconview/notifications/rules": { status: 404, data: {} },
      "falconview/notifications/mute": { status: 404, data: {} },
      "falconview/notifications/history": { status: 404, data: {} },
    };

    const chView = await renderAlertsApp(
      "admin",
      "/fv/alerts/channels",
      unavailableOverrides,
    );
    expect(chView.container.textContent).toContain(
      "This server version does not expose the FalconView notifications API.",
    );
    expect(
      (
        byRoleName(chView.container, "button", "Add channel") as
          HTMLButtonElement | undefined
      )?.disabled,
    ).toBe(true);

    await click(byRoleName(chView.container, "a", "Rules")!);
    await flush(6);
    expect(chView.container.textContent).toContain(
      "This server version does not expose the FalconView notifications API.",
    );
    expect(
      (
        byRoleName(chView.container, "button", "New rule") as
          HTMLButtonElement | undefined
      )?.disabled,
    ).toBe(true);

    await click(byRoleName(chView.container, "a", "Delivery history")!);
    await flush(6);
    expect(chView.container.textContent).toContain(
      "This server version does not expose the FalconView notifications API.",
    );
  });

  it("renders queued WebPush delivery status cleanly in history and filter", async () => {
    const queuedRecord: DeliveryRecord = {
      id: "d-queued-1",
      channel_id: "ch-wp",
      channel_name: "Browser Push",
      rule_id: null,
      rule_name: "",
      event_id: null,
      camera: null,
      summary: "Test push queued",
      status: "queued",
      http_status: null,
      duration_ms: 4,
      error_message: null,
      is_test: true,
      created_at: 1700000100,
    };
    const { container } = await renderAlertsApp("admin", "/fv/alerts/history", {
      "falconview/notifications/channels": { status: 200, data: [] },
      "falconview/notifications/rules": { status: 200, data: [] },
      "falconview/notifications/mute": {
        status: 200,
        data: {
          muted_all: false,
          global_muted_until: null,
          cameras: {},
          mutes: [],
        },
      },
      "falconview/notifications/history": {
        status: 200,
        data: { items: [queuedRecord], total: 1, limit: 50, offset: 0 },
      },
    });
    expect(
      container.querySelector('[data-delivery-id="d-queued-1"]')?.textContent,
    ).toContain("Queued");
    expect(document.querySelector('option[value="queued"]')).not.toBeNull();
  });
});
