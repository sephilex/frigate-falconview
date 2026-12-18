/**
 * "Organize Cameras" dialog: reorder cameras, edit display names (admin),
 * save locally to localStorage, or write ui.order + friendly_name back to the
 * server via PUT /api/config/set (requires_restart: 0).
 */
import { ArrowDown, ArrowUp, ArrowUpToLine } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useSWRConfig } from "swr";
import { apiClient } from "@/api/client";
import { CONFIG_KEY } from "@/auth/AuthProvider";
import { Dialog } from "@/components/Dialog";
import controls from "@/components/controls.module.css";
import { useToast } from "@/components/toastContext";
import styles from "./LiveWallView.module.css";

type OrganizeCamerasDialogProps = {
  open: boolean;
  cameras: readonly string[];
  cameraLabel: (camera: string) => string;
  isAdmin: boolean;
  onClose: () => void;
  onSaveLocalOrder: (nextOrder: string[]) => void;
};

export function OrganizeCamerasDialog({
  open,
  cameras,
  cameraLabel,
  isAdmin,
  onClose,
  onSaveLocalOrder,
}: OrganizeCamerasDialogProps) {
  const { t } = useTranslation(["fv/live", "fv/common"]);
  const { mutate } = useSWRConfig();
  const toast = useToast();

  const [order, setOrder] = useState<string[]>([...cameras]);
  const [names, setNames] = useState<Record<string, string>>({});
  const [syncToServer, setSyncToServer] = useState(false);
  const [saving, setSaving] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const rowMoveRef = useRef<Record<string, HTMLButtonElement | null>>({});
  // Keys to try, in order, once the reordered rows commit: a button that the
  // move just disabled (top of the list) cannot take focus, which would drop
  // keyboard focus to <body>.
  const pendingFocusRef = useRef<string[] | null>(null);
  useEffect(() => {
    const keys = pendingFocusRef.current;
    if (!keys) return;
    pendingFocusRef.current = null;
    const target = keys
      .map((key) => rowMoveRef.current[key])
      .find((el) => el && !el.disabled);
    target?.focus();
  }, [order]);

  const initialSnapshot = useMemo(() => {
    const initialNames: Record<string, string> = {};
    for (const id of cameras) {
      initialNames[id] = cameraLabel(id);
    }
    return {
      order: [...cameras],
      names: initialNames,
      signature: JSON.stringify([cameras, initialNames]),
    };
  }, [cameras, cameraLabel]);

  useEffect(() => {
    if (!open) return;
    setOrder(initialSnapshot.order);
    setNames(initialSnapshot.names);
    setSyncToServer(false);
    setSaving(false);
    setErrorMsg(null);
  }, [open, initialSnapshot]);

  const isDirty =
    JSON.stringify([order, names]) !== initialSnapshot.signature ||
    syncToServer;

  const requestClose = () => {
    if (saving) return;
    if (isDirty && !window.confirm(t("organize.discardConfirm"))) {
      return;
    }
    onClose();
  };

  const moveItem = (cameraId: string, delta: -1 | 1) => {
    const index = order.indexOf(cameraId);
    const nextIndex = index + delta;
    if (index < 0 || nextIndex < 0 || nextIndex >= order.length) return;
    const next = [...order];
    [next[index], next[nextIndex]] = [next[nextIndex], next[index]];
    setOrder(next);
    setErrorMsg(null);
    pendingFocusRef.current = [`${cameraId}:${delta}`, `${cameraId}:${-delta}`];
  };

  const moveToTop = (cameraId: string) => {
    const index = order.indexOf(cameraId);
    if (index <= 0) return;
    const next = [
      cameraId,
      ...order.slice(0, index),
      ...order.slice(index + 1),
    ];
    setOrder(next);
    setErrorMsg(null);
    // The row is now first, so its "top" and "up" buttons are disabled.
    pendingFocusRef.current = [`${cameraId}:1`];
  };

  const handleSave = async () => {
    if (saving) return;
    if (isAdmin) {
      const blank = order.find((id) => !(names[id] ?? "").trim());
      if (blank) {
        setErrorMsg(t("organize.emptyNameError"));
        return;
      }
    }
    setErrorMsg(null);
    setSaving(true);

    if (isAdmin && syncToServer) {
      const cameraUpdates: Record<
        string,
        { ui: { order: number }; friendly_name?: string }
      > = {};
      order.forEach((id, idx) => {
        const trimmed = (names[id] ?? "").trim();
        cameraUpdates[id] = {
          ui: { order: idx },
          ...(trimmed !== id ? { friendly_name: trimmed } : {}),
        };
      });

      try {
        await apiClient.put("config/set", {
          requires_restart: 0,
          config_data: {
            cameras: cameraUpdates,
          },
        });
        await mutate(CONFIG_KEY);
      } catch {
        setSaving(false);
        setErrorMsg(t("organize.saveFailed"));
        toast.error(t("organize.saveFailed"));
        return;
      }
    }

    onSaveLocalOrder(order);
    setSaving(false);
    toast.success(
      isAdmin && syncToServer
        ? t("organize.savedServer")
        : t("organize.savedLocal"),
    );
    onClose();
  };

  return (
    <Dialog
      open={open}
      title={t("organize.title")}
      onClose={requestClose}
      footer={
        <>
          <button
            type="button"
            className={controls.button}
            onClick={requestClose}
            aria-disabled={saving || undefined}
          >
            {t("fv/common:actions.cancel")}
          </button>
          <button
            type="button"
            className={`${controls.button} ${controls.primary}`}
            aria-busy={saving || undefined}
            aria-disabled={saving || undefined}
            onClick={() => void handleSave()}
          >
            {t("organize.save")}
          </button>
        </>
      }
    >
      <p className={styles.dialogDescription}>
        {isAdmin
          ? t("organize.descriptionAdmin")
          : t("organize.descriptionViewer")}
      </p>

      <ol className={styles.organizeList}>
        {order.map((id, index) => {
          const display = names[id] ?? id;
          return (
            <li key={id} className={styles.organizeRow}>
              <span className={`mono ${styles.organizeIndex}`}>
                {index + 1}
              </span>
              {isAdmin ? (
                <input
                  type="text"
                  className={styles.organizeInput}
                  aria-label={t("organize.friendlyNameAria", {
                    name: cameraLabel(id),
                  })}
                  value={display}
                  onChange={(event) => {
                    const value = event.target.value;
                    setNames((prev) => ({ ...prev, [id]: value }));
                    setErrorMsg(null);
                  }}
                />
              ) : (
                <span className={styles.organizeName}>{display}</span>
              )}
              <div className={styles.organizeActions}>
                <button
                  ref={(el) => {
                    rowMoveRef.current[`${id}:top`] = el;
                  }}
                  type="button"
                  className={styles.iconAction}
                  aria-label={t("organize.moveToTop", { name: display })}
                  title={t("organize.moveToTop", { name: display })}
                  disabled={index === 0 || saving}
                  onClick={() => moveToTop(id)}
                >
                  <ArrowUpToLine size={16} strokeWidth={1.75} aria-hidden />
                </button>
                <button
                  ref={(el) => {
                    rowMoveRef.current[`${id}:-1`] = el;
                  }}
                  type="button"
                  className={styles.iconAction}
                  aria-label={t("organize.moveUp", { name: display })}
                  disabled={index === 0 || saving}
                  onClick={() => moveItem(id, -1)}
                >
                  <ArrowUp size={16} strokeWidth={1.75} aria-hidden />
                </button>
                <button
                  ref={(el) => {
                    rowMoveRef.current[`${id}:1`] = el;
                  }}
                  type="button"
                  className={styles.iconAction}
                  aria-label={t("organize.moveDown", { name: display })}
                  disabled={index === order.length - 1 || saving}
                  onClick={() => moveItem(id, 1)}
                >
                  <ArrowDown size={16} strokeWidth={1.75} aria-hidden />
                </button>
              </div>
            </li>
          );
        })}
      </ol>

      {isAdmin ? (
        <label className={styles.syncCheckboxRow}>
          <input
            type="checkbox"
            checked={syncToServer}
            onChange={(event) => setSyncToServer(event.target.checked)}
          />
          <span>{t("organize.syncToServer")}</span>
        </label>
      ) : null}

      {errorMsg ? (
        <p className={styles.dialogError} role="alert">
          {errorMsg}
        </p>
      ) : null}
    </Dialog>
  );
}
