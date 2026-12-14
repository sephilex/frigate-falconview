/** safe_mode escape helper for the classic config editor. */
import { getBasePath } from "@/api/baseUrl";

/** Classic config editor URL, kept as a secondary escape hatch. */
export function getClassicSafeModeUrl(): string {
  return `${getBasePath()}config`;
}
