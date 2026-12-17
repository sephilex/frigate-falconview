/**
 * Native <dialog> wrapper (DESIGN.md section 6.10): modal, labelled by its
 * title, always with a visible close button, light dismiss on the backdrop
 * (closedby="any" is not in Safari yet, so it is handled here), and focus
 * returns to the control that opened it.
 */
import { X } from "lucide-react";
import { useEffect, useId, useRef, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { closeDialogElement, openDialogElement } from "./dialogElement";
import styles from "./Dialog.module.css";

type DialogProps = {
  open: boolean;
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  size?: "confirm" | "form" | "palette";
  /** hides the visible title (the palette labels itself with its input) */
  hideTitle?: boolean;
  /** omits the dialog header so the child can render its own inline close button */
  headerless?: boolean;
  className?: string;
  /** element focused after opening; defaults to the first focusable one */
  initialFocus?: () => HTMLElement | null | undefined;
};

export function Dialog({
  open,
  title,
  onClose,
  children,
  footer,
  size = "form",
  hideTitle = false,
  headerless = false,
  className,
  initialFocus,
}: DialogProps) {
  const { t } = useTranslation();
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const onCloseRef = useRef(onClose);
  const initialFocusRef = useRef(initialFocus);
  useEffect(() => {
    onCloseRef.current = onClose;
    initialFocusRef.current = initialFocus;
  });

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog || !open) return;
    const opener =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    openDialogElement(dialog);
    const target =
      initialFocusRef.current?.() ??
      dialog.querySelector<HTMLElement>("[data-autofocus]") ??
      dialog.querySelector<HTMLElement>(
        "input, select, textarea, button:not([data-close])",
      );
    target?.focus();
    return () => {
      if (dialog.open) closeDialogElement(dialog);
      // the opener may have been replaced while the dialog was open
      if (opener?.isConnected) opener.focus();
    };
  }, [open]);

  if (!open) return null;

  return (
    <dialog
      ref={ref}
      className={`${styles.dialog} ${className ?? ""}`}
      data-size={size}
      data-headerless={headerless ? "true" : undefined}
      aria-labelledby={titleId}
      onCancel={(event) => {
        event.preventDefault();
        onCloseRef.current();
      }}
      onClick={(event) => {
        // a click on the ::backdrop targets the dialog element itself
        if (event.target === event.currentTarget) onCloseRef.current();
      }}
    >
      <div className={styles.inner}>
        {headerless ? (
          <h2 id={titleId} className="sr">
            {title}
          </h2>
        ) : (
          <header className={styles.header}>
            <h2 id={titleId} className={hideTitle ? "sr" : styles.title}>
              {title}
            </h2>
            <button
              type="button"
              className={styles.close}
              data-close
              aria-label={t("actions.close")}
              title={t("actions.close")}
              onClick={() => onCloseRef.current()}
            >
              <X size={18} strokeWidth={1.75} aria-hidden />
            </button>
          </header>
        )}
        <div className={styles.body}>{children}</div>
        {footer ? <footer className={styles.footer}>{footer}</footer> : null}
      </div>
    </dialog>
  );
}
