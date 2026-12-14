import { Bell, BellOff } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useToast } from "@/components/toastContext";
import { useWebPush } from "@/features/webpush/useWebPush";
import styles from "./Alerts.module.css";

export function WebPushStatusPanel() {
  const { t } = useTranslation(["fv/alerts", "fv/common"]);
  const toast = useToast();
  const push = useWebPush();

  const on = push.state === "subscribed";
  const busy = push.state === "busy" || push.state === "checking";
  const unsupported = !push.support.supported;

  const toggle = async () => {
    if (busy || unsupported) return;
    if (on) {
      const ok = await push.disable();
      if (ok) {
        toast.success(t("fv/common:webpush.disabled"));
      } else {
        toast.error(t("fv/common:webpush.disableFailed"));
      }
      return;
    }

    const result = await push.enable();
    switch (result.status) {
      case "subscribed":
        toast.success(t("fv/common:webpush.enabled"));
        break;
      case "denied":
        toast.error(t("fv/common:webpush.denied"));
        break;
      case "server-disabled":
        toast.error(t("fv/common:webpush.serverDisabled"));
        break;
      default:
        toast.error(t(`fv/common:webpush.failed.${result.step}`));
    }
  };

  const hint = push.support.supported
    ? t(`fv/common:webpush.state.${push.state}`)
    : t(`fv/common:webpush.unsupported.${push.support.reason}`);

  return (
    <div className={styles.webpushPanel} data-testid="webpush-channel-panel">
      <div className={styles.webpushInfo}>
        <span className={styles.webpushTitle}>{t("webpushPanel.title")}</span>
        <span className={styles.webpushHint}>{hint}</span>
      </div>
      <div className={styles.switchWrap}>
        <button
          type="button"
          role="switch"
          aria-checked={on}
          aria-label={t("fv/common:webpush.label")}
          aria-disabled={busy || unsupported || undefined}
          aria-busy={busy || undefined}
          className={styles.switch}
          data-testid="webpush-channel-switch"
          onClick={() => void toggle()}
        />
        {on ? (
          <Bell size={14} strokeWidth={1.75} aria-hidden />
        ) : (
          <BellOff size={14} strokeWidth={1.75} aria-hidden />
        )}
      </div>
    </div>
  );
}
