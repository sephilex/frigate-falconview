/**
 * Typed REST API functions for Library sections (/library/faces, /plates, /classify, /chat).
 * Endpoints match frigate/api/classification.py, frigate/api/app.py, and frigate/api/chat.py.
 */
import { getBasePath } from "@/api/baseUrl";
import { apiClient } from "@/api/client";
import { parseTimestamp } from "@/features/review/api";
import type { ExtendedShellConfig } from "@/features/review/types";
import type {
  ChatCompletionResponse,
  ChatWireMessage,
  ClassificationDatasetResponse,
  CustomClassificationModel,
  FaceLibraryData,
  FaceReprocessResult,
  GenAIModelsResponse,
  RecognizedPlateItem,
} from "./types";

// ---------------------------------------------------------------------------
// Faces
// ---------------------------------------------------------------------------

export function faceImageUrl(folder: string, filename: string): string {
  return `${getBasePath()}clips/faces/${encodeURIComponent(folder)}/${encodeURIComponent(filename)}`;
}

export async function fetchFaces(): Promise<FaceLibraryData> {
  const { data } = await apiClient.get<FaceLibraryData>("faces");
  if (!data || typeof data !== "object") return {};
  return data;
}

export async function createFacePerson(name: string): Promise<void> {
  // Note: upstream Frigate POST /faces/{name}/create returns HTTP 200 even with
  // { success: false, message: "Successfully created face folder." }.
  await apiClient.post(`faces/${encodeURIComponent(name.trim())}/create`);
}

export async function registerFaceImage(
  name: string,
  file: File,
): Promise<void> {
  const form = new FormData();
  form.append("file", file);
  await apiClient.post(
    `faces/${encodeURIComponent(name.trim())}/register`,
    form,
  );
}

export async function renameFacePerson(
  oldName: string,
  newName: string,
): Promise<void> {
  await apiClient.put(`faces/${encodeURIComponent(oldName)}/rename`, {
    new_name: newName.trim(),
  });
}

export async function deleteFaceImages(
  folder: string,
  ids: string[],
): Promise<void> {
  if (ids.length === 0) return;
  await apiClient.post(`faces/${encodeURIComponent(folder)}/delete`, { ids });
}

export async function classifyPendingFace(
  targetName: string,
  trainingFile: string,
): Promise<void> {
  await apiClient.post(
    `faces/train/${encodeURIComponent(targetName)}/classify`,
    { training_file: trainingFile },
  );
}

export async function reclassifyFaceImage(
  currentName: string,
  id: string,
  newName: string,
): Promise<void> {
  await apiClient.post(`faces/${encodeURIComponent(currentName)}/reclassify`, {
    id,
    new_name: newName,
  });
}

export async function reprocessPendingFace(
  trainingFile: string,
): Promise<FaceReprocessResult> {
  const { data } = await apiClient.post<FaceReprocessResult>(
    "faces/reprocess",
    {
      training_file: trainingFile,
    },
  );
  return data ?? {};
}

// ---------------------------------------------------------------------------
// Recognized License Plates
// ---------------------------------------------------------------------------

type PlateEventRow = {
  id?: string;
  start_time?: number;
  camera?: string;
  data?: {
    recognized_license_plate?: string | null;
  };
  recognized_license_plate?: string | null;
};

