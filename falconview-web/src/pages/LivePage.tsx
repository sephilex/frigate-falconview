/**
 * "/" unified Live Wall & Shared-Clock Playback page; preserves the F1 empty
 * state when zero cameras are shared with the current user.
 */
import { Plus, Video } from "lucide-react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { LiveWallView } from "@/features/live/LiveWallView";
import styles from "./pages.module.css";

export default function LivePage() {
  const { t } = useTranslation();
  const { allowedCameras, isAdmin } = useAuth();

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

  return <LiveWallView soloCamera={null} />;
}
