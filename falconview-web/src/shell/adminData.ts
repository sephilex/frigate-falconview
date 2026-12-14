/**
 * Admin only endpoints read by the shell. Every key resolves to null unless
 * auth is ready and the user is an admin, so viewers and custom roles never
 * send these requests (they would only answer 403).
 */
import { useEffect, useState } from "react";
import useSWR from "swr";
import { httpStatus } from "@/api/errors";
import { handleSwrError } from "@/api/swrConfig";
import { useAuth } from "@/auth/useAuth";
import type { AuthState } from "@/auth/types";

export const RESTART_STATE_KEY = "falconview/system/restart-state";
export const TELEMETRY_KEY = "falconview/system/telemetry";
export const PROFILES_KEY = "profiles";
export const ACTIVE_PROFILE_KEY = "profile/active";

export const ADMIN_KEYS = [
  RESTART_STATE_KEY,
  TELEMETRY_KEY,
  PROFILES_KEY,
  ACTIVE_PROFILE_KEY,
] as const;

export type PendingChange = {
  key: string;
  source?: string | null;
  updated_at?: number | null;
  updated_by?: string | null;
};

/** GET /api/falconview/system/restart-state */
export type RestartState = {
  boot_id?: string | null;
  started_at?: number | null;
  restart_required: boolean;
  pending_changes: PendingChange[];
  external_config_modified: boolean;
};

/** Full GET /api/falconview/system/telemetry response schema. */
export type TelemetrySqlite = {
  cache_size_mb?: number | null;
  last_vacuum_at?: number | null;
  freelist_ratio?: number | null;
  auto_vacuum_mode?: string | null;
  db_size_bytes?: number | null;
};

export type TelemetryPostgresql = {
  max_connections?: number | null;
  in_use_connections?: number | null;
  hnsw_ef_search?: number | null;
  statement_timeout_ms?: number | null;
  maintenance_statement_timeout_ms?: number | null;
};

export type TelemetryStorage = {
  recordings_bytes?: number | null;
  total_bytes?: number | null;
  free_bytes?: number | null;
  per_camera_daily_bytes?: Record<string, number>;
  estimated_days_remaining?: number | null;
};

export type TelemetryTextModel = {
  enabled?: boolean;
  model?: string | null;
  model_size?: string | null;
  idle_unload_seconds?: number | null;
  supported?: boolean | null;
  loaded?: boolean | null;
  idle_seconds?: number | null;
};

export type TelemetryDetectorConfigured = {
  type?: string | null;
  device?: string | null;
  model_type?: string | null;
};

export type Telemetry = {
  restart_state?: RestartState | null;
  database?: {
    engine?: string | null;
    sqlite?: TelemetrySqlite | null;
    postgresql?: TelemetryPostgresql | null;
  } | null;
  storage?: TelemetryStorage | null;
  memory?: {
    malloc_arena_max?: string | null;
    semantic_text_model?: TelemetryTextModel | null;
  } | null;
  detectors?: {
    cpu_affinity_env?: string | null;
    configured?: Record<string, TelemetryDetectorConfigured>;
  } | null;
};

/** GET /api/profiles */
export type ProfilesResponse = {
  profiles: { name: string; friendly_name?: string | null }[];
  active_profile: string | null;
};

/** GET /api/profile/active */
export type ActiveProfileResponse = { active_profile: string | null };

export function adminKey<K extends string>(
  auth: Pick<AuthState, "status" | "isAdmin">,
  key: K,
): K | null {
  return auth.status === "ready" && auth.isAdmin ? key : null;
}

export const RESTART_STATE_REFRESH_MS = 30000;

export function useRestartState() {
  const auth = useAuth();
  const key = adminKey(auth, RESTART_STATE_KEY);
  const [unsupported, setUnsupported] = useState(false);

  useEffect(() => {
    if (!key) setUnsupported(false);
  }, [key]);

  return useSWR<RestartState>(key, {
    refreshInterval: unsupported ? 0 : RESTART_STATE_REFRESH_MS,
    onSuccess: () => setUnsupported(false),
    onError: (err) => {
      if (httpStatus(err) === 404) setUnsupported(true);
      handleSwrError(err);
    },
  });
}

export function useTelemetry() {
  const auth = useAuth();
  return useSWR<Telemetry>(adminKey(auth, TELEMETRY_KEY), {
    revalidateOnFocus: false,
  });
}

export function useProfiles() {
  const auth = useAuth();
  return useSWR<ProfilesResponse>(adminKey(auth, PROFILES_KEY));
}

export function useActiveProfile() {
  const auth = useAuth();
  return useSWR<ActiveProfileResponse>(adminKey(auth, ACTIVE_PROFILE_KEY));
}

/** "PG16" or "SQLite"; null when the telemetry has no engine. */
export function databaseEngineKey(
  telemetry: Telemetry | undefined,
): "postgresql" | "sqlite" | null {
  const engine = telemetry?.database?.engine;
  if (engine === "postgresql") return "postgresql";
  if (engine === "sqlite") return "sqlite";
  return null;
}
