/**
 * Applies resolveLegacyRoute to the current location before any page
 * renders. Runs inside the auth guard, so "/#<camera>" is only resolved
 * against cameras the user may see.
 */
import type { ReactNode } from "react";
import { Navigate, useLocation } from "react-router-dom";
import { useAuth } from "@/auth/useAuth";
import { resolveLegacyRoute } from "./deepLinks";

export function LegacyRedirect({ children }: { children: ReactNode }) {
  const location = useLocation();
  const { allowedCameras } = useAuth();
  const target = resolveLegacyRoute(
    location.pathname,
    location.search,
    location.hash,
    allowedCameras,
  );

  if (target) return <Navigate to={target} replace />;
  return children;
}
