/** Database engine chip, admin only; hidden below 1200px (DESIGN.md 7.1). */
import { Database } from "lucide-react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/auth/useAuth";
import { databaseEngineKey, useTelemetry } from "./adminData";
import styles from "./Topbar.module.css";

export function DatabaseBadge() {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const { data } = useTelemetry();
  const engine = databaseEngineKey(data);

  // no data, no value (DESIGN.md section 6.12)
  if (!isAdmin || !engine) return null;

  return (
    <Link
      to="/system/database"
      className={`${styles.chip} ${styles.wideOnly}`}
      title={t(`database.${engine}.title`)}
      aria-label={t("database.label", {
        engine: t(`database.${engine}.title`),
      })}
      data-testid="db-badge"
    >
      <Database size={16} strokeWidth={1.75} aria-hidden />
      <span className="mono">{t(`database.${engine}.short`)}</span>
    </Link>
  );
}
