/** safe_mode handoff to the classic config editor. */
import { getBasePath } from "@/api/baseUrl";
import { pageNavigation, type PageNavigation } from "@/api/navigation";

/** Classic config editor, the only safe_mode view upstream. */
export function getClassicSafeModeUrl(): string {
  return `${getBasePath()}config`;
}

/** Replaces this page with the classic recovery editor. */
export function redirectToClassicSafeMode(
  navigation: PageNavigation = pageNavigation,
): void {
  navigation.replace(getClassicSafeModeUrl());
}
