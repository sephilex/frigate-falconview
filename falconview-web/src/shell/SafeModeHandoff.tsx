/**
 * safe_mode handoff (DESIGN.md sections 7.7 and 7.8): no navigation, no
 * WebSocket, a single column usable at 390px. The classic UI owns the YAML
 * recovery editor, so the page forwards there and offers a manual link.
 */
import { ShieldAlert, Wrench } from "lucide-react";
import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import { getBasePath } from "@/api/baseUrl";
import controls from "@/components/controls.module.css";
import { useUiStore } from "@/state/uiStore";
import { getClassicSafeModeUrl, redirectToClassicSafeMode } from "./safeMode";
import styles from "./SafeModeHandoff.module.css";

export function SafeModeHandoff() {
  const { t } = useTranslation();
  const scheme = useUiStore((s) => s.resolvedScheme);

  useEffect(() => {
    redirectToClassicSafeMode();
  }, []);

  return (
    <main className={styles.page} data-testid="safe-mode">
      <header className={styles.header}>
        <img
          src={`${getBasePath()}fv/assets/${scheme === "dark" ? "falcon-dark" : "falcon"}.png`}
          alt=""
          width={36}
          height={36}
          className={styles.logo}
        />
        <h1>{t("safeMode.title")}</h1>
      </header>
      <div className={styles.note} role="status">
        <ShieldAlert size={20} strokeWidth={1.75} aria-hidden />
        <div>
          <p className={styles.strong}>{t("safeMode.lead")}</p>
          <p>{t("safeMode.body")}</p>
        </div>
      </div>
      <a
        href={getClassicSafeModeUrl()}
        className={`${controls.button} ${controls.primary} ${styles.action}`}
      >
        <Wrench size={16} strokeWidth={1.75} aria-hidden />
        {t("safeMode.open")}
      </a>
    </main>
  );
}
