/**
 * Typed REST API functions and HA-Ingress-safe media helpers for Exports & Cases.
 * Endpoints match frigate/api/export.py and nginx /exports/ routing.
 */
import { getApiBase } from "@/api/baseUrl";
import { apiClient } from "@/api/client";
import {
  extractApiError,
  parseTimestamp,
  resolveMediaOrApiUrl,
} from "@/features/review/api";
import type {
  ExportCase,
  ExportJob,
  ExportRecord,
  MultiCameraExportOutcome,
  RecordingSegment,
  StartExportBody,
  StartExportResponse,
} from "./types";

export function getExportCaseId(record: ExportRecord): string | null {
  const value = record.export_case_id ?? record.export_case ?? null;
  return typeof value === "string" && value.trim() ? value : null;
}

export function exportMediaUrl(rawPath: string | null | undefined): string {
  return resolveMediaOrApiUrl(rawPath);
}

export function caseDownloadUrl(caseId: string): string {
  return `${getApiBase()}cases/${encodeURIComponent(caseId)}/download`;
}

export async function fetchExports(): Promise<ExportRecord[]> {
  const { data } = await apiClient.get<ExportRecord[]>("exports");
  if (!Array.isArray(data)) return [];
  return data.map((row) => ({
    ...row,
    date: parseTimestamp(row.date),
    in_progress: Boolean(row.in_progress),
  }));
}

export async function fetchExportCases(): Promise<ExportCase[]> {
  const { data } = await apiClient.get<ExportCase[]>("cases");
  if (!Array.isArray(data)) return [];
  return data.map((c) => ({
    ...c,
    description: c.description ?? "",
    created_at: parseTimestamp(c.created_at),
    updated_at: parseTimestamp(c.updated_at),
  }));
}

export async function fetchExportJobs(): Promise<ExportJob[]> {
  const { data } = await apiClient.get<ExportJob[]>("jobs/export");
  if (!Array.isArray(data)) return [];
  return data;
}

export async function createExportCase(body: {
  name: string;
  description?: string;
}): Promise<ExportCase> {
  const { data } = await apiClient.post<ExportCase>("cases", {
    name: body.name.trim(),
    ...(body.description?.trim()
      ? { description: body.description.trim() }
      : {}),
  });
  return data;
}

export async function updateExportCase(
  caseId: string,
  body: { name?: string; description?: string },
): Promise<ExportCase> {
  const payload: { name?: string; description?: string } = {};
  if (body.name !== undefined) payload.name = body.name.trim();
  if (body.description !== undefined)
    payload.description = body.description.trim();
  const { data } = await apiClient.patch<ExportCase>(
    `cases/${encodeURIComponent(caseId)}`,
    payload,
  );
  return data;
}

export async function deleteExportCase(
  caseId: string,
  deleteExports: boolean,
): Promise<void> {
  await apiClient.delete(`cases/${encodeURIComponent(caseId)}`, {
    params: deleteExports ? { delete_exports: true } : {},
  });
}

export async function renameExport(
  exportId: string,
  name: string,
): Promise<void> {
  await apiClient.patch(`export/${encodeURIComponent(exportId)}/rename`, {
    name: name.trim(),
  });
}

export async function deleteExports(ids: string[]): Promise<void> {
  if (ids.length === 0) return;
  await apiClient.post("exports/delete", { ids });
}

export async function reassignExports(
  ids: string[],
  exportCaseId: string | null,
): Promise<void> {
  if (ids.length === 0) return;
  await apiClient.post("exports/reassign", {
    ids,
    export_case_id: exportCaseId,
  });
}

export async function fetchCameraRecordings(
  camera: string,
  after: number,
  before: number,
): Promise<RecordingSegment[]> {
  const { data } = await apiClient.get<RecordingSegment[]>(
    `${encodeURIComponent(camera)}/recordings`,
    {
      params: {
        after: Math.floor(after),
        before: Math.floor(before),
      },
    },
  );
  return Array.isArray(data) ? data : [];
}

export async function startCameraExport(
  camera: string,
  startTime: number,
  endTime: number,
  body: StartExportBody,
): Promise<StartExportResponse> {
  const payload: StartExportBody = {
    source: body.source ?? "recordings",
    ...(body.name?.trim() ? { name: body.name.trim() } : {}),
    ...(body.image_path ? { image_path: body.image_path } : {}),
    ...(body.export_case_id ? { export_case_id: body.export_case_id } : {}),
  };
  const { data } = await apiClient.post<StartExportResponse>(
    `export/${encodeURIComponent(camera)}/start/${Math.floor(startTime)}/end/${Math.floor(endTime)}`,
    payload,
  );
  return data;
}

export async function startMultiCameraExports(params: {
  cameras: string[];
  startTime: number;
  endTime: number;
  friendlyName?: string;
  cameraLabel?: (camera: string) => string;
  caseId?: string;
  isAdmin: boolean;
  fallbackError?: string;
}): Promise<MultiCameraExportOutcome[]> {
  const multi = params.cameras.length > 1;
  const trimmedName = params.friendlyName?.trim() || "";
  const settled = await Promise.allSettled(
    params.cameras.map(async (camera) => {
      const label = params.cameraLabel ? params.cameraLabel(camera) : camera;
      const name = trimmedName
        ? multi
          ? `${trimmedName} (${label})`
          : trimmedName
        : undefined;
      const body: StartExportBody = {
        source: "recordings",
        ...(name ? { name } : {}),
        ...(params.isAdmin && params.caseId
          ? { export_case_id: params.caseId }
          : {}),
      };
      const res = await startCameraExport(
        camera,
        params.startTime,
        params.endTime,
        body,
      );
      return { camera, res };
    }),
  );

  return settled.map((entry, idx) => {
    const camera = params.cameras[idx];
    if (entry.status === "fulfilled") {
      const { res } = entry.value;
      if (res && res.success === false) {
        return {
          camera,
          ok: false,
          error: res.message || params.fallbackError || "",
        };
      }
      return {
        camera,
        ok: true,
        exportId: res?.export_id ?? null,
      };
    }
    return {
      camera,
      ok: false,
      error: extractApiError(entry.reason, params.fallbackError ?? ""),
    };
  });
}
