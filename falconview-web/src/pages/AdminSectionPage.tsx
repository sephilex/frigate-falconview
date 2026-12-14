/**
 * Admin areas (alerts, library, system, settings) with their sections as
 * top bar segments (DESIGN.md sections 7.6 and 7.7). The route is wrapped in
 * an admin ProtectedRoute. Unknown sections fall back to the first one.
 */
import { Navigate, useParams } from "react-router-dom";
import { ADMIN_SECTIONS, type AdminArea } from "@/shell/navigation";
import AlertsPage from "./AlertsPage";
import LibraryPage from "./LibraryPage";
import SettingsPage from "./SettingsPage";
import SystemPage from "./SystemPage";

export default function AdminSectionPage({ area }: { area: AdminArea }) {
  const { section } = useParams();
  const sections = ADMIN_SECTIONS[area];

  if (!section || !sections.includes(section)) {
    return <Navigate to={`/${area}/${sections[0]}`} replace />;
  }

  if (area === "alerts") return <AlertsPage section={section} />;
  if (area === "library") return <LibraryPage section={section} />;
  if (area === "system") return <SystemPage section={section} />;
  return <SettingsPage section={section} />;
}