export async function fetchRecognizedPlates(
  allowedCameras?: readonly string[],
): Promise<RecognizedPlateItem[]> {
  const { data } = await apiClient.get<
    | string[]
    | Array<{ plate: string; count?: number; lastSeen?: number | null }>
  >("recognized_license_plates");

  const byPlate = new Map<string, RecognizedPlateItem>();
  if (Array.isArray(data)) {
    for (const entry of data) {
      if (typeof entry === "string" && entry.trim()) {
        byPlate.set(entry, { plate: entry, count: 0, lastSeen: null });
      } else if (entry && typeof entry === "object" && entry.plate) {
        byPlate.set(entry.plate, {
          plate: entry.plate,
          count: entry.count ?? 0,
          lastSeen: entry.lastSeen ?? null,
        });
      }
    }
  }

  // Optionally enrich occurrence counts and last-seen timestamp from recent events
  try {
    const cameraFilter =
      allowedCameras && allowedCameras.length > 0
        ? allowedCameras.join(",")
        : undefined;
    const { data: eventRows } = await apiClient.get<PlateEventRow[]>("events", {
      params: {
        limit: 200,
        ...(cameraFilter ? { cameras: cameraFilter } : {}),
      },
    });
    if (Array.isArray(eventRows)) {
      for (const row of eventRows) {
        const plate =
          row.recognized_license_plate ?? row.data?.recognized_license_plate;
        if (!plate) continue;
        const ts = parseTimestamp(row.start_time);
        const existing = byPlate.get(plate) ?? {
          plate,
          count: 0,
          lastSeen: null,
        };
        existing.count += 1;
        if (ts > 0 && (existing.lastSeen === null || ts > existing.lastSeen)) {
          existing.lastSeen = ts;
        }
        byPlate.set(plate, existing);
      }
    }
  } catch {
    // Enrichment is best-effort; keep recognized_license_plates list intact
  }

  return [...byPlate.values()].sort((a, b) => {
    if (
      a.lastSeen !== null &&
      b.lastSeen !== null &&
      a.lastSeen !== b.lastSeen
    ) {
      return b.lastSeen - a.lastSeen;
    }
    if (a.lastSeen !== null && b.lastSeen === null) return -1;
    if (a.lastSeen === null && b.lastSeen !== null) return 1;
    return a.plate.localeCompare(b.plate);
  });
}

// ---------------------------------------------------------------------------
// Custom Classification Models
// ---------------------------------------------------------------------------

export function extractCustomModels(
  config: ExtendedShellConfig | undefined,
): CustomClassificationModel[] {
  const custom = config?.classification?.custom;
  if (!custom || typeof custom !== "object") return [];
  return Object.entries(custom).map(([key, cfg]) => {
    const isState = Boolean(cfg.state_config);
    const cameras = cfg.state_config?.cameras
      ? Object.keys(cfg.state_config.cameras)
      : [];
    const objects = cfg.object_config?.objects ?? [];
    return {
      key,
      name: cfg.name?.trim() || key,
      enabled: cfg.enabled !== false,
      threshold: typeof cfg.threshold === "number" ? cfg.threshold : 0.8,
      type: isState ? "state" : "object",
      classificationType: cfg.object_config?.classification_type,
      objects,
      cameras,
    };
  });
}

export function classificationImageUrl(
  modelKey: string,
  category: string,
  filename: string,
): string {
  if (category === "train") {
    return `${getBasePath()}clips/${encodeURIComponent(modelKey)}/train/${encodeURIComponent(filename)}`;
  }
  return `${getBasePath()}clips/${encodeURIComponent(modelKey)}/dataset/${encodeURIComponent(category)}/${encodeURIComponent(filename)}`;
}

export async function fetchClassificationDataset(
  modelKey: string,
): Promise<ClassificationDatasetResponse> {
  const { data } = await apiClient.get<ClassificationDatasetResponse>(
    `classification/${encodeURIComponent(modelKey)}/dataset`,
  );
  return {
    categories: data?.categories ?? {},
    training_metadata: data?.training_metadata ?? null,
  };
}

export async function fetchClassificationTrainQueue(
  modelKey: string,
): Promise<string[]> {
  try {
    const { data } = await apiClient.get<string[]>(
      `classification/${encodeURIComponent(modelKey)}/train`,
    );
    return Array.isArray(data) ? data : [];
  } catch {
    return [];
  }
}

export async function trainClassificationModel(
  modelKey: string,
): Promise<void> {
  await apiClient.post(`classification/${encodeURIComponent(modelKey)}/train`);
}

export async function categorizeClassificationImage(
  modelKey: string,
  trainingFile: string,
  category: string,
): Promise<void> {
  await apiClient.post(
    `classification/${encodeURIComponent(modelKey)}/dataset/categorize`,
    { training_file: trainingFile, category },
  );
}

export async function reclassifyClassificationImage(
  modelKey: string,
  fromCategory: string,
  id: string,
  newCategory: string,
): Promise<void> {
  await apiClient.post(
    `classification/${encodeURIComponent(modelKey)}/dataset/${encodeURIComponent(fromCategory)}/reclassify`,
    { id, new_category: newCategory },
  );
}

