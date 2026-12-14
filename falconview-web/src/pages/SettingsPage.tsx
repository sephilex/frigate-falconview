/**
 * Zero-YAML Settings page (/settings/*). Wrapped in admin ProtectedRoute.
 */
import { Suspense } from "react";
import { LoadingState } from "@/components/LoadingState";
import { SettingsWorkspace } from "@/features/settings/SettingsWorkspace";
import type { SettingsSection } from "@/features/settings/types";

const VALID_SECTIONS: ReadonlySet<SettingsSection> = new Set([
  "cameras",
  "canvas",
  "record",
  "ai",
  "profiles",
  "users",
  "network",
  "advanced",
  "yaml",
]);

function normalizeSection(section: string): SettingsSection {
  if (VALID_SECTIONS.has(section as SettingsSection)) {
    return section as SettingsSection;
  }
  return "cameras";
}

export default function SettingsPage({ section }: { section: string }) {
  return (
    <Suspense fallback={<LoadingState />}>
      <SettingsWorkspace section={normalizeSection(section)} />
    </Suspense>
  );
}
