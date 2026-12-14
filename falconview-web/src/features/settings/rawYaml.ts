/** Normalizes raw config YAML returned either as plain text or JSON-encoded string. */
export function normalizeRawYaml(payload: unknown): string {
  if (typeof payload !== "string") return String(payload ?? "");
  const trimmed = payload.trimStart();
  if (trimmed.startsWith('"') && trimmed.endsWith('"')) {
    try {
      const decoded = JSON.parse(payload);
      if (typeof decoded === "string") return decoded;
    } catch {
      // fall through and return original text
    }
  }
  return payload;
}
