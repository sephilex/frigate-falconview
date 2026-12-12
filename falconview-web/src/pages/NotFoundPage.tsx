/** Fallback for /fv/ paths that later milestones will fill in. */
import { House, Undo2 } from "lucide-react";
import { Link, useLocation } from "react-router-dom";
import { useTranslation } from "react-i18next";
import controls from "@/components/controls.module.css";
import { switchToClassic } from "@/shell/classicUi";
import styles from "./pages.module.css";

export default function NotFoundPage() {
  const { t } = useTranslation();
  const location = useLocation();
  const path = `${location.pathname}${location.search}`;

  return (
    <div className={styles.page}>
      <header className={styles.header}>
        <h1>{t("notFound.title")}</h1>
        <p className={styles.lead}>{t("notFound.body", { path })}</p>
      </header>
      <div className={styles.actions}>
        <Link to="/" className={controls.button}>
          <House size={16} strokeWidth={1.75} aria-hidden />
          {t("actions.backHome")}
        </Link>
        <button
          type="button"
          className={`${controls.button} ${controls.primary}`}
          onClick={() => switchToClassic(path)}
        >
          <Undo2 size={16} strokeWidth={1.75} aria-hidden />
          {t("actions.openInClassic")}
        </button>
      </div>
    </div>
  );
}
