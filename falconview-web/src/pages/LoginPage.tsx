/**
 * Standalone sign-in page (/fv/login, DESIGN.md sections 6.1, 7.1, 7.7, 7.8):
 * single-column form usable at 390px and desktop; displays no cameras, no
 * sidebar, and opens no WebSocket.
 */
import { CircleAlert, ExternalLink, Eye, EyeOff, Info } from "lucide-react";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { resolvePostLoginUrl } from "@/api/authRedirect";
import { getBasePath } from "@/api/baseUrl";
import { apiClient } from "@/api/client";
import { httpStatus } from "@/api/errors";
import { pageNavigation } from "@/api/navigation";
import controls from "@/components/controls.module.css";
import { currentLanguage, FV_LANGUAGES, setLanguage } from "@/i18n";
import { applyViewport, isPhoneScreen } from "@/shell/viewport";
import { watchSystemScheme } from "@/state/theme";
import { useUiStore } from "@/state/uiStore";
import styles from "./LoginPage.module.css";

const ONBOARDING_DOC_URL =
  "https://docs.frigate.video/configuration/authentication#onboarding";

type FirstTimeLoginResponse = {
  admin_first_time_login?: boolean;
};

export default function LoginPage() {
  const { t, i18n } = useTranslation();
  const scheme = useUiStore((s) => s.resolvedScheme);
  const setSystemDark = useUiStore((s) => s.setSystemDark);
  const activeLanguage = currentLanguage(
    i18n.resolvedLanguage ?? i18n.language,
  );

  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [usernameError, setUsernameError] = useState<string | null>(null);
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [authDisabled, setAuthDisabled] = useState(false);
  const [firstTimeLogin, setFirstTimeLogin] = useState(false);

  const userRef = useRef<HTMLInputElement>(null);
  const passRef = useRef<HTMLInputElement>(null);

  useEffect(() => watchSystemScheme(window, setSystemDark), [setSystemDark]);

  useEffect(() => {
    applyViewport(document, isPhoneScreen(), true);
  }, []);

  useEffect(() => {
    document.title = `${t("login.title")} | ${t("brand")}`;
  }, [t]);

  useEffect(() => {
    let active = true;
    apiClient
      .get<FirstTimeLoginResponse>("auth/first_time_login")
      .then((res) => {
        if (active && res.data?.admin_first_time_login === true) {
          setFirstTimeLogin(true);
        }
      })
      .catch(() => {
        // Optional onboarding hint; never block sign-in if unavailable.
      });
    return () => {
      active = false;
    };
  }, []);

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (submitting) return;

    const trimmedUser = username.trim();
    const nextUserError = trimmedUser
      ? null
      : t("login.errors.usernameRequired");
    const nextPassError = password ? null : t("login.errors.passwordRequired");
    setUsernameError(nextUserError);
    setPasswordError(nextPassError);
    setFormError(null);
    setAuthDisabled(false);

    if (nextUserError) {
      userRef.current?.focus();
      return;
    }
    if (nextPassError) {
      passRef.current?.focus();
      return;
    }

    setSubmitting(true);
    try {
      await apiClient.post("login", {
        user: trimmedUser,
        password,
      });
      pageNavigation.assign(resolvePostLoginUrl(window.location.search));
    } catch (err) {
      setSubmitting(false);
      const code = httpStatus(err);
      if (code === 401) {
        setPassword("");
        setFormError(t("login.errors.invalidCredentials"));
        passRef.current?.focus();
      } else if (code === 429) {
        setPassword("");
        setFormError(t("login.errors.rateLimited"));
        passRef.current?.focus();
      } else if (code === 404) {
        setAuthDisabled(true);
        setFormError(t("login.errors.authDisabled"));
      } else {
        setFormError(t("login.errors.unreachable"));
      }
    }
  };

  return (
    <main className={styles.page} data-testid="login-page">
      <div className={styles.box}>
        <header className={styles.head}>
          <img
            src={`${getBasePath()}fv/assets/${scheme === "dark" ? "falcon-dark" : "falcon"}.png`}
            alt=""
            width={72}
            height={72}
            className={styles.logo}
          />
          <h1>{t("login.title")}</h1>
        </header>

        <form
          className={styles.panel}
          onSubmit={(e) => void handleSubmit(e)}
          noValidate
        >
          <div className={styles.field}>
            <label htmlFor="fv-login-user" className={styles.label}>
              {t("login.username")}
            </label>
            <input
              ref={userRef}
              id="fv-login-user"
              name="user"
              type="text"
              className={styles.input}
              autoComplete="username"
              autoCapitalize="off"
              autoCorrect="off"
              spellCheck={false}
              autoFocus
              aria-invalid={usernameError ? true : undefined}
              value={username}
              onChange={(e) => {
                setUsername(e.target.value);
                if (usernameError) setUsernameError(null);
              }}
            />
            {usernameError ? (
              <div className={styles.fieldError} role="alert">
                {usernameError}
              </div>
            ) : null}
          </div>

          <div className={styles.field}>
            <label htmlFor="fv-login-password" className={styles.label}>
              {t("login.password")}
            </label>
            <div className={styles.passwordWrap}>
              <input
                ref={passRef}
                id="fv-login-password"
                name="password"
                type={showPassword ? "text" : "password"}
                className={`${styles.input} ${styles.passwordInput}`}
                autoComplete="current-password"
                aria-invalid={passwordError ? true : undefined}
                value={password}
                onChange={(e) => {
                  setPassword(e.target.value);
                  if (passwordError) setPasswordError(null);
                }}
              />
              <button
                type="button"
                className={styles.eyeButton}
                aria-label={
                  showPassword
                    ? t("login.hidePassword")
                    : t("login.showPassword")
                }
                aria-pressed={showPassword}
                onClick={() => setShowPassword((v) => !v)}
              >
                {showPassword ? (
                  <EyeOff size={16} strokeWidth={1.75} aria-hidden />
                ) : (
                  <Eye size={16} strokeWidth={1.75} aria-hidden />
                )}
              </button>
            </div>
            {passwordError ? (
              <div className={styles.fieldError} role="alert">
                {passwordError}
              </div>
            ) : null}
          </div>

          {formError ? (
            <div
              className={styles.alert}
              role="alert"
              data-testid="login-form-error"
            >
              <CircleAlert size={18} strokeWidth={1.75} aria-hidden />
              <div className={styles.alertBody}>
                <span>{formError}</span>
                {authDisabled ? (
                  <a
                    href={`${getBasePath()}fv/`}
                    className={styles.openAppLink}
                  >
                    {t("login.openApp")}
                  </a>
                ) : null}
              </div>
            </div>
          ) : null}

          <button
            type="submit"
            disabled={submitting}
            aria-busy={submitting || undefined}
            className={`${controls.button} ${controls.primary} ${styles.submit}`}
          >
            {submitting ? t("login.signingIn") : t("login.submit")}
          </button>
        </form>

        {firstTimeLogin ? (
          <aside className={styles.note} data-testid="first-time-login-note">
            <Info size={18} strokeWidth={1.75} aria-hidden />
            <div className={styles.noteBody}>
              <p className={styles.noteTitle}>{t("login.firstTimeTitle")}</p>
              <p>{t("login.firstTimeNote")}</p>
              <a
                href={ONBOARDING_DOC_URL}
                target="_blank"
                rel="noopener noreferrer"
                className={styles.docLink}
              >
                {t("login.firstTimeDocs")}
                <ExternalLink size={14} strokeWidth={1.75} aria-hidden />
              </a>
            </div>
          </aside>
        ) : null}

        <div className={styles.langRow} aria-label={t("language.legend")}>
          {FV_LANGUAGES.map((lng) => (
            <button
              key={lng}
              type="button"
              className={styles.langButton}
              aria-pressed={activeLanguage === lng}
              onClick={() => void setLanguage(lng)}
            >
              {t(`language.${lng}`)}
            </button>
          ))}
        </div>
      </div>
    </main>
  );
}
