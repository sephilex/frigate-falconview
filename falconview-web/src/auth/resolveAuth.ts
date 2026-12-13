/**
 * Pure auth resolution, aligned with web/src/context/auth-context.tsx and
 * web/src/hooks/use-allowed-cameras.ts.
 */
import {
  ADMIN_ROLE,
  ANONYMOUS_USERNAME,
  REPLAY_CAMERA_PREFIX,
  type AuthStatus,
  type AuthUser,
  type Profile,
  type ShellConfig,
} from "./types";

export type ResolvedAuth = {
  status: AuthStatus;
  isAuthenticated: boolean;
  user: AuthUser | null;
  isAdmin: boolean;
  allowedCameras: string[];
};

type ResolveInput = {
  profile: Profile | undefined;
  profileUnauthorized: boolean;
  profileError: boolean;
  config: ShellConfig | undefined;
  configError: boolean;
};

/** Enabled, non replay cameras ordered like the classic live page. */
export function configuredCameras(config: ShellConfig | undefined): string[] {
  const cameras = config?.cameras ?? {};
  return Object.entries(cameras)
    .filter(
      ([name, camera]) =>
        !name.startsWith(REPLAY_CAMERA_PREFIX) &&
        camera?.enabled_in_config !== false,
    )
    .sort(
      ([a, ca], [b, cb]) =>
        (ca?.ui?.order ?? 0) - (cb?.ui?.order ?? 0) || a.localeCompare(b),
    )
    .map(([name]) => name);
}

export function resolveAuth({
  profile,
  profileUnauthorized,
  profileError,
  config,
  configError,
}: ResolveInput): ResolvedAuth {
  // auth required but not signed in: upstream keeps isAuthenticated true
  // with no user, which makes the route guard send the user to login
  if (profileUnauthorized) {
    return {
      status: "unauthenticated",
      isAuthenticated: true,
      user: null,
      isAdmin: false,
      allowedCameras: [],
    };
  }

  if (profileError || configError) {
    return {
      status: "error",
      isAuthenticated: false,
      user: null,
      isAdmin: false,
      allowedCameras: [],
    };
  }

  if (!profile || !config) {
    return {
      status: "loading",
      isAuthenticated: false,
      user: null,
      isAdmin: false,
      allowedCameras: [],
    };
  }

  const all = configuredCameras(config);

  // unauthenticated mode (internal port): everything is open
  if (!profile.username || profile.username === ANONYMOUS_USERNAME) {
    return {
      status: "ready",
      isAuthenticated: false,
      user: null,
      isAdmin: true,
      allowedCameras: all,
    };
  }

  const role = profile.role || "viewer";
  const user = { username: profile.username, role };

  if (role === ADMIN_ROLE) {
    return {
      status: "ready",
      isAuthenticated: true,
      user,
      isAdmin: true,
      allowedCameras: all,
    };
  }

  // viewer and custom roles: only what the server granted
  const granted = new Set(
    Array.isArray(profile.allowed_cameras) ? profile.allowed_cameras : [],
  );
  return {
    status: "ready",
    isAuthenticated: true,
    user,
    isAdmin: false,
    allowedCameras: all.filter((camera) => granted.has(camera)),
  };
}
