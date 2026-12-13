/**
 * Page wide banners (DESIGN.md section 6.11). Only the most important one
 * shows: disconnected, then pending restart (admins only, and only while
 * the server reports restart_required), then the phone note. Nothing takes
 * space when none applies.
 */
import { RotateCw, Smartphone, WifiOff } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { apiClient } from "@/api/client";
import { useAuth } from "@/auth/useAuth";
import { Dialog } from "@/components/Dialog";
import controls from "@/components/controls.module.css";
import { useToast } from "@/components/toastContext";
import { useWsConnectionStatus } from "@/kernel/ws/hooks";
import { reconnectWsNow } from "@/kernel/ws/store";
import { useRestartState, type RestartState } from "./adminData";
import {
  dismissPhoneNote,
  isPhoneNoteDismissed,
  isPhoneScreen,
} from "./viewport";
import styles from "./GlobalBanners.module.css";

function safeStorage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

export const PENDING_PREVIEW_COUNT = 3;

export function GlobalBanners() {
  const { t } = useTranslation();
  const status = useWsConnectionStatus();
  const { isAdmin } = useAuth();
  const { data: restart } = useRestartState();
  const [phoneNote, setPhoneNote] = useState(
    () => isPhoneScreen() && !isPhoneNoteDismissed(safeStorage()),
  );

  if (status === "disconnected") {
    return (
      <div className={styles.banner} data-kind="danger" role="alert">
        <WifiOff size={18} strokeWidth={1.75} aria-hidden />
        <p className={styles.text}>
          <strong>{t("banners.offline.title")}</strong>{" "}
          {t("banners.offline.body")}
        </p>
        <button
          type="button"
          className={`${controls.button} ${styles.action}`}
          onClick={() => reconnectWsNow()}
        >
          {t("banners.offline.reconnect")}
        </button>
      </div>
    );
  }

  if (isAdmin && restart?.restart_required === true) {
    return <RestartBanner state={restart} />;
  }

  if (phoneNote) {
    return (
      <div className={styles.banner} data-kind="attention">
        <Smartphone size={18} strokeWidth={1.75} aria-hidden />
        <p className={styles.text}>{t("banners.phone.body")}</p>
        <button
          type="button"
          className={`${controls.button} ${styles.action}`}
          onClick={() => {
            dismissPhoneNote(safeStorage());
            setPhoneNote(false);
          }}
        >
          {t("banners.phone.dismiss")}
        </button>
      </div>
    );
  }

  return null;
}

function RestartBanner({ state }: { state: RestartState }) {
  const { t } = useTranslation();
  const [view, setView] = useState<"none" | "changes" | "confirm">("none");
  const keys = [...new Set(state.pending_changes.map((change) => change.key))];
  const preview = keys
    .slice(0, PENDING_PREVIEW_COUNT)
    .join(t("list.separator"));
  const more = keys.length > PENDING_PREVIEW_COUNT;

  return (
    <>
      <div
        className={styles.banner}
        data-kind="attention"
        role="status"
        data-testid="restart-banner"
      >
        <RotateCw size={18} strokeWidth={1.75} aria-hidden />
        <p className={styles.text}>
          {keys.length > 0 ? (
            <>
              <strong>
                {t("banners.restart.count", { count: keys.length })}
              </strong>{" "}
              <span className="mono">{preview}</span>
              {more ? t("banners.restart.more") : null}
              {state.external_config_modified
                ? ` ${t("banners.restart.alsoExternal")}`
                : null}
            </>
          ) : (
            <strong>{t("banners.restart.external")}</strong>
          )}
        </p>
        <button
          type="button"
          className={`${controls.button} ${styles.action}`}
          onClick={() => setView("changes")}
        >
          {t("banners.restart.view")}
        </button>
        <button
          type="button"
          className={`${controls.button} ${styles.action}`}
          onClick={() => setView("confirm")}
        >
          {t("banners.restart.restartNow")}
        </button>
      </div>

      <PendingChangesDialog
        open={view === "changes"}
        state={state}
        onClose={() => setView("none")}
        onRestart={() => setView("confirm")}
      />
      <RestartConfirmDialog
        open={view === "confirm"}
        onClose={() => setView("none")}
      />
    </>
  );
}

function formatTime(seconds: number | null | undefined, lng: string) {
  if (!seconds) return null;
  return new Intl.DateTimeFormat(lng, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(seconds * 1000));
}

function PendingChangesDialog({
  open,
  state,
  onClose,
  onRestart,
}: {
  open: boolean;
  state: RestartState;
  onClose: () => void;
  onRestart: () => void;
}) {
  const { t, i18n } = useTranslation();
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={t("banners.restart.dialogTitle")}
      footer={
        <>
          <button type="button" className={controls.button} onClick={onClose}>
            {t("actions.close")}
          </button>
          <button
            type="button"
            className={`${controls.button} ${controls.primary}`}
            onClick={onRestart}
          >
            <RotateCw size={16} strokeWidth={1.75} aria-hidden />
            {t("banners.restart.restartNow")}
          </button>
        </>
      }
    >
      <p className={styles.dialogLead}>{t("banners.restart.dialogBody")}</p>
      {state.pending_changes.length > 0 ? (
        <ul className={styles.changes} data-testid="pending-list">
          {state.pending_changes.map((change) => {
            const when = formatTime(change.updated_at, i18n.language);
            return (
              <li key={change.key} className={styles.change}>
                <span className="mono">{change.key}</span>
                <span className={styles.changeMeta}>
                  {[
                    change.updated_by
                      ? t("banners.restart.by", { user: change.updated_by })
                      : null,
                    when,
                  ]
                    .filter(Boolean)
                    .join(t("list.separator"))}
                </span>
              </li>
            );
          })}
        </ul>
      ) : null}
      {state.external_config_modified ? (
        <p className={styles.note} data-testid="external-note">
          {t("banners.restart.externalDetail")}
        </p>
      ) : null}
    </Dialog>
  );
}

function RestartConfirmDialog({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const { allowedCameras } = useAuth();
  const toast = useToast();
  const [busy, setBusy] = useState(false);

  const restart = async () => {
    if (busy) return;
    setBusy(true);
    try {
      await apiClient.post("restart");
    } catch {
      setBusy(false);
      toast.error(t("banners.restart.failed"));
      return;
    }
    setBusy(false);
    onClose();
    toast.info(t("banners.restart.started"));
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      size="confirm"
      title={t("banners.restart.confirmTitle")}
      footer={
        <>
          <button
            type="button"
            className={controls.button}
            data-autofocus
            onClick={onClose}
          >
            {t("actions.cancel")}
          </button>
          <button
            type="button"
            className={`${controls.button} ${controls.danger}`}
            aria-busy={busy || undefined}
            aria-disabled={busy || undefined}
            data-testid="confirm-restart"
            onClick={() => void restart()}
          >
            {busy ? t("banners.restart.restarting") : t("actions.restart")}
          </button>
        </>
      }
    >
      <p>
        {t("banners.restart.confirmBody", { count: allowedCameras.length })}
      </p>
    </Dialog>
  );
}