export async function deleteClassificationDatasetImages(
  modelKey: string,
  category: string,
  ids: string[],
): Promise<void> {
  if (ids.length === 0) return;
  await apiClient.post(
    `classification/${encodeURIComponent(modelKey)}/dataset/${encodeURIComponent(category)}/delete`,
    { ids },
  );
}

export async function deleteClassificationTrainImages(
  modelKey: string,
  ids: string[],
): Promise<void> {
  if (ids.length === 0) return;
  await apiClient.post(
    `classification/${encodeURIComponent(modelKey)}/train/delete`,
    { ids },
  );
}

// ---------------------------------------------------------------------------
// GenAI Chat
// ---------------------------------------------------------------------------

export async function fetchGenAIModels(): Promise<GenAIModelsResponse> {
  const { data } = await apiClient.get<GenAIModelsResponse>("genai/models");
  return data && typeof data === "object" ? data : {};
}

export function isChatConfigured(
  config: ExtendedShellConfig | undefined,
  modelsResp: GenAIModelsResponse | null,
): boolean {
  if (modelsResp) {
    const providers = Object.values(modelsResp);
    for (const p of providers) {
      if (!p) continue;
      if (Array.isArray(p.roles) && p.roles.includes("chat")) return true;
      if (
        (!p.roles || p.roles.length === 0) &&
        Array.isArray(p.models) &&
        p.models.length > 0
      ) {
        return true;
      }
    }
  }
  const cfgGenai = config?.genai;
  if (cfgGenai && typeof cfgGenai === "object") {
    for (const providerCfg of Object.values(cfgGenai)) {
      if (!providerCfg || typeof providerCfg !== "object") continue;
      if (
        Array.isArray(providerCfg.roles) &&
        providerCfg.roles.includes("chat")
      ) {
        return true;
      }
      if (
        (!providerCfg.roles || providerCfg.roles.length === 0) &&
        Boolean(providerCfg.model || providerCfg.provider)
      ) {
        return true;
      }
    }
  }
  return false;
}

export async function executeChatTool(
  toolName: string,
  args: Record<string, unknown>,
): Promise<unknown> {
  const { data } = await apiClient.post("chat/execute", {
    tool_name: toolName,
    arguments: args,
  });
  return data;
}

export function extractEventIdsFromText(text: string): string[] {
  const found = new Set<string>();
  const regex = /\b\d{10,}\.\d+-[a-z0-9]+\b/gi;
  let match: RegExpExecArray | null;
  while ((match = regex.exec(text)) !== null) {
    found.add(match[0]);
  }
  return [...found];
}

export function parseNdjsonCompletion(raw: string): ChatCompletionResponse {
  const lines = raw
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
  let content = "";
  let reasoning = "";
  let messages: ChatWireMessage[] | undefined;

  for (const line of lines) {
    try {
      const chunk = JSON.parse(line) as {
        type?: string;
        content?: string;
        delta?: string;
        reasoning?: string;
        messages?: ChatWireMessage[];
        error?: string;
      };
      if (chunk.type === "error") {
        throw new Error(chunk.error || "Chat completion failed");
      }
      if (chunk.type === "messages" && Array.isArray(chunk.messages)) {
        messages = chunk.messages;
      } else if (chunk.type === "content") {
        const piece = chunk.delta ?? chunk.content;
        if (typeof piece === "string") content += piece;
      } else if (chunk.type === "reasoning") {
        const piece = chunk.delta ?? chunk.reasoning;
        if (typeof piece === "string") reasoning += piece;
      }
    } catch (err) {
      if (err instanceof Error && err.message !== "Chat completion failed") {
        continue;
      }
      throw err;
    }
  }

  return {
    message: {
      role: "assistant",
      content,
      ...(reasoning ? { reasoning } : {}),
    },
    finish_reason: "stop",
    messages,
    reasoning: reasoning || undefined,
  };
}

export async function sendChatCompletion(params: {
  messages: ChatWireMessage[];
  maxToolIterations?: number;
  signal?: AbortSignal;
}): Promise<ChatCompletionResponse> {
  const { data } = await apiClient.post<ChatCompletionResponse | string>(
    "chat/completion",
    {
      messages: params.messages,
      max_tool_iterations: params.maxToolIterations ?? 5,
      stream: false,
    },
    { signal: params.signal },
  );
  if (typeof data === "string") {
    return parseNdjsonCompletion(data);
  }
  return data ?? {};
}
