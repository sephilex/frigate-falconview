import { describe, expect, it } from "vitest";
import { CONFIG, PROFILES } from "@/test/fixtures";
import { configuredCameras, resolveAuth } from "./resolveAuth";

const base = {
  profileUnauthorized: false,
  profileError: false,
  configError: false,
  config: CONFIG,
};

describe("resolveAuth", () => {
  it("orders enabled cameras and drops replay and disabled ones", () => {
    expect(configuredCameras(CONFIG)).toEqual([
      "front_door",
      "garage",
      "back_yard",
    ]);
    expect(configuredCameras(undefined)).toEqual([]);
  });

  it("anonymous mode: not authenticated, admin, every camera", () => {
    const auth = resolveAuth({ ...base, profile: PROFILES.anonymous });
    expect(auth).toMatchObject({
      status: "ready",
      isAuthenticated: false,
      isAdmin: true,
      user: null,
    });
    expect(auth.allowedCameras).toEqual(["front_door", "garage", "back_yard"]);
  });

  it("admin: authenticated with every enabled camera", () => {
    const auth = resolveAuth({ ...base, profile: PROFILES.admin });
    expect(auth).toMatchObject({
      status: "ready",
      isAuthenticated: true,
      isAdmin: true,
      user: { username: "linxiao", role: "admin" },
    });
    expect(auth.allowedCameras).toEqual(["front_door", "garage", "back_yard"]);
  });

  it("viewer and custom roles only get granted cameras", () => {
    const viewer = resolveAuth({ ...base, profile: PROFILES.viewer });
    expect(viewer).toMatchObject({ isAuthenticated: true, isAdmin: false });
    expect(viewer.allowedCameras).toEqual(["front_door", "back_yard"]);

    const custom = resolveAuth({ ...base, profile: PROFILES.custom });
    expect(custom.user).toEqual({
      username: "front_desk",
      role: "reception_shift",
    });
    expect(custom.isAdmin).toBe(false);
    expect(custom.allowedCameras).toEqual(["garage"]);
  });

  it("falls back to viewer when the role is missing", () => {
    const auth = resolveAuth({
      ...base,
      profile: { username: "x", role: null, allowed_cameras: null },
    });
    expect(auth.user?.role).toBe("viewer");
    expect(auth.isAdmin).toBe(false);
    expect(auth.allowedCameras).toEqual([]);
  });

  it("401: authenticated mode without a user", () => {
    const auth = resolveAuth({
      ...base,
      profile: undefined,
      profileUnauthorized: true,
    });
    expect(auth).toMatchObject({
      status: "unauthenticated",
      isAuthenticated: true,
      user: null,
      isAdmin: false,
    });
  });

  it("stays loading until profile and config are both there", () => {
    expect(resolveAuth({ ...base, profile: undefined }).status).toBe("loading");
    expect(
      resolveAuth({ ...base, profile: PROFILES.admin, config: undefined })
        .status,
    ).toBe("loading");
    expect(
      resolveAuth({ ...base, profile: undefined, profileError: true }).status,
    ).toBe("error");
  });
});
