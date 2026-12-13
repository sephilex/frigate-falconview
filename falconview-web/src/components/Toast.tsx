/**
 * Toast region: at most 3 toasts, bottom right. Success and info close after
 * 4 seconds (10 seconds when carrying an action), errors stay until dismissed,
 * and timers pause while the region is hovered or focused. Errors are announced
 * through role="alert", the rest through role="status".
 */
import { CircleAlert, CircleCheck, Info, X } from "lucide-react";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import controls from "./controls.module.css";
import {
  ToastContext,
  type ToastAction,
  type ToastApi,
  type ToastKind,
  type ToastOptions,
} from "./toastContext";
import styles from "./Toast.module.css";

type Toast = {
  id: number;
  kind: ToastKind;
  message: string;
  action?: ToastAction;
};

export const TOAST_LIMIT = 3;
export const TOAST_DURATION_MS = 4000;
export const TOAST_ACTION_DURATION_MS = 10000;

const ICONS = { success: CircleCheck, info: Info, error: CircleAlert };

export function ToastProvider({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [paused, setPaused] = useState(false);
  const nextId = useRef(0);

  const dismiss = useCallback((id: number) => {
    setToasts((list) => list.filter((toast) => toast.id !== id));
  }, []);

  const show = useCallback(
    (kind: ToastKind, message: string, options?: ToastOptions) => {
      const id = nextId.current++;
      setToasts((list) =>
        [...list, { id, kind, message, action: options?.action }].slice(
          -TOAST_LIMIT,
        ),
      );
    },
    [],
  );

  const api = useMemo<ToastApi>(
    () => ({
      show,
      success: (message, options) => show("success", message, options),
      info: (message, options) => show("info", message, options),
      error: (message, options) => show("error", message, options),
    }),
    [show],
  );

  // one timer for the oldest transient toast keeps the order predictable
  const oldestTransient = toasts.find((toast) => toast.kind !== "error");
  useEffect(() => {
    if (!oldestTransient || paused) return;
    const delay = oldestTransient.action
      ? TOAST_ACTION_DURATION_MS
      : TOAST_DURATION_MS;
    const timer = setTimeout(() => dismiss(oldestTransient.id), delay);
    return () => clearTimeout(timer);
  }, [oldestTransient, paused, dismiss]);

  const render = (kind: "polite" | "alert") =>
    toasts
      .filter((toast) => (toast.kind === "error") === (kind === "alert"))
      .map((toast) => {
        const Icon = ICONS[toast.kind];
        return (
          <div key={toast.id} className={styles.toast} data-kind={toast.kind}>
            <Icon size={16} strokeWidth={1.75} aria-hidden />
            <span className={styles.message}>{toast.message}</span>
            {toast.action ? (
              toast.action.to ? (
                <Link
                  to={toast.action.to}
                  className={`${controls.button} ${styles.action}`}
                  onClick={() => {
                    toast.action?.onClick?.();
                    dismiss(toast.id);
                  }}
                >
                  {toast.action.label}
                </Link>
              ) : (
                <button
                  type="button"
                  className={`${controls.button} ${styles.action}`}
                  onClick={() => {
                    toast.action?.onClick?.();
                    dismiss(toast.id);
                  }}
                >
                  {toast.action.label}
                </button>
              )
            ) : null}
            <button
              type="button"
              className={styles.close}
              aria-label={t("actions.dismiss")}
              title={t("actions.dismiss")}
              onClick={() => dismiss(toast.id)}
            >
              <X size={16} strokeWidth={1.75} aria-hidden />
            </button>
          </div>
        );
      });

  return (
    <ToastContext.Provider value={api}>
      {children}
      <div
        className={styles.region}
        onMouseEnter={() => setPaused(true)}
        onMouseLeave={() => setPaused(false)}
        onFocus={() => setPaused(true)}
        onBlur={() => setPaused(false)}
      >
        <div role="status" aria-live="polite" className={styles.stack}>
          {render("polite")}
        </div>
        <div role="alert" className={styles.stack}>
          {render("alert")}
        </div>
      </div>
    </ToastContext.Provider>
  );
}
