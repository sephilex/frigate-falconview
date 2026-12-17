/**
 * Router and app-wide providers.
 *
 * Order matters:
 * - SWRConfig carries the fetcher and the global 401 handler. Only 401
 *   starts the login redirect; 403 means signed in without permission.
 * - safe_mode renders the classic handoff only: no navigation shell and no
 *   WebSocket (DESIGN.md section 7.8).
 * - Everything else waits for auth in ProtectedRoute, so the WebSocket only
 *   opens for a signed in (or anonymous) session.
 */
import { lazy, Suspense, useEffect } from "react";
import { BrowserRouter, Outlet, Route, Routes } from "react-router-dom";
import useSWR, { SWRConfig } from "swr";
import { getRouterBasename } from "@/api/baseUrl";
import { SWR_OPTIONS } from "@/api/swrConfig";
import {
  AuthProvider,
  CONFIG_KEY,
  CONFIG_SWR_OPTIONS,
} from "@/auth/AuthProvider";
import { ProtectedRoute } from "@/auth/ProtectedRoute";
import type { ShellConfig } from "@/auth/types";
import { LoadingState } from "@/components/LoadingState";
import { ToastProvider } from "@/components/Toast";
import { WsProvider } from "@/kernel/ws/WsProvider";
import AdminSectionPage from "@/pages/AdminSectionPage";
import CameraPage from "@/pages/CameraPage";
import ExportsPage from "@/pages/ExportsPage";
import LivePage from "@/pages/LivePage";
import NotFoundPage from "@/pages/NotFoundPage";
import ReviewPage from "@/pages/ReviewPage";
import SearchPage from "@/pages/SearchPage";
import UnauthorizedPage from "@/pages/UnauthorizedPage";
import { LegacyRedirect } from "@/routing/LegacyRedirect";
import { AppShell } from "@/shell/AppShell";
import { ADMIN_SECTIONS, type AdminArea } from "@/shell/navigation";
import { SafeModeHandoff } from "@/shell/SafeModeHandoff";
import { applyViewport, isPhoneScreen } from "@/shell/viewport";
import { watchSystemScheme } from "@/state/theme";
import { useUiStore } from "@/state/uiStore";

// The probe and standalone login page load on demand
const ProbePage = lazy(() => import("@/features/probe/ProbePage"));
const LoginPage = lazy(() => import("@/pages/LoginPage"));

const ADMIN_AREAS = Object.keys(ADMIN_SECTIONS) as AdminArea[];

/** WebSocket, toasts and old link forwarding around the shell. */
function MainShell() {
  return (
    <WsProvider>
      <ToastProvider>
        <LegacyRedirect>
          <AppShell />
        </LegacyRedirect>
      </ToastProvider>
    </WsProvider>
  );
}

export function AppRoutes() {
  const { data: config } = useSWR<ShellConfig>(CONFIG_KEY, CONFIG_SWR_OPTIONS);
  const safeMode = config?.safe_mode === true;

  useEffect(() => {
    applyViewport(document, isPhoneScreen(), safeMode);
  }, [safeMode]);

  if (safeMode) return <SafeModeHandoff />;

  return (
    <Routes>
      <Route element={<ProtectedRoute />}>
        <Route element={<MainShell />}>
          <Route index element={<LivePage />} />
          <Route
            path="live/:camera"
            element={
              <ProtectedRoute cameraParam="camera">
                <CameraPage />
              </ProtectedRoute>
            }
          />
          <Route path="review" element={<ReviewPage />} />
          <Route path="search" element={<SearchPage />} />
          <Route path="exports" element={<ExportsPage />} />
          <Route element={<ProtectedRoute adminOnly />}>
            <Route
              path="probe"
              element={
                <Suspense fallback={<LoadingState />}>
                  <ProbePage />
                </Suspense>
              }
            />
            {ADMIN_AREAS.map((area) => (
              <Route key={area} path={area} element={<Outlet />}>
                <Route index element={<AdminSectionPage area={area} />} />
                <Route
                  path=":section/*"
                  element={<AdminSectionPage area={area} />}
                />
              </Route>
            ))}
          </Route>
          <Route path="unauthorized" element={<UnauthorizedPage />} />
          <Route path="*" element={<NotFoundPage />} />
        </Route>
      </Route>
    </Routes>
  );
}

export default function App() {
  const setSystemDark = useUiStore((s) => s.setSystemDark);

  // any code reading prefers-color-scheme must follow its change event
  useEffect(() => watchSystemScheme(window, setSystemDark), [setSystemDark]);

  return (
    <SWRConfig value={SWR_OPTIONS}>
      <BrowserRouter basename={getRouterBasename()}>
        <Routes>
          <Route
            path="login"
            element={
              <Suspense fallback={null}>
                <LoginPage />
              </Suspense>
            }
          />
          <Route
            path="login.html"
            element={
              <Suspense fallback={null}>
                <LoginPage />
              </Suspense>
            }
          />
          <Route
            path="*"
            element={
              <AuthProvider>
                <AppRoutes />
              </AuthProvider>
            }
          />
        </Routes>
      </BrowserRouter>
    </SWRConfig>
  );
}
