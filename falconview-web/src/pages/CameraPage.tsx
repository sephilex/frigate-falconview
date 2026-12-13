/** /live/:camera skeleton; the route guard already checked access. */
import { useParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { snapshotUrl } from "@/api/media";
import { useAuth } from "@/auth/useAuth";
import { AREA_MILESTONES } from "@/shell/navigation";
import { ClassicLink } from "./ClassicLink";
import styles from "./pages.module.css";

export default function CameraPage() {
  const { t } = useTranslation();
  const { camera = "" } = useParams();
  const { cameraLabel } = useAuth();

  return (
    <div className={`${styles.page} ${styles.wide}`}>
      <div className={styles.detail}>
        <img
          className={styles.detailImage}
          src={snapshotUrl(camera, 720)}
          alt={t("camera.snapshotAlt", { camera: cameraLabel(camera) })}
          decoding="async"
        />
        <section className={styles.card}>
          <p className={styles.body}>
            {t("placeholder.comingIn", {
              page: t("camera.detail"),
              milestone: AREA_MILESTONES.live,
            })}
          </p>
          <ClassicLink />
        </section>
      </div>
    </div>
  );
}
