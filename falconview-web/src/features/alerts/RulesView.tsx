import {
  BellRing,
  CircleAlert,
  Copy,
  Layers,
  Pencil,
  Plus,
  Route,
  ScanSearch,
  Trash2,
} from "lucide-react";
import { useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { httpStatus } from "@/api/errors";
import { useAuth } from "@/auth/useAuth";
import { Dialog } from "@/components/Dialog";
import { LoadingState } from "@/components/LoadingState";
import controls from "@/components/controls.module.css";
import { useToast } from "@/components/toastContext";
import {
  deleteRule,
  extractApiErrorMessage,
  updateRule,
  useChannels,
  useRules,
} from "./api";
import { ChannelIcon } from "./ChannelIcon";
import { ALL_DAYS, WEEKDAY_DAYS, WEEKEND_DAYS } from "./constants";
import { RuleDialog, type RuleDialogMode } from "./RuleDialog";
import type { NotifyChannel, NotifyRule, RuleSeverity } from "./types";
import styles from "./Alerts.module.css";

type RulesViewProps = {
  dialogOpen: boolean;
  dialogMode: RuleDialogMode;
  editingRule: NotifyRule | null;
  onOpenCreate: () => void;
  onOpenEdit: (rule: NotifyRule) => void;
  onOpenDuplicate: (rule: NotifyRule) => void;
  onCloseDialog: () => void;
};

function severityTone(severity: RuleSeverity): "alert" | "info" | "accent" {
  switch (severity) {
    case "alert":
      return "alert";
    case "detection":
      return "info";
    case "all":
      return "accent";
  }
}

export function RulesView({
  dialogOpen,
  dialogMode,
  editingRule,
  onOpenCreate,
  onOpenEdit,
  onOpenDuplicate,
  onCloseDialog,
}: RulesViewProps) {
  const { t } = useTranslation(["fv/alerts", "fv/common"]);
  const { cameraLabel } = useAuth();
  const toast = useToast();

  const { data: rules, error, isLoading, mutate: mutateRules } = useRules();
  const { data: channels } = useChannels();

  const [togglingMap, setTogglingMap] = useState<Record<string, boolean>>({});
  const [deletingTarget, setDeletingTarget] = useState<NotifyRule | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const cancelDeleteRef = useRef<HTMLButtonElement>(null);

  const channelMap = useMemo(() => {
    const map = new Map<string, NotifyChannel>();
    for (const ch of channels ?? []) {
      map.set(ch.id, ch);
    }
    return map;
  }, [channels]);

  const formatDaysSummary = (days: readonly number[]): string => {
    const sorted = ALL_DAYS.filter((day) => days.includes(day));
    if (sorted.length === 7) return t("rules.daysEveryDay");
    if (
      sorted.length === WEEKDAY_DAYS.length &&
      WEEKDAY_DAYS.every((d) => sorted.includes(d))
    ) {
      return t("rules.daysWeekdays");
    }
    if (
      sorted.length === WEEKEND_DAYS.length &&
      WEEKEND_DAYS.every((d) => sorted.includes(d))
    ) {
      return t("rules.daysWeekends");
    }
    return sorted
      .map((day) => t(`rules.days.${day}`))
      .join(t("fv/common:list.separator"));
  };

  const handleToggle = async (rule: NotifyRule) => {
    if (rule.id in togglingMap) return;
    const nextEnabled = !rule.enabled;
    setTogglingMap((prev) => ({ ...prev, [rule.id]: nextEnabled }));
    try {
      const updated = await updateRule(rule.id, { enabled: nextEnabled });
      await mutateRules(
        (prev) =>
          prev?.map((item) => (item.id === updated.id ? updated : item)),
        { revalidate: false },
      );
      toast.success(
        t(nextEnabled ? "rules.toggleSuccessOn" : "rules.toggleSuccessOff", {
          name: updated.name,
        }),
      );
    } catch (err) {
      toast.error(
        t("rules.toggleFailed", {
          reason: extractApiErrorMessage(err, t("fv/common:actions.retry")),
        }),
      );
    } finally {
      setTogglingMap((prev) => {
        const next = { ...prev };
        delete next[rule.id];
        return next;
      });
    }
  };

  const handleDeleteConfirm = async () => {
    if (!deletingTarget || deleteBusy) return;
    setDeleteBusy(true);
    try {
      await deleteRule(deletingTarget.id);
      await mutateRules(
        (prev) => prev?.filter((item) => item.id !== deletingTarget.id),
        { revalidate: false },
      );
      toast.success(t("rules.deletedToast"));
      setDeletingTarget(null);
    } catch (err) {
      toast.error(
        t("rules.deleteFailed", {
          reason: extractApiErrorMessage(err, t("fv/common:actions.retry")),
        }),
      );
    } finally {
      setDeleteBusy(false);
    }
  };

  const handleSaved = (saved: NotifyRule, isNew: boolean) => {
    void mutateRules(
      (prev) => {
        if (!prev) return [saved];
        return isNew
          ? [...prev, saved]
          : prev.map((item) => (item.id === saved.id ? saved : item));
      },
      { revalidate: false },
    );
  };

  if (isLoading && !rules) {
    return <LoadingState />;
  }

  if (error && !rules) {
    return (
      <section className={styles.emptyCard} role="alert">
        <span className={styles.emptyIcon} aria-hidden>
          <CircleAlert size={22} strokeWidth={1.75} />
        </span>
        <h2>{t("rules.loadError")}</h2>
        {httpStatus(error) === 404 ? (
          <p className={styles.emptyBody}>
            {t("common.serviceUnavailableBody")}
          </p>
        ) : null}
        <button
          type="button"
          className={controls.button}
          onClick={() => void mutateRules()}
        >
          {t("fv/common:actions.retry")}
        </button>
      </section>
    );
  }

  const list = rules ?? [];

  return (
    <>
      <p className={styles.lead}>{t("lead.rules")}</p>

      {list.length === 0 ? (
        <section className={styles.emptyCard} data-testid="rules-empty">
          <span className={styles.emptyIcon} aria-hidden>
            <Route size={22} strokeWidth={1.75} />
          </span>
          <h2>{t("rules.emptyTitle")}</h2>
          <p className={styles.emptyBody}>{t("rules.emptyBody")}</p>
          <button
            type="button"
            className={`${controls.button} ${controls.primary}`}
            onClick={onOpenCreate}
          >
            <Plus size={16} strokeWidth={1.75} aria-hidden />
            <span>{t("topbar.newRule")}</span>
          </button>
        </section>
      ) : (
        <div className={styles.ruleList} data-testid="rules-list">
          {list.map((rule) => {
            const applying = rule.id in togglingMap;
            const checked = applying ? togglingMap[rule.id] : rule.enabled;
            const sep = t("fv/common:list.separator");
            const cameraSummary =
              rule.cameras.length > 0
                ? rule.cameras.map(cameraLabel).join(sep)
                : t("rules.summary.allCameras");
            const zoneSummary =
              rule.zones.length > 0 ? rule.zones.join(sep) : null;
            const labelSummary =
              rule.labels.length > 0
                ? rule.labels.join(sep)
                : t("rules.summary.allLabels");
            const profileSummary =
              rule.profiles.length > 0 ? rule.profiles.join(sep) : null;

            return (
              <article
                key={rule.id}
                className={styles.ruleCard}
                data-rule-id={rule.id}
              >
                <div className={styles.ruleCardTop}>
                  <h2 className={styles.cardTitle}>{rule.name}</h2>
                  <span
                    className={styles.pill}
                    data-tone={severityTone(rule.severity)}
                  >
                    {rule.severity === "alert" ? (
                      <BellRing size={12} strokeWidth={1.75} aria-hidden />
                    ) : rule.severity === "detection" ? (
                      <ScanSearch size={12} strokeWidth={1.75} aria-hidden />
                    ) : (
                      <Layers size={12} strokeWidth={1.75} aria-hidden />
                    )}
                    <span>{t(`rules.severity.${rule.severity}`)}</span>
                  </span>
                  <span className={styles.grow} />
                  <div className={styles.switchWrap}>
                    {applying ? (
                      <span className={styles.switchState}>
                        {t("channels.applying")}
                      </span>
                    ) : null}
                    <button
                      type="button"
                      role="switch"
                      aria-checked={checked}
                      aria-label={t("rules.enabledAria", { name: rule.name })}
                      aria-disabled={applying || undefined}
                      className={styles.switch}
                      onClick={() => void handleToggle(rule)}
                    />
                  </div>
                </div>

                <div className={styles.ruleMetaRow}>
                  <span>{cameraSummary}</span>
                  {zoneSummary ? (
                    <>
                      <span aria-hidden>/</span>
                      <span>{zoneSummary}</span>
                    </>
                  ) : null}
                  <span aria-hidden>/</span>
                  <span>{labelSummary}</span>
                  {profileSummary ? (
                    <>
                      <span aria-hidden>/</span>
                      <span>{profileSummary}</span>
                    </>
                  ) : null}
                </div>

                <div className={styles.ruleMetaRow}>
                  <span>{formatDaysSummary(rule.days)}</span>
                  <span className={`mono ${styles.monoNum}`}>
                    {t("rules.summary.window", {
                      from: rule.time_from,
                      to: rule.time_to,
                    })}
                  </span>
                  {rule.quiet_enabled ? (
                    <span className={`mono ${styles.monoNum}`}>
                      {t("rules.summary.quietHours", {
                        from: rule.quiet_from,
                        to: rule.quiet_to,
                      })}
                    </span>
                  ) : null}
                  <span className={`mono ${styles.monoNum}`}>
                    {t("rules.summary.cooldown", {
                      seconds: rule.cooldown_seconds,
                    })}
                  </span>
                  <span className={styles.pill}>
                    {t(`rules.media.${rule.media_mode}`)}
                  </span>
                </div>

                <div className={styles.ruleChannelsRow}>
                  {rule.channel_ids.length === 0 ? (
                    <span className={styles.pill} data-tone="attention">
                      {t("rules.summary.noChannels")}
                    </span>
                  ) : (
                    rule.channel_ids.map((cid) => {
                      const ch = channelMap.get(cid);
                      if (!ch) {
                        return (
                          <span key={cid} className={styles.pill}>
                            {t("rules.summary.unknownChannel")}
                          </span>
                        );
                      }
                      return (
                        <span
                          key={cid}
                          className={styles.pill}
                          data-tone={ch.enabled ? "accent" : undefined}
                        >
                          <ChannelIcon type={ch.channel_type} size={12} />
                          <span>
                            {ch.enabled
                              ? ch.name
                              : t("rules.summary.disabledChannelTag", {
                                  name: ch.name,
                                })}
                          </span>
                        </span>
                      );
                    })
                  )}
                </div>

                <div className={styles.cardActions}>
                  <button
                    type="button"
                    className={`${controls.button} ${styles.compactBtn} ${styles.ghostBtn}`}
                    onClick={() => onOpenEdit(rule)}
                  >
                    <Pencil size={14} strokeWidth={1.75} aria-hidden />
                    <span>{t("rules.edit")}</span>
                  </button>
                  <button
                    type="button"
                    className={`${controls.button} ${styles.compactBtn} ${styles.ghostBtn}`}
                    onClick={() => onOpenDuplicate(rule)}
                  >
                    <Copy size={14} strokeWidth={1.75} aria-hidden />
                    <span>{t("rules.duplicate")}</span>
                  </button>
                  <span className={styles.grow} />
                  <button
                    type="button"
                    className={styles.iconBtn}
                    aria-label={t("rules.deleteAria", { name: rule.name })}
                    title={t("rules.delete")}
                    onClick={() => setDeletingTarget(rule)}
                  >
                    <Trash2 size={15} strokeWidth={1.75} aria-hidden />
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      )}

      <RuleDialog
        open={dialogOpen}
        mode={dialogMode}
        rule={editingRule}
        channels={channels ?? []}
        onClose={onCloseDialog}
        onSaved={handleSaved}
      />

      <Dialog
        open={deletingTarget !== null}
        size="confirm"
        title={
          deletingTarget
            ? t("rules.deleteTitle", { name: deletingTarget.name })
            : ""
        }
        onClose={() => {
          if (!deleteBusy) setDeletingTarget(null);
        }}
        initialFocus={() => cancelDeleteRef.current}
        footer={
          <>
            <button
              ref={cancelDeleteRef}
              type="button"
              className={controls.button}
              disabled={deleteBusy}
              onClick={() => setDeletingTarget(null)}
            >
              {t("fv/common:actions.cancel")}
            </button>
            <button
              type="button"
              className={`${controls.button} ${controls.danger}`}
              disabled={deleteBusy}
              aria-busy={deleteBusy || undefined}
              data-testid="confirm-delete-rule"
              onClick={() => void handleDeleteConfirm()}
            >
              {deleteBusy ? t("rules.deleting") : t("rules.deleteConfirm")}
            </button>
          </>
        }
      >
        <p>{t("rules.deleteBody")}</p>
      </Dialog>
    </>
  );
}
