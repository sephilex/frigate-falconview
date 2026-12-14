/**
 * Admin areas (alerts, library, system, settings) with their sections as
 * top bar segments (DESIGN.md sections 7.6 and 7.7). The route is wrapped in
 * an admin ProtectedRoute. Unknown sections fall back to the first one.
 */
import { Navigate, useParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import {
  ADMIN_SECTIONS,
  AREA_MILESTONES,
  type AdminArea,
} from "@/shell/navigation";
import { databaseEngineKey, useTelemetry } from "@/shell/adminData";
import AlertsPage from "./AlertsPage";
import { ClassicLink } from "./ClassicLink";
import LibraryPage from "./LibraryPage";
import styles from "./pages.module.css";

export default function AdminSectionPage({ area }: { area: AdminArea }) {
  const { t } = useTranslation();
  const { section } = useParams();
  const sections = ADMIN_SECTIONS[area];

  if (!section || !sections.includes(section)) {
    return <Navigate to={`/${area}/${sections[0]}`} replace />;
  }

  if (area === "alerts") return <AlertsPage section={section} />;
  if (area === "library") return <LibraryPage section={section} />;

  return (
    <div className={styles.page}>
      <section className={styles.card} data-section={`${area}/${section}`}>
        <h2>{t(`sections.${area}.${section}`)}</h2>
        <p className={styles.body}>
          {t("placeholder.comingIn", {
            page: t(`sections.${area}.${section}`),
            milestone: AREA_MILESTONES[area],
          })}
        </p>
        {area === "system" && section === "database" ? (
          <DatabaseSummary />
        ) : null}
        <ClassicLink />
      </section>
    </div>
  );
}

/** Real telemetry only; without data nothing is drawn (DESIGN.md 6.12). */
function DatabaseSummary() {
  const { t } = useTranslation();
  const { data, error } = useTelemetry();
  const engine = databaseEngineKey(data);

  if (error) {
    return <p className={styles.body}>{t("database.unavailable")}</p>;
  }
  if (!engine) return null;
  return (
    <dl className={styles.kv}>
      <dt>{t("database.engine")}</dt>
      <dd>{t(`database.${engine}.title`)}</dd>
    </dl>
  );
}
