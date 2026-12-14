import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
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
import { resetAuthRedirectForTest } from "@/api/authRedirect";
import { pageNavigation } from "@/api/navigation";
import { SWR_OPTIONS } from "@/api/swrConfig";
import { installFakeApi, type FakeApi, type FakeRoute } from "@/test/fakeApi";
import { apiRoutes, type PROFILES } from "@/test/fixtures";
import { initTestI18n } from "@/test/i18n";
import { cleanup, flush, render } from "@/test/render";
import { AuthProvider } from "./AuthProvider";
import { ProtectedRoute } from "./ProtectedRoute";
import type { AuthState } from "./types";
import { useAuth } from "./useAuth";

let api: FakeApi;
let seen: AuthState;

function Probe() {
  seen = useAuth();
  const location = useLocation();
  return <p data-testid="page">{location.pathname}</p>;
}

async function mount(
  role: keyof typeof PROFILES,
  path: string,
  overrides: Record<string, FakeRoute> = {},
) {
  api = installFakeApi(apiRoutes(role, overrides));
  const view = await render(
    <SWRConfig
      value={{ ...SWR_OPTIONS, provider: () => new Map(), dedupingInterval: 0 }}
    >
      <AuthProvider>
        <MemoryRouter initialEntries={[path]}>
          <Routes>
            <Route element={<ProtectedRoute />}>
              <Route index element={<Probe />} />
              <Route
                path="live/:camera"
                element={
                  <ProtectedRoute cameraParam="camera">
                    <Probe />
                  </ProtectedRoute>
                }
              />
              <Route element={<ProtectedRoute adminOnly />}>
                <Route path="system" element={<Probe />} />
              </Route>
              <Route path="unauthorized" element={<Probe />} />
            </Route>
          </Routes>
        </MemoryRouter>
      </AuthProvider>
    </SWRConfig>,
  );
  await flush(8);
  return (
    view.container.querySelector('[data-testid="page"]')?.textContent ?? null
  );
}

beforeAll(async () => {
  await initTestI18n("en");
});

beforeEach(() => {
  resetAuthRedirectForTest();
});

afterEach(async () => {
  await cleanup();
  api?.restore();
  resetAuthRedirectForTest();
});

describe("useAuth and ProtectedRoute", () => {
  it("anonymous: open admin pages and configured cameras", async () => {
    expect(await mount("anonymous", "/system")).toBe("/system");
    expect(seen).toMatchObject({
      isAuthenticated: false,
      isAdmin: true,
      user: null,
    });
    expect(seen.canAccessCamera("garage")).toBe(true);
    expect(seen.canAccessCamera("attic")).toBe(false);
    expect(seen.canAccessCamera(undefined)).toBe(false);
  });

  it("admin: admin pages and every enabled camera", async () => {
    expect(await mount("admin", "/system")).toBe("/system");
    expect(seen).toMatchObject({ isAuthenticated: true, isAdmin: true });
    expect(await mount("admin", "/live/back_yard")).toBe("/live/back_yard");
  });

  it.each([
    ["viewer", "/live/front_door", "/live/front_door"],
    ["viewer", "/live/garage", "/unauthorized"],
    ["viewer", "/system", "/unauthorized"],
    ["custom", "/live/garage", "/live/garage"],
    ["custom", "/live/front_door", "/unauthorized"],
    ["custom", "/system", "/unauthorized"],
    ["admin", "/live/_replay_front", "/unauthorized"],
  ] as const)("%s at %s ends at %s", async (role, path, expected) => {
    expect(await mount(role, path)).toBe(expected);
    expect(seen.isAdmin).toBe(role === "admin");
  });

  it("custom role reads allowed_cameras from the profile", async () => {
    await mount("custom", "/");
    expect(seen.user).toEqual({
      username: "front_desk",
      role: "reception_shift",
    });
    expect(seen.allowedCameras).toEqual(["garage"]);
    expect(seen.cameraLabel("front_door")).toBe("Front door");
  });

  it("401: no outlet, a status indicator and a single login redirect", async () => {
    const assign = vi
      .spyOn(pageNavigation, "assign")
      .mockImplementation(() => {});
    const page = await mount("admin", "/", {
      profile: { status: 401, data: {} },
    });
    expect(page).toBeNull();
    expect(seen).toBeDefined();
    expect(document.querySelector('[role="status"]')).not.toBeNull();
    expect(assign).toHaveBeenCalledTimes(1);
    expect(assign).toHaveBeenCalledWith("/fv/login");
  });

  it("shows a retry when the server cannot be reached", async () => {
    const page = await mount("admin", "/", {
      profile: { status: 500, data: {} },
    });
    expect(page).toBeNull();
    expect(document.querySelector('[role="alert"]')?.textContent).toContain(
      "Can't reach the server",
    );
    api.set("profile", {
      status: 200,
      data: { username: "linxiao", role: "admin" },
    });
    (
      document.querySelector('[role="alert"] button') as HTMLButtonElement
    ).click();
    await flush(8);
    expect(document.querySelector('[data-testid="page"]')?.textContent).toBe(
      "/",
    );
  });
});
