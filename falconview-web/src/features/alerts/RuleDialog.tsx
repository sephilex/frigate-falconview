import {
  CalendarClock,
  CircleAlert,
  Plus,
  ScanSearch,
  Send,
  Video,
} from "lucide-react";
import { useId, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/auth/useAuth";
import { Dialog } from "@/components/Dialog";
import { Segmented } from "@/components/Segmented";
import controls from "@/components/controls.module.css";
import { useToast } from "@/components/toastContext";
import { useProfiles } from "@/shell/adminData";
import {
  createRule,
  extractApiErrorMessage,
  extractCameraZones,
  parseValidationDetail,
  updateRule,
  useLabels,
} from "./api";
import { ChannelIcon } from "./ChannelIcon";
import {
  ALL_DAYS,
  DEFAULT_RULE_VALUES,
  MAX_COOLDOWN_SLIDER_SECONDS,
  WEEKDAY_DAYS,
  WEEKEND_DAYS,
} from "./constants";
import type {
  NotifyChannel,
  NotifyRule,
  RuleMediaMode,
  RulePayload,
  RuleSeverity,
} from "./types";
import styles from "./Alerts.module.css";

const TIME_RE = /^(\d{2}):(\d{2})$/;

function parseTimeMinutes(value: string, allow24: boolean): number | null {
  const match = TIME_RE.exec(value.trim());
  if (!match) return null;
  const hours = Number(match[1]);
  const minutes = Number(match[2]);
  if (hours === 24 && minutes === 0) return allow24 ? 1440 : null;
  if (hours >= 0 && hours < 24 && minutes >= 0 && minutes < 60) {
    return hours * 60 + minutes;
  }
  return null;
}

function buildTimeSegments(
  startStr: string,
  endStr: string,
  allowEnd24: boolean,
): Array<{ leftPct: number; widthPct: number }> {
  const start = parseTimeMinutes(startStr, false);
  const end = parseTimeMinutes(endStr, allowEnd24);
  if (start === null || end === null || start === end) return [];
  if (start < end) {
    return [
      {
        leftPct: (start / 1440) * 100,
        widthPct: ((end - start) / 1440) * 100,
      },
    ];
  }
  return [
    { leftPct: (start / 1440) * 100, widthPct: ((1440 - start) / 1440) * 100 },
    { leftPct: 0, widthPct: (end / 1440) * 100 },
  ];
}

function toggleListItem<T>(list: readonly T[], item: T): T[] {
  return list.includes(item)
    ? list.filter((entry) => entry !== item)
    : [...list, item];
}

export type RuleDialogMode = "create" | "edit" | "duplicate";

type RuleDialogProps = {
  open: boolean;
  mode: RuleDialogMode;
  rule: NotifyRule | null;
  channels: readonly NotifyChannel[];
  onClose: () => void;
  onSaved: (rule: NotifyRule, isNew: boolean) => void;
};

export function RuleDialog({
  open,
  mode,
  rule,
  channels,
  onClose,
  onSaved,
}: RuleDialogProps) {
  if (!open) return null;
  return (
    <RuleDialogInner
      key={`${mode}-${rule?.id ?? "new"}`}
      mode={mode}
      rule={rule}
      channels={channels}
      onClose={onClose}
      onSaved={onSaved}
    />
  );
}

function RuleDialogInner({
  mode,
  rule,
  channels,
  onClose,
  onSaved,
}: Omit<RuleDialogProps, "open">) {
  const { t } = useTranslation(["fv/alerts", "fv/common"]);
  const { allowedCameras, cameraLabel, config } = useAuth();
  const { data: apiLabels } = useLabels();
  const { data: profilesData } = useProfiles();
  const toast = useToast();

  const initialPayload = useMemo<RulePayload>(() => {
    if (!rule) return { ...DEFAULT_RULE_VALUES };
    return {
      name:
        mode === "duplicate"
          ? t("rules.copySuffix", { name: rule.name })
          : rule.name,
      enabled: rule.enabled,
      cameras: [...rule.cameras],
      zones: [...rule.zones],
      labels: [...rule.labels],
      severity: rule.severity,
      days: [...rule.days],
      time_from: rule.time_from,
      time_to: rule.time_to,
      quiet_enabled: rule.quiet_enabled,
      quiet_from: rule.quiet_from,
      quiet_to: rule.quiet_to,
      profiles: [...rule.profiles],
      channel_ids: [...rule.channel_ids],
      cooldown_seconds: rule.cooldown_seconds,
      media_mode: rule.media_mode,
    };
  }, [rule, mode, t]);

  const [name, setName] = useState(initialPayload.name);
  const [enabled, setEnabled] = useState(initialPayload.enabled);
  const [cameras, setCameras] = useState<string[]>(initialPayload.cameras);
  const [zones, setZones] = useState<string[]>(initialPayload.zones);
  const [labels, setLabels] = useState<string[]>(initialPayload.labels);
  const [customLabelInput, setCustomLabelInput] = useState("");
  const [severity, setSeverity] = useState<RuleSeverity>(
    initialPayload.severity,
  );
  const [days, setDays] = useState<number[]>(initialPayload.days);
  const [timeFrom, setTimeFrom] = useState(initialPayload.time_from);
  const [timeTo, setTimeTo] = useState(initialPayload.time_to);
  const [quietEnabled, setQuietEnabled] = useState(
    initialPayload.quiet_enabled,
  );
  const [quietFrom, setQuietFrom] = useState(initialPayload.quiet_from);
  const [quietTo, setQuietTo] = useState(initialPayload.quiet_to);
  const [profiles, setProfiles] = useState<string[]>(initialPayload.profiles);
  const [channelIds, setChannelIds] = useState<string[]>(
    initialPayload.channel_ids,
  );
  const [cooldownText, setCooldownText] = useState(
    String(initialPayload.cooldown_seconds),
  );
  const [mediaMode, setMediaMode] = useState<RuleMediaMode>(
    initialPayload.media_mode,
  );

  const [saving, setSaving] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);

  const fieldRefs = useRef<Record<string, HTMLElement | null>>({});
  const formId = useId();
  const fid = (field: string) => `${formId}-${field}`;
  const errId = (field: string) => `${formId}-err-${field}`;

  const isDirty = useMemo(() => {
    const current = JSON.stringify({
      name,
      enabled,
      cameras,
      zones,
      labels,
      customLabelInput,
      severity,
      days,
      timeFrom,
      timeTo,
      quietEnabled,
      quietFrom,
      quietTo,
      profiles,
      channelIds,
      cooldownText,
      mediaMode,
    });
    const base = JSON.stringify({
      name: initialPayload.name,
      enabled: initialPayload.enabled,
      cameras: initialPayload.cameras,
      zones: initialPayload.zones,
      labels: initialPayload.labels,
      customLabelInput: "",
      severity: initialPayload.severity,
      days: initialPayload.days,
      timeFrom: initialPayload.time_from,
      timeTo: initialPayload.time_to,
      quietEnabled: initialPayload.quiet_enabled,
      quietFrom: initialPayload.quiet_from,
      quietTo: initialPayload.quiet_to,
      profiles: initialPayload.profiles,
      channelIds: initialPayload.channel_ids,
      cooldownText: String(initialPayload.cooldown_seconds),
      mediaMode: initialPayload.media_mode,
    });
    return current !== base;
  }, [
    name,
    enabled,
    cameras,
    zones,
    labels,
    customLabelInput,
    severity,
    days,
    timeFrom,
    timeTo,
    quietEnabled,
    quietFrom,
    quietTo,
    profiles,
    channelIds,
    cooldownText,
    mediaMode,
    initialPayload,
  ]);

  const requestClose = () => {
    if (saving) return;
    if (isDirty && !window.confirm(t("rules.form.discardConfirm"))) {
      return;
    }
    onClose();
  };

  const clearFieldError = (field: string) => {
    setFieldErrors((prev) => {
      if (!prev[field]) return prev;
      const next = { ...prev };
      delete next[field];
      return next;
    });
  };

  const focusFirstError = (errors: Record<string, string>) => {
    const firstKey = Object.keys(errors)[0];
    if (!firstKey) return;
    queueMicrotask(() => {
      fieldRefs.current[firstKey]?.focus();
    });
  };

  const configCameras = (config?.cameras ?? undefined) as
    Record<string, unknown> | undefined;

  const availableZones = useMemo(() => {
    const fromConfig = extractCameraZones(
      configCameras,
      cameras,
      allowedCameras,
    );
    const merged = new Set([...fromConfig, ...zones]);
    return Array.from(merged).sort((a, b) => a.localeCompare(b));
  }, [configCameras, cameras, allowedCameras, zones]);

  const availableLabels = useMemo(() => {
    const set = new Set<string>([...(apiLabels ?? []), ...labels]);
    return Array.from(set).sort((a, b) => a.localeCompare(b));
  }, [apiLabels, labels]);

  const availableProfiles = useMemo(() => {
    const items = profilesData?.profiles ?? [];
    const seen = new Set(items.map((p) => p.name));
    const extra = profiles
      .filter((p) => !seen.has(p))
      .map((p) => ({ name: p, friendly_name: p }));
    return [...items, ...extra];
  }, [profilesData?.profiles, profiles]);

  const handleToggleCamera = (camera: string) => {
    const nextCameras = toggleListItem(cameras, camera);
    setCameras(nextCameras);
    clearFieldError("cameras");
    if (nextCameras.length > 0) {
      const nextZones = new Set(
        extractCameraZones(configCameras, nextCameras, allowedCameras),
      );
      setZones((prev) => prev.filter((z) => nextZones.has(z)));
    }
  };

  const handleAddCustomLabel = () => {
    const trimmed = customLabelInput.trim();
    if (!trimmed) return;
    if (!labels.includes(trimmed)) {
      setLabels((prev) => [...prev, trimmed]);
    }
    setCustomLabelInput("");
    clearFieldError("labels");
  };

  const parsedCooldown = Number(cooldownText.trim());
  const sliderCooldown =
    cooldownText.trim() !== "" &&
    Number.isInteger(parsedCooldown) &&
    parsedCooldown >= 0
      ? Math.min(parsedCooldown, MAX_COOLDOWN_SLIDER_SECONDS)
      : 0;

  const activeSegments = useMemo(
    () => buildTimeSegments(timeFrom, timeTo, true),
    [timeFrom, timeTo],
  );
  const quietSegments = useMemo(
    () => (quietEnabled ? buildTimeSegments(quietFrom, quietTo, false) : []),
    [quietEnabled, quietFrom, quietTo],
  );

  const validate = (): { valid: boolean; payload?: RulePayload } => {
    const errors: Record<string, string> = {};
    const trimmedName = name.trim();
    if (!trimmedName) {
      errors.name = t("rules.form.nameRequired");
    }

    if (days.length === 0) {
      errors.days = t("rules.form.daysRequired");
    }

    if (parseTimeMinutes(timeFrom, false) === null) {
      errors.time_from = t("rules.form.timeInvalid");
    }
    if (parseTimeMinutes(timeTo, true) === null) {
      errors.time_to = t("rules.form.timeEndInvalid");
    }

    if (quietEnabled) {
      if (parseTimeMinutes(quietFrom, false) === null) {
        errors.quiet_from = t("rules.form.timeInvalid");
      }
      if (parseTimeMinutes(quietTo, false) === null) {
        errors.quiet_to = t("rules.form.timeInvalid");
      }
    }

    const cdRaw = cooldownText.trim();
    const cdNum = Number(cdRaw);
    if (!cdRaw || !Number.isInteger(cdNum) || cdNum < 0) {
      errors.cooldown_seconds = t("rules.form.cooldownInvalid");
    }

    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors);
      focusFirstError(errors);
      return { valid: false };
    }

    const pendingLabel = customLabelInput.trim();
    const finalLabels =
      pendingLabel && !labels.includes(pendingLabel)
        ? [...labels, pendingLabel]
        : labels;

    const sortedDays = ALL_DAYS.filter((day) => days.includes(day));

    return {
      valid: true,
      payload: {
        name: trimmedName,
        enabled,
        cameras,
        zones,
        labels: finalLabels,
        severity,
        days: sortedDays,
        time_from: timeFrom.trim(),
        time_to: timeTo.trim(),
        quiet_enabled: quietEnabled,
        quiet_from: quietFrom.trim(),
        quiet_to: quietTo.trim(),
        profiles,
        channel_ids: channelIds,
        cooldown_seconds: cdNum,
        media_mode: mediaMode,
      },
    };
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (saving) return;

    setFormError(null);
    const { valid, payload } = validate();
    if (!valid || !payload) return;

    setSaving(true);
    try {
      let saved: NotifyRule;
      const isCreate = mode !== "edit";
      if (!isCreate && rule) {
        saved = await updateRule(rule.id, payload);
        toast.success(t("rules.form.savedToast"));
      } else {
        saved = await createRule(payload);
        toast.success(t("rules.form.createdToast"));
      }
      onSaved(saved, isCreate);
      onClose();
    } catch (error) {
      const parsed = parseValidationDetail(error);
      if (Object.keys(parsed.fieldErrors).length > 0) {
        setFieldErrors(parsed.fieldErrors);
        focusFirstError(parsed.fieldErrors);
      }
      if (parsed.formError) {
        setFormError(parsed.formError);
      } else if (Object.keys(parsed.fieldErrors).length === 0) {
        setFormError(
          extractApiErrorMessage(
            error,
            t("rules.form.saveFailed", { reason: "" }),
          ),
        );
      }
    } finally {
      setSaving(false);
    }
  };

  const renderFieldError = (field: string) => {
    const msg = fieldErrors[field];
    if (!msg) return null;
    return (
      <p id={errId(field)} className={styles.fieldError} role="alert">
        <CircleAlert size={14} strokeWidth={1.75} aria-hidden />
        <span>{msg}</span>
      </p>
    );
  };

  const dialogTitle =
    mode === "edit" && rule
      ? t("rules.form.editTitle", { name: rule.name })
      : mode === "duplicate"
        ? t("rules.form.duplicateTitle")
        : t("rules.form.createTitle");

  return (
    <Dialog
      open
      className={styles.ruleDialog}
      title={dialogTitle}
      onClose={requestClose}
      footer={
        <>
          <button
            type="button"
            className={controls.button}
            disabled={saving}
            onClick={requestClose}
          >
            {t("fv/common:actions.cancel")}
          </button>
          <button
            type="submit"
            form={fid("form")}
            className={`${controls.button} ${controls.primary}`}
            aria-busy={saving || undefined}
            disabled={saving}
          >
            {saving
              ? t("rules.form.submitting")
              : mode === "edit"
                ? t("rules.form.submitSave")
                : t("rules.form.submitCreate")}
          </button>
        </>
      }
    >
      <form
        id={fid("form")}
        className={styles.formStack}
        onSubmit={(event) => void handleSubmit(event)}
        noValidate
      >
        {formError ? (
          <div
            className={styles.note}
            data-kind="danger"
            role="alert"
            data-testid="rule-form-error"
          >
            <CircleAlert size={16} strokeWidth={1.75} aria-hidden />
            <span>{formError}</span>
          </div>
        ) : null}

        <div className={styles.field}>
          <label htmlFor={fid("name")} className={styles.fieldLabel}>
            {t("rules.form.nameLabel")}
          </label>
          <input
            ref={(el) => {
              fieldRefs.current.name = el;
            }}
            id={fid("name")}
            type="text"
            className={styles.input}
            placeholder={t("rules.form.namePlaceholder")}
            value={name}
            aria-invalid={fieldErrors.name ? "true" : undefined}
            aria-describedby={fieldErrors.name ? errId("name") : undefined}
            onChange={(event) => {
              setName(event.target.value);
              clearFieldError("name");
            }}
            onBlur={() => {
              if (!name.trim()) {
                setFieldErrors((prev) => ({
                  ...prev,
                  name: t("rules.form.nameRequired"),
                }));
              }
            }}
          />
          {renderFieldError("name")}
        </div>

        <label className={styles.checkRow}>
          <input
            type="checkbox"
            checked={enabled}
            onChange={(event) => setEnabled(event.target.checked)}
          />
          <span>{t("rules.form.enabledLabel")}</span>
        </label>

        <div className={styles.ruleFlow}>
          {/* Step 1: Cameras & Zones */}
          <div className={styles.ruleStep}>
            <div className={styles.ruleStepRail}>
              <span className={styles.ruleStepIcon}>
                <Video size={16} strokeWidth={1.75} aria-hidden />
              </span>
            </div>
            <div className={styles.ruleStepBody}>
              <h3 className={styles.ruleStepTitle}>
                {t("rules.form.stepWhere")}
              </h3>

              <div className={styles.field}>
                <span className={styles.fieldLabel}>
                  {t("rules.form.camerasLabel")}
                </span>
                <span className={styles.fieldHint}>
                  {t("rules.form.camerasHint")}
                </span>
                <div className={styles.chipList}>
                  {allowedCameras.map((camera, idx) => (
                    <button
                      key={camera}
                      ref={
                        idx === 0
                          ? (el) => {
                              fieldRefs.current.cameras = el;
                            }
                          : undefined
                      }
                      type="button"
                      className={styles.chip}
                      aria-pressed={cameras.includes(camera)}
                      onClick={() => handleToggleCamera(camera)}
                    >
                      {cameraLabel(camera)}
                    </button>
                  ))}
                </div>
                {renderFieldError("cameras")}
              </div>

              <div className={styles.field}>
                <span className={styles.fieldLabel}>
                  {t("rules.form.zonesLabel")}
                </span>
                <span className={styles.fieldHint}>
                  {availableZones.length > 0
                    ? t("rules.form.zonesHint")
                    : t("rules.form.zonesEmpty")}
                </span>
                {availableZones.length > 0 ? (
                  <div className={styles.chipList}>
                    {availableZones.map((zone, idx) => (
                      <button
                        key={zone}
                        ref={
                          idx === 0
                            ? (el) => {
                                fieldRefs.current.zones = el;
                              }
                            : undefined
                        }
                        type="button"
                        className={styles.chip}
                        aria-pressed={zones.includes(zone)}
                        onClick={() => {
                          setZones((prev) => toggleListItem(prev, zone));
                          clearFieldError("zones");
                        }}
                      >
                        {zone}
                      </button>
                    ))}
                  </div>
                ) : null}
                {renderFieldError("zones")}
              </div>
            </div>
          </div>

          {/* Step 2: Labels & Severity */}
          <div className={styles.ruleStep}>
            <div className={styles.ruleStepRail}>
              <span className={styles.ruleStepIcon}>
                <ScanSearch size={16} strokeWidth={1.75} aria-hidden />
              </span>
            </div>
            <div className={styles.ruleStepBody}>
              <h3 className={styles.ruleStepTitle}>
                {t("rules.form.stepWhat")}
              </h3>

              <div className={styles.field}>
                <span className={styles.fieldLabel}>
                  {t("rules.form.labelsLabel")}
                </span>
                <span className={styles.fieldHint}>
                  {t("rules.form.labelsHint")}
                </span>
                {availableLabels.length > 0 ? (
                  <div className={styles.chipList}>
                    {availableLabels.map((label) => (
                      <button
                        key={label}
                        type="button"
                        className={styles.chip}
                        aria-pressed={labels.includes(label)}
                        onClick={() => {
                          setLabels((prev) => toggleListItem(prev, label));
                          clearFieldError("labels");
                        }}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                ) : null}
                <div className={styles.inlineAddRow}>
                  <input
                    ref={(el) => {
                      fieldRefs.current.labels = el;
                    }}
                    type="text"
                    className={styles.input}
                    placeholder={t("rules.form.customLabelPlaceholder")}
                    aria-label={t("rules.form.customLabelPlaceholder")}
                    value={customLabelInput}
                    aria-invalid={fieldErrors.labels ? "true" : undefined}
                    aria-describedby={
                      fieldErrors.labels ? errId("labels") : undefined
                    }
                    onChange={(event) => {
                      setCustomLabelInput(event.target.value);
                      clearFieldError("labels");
                    }}
                    onKeyDown={(event) => {
                      if (event.key === "Enter") {
                        event.preventDefault();
                        handleAddCustomLabel();
                      }
                    }}
                  />
                  <button
                    type="button"
                    className={`${controls.button} ${styles.compactBtn}`}
                    onClick={handleAddCustomLabel}
                  >
                    <Plus size={14} strokeWidth={1.75} aria-hidden />
                    <span>{t("rules.form.addCustomLabel")}</span>
                  </button>
                </div>
                {renderFieldError("labels")}
              </div>

              <div className={styles.field}>
                <Segmented<RuleSeverity>
                  legend={t("rules.form.severityLabel")}
                  value={severity}
                  options={[
                    { value: "alert", label: t("rules.severity.alert") },
                    {
                      value: "detection",
                      label: t("rules.severity.detection"),
                    },
                    { value: "all", label: t("rules.severity.all") },
                  ]}
                  onChange={(val) => {
                    setSeverity(val);
                    clearFieldError("severity");
                  }}
                />
                {renderFieldError("severity")}
              </div>
            </div>
          </div>

          {/* Step 3: Days, Schedule, Quiet Hours & Profiles */}
          <div className={styles.ruleStep}>
            <div className={styles.ruleStepRail}>
              <span className={styles.ruleStepIcon}>
                <CalendarClock size={16} strokeWidth={1.75} aria-hidden />
              </span>
            </div>
            <div className={styles.ruleStepBody}>
              <h3 className={styles.ruleStepTitle}>
                {t("rules.form.stepWhen")}
              </h3>

              <div className={styles.field}>
                <span className={styles.fieldLabel}>
                  {t("rules.form.daysLabel")}
                </span>
                <div className={styles.chipList}>
                  {ALL_DAYS.map((day, idx) => (
                    <button
                      key={day}
                      ref={
                        idx === 0
                          ? (el) => {
                              fieldRefs.current.days = el;
                            }
                          : undefined
                      }
                      type="button"
                      data-day={day}
                      className={styles.chip}
                      aria-pressed={days.includes(day)}
                      onClick={() => {
                        setDays((prev) => toggleListItem(prev, day));
                        clearFieldError("days");
                      }}
                    >
                      {t(`rules.days.${day}`)}
                    </button>
                  ))}
                </div>
                <div className={styles.chipList}>
                  <button
                    type="button"
                    className={`${controls.button} ${styles.compactBtn}`}
                    onClick={() => {
                      setDays([...ALL_DAYS]);
                      clearFieldError("days");
                    }}
                  >
                    {t("rules.form.presetAllDays")}
                  </button>
                  <button
                    type="button"
                    className={`${controls.button} ${styles.compactBtn}`}
                    onClick={() => {
                      setDays([...WEEKDAY_DAYS]);
                      clearFieldError("days");
                    }}
                  >
                    {t("rules.form.presetWeekdays")}
                  </button>
                  <button
                    type="button"
                    className={`${controls.button} ${styles.compactBtn}`}
                    onClick={() => {
                      setDays([...WEEKEND_DAYS]);
                      clearFieldError("days");
                    }}
                  >
                    {t("rules.form.presetWeekends")}
                  </button>
                </div>
                {renderFieldError("days")}
              </div>

              <div className={styles.timeRow}>
                <div className={`${styles.field} ${styles.timeInput}`}>
                  <label
                    htmlFor={fid("time_from")}
                    className={styles.fieldLabel}
                  >
                    {t("rules.form.timeFromLabel")}
                  </label>
                  <input
                    ref={(el) => {
                      fieldRefs.current.time_from = el;
                    }}
                    id={fid("time_from")}
                    type="text"
                    inputMode="numeric"
                    className={`${styles.input} ${styles.monoNum}`}
                    placeholder="00:00"
                    value={timeFrom}
                    aria-invalid={fieldErrors.time_from ? "true" : undefined}
                    aria-describedby={
                      fieldErrors.time_from ? errId("time_from") : undefined
                    }
                    onChange={(event) => {
                      setTimeFrom(event.target.value);
                      clearFieldError("time_from");
                    }}
                  />
                  {renderFieldError("time_from")}
                </div>

                <div className={`${styles.field} ${styles.timeInput}`}>
                  <label htmlFor={fid("time_to")} className={styles.fieldLabel}>
                    {t("rules.form.timeToLabel")}
                  </label>
                  <input
                    ref={(el) => {
                      fieldRefs.current.time_to = el;
                    }}
                    id={fid("time_to")}
                    type="text"
                    inputMode="numeric"
                    className={`${styles.input} ${styles.monoNum}`}
                    placeholder="24:00"
                    value={timeTo}
                    aria-invalid={fieldErrors.time_to ? "true" : undefined}
                    aria-describedby={
                      fieldErrors.time_to ? errId("time_to") : undefined
                    }
                    onChange={(event) => {
                      setTimeTo(event.target.value);
                      clearFieldError("time_to");
                    }}
                  />
                  {renderFieldError("time_to")}
                </div>
              </div>

              <label className={styles.checkRow}>
                <input
                  type="checkbox"
                  checked={quietEnabled}
                  onChange={(event) => {
                    setQuietEnabled(event.target.checked);
                    clearFieldError("quiet_from");
                    clearFieldError("quiet_to");
                  }}
                />
                <span>{t("rules.form.quietToggle")}</span>
              </label>

              {quietEnabled ? (
                <div className={styles.timeRow}>
                  <div className={`${styles.field} ${styles.timeInput}`}>
                    <label
                      htmlFor={fid("quiet_from")}
                      className={styles.fieldLabel}
                    >
                      {t("rules.form.quietFromLabel")}
                    </label>
                    <input
                      ref={(el) => {
                        fieldRefs.current.quiet_from = el;
                      }}
                      id={fid("quiet_from")}
                      type="text"
                      inputMode="numeric"
                      className={`${styles.input} ${styles.monoNum}`}
                      placeholder="23:00"
                      value={quietFrom}
                      aria-invalid={fieldErrors.quiet_from ? "true" : undefined}
                      aria-describedby={
                        fieldErrors.quiet_from ? errId("quiet_from") : undefined
                      }
                      onChange={(event) => {
                        setQuietFrom(event.target.value);
                        clearFieldError("quiet_from");
                      }}
                    />
                    {renderFieldError("quiet_from")}
                  </div>

                  <div className={`${styles.field} ${styles.timeInput}`}>
                    <label
                      htmlFor={fid("quiet_to")}
                      className={styles.fieldLabel}
                    >
                      {t("rules.form.quietToLabel")}
                    </label>
                    <input
                      ref={(el) => {
                        fieldRefs.current.quiet_to = el;
                      }}
                      id={fid("quiet_to")}
                      type="text"
                      inputMode="numeric"
                      className={`${styles.input} ${styles.monoNum}`}
                      placeholder="06:30"
                      value={quietTo}
                      aria-invalid={fieldErrors.quiet_to ? "true" : undefined}
                      aria-describedby={
                        fieldErrors.quiet_to ? errId("quiet_to") : undefined
                      }
                      onChange={(event) => {
                        setQuietTo(event.target.value);
                        clearFieldError("quiet_to");
                      }}
                    />
                    {renderFieldError("quiet_to")}
                  </div>
                </div>
              ) : null}

              <div>
                <div
                  className={styles.dayBar}
                  role="img"
                  aria-label={t("rules.form.scheduleBarAria", {
                    from: timeFrom,
                    to: timeTo,
                    quiet: quietEnabled
                      ? t("rules.form.scheduleBarQuietSuffix", {
                          from: quietFrom,
                          to: quietTo,
                        })
                      : "",
                  })}
                >
                  {activeSegments.map((seg, idx) => (
                    <span
                      key={`a-${idx}`}
                      className={styles.dayBarActive}
                      style={{
                        insetInlineStart: `${seg.leftPct}%`,
                        inlineSize: `${seg.widthPct}%`,
                      }}
                    />
                  ))}
                  {quietSegments.map((seg, idx) => (
                    <span
                      key={`q-${idx}`}
                      className={styles.dayBarQuiet}
                      style={{
                        insetInlineStart: `${seg.leftPct}%`,
                        inlineSize: `${seg.widthPct}%`,
                      }}
                    />
                  ))}
                </div>
                <div className={styles.dayAxis} aria-hidden>
                  <span>00:00</span>
                  <span>06:00</span>
                  <span>12:00</span>
                  <span>18:00</span>
                  <span>24:00</span>
                </div>
              </div>

              {availableProfiles.length > 0 ? (
                <div className={styles.field}>
                  <span className={styles.fieldLabel}>
                    {t("rules.form.profilesLabel")}
                  </span>
                  <span className={styles.fieldHint}>
                    {t("rules.form.profilesHint")}
                  </span>
                  <div className={styles.chipList}>
                    {availableProfiles.map((profile, idx) => (
                      <button
                        key={profile.name}
                        ref={
                          idx === 0
                            ? (el) => {
                                fieldRefs.current.profiles = el;
                              }
                            : undefined
                        }
                        type="button"
                        className={styles.chip}
                        aria-pressed={profiles.includes(profile.name)}
                        onClick={() => {
                          setProfiles((prev) =>
                            toggleListItem(prev, profile.name),
                          );
                          clearFieldError("profiles");
                        }}
                      >
                        {profile.friendly_name || profile.name}
                      </button>
                    ))}
                  </div>
                  {renderFieldError("profiles")}
                </div>
              ) : null}
            </div>
          </div>

          {/* Step 4: Channels, Cooldown & Media */}
          <div className={styles.ruleStep}>
            <div className={styles.ruleStepRail}>
              <span className={styles.ruleStepIcon}>
                <Send size={16} strokeWidth={1.75} aria-hidden />
              </span>
            </div>
            <div className={styles.ruleStepBody}>
              <h3 className={styles.ruleStepTitle}>
                {t("rules.form.stepSend")}
              </h3>

              <div className={styles.field}>
                <span className={styles.fieldLabel}>
                  {t("rules.form.channelsLabel")}
                </span>
                <span className={styles.fieldHint}>
                  {channels.length === 0
                    ? t("rules.form.noChannelsHint")
                    : channelIds.length === 0
                      ? t("rules.form.noChannelsLinkedHint")
                      : t("rules.form.channelsHint")}
                </span>
                {channels.length > 0 ? (
                  <div className={styles.chipList}>
                    {channels.map((ch, idx) => (
                      <button
                        key={ch.id}
                        ref={
                          idx === 0
                            ? (el) => {
                                fieldRefs.current.channel_ids = el;
                              }
                            : undefined
                        }
                        type="button"
                        className={styles.chip}
                        aria-pressed={channelIds.includes(ch.id)}
                        onClick={() => {
                          setChannelIds((prev) => toggleListItem(prev, ch.id));
                          clearFieldError("channel_ids");
                        }}
                      >
                        <ChannelIcon type={ch.channel_type} size={14} />
                        <span>
                          {ch.enabled
                            ? ch.name
                            : t("rules.summary.disabledChannelTag", {
                                name: ch.name,
                              })}
                        </span>
                      </button>
                    ))}
                  </div>
                ) : null}
                {renderFieldError("channel_ids")}
              </div>

              <div className={styles.splitRow}>
                <div className={styles.field}>
                  <label
                    htmlFor={fid("cooldown_seconds")}
                    className={styles.fieldLabel}
                  >
                    {t("rules.form.cooldownLabel")}
                  </label>
                  <div className={styles.sliderRow}>
                    <input
                      type="range"
                      min={0}
                      max={MAX_COOLDOWN_SLIDER_SECONDS}
                      step={5}
                      className={styles.slider}
                      aria-label={t("rules.form.cooldownSliderAria")}
                      value={sliderCooldown}
                      onChange={(event) => {
                        setCooldownText(event.target.value);
                        clearFieldError("cooldown_seconds");
                      }}
                    />
                    <input
                      ref={(el) => {
                        fieldRefs.current.cooldown_seconds = el;
                      }}
                      id={fid("cooldown_seconds")}
                      type="number"
                      min={0}
                      step={1}
                      className={`${styles.input} ${styles.cooldownBox} ${styles.monoNum}`}
                      aria-label={t("rules.form.cooldownNumberAria")}
                      value={cooldownText}
                      aria-invalid={
                        fieldErrors.cooldown_seconds ? "true" : undefined
                      }
                      aria-describedby={
                        fieldErrors.cooldown_seconds
                          ? errId("cooldown_seconds")
                          : undefined
                      }
                      onChange={(event) => {
                        setCooldownText(event.target.value);
                        clearFieldError("cooldown_seconds");
                      }}
                    />
                    <span className={styles.unitLabel}>
                      {t("rules.form.cooldownUnit")}
                    </span>
                  </div>
                  {renderFieldError("cooldown_seconds")}
                </div>

                <div className={styles.field}>
                  <label
                    htmlFor={fid("media_mode")}
                    className={styles.fieldLabel}
                  >
                    {t("rules.form.mediaModeLabel")}
                  </label>
                  <select
                    ref={(el) => {
                      fieldRefs.current.media_mode = el;
                    }}
                    id={fid("media_mode")}
                    className={styles.select}
                    value={mediaMode}
                    aria-invalid={fieldErrors.media_mode ? "true" : undefined}
                    aria-describedby={
                      fieldErrors.media_mode ? errId("media_mode") : undefined
                    }
                    onChange={(event) => {
                      setMediaMode(event.target.value as RuleMediaMode);
                      clearFieldError("media_mode");
                    }}
                  >
                    <option value="none">{t("rules.media.none")}</option>
                    <option value="snapshot">
                      {t("rules.media.snapshot")}
                    </option>
                    <option value="clip">{t("rules.media.clip")}</option>
                  </select>
                  {renderFieldError("media_mode")}
                </div>
              </div>
            </div>
          </div>
        </div>
      </form>
    </Dialog>
  );
}
