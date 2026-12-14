import {
  Bell,
  CircleAlert,
  CircleCheck,
  Clock,
  Pencil,
  Plus,
  Send,
  Trash2,
} from "lucide-react";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useSWRConfig } from "swr";
import { httpStatus } from "@/api/errors";
import { Dialog } from "@/components/Dialog";
import { LoadingState } from "@/components/LoadingState";
import controls from "@/components/controls.module.css";
import { useToast } from "@/components/toastContext";
import {
  CHANNELS_KEY,
  RULES_KEY,
  deleteChannel,
  extractApiErrorMessage,
  isConflictError,
  isHistoryCacheKey,
  testChannel,
  updateChannel,
  useChannels,
  useRules,
} from "./api";
import { ChannelDialog } from "./ChannelDialog";
import { ChannelIcon } from "./ChannelIcon";
import type { ChannelActionResult, NotifyChannel } from "./types";
import { WebPushStatusPanel } from "./WebPushStatusPanel";
import styles from "./Alerts.module.css";

type ChannelsViewProps = {
  dialogOpen: boolean;
  editingChannel: NotifyChannel | null;
  onOpenCreate: () => void;
  onOpenEdit: (channel: NotifyChannel) => void;
  onCloseDialog: () => void;
};

export function ChannelsView({
  dialogOpen,
  editingChannel,
  onOpenCreate,
  onOpenEdit,
  onCloseDialog,
}: ChannelsViewProps) {
  const { t } = useTranslation(["fv/alerts", "fv/common"]);
  const toast = useToast();
  const { mutate } = useSWRConfig();
  const {
    data: channels,
    error,
    isLoading,
    mutate: mutateChannels,
  } = useChannels();
  const { data: rules } = useRules();

  const [togglingMap, setTogglingMap] = useState<Record<string, boolean>>({});
  const [testingId, setTestingId] = useState<string | null>(null);
  const [testResults, setTestResults] = useState<
    Record<string, ChannelActionResult>
  >({});
  const [deletingTarget, setDeletingTarget] = useState<NotifyChannel | null>(
    null,
  );
  const [deleteBusy, setDeleteBusy] = useState(false);
  const cancelDeleteRef = useRef<HTMLButtonElement>(null);

  const summarizeChannel = (channel: NotifyChannel): string => {
    const cfg = channel.config ?? {};
    switch (channel.channel_type) {
      case "webhook":
        return typeof cfg.url === "string" && cfg.url
          ? t("channels.summary.url", { url: cfg.url })
          : "";
      case "feishu":
      case "wecom":
        return t("channels.summary.secretUrl");
      case "telegram":
        return typeof cfg.chat_id === "string"
          ? t("channels.summary.chatId", { chatId: cfg.chat_id })
          : "";
      case "bark":
        return typeof cfg.server_url === "string"
          ? t("channels.summary.serverUrl", { url: cfg.server_url })
          : "";
      case "email":
        return typeof cfg.smtp_host === "string"
          ? t("channels.summary.smtpHost", {
              host: cfg.smtp_host,
              port: String(cfg.smtp_port ?? 465),
            })
          : "";
      case "webpush": {
        const users = Array.isArray(cfg.target_users)
          ? cfg.target_users.map(String)
          : [];
        return users.length > 0
          ? t("channels.summary.targetUsers", { users: users.join(", ") })
          : t("channels.summary.targetAll");
      }
    }
  };

  const handleToggle = async (channel: NotifyChannel) => {
    if (channel.id in togglingMap) return;
    const nextEnabled = !channel.enabled;
    setTogglingMap((prev) => ({ ...prev, [channel.id]: nextEnabled }));
    try {
      const updated = await updateChannel(channel.id, { enabled: nextEnabled });
      await mutateChannels(
        (prev) =>
          prev?.map((item) => (item.id === updated.id ? updated : item)),
        { revalidate: false },
      );
      toast.success(
        t(
          nextEnabled
            ? "channels.toggleSuccessOn"
            : "channels.toggleSuccessOff",
          { name: updated.name },
        ),
      );
    } catch (err) {
      toast.error(
        t("channels.toggleFailed", {
          name: channel.name,
          reason: extractApiErrorMessage(err, t("fv/common:actions.retry")),
        }),
      );
    } finally {
      setTogglingMap((prev) => {
        const next = { ...prev };
        delete next[channel.id];
        return next;
      });
    }
  };

  const handleTest = async (channel: NotifyChannel) => {
    if (testingId !== null) return;
    setTestingId(channel.id);
    try {
      const result = await testChannel(channel.id);
      setTestResults((prev) => ({ ...prev, [channel.id]: result }));
      void mutate(isHistoryCacheKey);
      if (result.success) {
        if (result.status === "queued") {
          toast.info(t("channels.testQueuedToast", { name: channel.name }));
        } else {
          toast.success(t("channels.testSuccessToast", { name: channel.name }));
        }
      } else {
        toast.error(
          t("channels.testFailedToast", {
            name: channel.name,
            reason: result.error_message ?? t("channels.testFailed"),
          }),
        );
      }
    } catch (err) {
      if (isConflictError(err)) {
        const conflictMsg = t("channels.testConflictToast", {
          name: channel.name,
        });
        setTestResults((prev) => ({
          ...prev,
          [channel.id]: {
            success: false,
            delivery_id: "",
            status: "failed",
            http_status: 409,
            duration_ms: 0,
            error_message: conflictMsg,
          },
        }));
        toast.error(conflictMsg);
      } else {
        const reason = extractApiErrorMessage(err, t("channels.testFailed"));
        setTestResults((prev) => ({
          ...prev,
          [channel.id]: {
            success: false,
            delivery_id: "",
            status: "failed",
            http_status: null,
            duration_ms: 0,
            error_message: reason,
          },
        }));
        toast.error(
          t("channels.testFailedToast", { name: channel.name, reason }),
        );
      }
    } finally {
      setTestingId(null);
    }
  };

  const handleDeleteConfirm = async () => {
    if (!deletingTarget || deleteBusy) return;
    setDeleteBusy(true);
    try {
      const res = await deleteChannel(deletingTarget.id);
      await mutateChannels(
        (prev) => prev?.filter((item) => item.id !== deletingTarget.id),
        { revalidate: false },
      );
      void mutate(RULES_KEY);
      if (res.updated_rules > 0) {
        toast.success(
          t("channels.deletedWithRulesToast", { count: res.updated_rules }),
        );
      } else {
        toast.success(t("channels.deletedToast"));
      }
      setDeletingTarget(null);
    } catch (err) {
      toast.error(
        t("channels.deleteFailed", {
          reason: extractApiErrorMessage(err, t("fv/common:actions.retry")),
        }),
      );
    } finally {
      setDeleteBusy(false);
    }
  };

  const handleSaved = (saved: NotifyChannel, isNew: boolean) => {
    void mutateChannels(
      (prev) => {
        if (!prev) return [saved];
        return isNew
          ? [...prev, saved]
          : prev.map((item) => (item.id === saved.id ? saved : item));
      },
      { revalidate: false },
    );
    void mutate(CHANNELS_KEY);
  };

  const affectedRuleCount = deletingTarget
    ? (rules ?? []).filter((rule) =>
        rule.channel_ids.includes(deletingTarget.id),
      ).length
    : 0;

  if (isLoading && !channels) {
    return <LoadingState />;
  }

  if (error && !channels) {
    return (
      <section className={styles.emptyCard} role="alert">
        <span className={styles.emptyIcon} aria-hidden>
          <CircleAlert size={22} strokeWidth={1.75} />
        </span>
        <h2>{t("channels.loadError")}</h2>
        {httpStatus(error) === 404 ? (
          <p className={styles.emptyBody}>
            {t("common.serviceUnavailableBody")}
          </p>
        ) : null}
        <button
          type="button"
          className={controls.button}
          onClick={() => void mutateChannels()}
        >
          {t("fv/common:actions.retry")}
        </button>
      </section>
    );
  }

  const list = channels ?? [];

  return (
    <>
      <p className={styles.lead}>{t("lead.channels")}</p>

      {list.length === 0 ? (
        <section className={styles.emptyCard} data-testid="channels-empty">
          <span className={styles.emptyIcon} aria-hidden>
            <Bell size={22} strokeWidth={1.75} />
          </span>
          <h2>{t("channels.emptyTitle")}</h2>
          <p className={styles.emptyBody}>{t("channels.emptyBody")}</p>
          <button
            type="button"
            className={`${controls.button} ${controls.primary}`}
            onClick={onOpenCreate}
          >
            <Plus size={16} strokeWidth={1.75} aria-hidden />
            <span>{t("topbar.addChannel")}</span>
          </button>
        </section>
      ) : (
        <div className={styles.channelGrid} data-testid="channels-grid">
          {list.map((channel) => {
            const applying = channel.id in togglingMap;
            const checked = applying
              ? togglingMap[channel.id]
              : channel.enabled;
            const testing = testingId === channel.id;
            const result = testResults[channel.id];
            const summary = summarizeChannel(channel);

            return (
              <article
                key={channel.id}
                className={styles.card}
                data-channel-id={channel.id}
              >
                <div className={styles.cardHead}>
                  <span className={styles.channelIcon}>
                    <ChannelIcon type={channel.channel_type} size={20} />
                  </span>
                  <div className={styles.cardTitleGroup}>
                    <h2 className={styles.cardTitle}>{channel.name}</h2>
                    <span className={styles.cardSub}>
                      {t(`channelTypes.${channel.channel_type}.label`)}
                    </span>
                  </div>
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
                      aria-label={t("channels.enabledAria", {
                        name: channel.name,
                      })}
                      aria-disabled={applying || undefined}
                      className={styles.switch}
                      onClick={() => void handleToggle(channel)}
                    />
                  </div>
                </div>

                {summary ? (
                  <p className={styles.cardSub} title={summary}>
                    {summary}
                  </p>
                ) : null}

                {channel.channel_type === "webpush" ? (
                  <WebPushStatusPanel />
                ) : null}

                <div
                  role="status"
                  aria-live="polite"
                  data-testid={`channel-test-status-${channel.id}`}
                >
                  {testing ? (
                    <div className={styles.testResultBox}>
                      <span>{t("channels.sendingTest")}</span>
                    </div>
                  ) : result ? (
                    <div
                      className={styles.testResultBox}
                      data-status={result.status}
                    >
                      <div className={styles.testResultHeader}>
                        <span
                          className={styles.pill}
                          data-tone={
                            result.status === "queued"
                              ? "info"
                              : result.success
                                ? "ok"
                                : "danger"
                          }
                        >
                          {result.status === "queued" ? (
                            <Clock size={12} strokeWidth={1.75} aria-hidden />
                          ) : result.success ? (
                            <CircleCheck
                              size={12}
                              strokeWidth={1.75}
                              aria-hidden
                            />
                          ) : (
                            <CircleAlert
                              size={12}
                              strokeWidth={1.75}
                              aria-hidden
                            />
                          )}
                          <span>
                            {t(
                              result.status === "queued"
                                ? "channels.testQueued"
                                : result.success
                                  ? "channels.testSuccess"
                                  : "channels.testFailed",
                            )}
                          </span>
                        </span>
                        {result.http_status !== null ? (
                          <span className={`mono ${styles.monoNum}`}>
                            {t("channels.testHttpStatus", {
                              status: result.http_status,
                            })}
                          </span>
                        ) : null}
                        <span className={`mono ${styles.monoNum}`}>
                          {t("channels.testDurationMs", {
                            ms: result.duration_ms,
                          })}
                        </span>
                      </div>
                      {result.error_message ? (
                        <span className={styles.testErrorText}>
                          {result.error_message}
                        </span>
                      ) : null}
                    </div>
                  ) : (
                    <span className={styles.cardSub}>
                      {t("channels.testIdle")}
                    </span>
                  )}
                </div>

                <div className={styles.cardActions}>
                  <button
                    type="button"
                    className={`${controls.button} ${styles.compactBtn}`}
                    disabled={testingId !== null}
                    aria-busy={testing || undefined}
                    onClick={() => void handleTest(channel)}
                  >
                    <Send size={14} strokeWidth={1.75} aria-hidden />
                    <span>{t("channels.sendTest")}</span>
                  </button>
                  <span className={styles.grow} />
                  <button
                    type="button"
                    className={`${controls.button} ${styles.compactBtn} ${styles.ghostBtn}`}
                    onClick={() => onOpenEdit(channel)}
                  >
                    <Pencil size={14} strokeWidth={1.75} aria-hidden />
                    <span>{t("channels.edit")}</span>
                  </button>
                  <button
                    type="button"
                    className={styles.iconBtn}
                    aria-label={t("channels.deleteAria", {
                      name: channel.name,
                    })}
                    title={t("channels.delete")}
                    onClick={() => setDeletingTarget(channel)}
                  >
                    <Trash2 size={15} strokeWidth={1.75} aria-hidden />
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      )}

      <ChannelDialog
        open={dialogOpen}
        channel={editingChannel}
        onClose={onCloseDialog}
        onSaved={handleSaved}
      />

      <Dialog
        open={deletingTarget !== null}
        size="confirm"
        title={
          deletingTarget
            ? t("channels.deleteTitle", { name: deletingTarget.name })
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
              data-testid="confirm-delete-channel"
              onClick={() => void handleDeleteConfirm()}
            >
              {deleteBusy
                ? t("channels.deleting")
                : t("channels.deleteConfirm")}
            </button>
          </>
        }
      >
        <p>
          {affectedRuleCount > 0
            ? t("channels.deleteBodyWithRules", { count: affectedRuleCount })
            : t("channels.deleteBody")}
        </p>
      </Dialog>
    </>
  );
}
