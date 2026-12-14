/**
 * Alerts & Notifications Center page (/alerts/channels, /alerts/rules,
 * /alerts/history). Wrapped in an admin-only ProtectedRoute by App.tsx.
 */
import { Suspense } from "react";
import { LoadingState } from "@/components/LoadingState";
import { AlertsWorkspace } from "@/features/alerts/AlertsWorkspace";
import type { AlertsSection } from "@/features/alerts/types";

function normalizeAlertsSection(section: string): AlertsSection {
  if (section === "rules" || section === "history") return section;
  return "channels";
}

export default function AlertsPage({ section }: { section: string }) {
  return (
    <Suspense fallback={<LoadingState />}>
      <AlertsWorkspace section={normalizeAlertsSection(section)} />
    </Suspense>
  );
}
