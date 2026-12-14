import { BellOff, Play } from "lucide-react";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useSWRConfig } from "swr";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { useToast } from "@/components/toastContext";
import {
  clearMute,
  extractApiErrorMessage,
  formatMuteUntil,
  MUTE_KEY,
  useMuteState,
} from "./api";
import styles from "./Alerts.module.css";

const MAX_TIMER_DELAY_MS = 24 * 60 * 60 * 1000;

export function ActiveMuteBanner() {
  const { t } = useTranslation(["fv/alerts", "fv/common"]);
  const { cameraLabel, config } = useAuth();
  const toast = useToast();
  const { mutate } = useSWRConfig();
  const { data } = useMuteState();
  const [busyTarget, setBusyTarget] = useState<string | null>(null);

  const timeZone = config?.ui?.timezone;
  const timeFormat = config?.ui?.time_format;

  useEffect(() => {
    if (!data) return;
    const candidates: number[] = [];
    if (data.muted_all && data.global_muted_until !== null) {
      candidates.push(data.global_muted_until);
    }
    for (const until of Object.values(data.cameras)) {
      candidates.push(until);
    }
    const nowMs = Date.now();
    const futureDelays = candidates
      .map((until) => until * 1000 - nowMs)
      .filter((ms) => ms > 0);
    if (futureDelays.length === 0) return;

    const earliest = Math.min(...futureDelays);
    const delay = Math.min(earliest + 250, MAX_TIMER_DELAY_MS);
    const timer = window.setTimeout(() => {
      void mutate(MUTE_KEY);
    }, delay);
    return () => window.clearTimeout(timer);
  }, [data, mutate]);

  const cameraEntries = data ? Object.entries(data.cameras) : [];
  const hasMutes = Boolean(
    data && (data.muted_all || cameraEntries.length > 0),
  );
  if (!data || !hasMutes) return null;

  const handleResumeOne = async (camera: string) => {
    if (busyTarget !== null) return;
    setBusyTarget(camera);
    try {
      const updated = await clearMute(camera);
      await mutate(MUTE_KEY, updated, { revalidate: false });
      toast.success(t("mute.resumedOne", { scope: cameraLabel(camera) }));
    } catch (error) {
      toast.error(extractApiErrorMessage(error, t("mute.resumeFailed")));
    } finally {
      setBusyTarget(null);
    }
  };

  const handleResumeAll = async () => {
    if (busyTarget !== null) return;
    setBusyTarget("__all__");
    try {
      const updated = await clearMute();
      await mutate(MUTE_KEY, updated, { revalidate: false });
      toast.success(t("mute.resumedAll"));
    } catch (error) {
      toast.error(extractApiErrorMessage(error, t("mute.resumeFailed")));
    } finally {
      setBusyTarget(null);
    }
  };

  return (
    <div
      className={styles.muteBanner}
      role="status"
      data-testid="active-mute-banner"
    >
      <BellOff
        size={18}
        strokeWidth={1.75}
        className={styles.muteBannerIcon}
        aria-hidden
      />
      <div className={styles.muteBannerBody}>
        <span className={styles.muteBannerTitle}>{t("mute.bannerTitle")}</span>
        <div className={styles.muteScopes}>
          {data.muted_all && data.global_muted_until !== null ? (
            <span className={styles.muteScopeChip} data-scope="all">
              <span>{t("mute.allCameras")}</span>
              <span className={`mono ${styles.monoNum}`}>
                {t("mute.until", {
                  time: formatMuteUntil(data.global_muted_until, {
                    timeZone,
                    timeFormat,
                  }),
                })}
              </span>
            </span>
          ) : null}

          {cameraEntries.map(([camera, until]) => {
            const label = cameraLabel(camera);
            return (
              <span
                key={camera}
                className={styles.muteScopeChip}
                data-scope={camera}
              >
                <span>{label}</span>
                <span className={`mono ${styles.monoNum}`}>
                  {t("mute.until", {
                    time: formatMuteUntil(until, {
                      timeZone,
                      timeFormat,
                    }),
                  })}
                </span>
                <button
                  type="button"
                  className={styles.muteScopeResume}
                  aria-label={t("mute.resumeOneAria", { scope: label })}
                  disabled={busyTarget !== null}
                  onClick={() => void handleResumeOne(camera)}
                >
                  <Play size={12} strokeWidth={1.75} aria-hidden />
                  <span>{t("mute.resumeOne")}</span>
                </button>
              </span>
            );
          })}
        </div>
      </div>
      <button
        type="button"
        className={`${controls.button} ${styles.muteBannerAction}`}
        disabled={busyTarget !== null}
        onClick={() => void handleResumeAll()}
      >
        {t("mute.resumeAll")}
      </button>
    </div>
  );
}
