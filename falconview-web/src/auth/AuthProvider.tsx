/**
 * Loads GET /api/profile and GET /api/config and derives the role view.
 * A 401 on the profile starts the single login redirect.
 */
import { useCallback, useEffect, useMemo, type ReactNode } from "react";
import useSWR from "swr";
import { redirectToLogin } from "@/api/authRedirect";
import { isUnauthorizedError } from "@/api/errors";
import { AuthContext } from "./context";
import { resolveAuth } from "./resolveAuth";
import type { AuthState, Profile, ShellConfig } from "./types";

export const PROFILE_KEY = "profile";
export const CONFIG_KEY = "config";

/** Shared options so every reader of "config" dedupes into one request. */
export const CONFIG_SWR_OPTIONS = { revalidateOnFocus: false } as const;

export function AuthProvider({ children }: { children: ReactNode }) {
  const profileQuery = useSWR<Profile>(PROFILE_KEY, {
    revalidateOnFocus: false,
    revalidateOnReconnect: true,
  });
  const configQuery = useSWR<ShellConfig>(CONFIG_KEY, CONFIG_SWR_OPTIONS);

  const profileUnauthorized = isUnauthorizedError(profileQuery.error);
  const configUnauthorized = isUnauthorizedError(configQuery.error);

  const resolved = useMemo(
    () =>
      resolveAuth({
        profile: profileQuery.data,
        profileUnauthorized,
        // a cached profile stays valid while a revalidation fails
        profileError: !!profileQuery.error && !profileQuery.data,
        config: configQuery.data,
        // a 401 on config is the same sign in problem as on profile
        configError:
          !!configQuery.error && !configQuery.data && !configUnauthorized,
      }),
    [
      profileQuery.data,
      profileQuery.error,
      profileUnauthorized,
      configQuery.data,
      configQuery.error,
      configUnauthorized,
    ],
  );

  useEffect(() => {
    if (resolved.status === "unauthenticated") redirectToLogin();
  }, [resolved.status]);

  const { mutate: mutateProfile } = profileQuery;
  const { mutate: mutateConfig } = configQuery;
  const retry = useCallback(() => {
    void mutateProfile();
    void mutateConfig();
  }, [mutateProfile, mutateConfig]);

  const config = configQuery.data;
  const value = useMemo<AuthState>(() => {
    const allowed = new Set(resolved.allowedCameras);
    return {
      ...resolved,
      isLoading: resolved.status === "loading",
      canAccessCamera: (camera) => !!camera && allowed.has(camera),
      cameraLabel: (camera) =>
        config?.cameras?.[camera]?.friendly_name || camera,
      config,
      retry,
    };
  }, [resolved, config, retry]);

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
