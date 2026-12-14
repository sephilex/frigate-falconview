import { StrictMode, Suspense } from "react";
import { createRoot } from "react-dom/client";
import { initI18n } from "./i18n";
import LoginPage from "./pages/LoginPage";
import "./styles/tokens.css";
import "./styles/base.css";

initI18n();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Suspense fallback={null}>
      <LoginPage />
    </Suspense>
  </StrictMode>,
);
