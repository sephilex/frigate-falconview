/**
 * Account menu (DESIGN.md section 7.8), the same for every role: user and
 * role, theme, language, this device's WebPush subscription, the probe, the
 * classic UI and sign out. Sign out is hidden under Home Assistant Ingress
 * (Home Assistant owns the session) and when the server requires no login.
 */
import {
  Activity,
  Bell,
  BellOff,
  LogOut,
  Undo2,
  UserRound,
} from "lucide-react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { isHaIngress } from "@/api/baseUrl";
import { logout, showsLogout } from "@/auth/logout";
import { useAuth } from "@/auth/useAuth";
import { Popover } from "@/components/Popover";
import { Segmented } from "@/components/Segmented";
import { SwitchTrack } from "@/components/Switch";
import { useToast } from "@/components/toastContext";
import { useWebPush } from "@/features/webpush/useWebPush";
import {
  currentLanguage,
  FV_LANGUAGES,
  setLanguage,
  type FvLanguage,
} from "@/i18n";
import { THEME_PREFERENCES, type ThemePreference } from "@/state/theme";
import { useUiStore } from "@/state/uiStore";
import { switchToClassic } from "./classicUi";
import styles from "./Topbar.module.css";

export function AccountMenu() {
  const { t, i18n } = useTranslation();
  const auth = useAuth();

  return (
    <Popover
      label={t("account.label")}
      panelLabel={t("account.label")}
      triggerClassName={styles.iconButton}
      trigger={<UserRound size={18} strokeWidth={1.75} aria-hidden />}
    >
      {(close) => (
        <AccountPanel
          close={close}
          language={currentLanguage(i18n.resolvedLanguage ?? i18n.language)}
          username={auth.user?.username ?? null}
          role={auth.user?.role ?? null}
          isAdmin={auth.isAdmin}
          canLogout={showsLogout(auth.isAuthenticated)}
        />
      )}
    </Popover>
  );
}

type AccountPanelProps = {
  close: () => void;
  language: FvLanguage;
  username: string | null;
  role: string | null;
  isAdmin: boolean;
  canLogout: boolean;
};

function AccountPanel({
  close,
  language,
  username,
  role,
  isAdmin,
  canLogout,
}: AccountPanelProps) {
  const { t } = useTranslation();
  const theme = useUiStore((s) => s.theme);
  const resolved = useUiStore((s) => s.resolvedScheme);
  const setTheme = useUiStore((s) => s.setTheme);

  return (
    <>
      <div className={styles.accountHead}>
        <span className={styles.accountName} data-testid="account-user">
          {username ?? t("account.noAuth")}
        </span>
        <span className={styles.accountRole}>
          {role
            ? t("account.role", { role })
            : isHaIngress()
              ? t("account.ingress")
              : t("account.noAuthHint")}
        </span>
      </div>

      <div className={styles.menuSection}>
        <Segmented<ThemePreference>
          legend={t("theme.legend")}
          value={theme}
          block
          options={THEME_PREFERENCES.map((value) => ({
            value,
            label: t(`theme.${value}`),
          }))}
          onChange={setTheme}
        />
        <p className={styles.menuHint}>
          {t("theme.currentScheme", { scheme: t(`theme.scheme.${resolved}`) })}
        </p>
      </div>

      <div className={styles.menuSection}>
        <Segmented<FvLanguage>
          legend={t("language.legend")}
          value={language}
          block
          options={FV_LANGUAGES.map((value) => ({
            value,
            label: t(`language.${value}`),
          }))}
          onChange={(value) => void setLanguage(value)}
        />
      </div>

      <WebPushRow />

      <div className={styles.menuSection}>
        {isAdmin ? (
          <Link to="/probe" className={styles.menuItem} onClick={close}>
            <Activity size={16} strokeWidth={1.75} aria-hidden />
            <span className={styles.grow}>{t("actions.openProbe")}</span>
          </Link>
        ) : null}
        <button
          type="button"
          className={styles.menuItem}
          onClick={() => switchToClassic()}
        >
          <Undo2 size={16} strokeWidth={1.75} aria-hidden />
          <span className={styles.grow}>{t("actions.switchToClassic")}</span>
        </button>
        {canLogout ? (
          <button
            type="button"
            className={styles.menuItem}
            data-testid="logout"
            onClick={() => void logout()}
          >
            <LogOut size={16} strokeWidth={1.75} aria-hidden />
            <span className={styles.grow}>{t("account.logout")}</span>
          </button>
        ) : null}
      </div>
    </>
  );
}

function WebPushRow() {
  const { t } = useTranslation();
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
        toast.success(t("webpush.disabled"));
      } else {
        toast.error(t("webpush.disableFailed"));
      }
      return;
    }
    const result = await push.enable();
    switch (result.status) {
      case "subscribed":
        toast.success(t("webpush.enabled"));
        break;
      case "denied":
        toast.error(t("webpush.denied"));
        break;
      case "server-disabled":
        toast.error(t("webpush.serverDisabled"));
        break;
      default:
        toast.error(t(`webpush.failed.${result.step}`));
    }
  };

  const hint = push.support.supported
    ? t(`webpush.state.${push.state}`)
    : t(`webpush.unsupported.${push.support.reason}`);

  return (
    <div className={styles.menuSection}>
      <button
        type="button"
        role="switch"
        aria-checked={on}
        aria-disabled={busy || unsupported || undefined}
        aria-busy={busy || undefined}
        aria-describedby="fv-webpush-hint"
        className={styles.menuItem}
        data-testid="webpush-toggle"
        onClick={() => void toggle()}
      >
        {on ? (
          <Bell size={16} strokeWidth={1.75} aria-hidden />
        ) : (
          <BellOff size={16} strokeWidth={1.75} aria-hidden />
        )}
        <span className={styles.grow}>{t("webpush.label")}</span>
        <SwitchTrack checked={on} size="sm" />
      </button>
      <p id="fv-webpush-hint" className={styles.menuHint}>
        {hint}
      </p>
    </div>
  );
}
