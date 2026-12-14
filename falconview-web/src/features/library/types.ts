/** Types for Library pages: Faces, License Plates, Classification, and GenAI Chat. */

export type FaceLibraryData = Record<string, string[]>;

export type FaceReprocessResult = {
  success?: boolean;
  message?: string;
  face_name?: string;
  score?: number;
};

export type RecognizedPlateItem = {
  plate: string;
  count: number;
  lastSeen: number | null;
};

export type CustomClassificationModel = {
  key: string;
  name: string;
  enabled: boolean;
  threshold: number;
  type: "object" | "state";
  classificationType?: "sub_label" | "attribute";
  objects: string[];
  cameras: string[];
};

export type ClassificationTrainingMetadata = {
  has_trained: boolean;
  last_training_date: string | null;
  last_training_image_count: number;
  current_image_count: number;
  new_images_count: number;
  dataset_changed: boolean;
};

export type ClassificationDatasetResponse = {
  categories: Record<string, string[]>;
  training_metadata: ClassificationTrainingMetadata | null;
};

export type ChatStats = {
  promptTokens?: number;
  completionTokens?: number;
  completionDurationMs?: number;
  tokensPerSecond?: number;
};

export type ChatWireToolCall = {
  id: string;
  type?: string;
  function: {
    name: string;
    arguments: string;
  };
};

export type ChatWireMessage = {
  role: "system" | "user" | "assistant" | "tool";
  content: unknown;
  tool_call_id?: string;
  name?: string;
  tool_calls?: ChatWireToolCall[];
  reasoning?: string;
};

export type ChatCompletionResponse = {
  message?: ChatWireMessage | null;
  finish_reason?: string;
  tool_iterations?: number;
  tool_calls?: Array<{
    name: string;
    arguments?: Record<string, unknown>;
    response?: string;
  }>;
  messages?: ChatWireMessage[];
  reasoning?: string;
  stats?: ChatStats;
};

export type ChatUiMessage = {
  id: string;
  role: "user" | "assistant";
  content: string;
  reasoning?: string;
  toolsUsed?: string[];
  eventIds?: string[];
  error?: boolean;
};

export type GenAIProviderInfo = {
  models?: string[];
  roles?: string[];
  supports_toggleable_thinking?: boolean;
  supports_embeddings?: boolean;
};

export type GenAIModelsResponse = Record<string, GenAIProviderInfo>;
