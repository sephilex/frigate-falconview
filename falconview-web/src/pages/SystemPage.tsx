/**
 * System Observability page (/system/*). Wrapped in admin ProtectedRoute.
 */
import { Suspense } from "react";
import { LoadingState } from "@/components/LoadingState";
import { SystemWorkspace } from "@/features/system/SystemWorkspace";
import type { SystemSection } from "@/features/system/types";

const VALID_SECTIONS: ReadonlySet<SystemSection> = new Set([
  "overview",
  "database",
  "storage",
  "memory",
  "detectors",
  "cameras",
  "logs",
  "debug",
]);

function normalizeSection(section: string): SystemSection {
  if (VALID_SECTIONS.has(section as SystemSection)) {
    return section as SystemSection;
  }
  return "overview";
}

export default function SystemPage({ section }: { section: string }) {
  return (
    <Suspense fallback={<LoadingState />}>
      <SystemWorkspace section={normalizeSection(section)} />
    </Suspense>
  );
}
