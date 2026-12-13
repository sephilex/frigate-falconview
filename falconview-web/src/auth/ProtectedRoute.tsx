/**
 * Route guard aligned with web/src/components/auth/ProtectedRoute.tsx.
 *
 * - While auth or config load, or a login redirect runs, a non blocking
 *   indicator renders instead of the outlet, so lazy routes never suspend
 *   during the full page navigation (upstream React error 426).
 * - `adminOnly` sends every other role to /unauthorized.
 * - `cameraParam` names the route parameter holding a camera; cameras the
 *   user may not see (or that are not configured) also go to /unauthorized.
 */
import { RotateCw } from "lucide-react";
import type { ReactNode } from "react";
import { Navigate, Outlet, useParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { isRedirectingToLogin } from "@/api/authRedirect";
import { LoadingState } from "@/components/LoadingState";
import controls from "@/components/controls.module.css";
import pages from "@/pages/pages.module.css";
import { useAuth } from "./useAuth";

type ProtectedRouteProps = {
  adminOnly?: boolean;
  cameraParam?: string;
  children?: ReactNode;
};

export const UNAUTHORIZED_PATH = "/unauthorized";

export function ProtectedRoute({
  adminOnly = false,
  cameraParam,
  children,
}: ProtectedRouteProps) {
  const auth = useAuth();
  const params = useParams();

  if (
    isRedirectingToLogin() ||
    auth.status === "loading" ||
    auth.status === "unauthenticated"
  ) {
    return <LoadingState />;
  }

  if (auth.status === "error") {
    return <AuthError onRetry={auth.retry} />;
  }

  if (adminOnly && !auth.isAdmin) {
    return <Navigate to={UNAUTHORIZED_PATH} replace />;
  }

  if (cameraParam && !auth.canAccessCamera(params[cameraParam])) {
    return <Navigate to={UNAUTHORIZED_PATH} replace />;
  }

  return children ?? <Outlet />;
}

function AuthError({ onRetry }: { onRetry: () => void }) {
  const { t } = useTranslation();
  return (
    <div className={pages.page}>
      <div className={pages.card} role="alert">
        <h2>{t("auth.errorTitle")}</h2>
        <p className={pages.body}>{t("auth.errorBody")}</p>
        <button
          type="button"
          className={controls.button}
          onClick={() => onRetry()}
        >
          <RotateCw size={16} strokeWidth={1.75} aria-hidden />
          {t("actions.retry")}
        </button>
      </div>
    </div>
  );
}
