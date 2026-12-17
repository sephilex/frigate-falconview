/** License Plates library section (`/library/plates`). */
import { CarFront, ExternalLink, RotateCw } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { LoadingState } from "@/components/LoadingState";
import { formatTimestamp } from "@/features/review/time";
import type { ExtendedShellConfig } from "@/features/review/types";
import { fetchRecognizedPlates } from "./api";
import type { RecognizedPlateItem } from "./types";
import styles from "./Library.module.css";

export function PlatesSection() {
  const { t, i18n } = useTranslation(["fv/events", "fv/common"]);
  const { allowedCameras, config } = useAuth();
  const extConfig = config as ExtendedShellConfig | undefined;
  const lprEnabled = extConfig?.lpr?.enabled !== false;
  const timeZone = extConfig?.ui?.timezone;
  const timeFormat = extConfig?.ui?.time_format;

  const [plates, setPlates] = useState<RecognizedPlateItem[]>([]);
  const [filterText, setFilterText] = useState("");
  const [loading, setLoading] = useState(lprEnabled);
  const [loadError, setLoadError] = useState(false);

  const loadPlates = useCallback(async () => {
    setLoading(true);
    setLoadError(false);
    try {
      const items = await fetchRecognizedPlates(allowedCameras);
      setPlates(items);
    } catch {
      setLoadError(true);
    } finally {
      setLoading(false);
    }
  }, [allowedCameras]);

  useEffect(() => {
    if (!lprEnabled) {
      setLoading(false);
      return;
    }
    void loadPlates();
  }, [lprEnabled, loadPlates]);

  const filteredPlates = useMemo(() => {
    const q = filterText.trim().toLowerCase();
    if (!q) return plates;
    return plates.filter((item) => item.plate.toLowerCase().includes(q));
  }, [plates, filterText]);

  return (
    <div className={styles.page}>
      <div className={styles.headerBar}>
        <div className={styles.compactRow}>
          <h2 className={styles.sectionTitle}>
            {t("fv/common:sections.library.plates")}
          </h2>
          <span className={styles.pill}>
            {t("fv/events:library.plates.count", {
              count: filteredPlates.length,
            })}
          </span>
        </div>

        <div className={styles.sectionActions}>
          <input
            type="search"
            className={styles.searchInput}
            value={filterText}
            placeholder={t("fv/events:library.plates.searchPlaceholder")}
            aria-label={t("fv/events:library.plates.searchAria")}
            onChange={(e) => setFilterText(e.target.value)}
          />
          <button
            type="button"
            className={controls.button}
            onClick={() => void loadPlates()}
          >
            <RotateCw size={15} aria-hidden />
            <span>{t("fv/events:common.refresh")}</span>
          </button>
        </div>
      </div>

      {!lprEnabled ? (
        <div className={styles.warningBanner}>
          <span>{t("fv/events:library.plates.disabledBanner")}</span>
          <Link to="/settings/ai" className={styles.bannerLink}>
            {t("fv/events:library.chat.openAiSettings")}
          </Link>
        </div>
      ) : null}

      {loading ? (
        <LoadingState label={t("fv/common:loading")} />
      ) : loadError ? (
        <div className={styles.emptyState}>
          <p className={styles.emptyTitle}>{t("fv/events:common.loadError")}</p>
          <button
            type="button"
            className={`${controls.button} ${controls.primary}`}
            onClick={() => void loadPlates()}
          >
            {t("fv/common:actions.retry")}
          </button>
        </div>
      ) : filteredPlates.length === 0 ? (
        <div className={styles.emptyState}>
          <CarFront size={28} aria-hidden />
          <p className={styles.emptyTitle}>
            {t("fv/events:library.plates.emptyTitle")}
          </p>
          <p className={styles.emptyBody}>
            {t("fv/events:library.plates.emptyBody")}
          </p>
        </div>
      ) : (
        <div className={styles.platesList}>
          {filteredPlates.map((item) => (
            <article key={item.plate} className={styles.plateCard}>
              <div>
                <div className={styles.plateCode}>{item.plate}</div>
                {item.count > 0 || item.lastSeen !== null ? (
                  <div className={styles.plateMeta}>
                    {item.count > 0
                      ? t("fv/events:library.plates.occurrences", {
                          count: item.count,
                        })
                      : ""}
                    {item.count > 0 && item.lastSeen !== null ? " / " : ""}
                    {item.lastSeen !== null
                      ? t("fv/events:library.plates.lastSeen", {
                          time: formatTimestamp(item.lastSeen, {
                            timeZone,
                            timeFormat,
                            locale: i18n.language,
                            includeDate: true,
                          }),
                        })
                      : ""}
                  </div>
                ) : null}
              </div>

              <Link
                to={`/search?plate=${encodeURIComponent(item.plate)}`}
                className={controls.button}
              >
                <ExternalLink size={14} aria-hidden />
                <span>{t("fv/events:library.plates.viewEvents")}</span>
              </Link>
            </article>
          ))}
        </div>
      )}
    </div>
  );
}
