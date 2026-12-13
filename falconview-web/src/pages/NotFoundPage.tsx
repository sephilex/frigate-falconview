/** Fallback for /fv/ paths no milestone serves. */
import { House } from "lucide-react";
import { Link, useLocation } from "react-router-dom";
import { useTranslation } from "react-i18next";
import controls from "@/components/controls.module.css";
import { ClassicLink } from "./ClassicLink";
import styles from "./pages.module.css";

export default function NotFoundPage() {
  const { t } = useTranslation();
  const location = useLocation();
  const path = `${location.pathname}${location.search}`;

  return (
    <div className={styles.page}>
      <section className={styles.card}>
        <p className={styles.body}>{t("notFound.body", { path })}</p>
        <div className={styles.actions}>
          <Link to="/" className={controls.button}>
            <House size={16} strokeWidth={1.75} aria-hidden />
            {t("actions.backHome")}
          </Link>
          <ClassicLink primary />
        </div>
      </section>
    </div>
  );
}
