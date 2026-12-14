/**
 * SWR hooks and mutating actions for F5a System Observability.
 */
import { useState } from "react";
import useSWR from "swr";
import { apiClient, swrFetcher } from "@/api/client";
import { useAuth } from "@/auth/useAuth";
import { adminKey } from "@/shell/adminData";
import type {
  DebugReplayStatus,
  FrigateStats,
  LogServiceName,
  LogsApiResponse,
  RecordingsStorageMap,
} from "./types";

export const STATS_REFRESH_MS = 5000;

export function useSystemStats(refreshInterval = STATS_REFRESH_MS) {
  const auth = useAuth();
  const [updatedAt, setUpdatedAt] = useState<number | null>(null);
  const key = adminKey(auth, "stats");

  const query = useSWR<FrigateStats>(key, {
    refreshInterval,
    revalidateOnFocus: false,
    onSuccess: () => setUpdatedAt(Date.now()),
  });

  return { ...query, updatedAt };
}

export function useStatsHistory(enabled = true) {
  const auth = useAuth();
  return useSWR<FrigateStats[]>(
    enabled ? adminKey(auth, "stats/history") : null,
    {
      revalidateOnFocus: false,
    },
  );
}

export function useRecordingsStorage(enabled = true) {
  const auth = useAuth();
  return useSWR<RecordingsStorageMap>(
    enabled ? adminKey(auth, "recordings/storage") : null,
    {
      revalidateOnFocus: false,
    },
  );
}

export function useServiceLogs(service: LogServiceName, autoFollow: boolean) {
  const auth = useAuth();
  const key = adminKey(auth, `logs/${service}`);
  return useSWR<LogsApiResponse>(key, {
    refreshInterval: autoFollow ? 3000 : 0,
    revalidateOnFocus: false,
  });
}

export async function downloadServiceLogs(
  service: LogServiceName,
): Promise<string> {
  const data = await swrFetcher<string | LogsApiResponse>([
    `logs/${service}`,
    { download: "1" },
  ]);
  if (typeof data === "string") return data;
  if (Array.isArray(data?.lines)) return data.lines.join("\n");
  return "";
}

export type UnloadTextModelResult = {
  success: boolean;
  unloaded: boolean;
  loaded: boolean | null;
  message: string;
};

export async function unloadTextModel(): Promise<UnloadTextModelResult> {
  const response = await apiClient.post<UnloadTextModelResult>(
    "falconview/embeddings/text-model/unload",
  );
  return response.data;
}

export function useDebugReplayStatus() {
  const auth = useAuth();
  return useSWR<DebugReplayStatus>(adminKey(auth, "debug_replay/status"), {
    refreshInterval: (data) => (data?.active ? 2000 : 0),
    revalidateOnFocus: false,
  });
}

export async function startDebugReplay(body: {
  camera: string;
  start_time: number;
  end_time: number;
}): Promise<{ success: boolean; replay_camera: string; job_id: string }> {
  const response = await apiClient.post<{
    success: boolean;
    replay_camera: string;
    job_id: string;
  }>("debug_replay/start", body);
  return response.data;
}

export async function stopDebugReplay(): Promise<{ success: boolean }> {
  const response = await apiClient.post<{ success: boolean }>(
    "debug_replay/stop",
  );
  return response.data;
}
