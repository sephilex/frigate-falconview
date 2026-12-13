/**
 * "/" live wall skeleton: one card per camera the user may see, linking to
 * /live/:camera, with the latest snapshot from the API. The real wall
 * arrives in F2 (07 section 2).
 */
import { Activity, Plus, Video } from "lucide-react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { snapshotUrl } from "@/api/media";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import styles from "./pages.module.css";

export default function LivePage() {
  const { t } = useTranslation();
  const { allowedCameras, cameraLabel, isAdmin } = useAuth();

  if (allowedCameras.length === 0) {
    return (
      <div className={styles.page}>
        <section className={`${styles.card} ${styles.empty}`}>
          <span className={styles.emptyIcon} aria-hidden>
            <Video size={24} strokeWidth={1.75} />
          </span>
          <h2>{t("live.empty.title")}</h2>
          <p className={styles.body}>
            {isAdmin ? t("live.empty.bodyAdmin") : t("live.empty.bodyViewer")}
          </p>
          {isAdmin ? (
            <Link
              to="/settings/cameras"
              className={`${controls.button} ${controls.primary}`}
            >
              <Plus size={16} strokeWidth={1.75} aria-hidden />
              {t("live.empty.add")}
            </Link>
          ) : null}
        </section>
      </div>
    );
  }

  return (
    <div className={`${styles.page} ${styles.wide}`}>
      <div className={styles.actions}>
        <p className={styles.lead}>
          {t("live.intro", { count: allowedCameras.length })}
        </p>
        <Link to="/probe" className={controls.button}>
          <Activity size={16} strokeWidth={1.75} aria-hidden />
          {t("actions.openProbe")}
        </Link>
      </div>
      <ul className={styles.camGrid} aria-label={t("live.listLabel")}>
        {allowedCameras.map((camera) => (
          <li key={camera}>
            <Link
              to={`/live/${encodeURIComponent(camera)}`}
              className={styles.camCard}
              data-camera={camera}
            >
              <img
                className={styles.camThumb}
                src={snapshotUrl(camera, 270)}
                alt=""
                loading="lazy"
                decoding="async"
                width={480}
                height={270}
              />
              <span className={styles.camName}>
                <Video size={16} strokeWidth={1.75} aria-hidden />
                <span>{cameraLabel(camera)}</span>
              </span>
            </Link>
          </li>
        ))}
      </ul>
    </div>
  );
}
