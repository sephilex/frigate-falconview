import { Plus } from "lucide-react";
import { useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { httpStatus } from "@/api/errors";
import { useTopbarSlot } from "@/shell/topbarSlot";
import { ActiveMuteBanner } from "./ActiveMuteBanner";
import { useChannels, useRules } from "./api";
import { ChannelsView } from "./ChannelsView";
import { HistoryView } from "./HistoryView";
import { QuickMutePopover } from "./QuickMutePopover";
import type { RuleDialogMode } from "./RuleDialog";
import { RulesView } from "./RulesView";
import type {
  AlertsSection,
  DeliveryStatus,
  NotifyChannel,
  NotifyRule,
} from "./types";
import styles from "./Alerts.module.css";

export function AlertsWorkspace({ section }: { section: AlertsSection }) {
  const { t } = useTranslation(["fv/alerts", "fv/common"]);
  const topbarSlot = useTopbarSlot();
  const { error: channelsError } = useChannels();
  const { error: rulesError } = useRules();
  const channelsUnavailable = httpStatus(channelsError) === 404;
  const rulesUnavailable = httpStatus(rulesError) === 404;

  // Channel dialog state
  const [channelDialogOpen, setChannelDialogOpen] = useState(false);
  const [editingChannel, setEditingChannel] = useState<NotifyChannel | null>(
    null,
  );

  // Rule dialog state
  const [ruleDialogOpen, setRuleDialogOpen] = useState(false);
  const [ruleDialogMode, setRuleDialogMode] =
    useState<RuleDialogMode>("create");
  const [editingRule, setEditingRule] = useState<NotifyRule | null>(null);

  // History filter & pagination state (status filter lives in Topbar)
  const [statusFilter, setStatusFilter] = useState<DeliveryStatus | "">("");
  const [historyOffset, setHistoryOffset] = useState(0);

  const openCreateChannel = () => {
    setEditingChannel(null);
    setChannelDialogOpen(true);
  };

  const openEditChannel = (channel: NotifyChannel) => {
    setEditingChannel(channel);
    setChannelDialogOpen(true);
  };

  const openCreateRule = () => {
    setRuleDialogMode("create");
    setEditingRule(null);
    setRuleDialogOpen(true);
  };

  const openEditRule = (rule: NotifyRule) => {
    setRuleDialogMode("edit");
    setEditingRule(rule);
    setRuleDialogOpen(true);
  };

  const openDuplicateRule = (rule: NotifyRule) => {
    setRuleDialogMode("duplicate");
    setEditingRule(rule);
    setRuleDialogOpen(true);
  };

  const toolbarNode = (
    <div className={styles.topbarActions} data-testid="alerts-topbar-tools">
      <div className={styles.topbarCapsule}>
        {section === "channels" ? (
          <button
            type="button"
            className={styles.topbarPrimary}
            disabled={channelsUnavailable}
            onClick={openCreateChannel}
          >
            <Plus size={16} strokeWidth={1.75} aria-hidden />
            <span>{t("topbar.addChannel")}</span>
          </button>
        ) : null}

        {section === "rules" ? (
          <button
            type="button"
            className={styles.topbarPrimary}
            disabled={rulesUnavailable}
            onClick={openCreateRule}
          >
            <Plus size={16} strokeWidth={1.75} aria-hidden />
            <span>{t("topbar.newRule")}</span>
          </button>
        ) : null}

        {section === "history" ? (
          <select
            className={styles.topbarSelect}
            aria-label={t("topbar.statusFilterLabel")}
            value={statusFilter}
            onChange={(event) => {
              setStatusFilter(event.target.value as DeliveryStatus | "");
              setHistoryOffset(0);
            }}
          >
            <option value="">{t("topbar.statusAll")}</option>
            <option value="success">{t("history.status.success")}</option>
            <option value="queued">{t("history.status.queued")}</option>
            <option value="failed">{t("history.status.failed")}</option>
            <option value="skipped">{t("history.status.skipped")}</option>
          </select>
        ) : null}

        <QuickMutePopover />
      </div>
    </div>
  );

  return (
    <div className={styles.page} data-alerts-section={section}>
      {topbarSlot ? createPortal(toolbarNode, topbarSlot) : toolbarNode}

      <ActiveMuteBanner />

      {section === "channels" ? (
        <ChannelsView
          dialogOpen={channelDialogOpen}
          editingChannel={editingChannel}
          onOpenCreate={openCreateChannel}
          onOpenEdit={openEditChannel}
          onCloseDialog={() => setChannelDialogOpen(false)}
        />
      ) : null}

      {section === "rules" ? (
        <RulesView
          dialogOpen={ruleDialogOpen}
          dialogMode={ruleDialogMode}
          editingRule={editingRule}
          onOpenCreate={openCreateRule}
          onOpenEdit={openEditRule}
          onOpenDuplicate={openDuplicateRule}
          onCloseDialog={() => setRuleDialogOpen(false)}
        />
      ) : null}

      {section === "history" ? (
        <HistoryView
          statusFilter={statusFilter}
          offset={historyOffset}
          onOffsetChange={setHistoryOffset}
          onResetFilters={() => {
            setStatusFilter("");
            setHistoryOffset(0);
          }}
        />
      ) : null}
    </div>
  );
}
