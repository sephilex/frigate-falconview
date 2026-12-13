/** /unauthorized: shown for admin pages and cameras outside the role. */
import { Lock } from "lucide-react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import controls from "@/components/controls.module.css";
import styles from "./pages.module.css";

export default function UnauthorizedPage() {
  const { t } = useTranslation();
  return (
    <div className={styles.page}>
      <section className={`${styles.card} ${styles.empty}`}>
        <span className={styles.emptyIcon} aria-hidden>
          <Lock size={24} strokeWidth={1.75} />
        </span>
        <h2>{t("unauthorized.heading")}</h2>
        <p className={styles.body}>{t("unauthorized.body")}</p>
        <Link to="/" className={`${controls.button} ${controls.primary}`}>
          {t("unauthorized.back")}
        </Link>
      </section>
    </div>
  );
}
