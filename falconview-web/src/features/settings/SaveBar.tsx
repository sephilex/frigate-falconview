/**
 * Unified sticky bottom Save Bar + Diff Preview Dialog (DESIGN.md section 6.7).
 * Groups dirty changes into Immediate, Brief Camera Reconnect, and Restart
 * batches, handles 503 lock contention & partial failures, and provides Undo.
 */
import { CircleAlert } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import controls from "@/components/controls.module.css";
import { Dialog } from "@/components/Dialog";
import { formatReadableValue } from "./configOps";
import { EffectBadge } from "./EffectBadge";
import { summarizeEffects } from "./effectMeta";
import type { PendingPatch } from "./types";
import styles from "./Settings.module.css";

type SaveBarProps = {
  patches: PendingPatch[];
  saving: boolean;
  lockContention503: boolean;
  cameraLabel: (slug: string) => string;
  onDiscard: () => void;
  onSave: () => Promise<void>;
};

export function SaveBar({
  patches,
  saving,
  lockContention503,
  cameraLabel,
  onDiscard,
  onSave,
}: SaveBarProps) {
  const { t } = useTranslation(["fv/settings", "fv/common"]);
  const [diffOpen, setDiffOpen] = useState(false);

  if (patches.length === 0) return null;

  const summary = summarizeEffects(patches.map((p) => p.path));
  const reconnectNames = summary.reconnectCameras
    .map((cam) => cameraLabel(cam))
    .join(", ");

  return (
    <div className={styles.saveBarWrap} data-testid="settings-save-bar">
      {lockContention503 ? (
        <div
          className={styles.notice}
          data-kind="attention"
          role="alert"
          style={{ marginBlockEnd: "var(--space-2)" }}
        >
          <CircleAlert size={16} strokeWidth={1.75} aria-hidden />
          <span>{t("saveBar.lockContention")}</span>
        </div>
      ) : null}

      <div className={styles.saveBar}>
        <div className={styles.saveInfo}>
          <strong>
            {t("saveBar.pendingCount", { count: patches.length })}
          </strong>
          {reconnectNames ? (
            <span className={styles.metaText}>
              {t("saveBar.reconnectCameras", { cameras: reconnectNames })}
            </span>
          ) : summary.heaviest === "reconnect" ? (
            <span className={styles.metaText}>
              {t("saveBar.reconnectAllCameras")}
            </span>
          ) : null}
        </div>

        <div className={styles.saveActions}>
          <button
            type="button"
            className={controls.button}
            onClick={() => setDiffOpen(true)}
          >
            {t("saveBar.viewDiff")}
          </button>
          <button
            type="button"
            className={controls.button}
            disabled={saving}
            onClick={onDiscard}
          >
            {t("saveBar.discard")}
          </button>
          <button
            type="button"
            className={`${controls.button} ${controls.primary}`}
            aria-busy={saving || undefined}
            disabled={saving}
            data-testid="settings-save-btn"
            onClick={() => void onSave()}
          >
            {saving ? t("saveBar.saving") : t("saveBar.save")}
          </button>
        </div>
      </div>

      <Dialog
        open={diffOpen}
        onClose={() => setDiffOpen(false)}
        title={t("saveBar.diffTitle")}
        className={styles.wideDialog}
        footer={
          <>
            <button
              type="button"
              className={controls.button}
              onClick={() => setDiffOpen(false)}
            >
              {t("fv/common:actions.close")}
            </button>
            <button
              type="button"
              className={`${controls.button} ${controls.primary}`}
              disabled={saving}
              onClick={() => {
                setDiffOpen(false);
                void onSave();
              }}
            >
              {t("saveBar.save")}
            </button>
          </>
        }
      >
        <p
          className={styles.metaText}
          style={{ marginBlockEnd: "var(--space-3)" }}
        >
          {t("saveBar.diffLead")}
        </p>
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>{t("saveBar.diffPath")}</th>
                <th>{t("saveBar.diffBefore")}</th>
                <th>{t("saveBar.diffAfter")}</th>
                <th>{t("saveBar.diffEffect")}</th>
              </tr>
            </thead>
            <tbody>
              {patches.map((patch) => (
                <tr key={patch.path}>
                  <td className="mono">{patch.path}</td>
                  <td className="mono">
                    {formatReadableValue(patch.previousValue)}
                  </td>
                  <td className="mono">
                    {formatReadableValue(patch.nextValue)}
                  </td>
                  <td>
                    <EffectBadge
                      path={patch.path}
                      tier={
                        patch.explicitRequiresRestart === true
                          ? "restart"
                          : patch.explicitRequiresRestart === false
                            ? "immediate"
                            : undefined
                      }
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Dialog>
    </div>
  );
}
