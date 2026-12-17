import { BellOff, CircleAlert } from "lucide-react";
import { useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { useSWRConfig } from "swr";
import { useAuth } from "@/auth/useAuth";
import { Popover } from "@/components/Popover";
import controls from "@/components/controls.module.css";
import { useToast } from "@/components/toastContext";
import {
  clearMute,
  createMute,
  extractApiErrorMessage,
  formatMuteUntil,
  MUTE_KEY,
  useMuteState,
} from "./api";
import {
  MAX_MUTE_MINUTES,
  MIN_MUTE_MINUTES,
  MUTE_PRESET_MINUTES,
} from "./constants";
import styles from "./Alerts.module.css";

const ALL_CAMERAS_VALUE = "__all__";

export function QuickMutePopover() {
  const { t } = useTranslation(["fv/alerts", "fv/common"]);
  const { data: muteState } = useMuteState();
  const activeCount = muteState
    ? (muteState.muted_all ? 1 : 0) + Object.keys(muteState.cameras).length
    : 0;
  const triggerLabel =
    activeCount > 0
      ? t("topbar.quickMuteActive", { count: activeCount })
      : t("topbar.quickMute");

  return (
    <Popover
      kind="dialog"
      label={triggerLabel}
      panelLabel={t("mute.popoverTitle")}
      triggerClassName={
        activeCount > 0
          ? `${styles.topbarGhostBtn} ${styles.topbarGhostActive}`
          : styles.topbarGhostBtn
      }
      trigger={
        <span className={styles.topbarTriggerInner}>
          <BellOff size={16} strokeWidth={1.75} aria-hidden />
          <span>{t("topbar.quickMute")}</span>
          {activeCount > 0 ? (
            <span className={`mono ${styles.monoNum}`} data-testid="mute-count">
              ({activeCount})
            </span>
          ) : null}
        </span>
      }
    >
      {(close) => <QuickMutePanel close={close} />}
    </Popover>
  );
}

function QuickMutePanel({ close }: { close: () => void }) {
  const { t } = useTranslation(["fv/alerts", "fv/common"]);
  const { allowedCameras, cameraLabel, config } = useAuth();
  const toast = useToast();
  const { mutate } = useSWRConfig();

  const scopeId = useId();
  const customId = useId();
  const customErrId = useId();

  const [scope, setScope] = useState<string>(ALL_CAMERAS_VALUE);
  const [customMinutes, setCustomMinutes] = useState("30");
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const timeZone = config?.ui?.timezone;
  const timeFormat = config?.ui?.time_format;

  const submitMute = async (minutes: number) => {
    if (busy) return;
    setBusy(true);
    setErrorMsg(null);
    const camera = scope === ALL_CAMERAS_VALUE ? null : scope;

    try {
      const response = await createMute({
        camera,
        duration_minutes: minutes,
      });
      await mutate(MUTE_KEY, response, { revalidate: false });
      const scopeName = camera ? cameraLabel(camera) : t("mute.allCameras");
      const untilEpoch =
        response.muted_until ?? Date.now() / 1000 + minutes * 60;
      const untilText = formatMuteUntil(untilEpoch, { timeZone, timeFormat });
      close();
      toast.success(
        t("mute.mutedSuccess", { scope: scopeName, time: untilText }),
        {
          action: {
            label: t("mute.undo"),
            onClick: () => {
              void clearMute(camera ?? undefined)
                .then((next) => mutate(MUTE_KEY, next, { revalidate: false }))
                .catch(() => {
                  toast.error(t("mute.resumeFailed"));
                });
            },
          },
        },
      );
    } catch (error) {
      setErrorMsg(extractApiErrorMessage(error, t("mute.muteFailed")));
    } finally {
      setBusy(false);
    }
  };

  const handleCustomSubmit = () => {
    const trimmed = customMinutes.trim();
    const parsed = Number(trimmed);
    if (
      !trimmed ||
      !Number.isInteger(parsed) ||
      parsed < MIN_MUTE_MINUTES ||
      parsed > MAX_MUTE_MINUTES
    ) {
      setErrorMsg(t("mute.invalidMinutes"));
      return;
    }
    void submitMute(parsed);
  };

  return (
    <div className={styles.mutePopoverBody}>
      <div className={styles.popoverHead}>
        <span className={styles.popoverTitle}>{t("mute.popoverTitle")}</span>
        <span className={styles.popoverHint}>{t("mute.popoverHint")}</span>
      </div>

      <div className={styles.field}>
        <label htmlFor={scopeId} className={styles.filterLabel}>
          {t("mute.scopeLabel")}
        </label>
        <select
          id={scopeId}
          className={`${controls.selectField} ${styles.select}`}
          value={scope}
          disabled={busy}
          onChange={(event) => setScope(event.target.value)}
        >
          <option value={ALL_CAMERAS_VALUE}>{t("mute.allCameras")}</option>
          {allowedCameras.map((camera) => (
            <option key={camera} value={camera}>
              {cameraLabel(camera)}
            </option>
          ))}
        </select>
      </div>

      <div className={styles.field}>
        <span className={styles.filterLabel}>{t("mute.durationLabel")}</span>
        <div className={styles.presetGrid}>
          {MUTE_PRESET_MINUTES.map((minutes) => (
            <button
              key={minutes}
              type="button"
              className={styles.presetButton}
              disabled={busy}
              onClick={() => void submitMute(minutes)}
            >
              {t(`mute.presets.${minutes}`)}
            </button>
          ))}
        </div>
      </div>

      <div className={styles.field}>
        <label htmlFor={customId} className={styles.filterLabel}>
          {t("mute.customLabel")}
        </label>
        <div className={styles.customMuteRow}>
          <input
            id={customId}
            type="number"
            min={MIN_MUTE_MINUTES}
            max={MAX_MUTE_MINUTES}
            step={1}
            className={`${styles.input} ${styles.monoNum}`}
            placeholder={t("mute.customPlaceholder")}
            value={customMinutes}
            disabled={busy}
            aria-invalid={errorMsg ? "true" : undefined}
            aria-describedby={errorMsg ? customErrId : undefined}
            onChange={(event) => {
              setCustomMinutes(event.target.value);
              if (errorMsg) setErrorMsg(null);
            }}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                handleCustomSubmit();
              }
            }}
          />
          <span className={styles.unitLabel}>{t("mute.customUnit")}</span>
          <button
            type="button"
            className={`${controls.button} ${controls.primary} ${styles.compactBtn}`}
            disabled={busy}
            onClick={handleCustomSubmit}
          >
            {busy ? t("mute.applying") : t("mute.applyCustom")}
          </button>
        </div>
        {errorMsg ? (
          <p id={customErrId} className={styles.fieldError} role="alert">
            <CircleAlert size={14} strokeWidth={1.75} aria-hidden />
            <span>{errorMsg}</span>
          </p>
        ) : null}
      </div>
    </div>
  );
}
