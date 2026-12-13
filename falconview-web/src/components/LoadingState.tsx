/**
 * Non blocking loading placeholder. It only becomes visible after 200ms, so
 * short loads never flash (DESIGN.md section 6.1), and it never suspends.
 */
import { useTranslation } from "react-i18next";
import styles from "./LoadingState.module.css";

export function LoadingState({ label }: { label?: string }) {
  const { t } = useTranslation();
  return (
    <div className={styles.loading} role="status" aria-live="polite">
      <span className={styles.bar} aria-hidden />
      <span className="sr">{label ?? t("loading")}</span>
    </div>
  );
}
