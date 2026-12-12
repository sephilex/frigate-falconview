/** Router and app-wide providers. */
import { lazy, Suspense, useEffect } from "react";
import { BrowserRouter, Route, Routes } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { SWRConfig } from "swr";
import { getRouterBasename } from "@/api/baseUrl";
import { swrFetcher } from "@/api/client";
import HomePage from "@/pages/HomePage";
import NotFoundPage from "@/pages/NotFoundPage";
import { AppShell } from "@/shell/AppShell";
import { watchSystemScheme } from "@/state/theme";
import { useUiStore } from "@/state/uiStore";

// The probe pulls in the player kernel, so it loads on demand
const ProbePage = lazy(() => import("@/features/probe/ProbePage"));

function Loading() {
  const { t } = useTranslation();
  return (
    <p role="status" className="sr">
      {t("loading")}
    </p>
  );
}

export default function App() {
  const setSystemDark = useUiStore((s) => s.setSystemDark);

  // any code reading prefers-color-scheme must follow its change event
  useEffect(() => watchSystemScheme(window, setSystemDark), [setSystemDark]);

  return (
    <SWRConfig value={{ fetcher: swrFetcher }}>
      <BrowserRouter basename={getRouterBasename()}>
        <Routes>
          <Route element={<AppShell />}>
            <Route index element={<HomePage />} />
            <Route
              path="probe"
              element={
                <Suspense fallback={<Loading />}>
                  <ProbePage />
                </Suspense>
              }
            />
            <Route path="*" element={<NotFoundPage />} />
          </Route>
        </Routes>
      </BrowserRouter>
    </SWRConfig>
  );
}
