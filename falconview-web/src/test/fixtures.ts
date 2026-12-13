/** Shared API fixtures for the shell tests. */
import type { Profile, ShellConfig } from "@/auth/types";
import type { FakeRoute } from "./fakeApi";

export const CONFIG: ShellConfig = {
  safe_mode: false,
  cameras: {
    front_door: {
      name: "front_door",
      friendly_name: "Front door",
      enabled_in_config: true,
      ui: { order: 0 },
    },
    garage: { name: "garage", enabled_in_config: true, ui: { order: 1 } },
    back_yard: { name: "back_yard", enabled_in_config: true, ui: { order: 2 } },
    attic: { name: "attic", enabled_in_config: false, ui: { order: 3 } },
    _replay_front: { name: "_replay_front", enabled_in_config: true },
  },
  auth: { roles: { admin: [], viewer: [], reception_shift: ["garage"] } },
};

export const PROFILES: Record<string, Profile> = {
  anonymous: {
    username: "anonymous",
    role: "admin",
    allowed_cameras: ["front_door", "garage", "back_yard", "attic"],
  },
  admin: {
    username: "linxiao",
    role: "admin",
    allowed_cameras: ["front_door", "garage", "back_yard", "attic"],
  },
  viewer: {
    username: "zhoumy",
    role: "viewer",
    allowed_cameras: ["front_door", "back_yard"],
  },
  custom: {
    username: "front_desk",
    role: "reception_shift",
    allowed_cameras: ["garage"],
  },
};

export const RESTART_IDLE = {
  boot_id: "b1",
  started_at: 1765500000,
  restart_required: false,
  pending_changes: [],
  external_config_modified: false,
};

export const RESTART_PENDING = {
  boot_id: "b1",
  started_at: 1765500000,
  restart_required: true,
  pending_changes: [
    {
      key: "mqtt.host",
      source: "config/set",
      updated_at: 1765500100,
      updated_by: "linxiao",
    },
    {
      key: "detectors.coral.type",
      source: "config/set",
      updated_at: 1765500200,
      updated_by: "linxiao",
    },
    {
      key: "database.engine",
      source: "config/set",
      updated_at: 1765500300,
      updated_by: null,
    },
    {
      key: "logger.default",
      source: "config/set",
      updated_at: 1765500400,
      updated_by: "linxiao",
    },
  ],
  external_config_modified: true,
};

export function apiRoutes(
  role: keyof typeof PROFILES,
  overrides: Record<string, FakeRoute> = {},
): Record<string, FakeRoute> {
  return {
    profile: { status: 200, data: PROFILES[role] },
    config: { status: 200, data: CONFIG },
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
    ...overrides,
  };
}
