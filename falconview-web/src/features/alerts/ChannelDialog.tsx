import { CircleAlert, Plus, Trash2, X } from "lucide-react";
import { useId, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Dialog } from "@/components/Dialog";
import controls from "@/components/controls.module.css";
import { useToast } from "@/components/toastContext";
import {
  createChannel,
  extractApiErrorMessage,
  isConflictError,
  parseValidationDetail,
  updateChannel,
} from "./api";
import { ChannelIcon } from "./ChannelIcon";
import {
  CHANNEL_SECRET_SPECS,
  CHANNEL_TYPES,
  DEFAULT_BARK_SERVER_URL,
  DEFAULT_SMTP_PORT,
  REDACTED_CREDENTIAL_SENTINEL,
} from "./constants";
import type { ChannelType, NotifyChannel } from "./types";
import { WebPushStatusPanel } from "./WebPushStatusPanel";
import styles from "./Alerts.module.css";

type SecretMode = "saved" | "edit" | "clear";

type HeaderRow = {
  id: string;
  key: string;
  value: string;
};

type FormSnapshot = {
  channelType: ChannelType;
  name: string;
  enabled: boolean;
  url: string;
  headers: HeaderRow[];
  chatId: string;
  serverUrl: string;
  smtpHost: string;
  smtpPort: string;
  useTls: boolean;
  username: string;
  fromAddr: string;
  toAddrs: string[];
  targetUsers: string[];
  secretModes: Record<string, SecretMode>;
  secretValues: Record<string, string>;
};

function buildInitialSnapshot(channel: NotifyChannel | null): FormSnapshot {
  const channelType: ChannelType = channel?.channel_type ?? "webhook";
  const cfg = channel?.config ?? {};

  const rawHeaders =
    cfg.headers &&
    typeof cfg.headers === "object" &&
    !Array.isArray(cfg.headers)
      ? (cfg.headers as Record<string, unknown>)
      : {};
  const headers: HeaderRow[] = Object.entries(rawHeaders).map(
    ([key, value], index) => ({
      id: `h-${index}-${key}`,
      key,
      value: String(value ?? ""),
    }),
  );

  const rawToAddrs = Array.isArray(cfg.to_addrs)
    ? cfg.to_addrs.map((item) => String(item))
    : [];
  const rawTargetUsers = Array.isArray(cfg.target_users)
    ? cfg.target_users.map((item) => String(item))
    : [];

  const secretModes: Record<string, SecretMode> = {};
  const secretValues: Record<string, string> = {};
  for (const spec of CHANNEL_SECRET_SPECS[channelType]) {
    const raw = cfg[spec.name];
    if (channel && raw === REDACTED_CREDENTIAL_SENTINEL) {
      secretModes[spec.name] = "saved";
      secretValues[spec.name] = "";
    } else {
      secretModes[spec.name] = "edit";
      secretValues[spec.name] = "";
    }
  }

  return {
    channelType,
    name: channel?.name ?? "",
    enabled: channel?.enabled ?? true,
    url:
      channelType === "webhook" && typeof cfg.url === "string" ? cfg.url : "",
    headers,
    chatId: typeof cfg.chat_id === "string" ? cfg.chat_id : "",
    serverUrl:
      typeof cfg.server_url === "string"
        ? cfg.server_url
        : DEFAULT_BARK_SERVER_URL,
    smtpHost: typeof cfg.smtp_host === "string" ? cfg.smtp_host : "",
    smtpPort:
      typeof cfg.smtp_port === "number"
        ? String(cfg.smtp_port)
        : String(DEFAULT_SMTP_PORT),
    useTls: typeof cfg.use_tls === "boolean" ? cfg.use_tls : true,
    username: typeof cfg.username === "string" ? cfg.username : "",
    fromAddr: typeof cfg.from_addr === "string" ? cfg.from_addr : "",
    toAddrs: rawToAddrs,
    targetUsers: rawTargetUsers,
    secretModes,
    secretValues,
  };
}

function isValidHttpUrl(value: string): boolean {
  try {
    const parsed = new URL(value.trim());
    return (
      (parsed.protocol === "http:" || parsed.protocol === "https:") &&
      Boolean(parsed.host)
    );
  } catch {
    return false;
  }
}

type ChannelDialogProps = {
  open: boolean;
  channel: NotifyChannel | null;
  onClose: () => void;
  onSaved: (channel: NotifyChannel, isNew: boolean) => void;
};

export function ChannelDialog({
  open,
  channel,
  onClose,
  onSaved,
}: ChannelDialogProps) {
  if (!open) return null;
  return (
    <ChannelDialogInner
      key={channel?.id ?? "create"}
      channel={channel}
      onClose={onClose}
      onSaved={onSaved}
    />
  );
}

function ChannelDialogInner({
  channel,
  onClose,
  onSaved,
}: Omit<ChannelDialogProps, "open">) {
  const { t } = useTranslation(["fv/alerts", "fv/common"]);
  const toast = useToast();
  const isEdit = channel !== null;

  const initial = useMemo(() => buildInitialSnapshot(channel), [channel]);
  const [channelType, setChannelType] = useState<ChannelType>(
    initial.channelType,
  );
  const [name, setName] = useState(initial.name);
  const [enabled, setEnabled] = useState(initial.enabled);
  const [url, setUrl] = useState(initial.url);
  const [headers, setHeaders] = useState<HeaderRow[]>(initial.headers);
  const [chatId, setChatId] = useState(initial.chatId);
  const [serverUrl, setServerUrl] = useState(initial.serverUrl);
  const [smtpHost, setSmtpHost] = useState(initial.smtpHost);
  const [smtpPort, setSmtpPort] = useState(initial.smtpPort);
  const [useTls, setUseTls] = useState(initial.useTls);
  const [username, setUsername] = useState(initial.username);
  const [fromAddr, setFromAddr] = useState(initial.fromAddr);
  const [toAddrs, setToAddrs] = useState<string[]>(initial.toAddrs);
  const [toAddrInput, setToAddrInput] = useState("");
  const [targetUsers, setTargetUsers] = useState<string[]>(initial.targetUsers);
  const [targetUserInput, setTargetUserInput] = useState("");

  const [secretModes, setSecretModes] = useState<Record<string, SecretMode>>(
    initial.secretModes,
  );
  const [secretValues, setSecretValues] = useState<Record<string, string>>(
    initial.secretValues,
  );

  const [conflictMode, setConflictMode] = useState(false);
  const [saving, setSaving] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);

  const headerSeqRef = useRef(0);
  const fieldRefs = useRef<Record<string, HTMLElement | null>>({});

  const formId = useId();
  const fid = (field: string) => `${formId}-${field}`;
  const errId = (field: string) => `${formId}-err-${field}`;

  const isDirty = useMemo(() => {
    const currentSignature = JSON.stringify({
      channelType,
      name,
      enabled,
      url,
      headers: headers.map(({ key, value }) => ({ key, value })),
      chatId,
      serverUrl,
      smtpHost,
      smtpPort,
      useTls,
      username,
      fromAddr,
      toAddrs,
      toAddrInput,
      targetUsers,
      targetUserInput,
      secretModes,
      secretValues,
    });
    const initialSignature = JSON.stringify({
      channelType: initial.channelType,
      name: initial.name,
      enabled: initial.enabled,
      url: initial.url,
      headers: initial.headers.map(({ key, value }) => ({ key, value })),
      chatId: initial.chatId,
      serverUrl: initial.serverUrl,
      smtpHost: initial.smtpHost,
      smtpPort: initial.smtpPort,
      useTls: initial.useTls,
      username: initial.username,
      fromAddr: initial.fromAddr,
      toAddrs: initial.toAddrs,
      toAddrInput: "",
      targetUsers: initial.targetUsers,
      targetUserInput: "",
      secretModes: initial.secretModes,
      secretValues: initial.secretValues,
    });
    return currentSignature !== initialSignature;
  }, [
    channelType,
    name,
    enabled,
    url,
    headers,
    chatId,
    serverUrl,
    smtpHost,
    smtpPort,
    useTls,
    username,
    fromAddr,
    toAddrs,
    toAddrInput,
    targetUsers,
    targetUserInput,
    secretModes,
    secretValues,
    initial,
  ]);

  const requestClose = () => {
    if (saving) return;
    if (isDirty && !window.confirm(t("channels.form.discardConfirm"))) {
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

  const handleSelectType = (nextType: ChannelType) => {
    if (isEdit || nextType === channelType) return;
    setChannelType(nextType);
    const nextModes: Record<string, SecretMode> = {};
    const nextVals: Record<string, string> = {};
    for (const spec of CHANNEL_SECRET_SPECS[nextType]) {
      nextModes[spec.name] = "edit";
      nextVals[spec.name] = "";
    }
    setSecretModes(nextModes);
    setSecretValues(nextVals);
    setFieldErrors({});
    setFormError(null);
  };

  const setSecretMode = (field: string, mode: SecretMode) => {
    setSecretModes((prev) => ({ ...prev, [field]: mode }));
    if (mode !== "edit") {
      setSecretValues((prev) => ({ ...prev, [field]: "" }));
    }
    clearFieldError(field);
  };

  const setSecretValue = (field: string, value: string) => {
    setSecretValues((prev) => ({ ...prev, [field]: value }));
    clearFieldError(field);
  };

  const addHeaderRow = () => {
    headerSeqRef.current += 1;
    setHeaders((prev) => [
      ...prev,
      { id: `new-${headerSeqRef.current}`, key: "", value: "" },
    ]);
    clearFieldError("headers");
  };

  const updateHeaderRow = (
    id: string,
    part: "key" | "value",
    nextValue: string,
  ) => {
    setHeaders((prev) =>
      prev.map((row) => (row.id === id ? { ...row, [part]: nextValue } : row)),
    );
    clearFieldError("headers");
  };

  const removeHeaderRow = (id: string) => {
    setHeaders((prev) => prev.filter((row) => row.id !== id));
    clearFieldError("headers");
  };

  const commitPendingToAddrs = (): string[] => {
    const tokens = toAddrInput
      .split(/[,\s]+/)
      .map((item) => item.trim())
      .filter(Boolean);
    if (tokens.length === 0) return toAddrs;
    const merged = Array.from(new Set([...toAddrs, ...tokens]));
    setToAddrs(merged);
    setToAddrInput("");
    return merged;
  };

  const commitPendingTargetUsers = (): string[] => {
    const tokens = targetUserInput
      .split(/[,\s]+/)
      .map((item) => item.trim())
      .filter(Boolean);
    if (tokens.length === 0) return targetUsers;
    const merged = Array.from(new Set([...targetUsers, ...tokens]));
    setTargetUsers(merged);
    setTargetUserInput("");
    return merged;
  };

  const focusFirstError = (errors: Record<string, string>) => {
    const firstKey = Object.keys(errors)[0];
    if (!firstKey) return;
    queueMicrotask(() => {
      fieldRefs.current[firstKey]?.focus();
    });
  };

  const validateAndBuildConfig = (): {
    valid: boolean;
    config: Record<string, unknown>;
  } => {
    const errors: Record<string, string> = {};
    const trimmedName = name.trim();
    if (!trimmedName) {
      errors.name = t("channels.form.nameRequired");
    }

    const config: Record<string, unknown> = {};

    const readSecret = (spec: { name: string; required: boolean }) => {
      const mode = secretModes[spec.name] ?? "edit";
      const val = secretValues[spec.name] ?? "";
      const hadSaved =
        isEdit && channel?.config[spec.name] === REDACTED_CREDENTIAL_SENTINEL;

      if (mode === "saved" && !conflictMode) {
        return;
      }

      if (mode === "clear") {
        if (spec.required) {
          errors[spec.name] = t("channels.form.requiredField");
          return;
        }
        config[spec.name] = conflictMode ? "" : null;
        return;
      }

      const trimmed = val.trim();
      if (!trimmed) {
        if (spec.required) {
          errors[spec.name] = t("channels.form.requiredField");
          return;
        }
        if (conflictMode) {
          config[spec.name] = "";
        } else if (isEdit && hadSaved) {
          config[spec.name] = null;
        }
        return;
      }

      if (spec.name === "url" && !isValidHttpUrl(trimmed)) {
        errors[spec.name] = t("channels.form.urlInvalid");
        return;
      }

      config[spec.name] = spec.name === "url" ? trimmed : val;
    };

    for (const spec of CHANNEL_SECRET_SPECS[channelType]) {
      readSecret(spec);
    }

    if (channelType === "webhook") {
      const trimmedUrl = url.trim();
      if (!trimmedUrl) {
        errors.url = t("channels.form.requiredField");
      } else if (!isValidHttpUrl(trimmedUrl)) {
        errors.url = t("channels.form.urlInvalid");
      } else {
        config.url = trimmedUrl;
      }

      const headerMap: Record<string, string> = {};
      for (const row of headers) {
        const hk = row.key.trim();
        const hv = row.value;
        if (!hk && !hv.trim()) continue;
        if (!hk || !/^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/.test(hk)) {
          errors.headers = t("channels.form.headersHint");
          break;
        }
        headerMap[hk] = hv;
      }
      config.headers = headerMap;
    } else if (channelType === "telegram") {
      const trimmedChat = chatId.trim();
      if (!trimmedChat) {
        errors.chat_id = t("channels.form.requiredField");
      } else {
        config.chat_id = trimmedChat;
      }
    } else if (channelType === "bark") {
      const trimmedServer = serverUrl.trim() || DEFAULT_BARK_SERVER_URL;
      if (!isValidHttpUrl(trimmedServer)) {
        errors.server_url = t("channels.form.urlInvalid");
      } else {
        config.server_url = trimmedServer;
      }
    } else if (channelType === "email") {
      const trimmedHost = smtpHost.trim();
      if (!trimmedHost) {
        errors.smtp_host = t("channels.form.requiredField");
      } else {
        config.smtp_host = trimmedHost;
      }

      const portNum = Number(smtpPort.trim());
      if (
        !smtpPort.trim() ||
        !Number.isInteger(portNum) ||
        portNum < 1 ||
        portNum > 65535
      ) {
        errors.smtp_port = t("channels.form.portInvalid");
      } else {
        config.smtp_port = portNum;
      }

      config.use_tls = useTls;

      const trimmedUser = username.trim();
      if (!trimmedUser) {
        errors.username = t("channels.form.requiredField");
      } else {
        config.username = trimmedUser;
      }

      const trimmedFrom = fromAddr.trim();
      if (trimmedFrom) {
        if (!trimmedFrom.includes("@")) {
          errors.from_addr = t("channels.form.emailInvalid");
        } else {
          config.from_addr = trimmedFrom;
        }
      } else if (isEdit) {
        config.from_addr = null;
      }

      const resolvedRecipients = commitPendingToAddrs();
      if (resolvedRecipients.length === 0) {
        errors.to_addrs = t("channels.form.toAddrsRequired");
      } else if (resolvedRecipients.some((addr) => !addr.includes("@"))) {
        errors.to_addrs = t("channels.form.emailInvalid");
      } else {
        config.to_addrs = resolvedRecipients;
      }
    } else if (channelType === "webpush") {
      config.target_users = commitPendingTargetUsers();
    }

    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors);
      focusFirstError(errors);
      return { valid: false, config };
    }

    return { valid: true, config };
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (saving) return;

    setFormError(null);
    const { valid, config } = validateAndBuildConfig();
    if (!valid) return;

    setSaving(true);
    try {
      let saved: NotifyChannel;
      if (isEdit && channel) {
        saved = await updateChannel(channel.id, {
          name: name.trim(),
          enabled,
          config,
        });
        toast.success(t("channels.form.savedToast"));
      } else {
        saved = await createChannel({
          name: name.trim(),
          channel_type: channelType,
          enabled,
          config,
        });
        toast.success(t("channels.form.createdToast"));
      }
      onSaved(saved, !isEdit);
      onClose();
    } catch (error) {
      if (isConflictError(error)) {
        setConflictMode(true);
        const resetModes: Record<string, SecretMode> = {};
        const resetVals: Record<string, string> = {};
        for (const spec of CHANNEL_SECRET_SPECS[channelType]) {
          resetModes[spec.name] = "edit";
          resetVals[spec.name] = secretValues[spec.name] ?? "";
        }
        setSecretModes(resetModes);
        setSecretValues(resetVals);
        setFormError(t("channels.form.conflictBanner"));
        const firstSecret = CHANNEL_SECRET_SPECS[channelType][0]?.name;
        if (firstSecret) {
          queueMicrotask(() => fieldRefs.current[firstSecret]?.focus());
        }
      } else {
        const parsed = parseValidationDetail(error, {
          stripConfigPrefix: true,
        });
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
              t("channels.form.saveFailed", { reason: "" }),
            ),
          );
        }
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

  const renderSecretField = (options: {
    name: string;
    required: boolean;
    label: string;
    hint?: string;
    placeholder?: string;
    inputType?: "password" | "url";
  }) => {
    const {
      name: fieldName,
      required,
      label,
      hint,
      placeholder,
      inputType = "password",
    } = options;
    const mode = secretModes[fieldName] ?? "edit";
    const hadSaved =
      isEdit && channel?.config[fieldName] === REDACTED_CREDENTIAL_SENTINEL;
    const error = fieldErrors[fieldName];

    return (
      <div className={styles.field} key={fieldName}>
        <label htmlFor={fid(fieldName)} className={styles.fieldLabel}>
          {label}
        </label>
        {hint ? <span className={styles.fieldHint}>{hint}</span> : null}

        {mode === "saved" ? (
          <>
            <div className={styles.secretSavedRow}>
              <span className={`mono ${styles.grow}`}>
                {t("channels.form.savedCredential")}
              </span>
              <button
                type="button"
                className={`${controls.button} ${styles.compactBtn}`}
                onClick={() => setSecretMode(fieldName, "edit")}
              >
                {t("channels.form.replaceSecret")}
              </button>
              {!required ? (
                <button
                  type="button"
                  className={`${controls.button} ${styles.compactBtn} ${styles.ghostBtn}`}
                  onClick={() => setSecretMode(fieldName, "clear")}
                >
                  {t("channels.form.clearSecret")}
                </button>
              ) : null}
            </div>
            <span className={styles.fieldHint}>
              {t("channels.form.savedCredentialHint")}
            </span>
          </>
        ) : mode === "clear" ? (
          <div className={styles.secretSavedRow}>
            <span className={styles.grow}>
              {t("channels.form.willClearSecret")}
            </span>
            <button
              type="button"
              className={`${controls.button} ${styles.compactBtn}`}
              onClick={() => setSecretMode(fieldName, "saved")}
            >
              {t("channels.form.undoClear")}
            </button>
          </div>
        ) : (
          <div className={styles.inlineAddRow}>
            <input
              ref={(el) => {
                fieldRefs.current[fieldName] = el;
              }}
              id={fid(fieldName)}
              type={inputType}
              className={styles.input}
              autoComplete="off"
              spellCheck={false}
              placeholder={placeholder}
              value={secretValues[fieldName] ?? ""}
              aria-invalid={error ? "true" : undefined}
              aria-describedby={error ? errId(fieldName) : undefined}
              onChange={(event) =>
                setSecretValue(fieldName, event.target.value)
              }
            />
            {hadSaved && !conflictMode ? (
              <button
                type="button"
                className={`${controls.button} ${styles.compactBtn}`}
                onClick={() => setSecretMode(fieldName, "saved")}
              >
                {t("channels.form.cancelReplace")}
              </button>
            ) : null}
          </div>
        )}
        {renderFieldError(fieldName)}
      </div>
    );
  };

  return (
    <Dialog
      open
      size="form"
      title={
        isEdit
          ? t("channels.form.editTitle", { name: channel.name })
          : t("channels.form.addTitle")
      }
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
              ? t("channels.form.submitting")
              : isEdit
                ? t("channels.form.submitSave")
                : t("channels.form.submitCreate")}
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
            data-testid="channel-form-error"
          >
            <CircleAlert size={16} strokeWidth={1.75} aria-hidden />
            <span>{formError}</span>
          </div>
        ) : null}

        {!isEdit ? (
          <div className={styles.field}>
            <span className={styles.fieldLabel}>
              {t("channels.form.typeLabel")}
            </span>
            <div className={styles.typeGrid}>
              {CHANNEL_TYPES.map((type) => (
                <button
                  key={type}
                  type="button"
                  className={styles.typeOption}
                  aria-pressed={channelType === type}
                  onClick={() => handleSelectType(type)}
                >
                  <ChannelIcon type={type} size={18} />
                  <span>{t(`channelTypes.${type}.label`)}</span>
                </button>
              ))}
            </div>
            <span className={styles.fieldHint}>
              {t(`channelTypes.${channelType}.description`)}
            </span>
          </div>
        ) : (
          <div className={styles.field}>
            <span className={styles.fieldLabel}>
              {t("channels.form.typeLabel")}
            </span>
            <div>
              <span className={styles.pill} data-tone="accent">
                <ChannelIcon type={channelType} size={14} />
                <span>{t(`channelTypes.${channelType}.label`)}</span>
              </span>
            </div>
          </div>
        )}

        <div className={styles.field}>
          <label htmlFor={fid("name")} className={styles.fieldLabel}>
            {t("channels.form.nameLabel")}
          </label>
          <input
            ref={(el) => {
              fieldRefs.current.name = el;
            }}
            id={fid("name")}
            type="text"
            className={styles.input}
            placeholder={t("channels.form.namePlaceholder")}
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
                  name: t("channels.form.nameRequired"),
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
          <span>{t("channels.enabled")}</span>
        </label>

        {channelType === "webhook" ? (
          <>
            <div className={styles.field}>
              <label htmlFor={fid("url")} className={styles.fieldLabel}>
                {t("channels.form.urlLabel")}
              </label>
              <input
                ref={(el) => {
                  fieldRefs.current.url = el;
                }}
                id={fid("url")}
                type="url"
                className={styles.input}
                placeholder={t("channels.form.urlPlaceholder")}
                value={url}
                aria-invalid={fieldErrors.url ? "true" : undefined}
                aria-describedby={fieldErrors.url ? errId("url") : undefined}
                onChange={(event) => {
                  setUrl(event.target.value);
                  clearFieldError("url");
                }}
                onBlur={() => {
                  if (url.trim() && !isValidHttpUrl(url)) {
                    setFieldErrors((prev) => ({
                      ...prev,
                      url: t("channels.form.urlInvalid"),
                    }));
                  }
                }}
              />
              {renderFieldError("url")}
            </div>

            {renderSecretField({
              name: "secret",
              required: false,
              label: t("channels.form.secretLabel"),
              hint: t("channels.form.secretHint"),
            })}

            {renderSecretField({
              name: "auth_header",
              required: false,
              label: t("channels.form.authHeaderLabel"),
              hint: t("channels.form.authHeaderHint"),
            })}

            <div className={styles.field}>
              <span className={styles.fieldLabel}>
                {t("channels.form.headersLabel")}
              </span>
              <span className={styles.fieldHint}>
                {t("channels.form.headersHint")}
              </span>
              <div className={styles.kvList}>
                {headers.map((row) => (
                  <div key={row.id} className={styles.kvRow}>
                    <input
                      type="text"
                      className={styles.input}
                      placeholder={t("channels.form.headerNamePlaceholder")}
                      aria-label={t("channels.form.headerNamePlaceholder")}
                      value={row.key}
                      onChange={(event) =>
                        updateHeaderRow(row.id, "key", event.target.value)
                      }
                    />
                    <input
                      type="text"
                      className={styles.input}
                      placeholder={t("channels.form.headerValuePlaceholder")}
                      aria-label={t("channels.form.headerValuePlaceholder")}
                      value={row.value}
                      onChange={(event) =>
                        updateHeaderRow(row.id, "value", event.target.value)
                      }
                    />
                    <button
                      type="button"
                      className={styles.iconBtn}
                      aria-label={t("channels.form.removeHeader")}
                      onClick={() => removeHeaderRow(row.id)}
                    >
                      <Trash2 size={15} strokeWidth={1.75} aria-hidden />
                    </button>
                  </div>
                ))}
              </div>
              <div>
                <button
                  ref={(el) => {
                    fieldRefs.current.headers = el;
                  }}
                  type="button"
                  className={`${controls.button} ${styles.compactBtn}`}
                  onClick={addHeaderRow}
                >
                  <Plus size={14} strokeWidth={1.75} aria-hidden />
                  <span>{t("channels.form.addHeader")}</span>
                </button>
              </div>
              {renderFieldError("headers")}
            </div>
          </>
        ) : null}

        {channelType === "feishu" ? (
          <>
            {renderSecretField({
              name: "url",
              required: true,
              label: t("channels.form.urlLabel"),
              hint: t("channels.form.feishuUrlHint"),
              placeholder: t("channels.form.urlPlaceholder"),
              inputType: "url",
            })}
            {renderSecretField({
              name: "secret",
              required: false,
              label: t("channels.form.secretLabel"),
              hint: t("channels.form.secretHint"),
            })}
          </>
        ) : null}

        {channelType === "wecom"
          ? renderSecretField({
              name: "url",
              required: true,
              label: t("channels.form.urlLabel"),
              hint: t("channels.form.wecomUrlHint"),
              placeholder: t("channels.form.urlPlaceholder"),
              inputType: "url",
            })
          : null}

        {channelType === "telegram" ? (
          <>
            {renderSecretField({
              name: "bot_token",
              required: true,
              label: t("channels.form.botTokenLabel"),
              placeholder: t("channels.form.botTokenPlaceholder"),
            })}
            <div className={styles.field}>
              <label htmlFor={fid("chat_id")} className={styles.fieldLabel}>
                {t("channels.form.chatIdLabel")}
              </label>
              <input
                ref={(el) => {
                  fieldRefs.current.chat_id = el;
                }}
                id={fid("chat_id")}
                type="text"
                className={styles.input}
                placeholder={t("channels.form.chatIdPlaceholder")}
                value={chatId}
                aria-invalid={fieldErrors.chat_id ? "true" : undefined}
                aria-describedby={
                  fieldErrors.chat_id ? errId("chat_id") : undefined
                }
                onChange={(event) => {
                  setChatId(event.target.value);
                  clearFieldError("chat_id");
                }}
              />
              {renderFieldError("chat_id")}
            </div>
          </>
        ) : null}

        {channelType === "bark" ? (
          <>
            <div className={styles.field}>
              <label htmlFor={fid("server_url")} className={styles.fieldLabel}>
                {t("channels.form.serverUrlLabel")}
              </label>
              <input
                ref={(el) => {
                  fieldRefs.current.server_url = el;
                }}
                id={fid("server_url")}
                type="url"
                className={styles.input}
                placeholder={t("channels.form.serverUrlPlaceholder")}
                value={serverUrl}
                aria-invalid={fieldErrors.server_url ? "true" : undefined}
                aria-describedby={
                  fieldErrors.server_url ? errId("server_url") : undefined
                }
                onChange={(event) => {
                  setServerUrl(event.target.value);
                  clearFieldError("server_url");
                }}
              />
              {renderFieldError("server_url")}
            </div>
            {renderSecretField({
              name: "device_key",
              required: true,
              label: t("channels.form.deviceKeyLabel"),
            })}
          </>
        ) : null}

        {channelType === "email" ? (
          <>
            <div className={styles.splitRow}>
              <div className={styles.field}>
                <label htmlFor={fid("smtp_host")} className={styles.fieldLabel}>
                  {t("channels.form.smtpHostLabel")}
                </label>
                <input
                  ref={(el) => {
                    fieldRefs.current.smtp_host = el;
                  }}
                  id={fid("smtp_host")}
                  type="text"
                  className={styles.input}
                  placeholder={t("channels.form.smtpHostPlaceholder")}
                  value={smtpHost}
                  aria-invalid={fieldErrors.smtp_host ? "true" : undefined}
                  aria-describedby={
                    fieldErrors.smtp_host ? errId("smtp_host") : undefined
                  }
                  onChange={(event) => {
                    setSmtpHost(event.target.value);
                    clearFieldError("smtp_host");
                  }}
                />
                {renderFieldError("smtp_host")}
              </div>
              <div className={styles.field}>
                <label htmlFor={fid("smtp_port")} className={styles.fieldLabel}>
                  {t("channels.form.smtpPortLabel")}
                </label>
                <input
                  ref={(el) => {
                    fieldRefs.current.smtp_port = el;
                  }}
                  id={fid("smtp_port")}
                  type="number"
                  min={1}
                  max={65535}
                  step={1}
                  className={`${styles.input} ${styles.monoNum}`}
                  value={smtpPort}
                  aria-invalid={fieldErrors.smtp_port ? "true" : undefined}
                  aria-describedby={
                    fieldErrors.smtp_port ? errId("smtp_port") : undefined
                  }
                  onChange={(event) => {
                    setSmtpPort(event.target.value);
                    clearFieldError("smtp_port");
                  }}
                />
                {renderFieldError("smtp_port")}
              </div>
            </div>

            <label className={styles.checkRow}>
              <input
                type="checkbox"
                checked={useTls}
                onChange={(event) => setUseTls(event.target.checked)}
              />
              <span>{t("channels.form.useTlsLabel")}</span>
            </label>

            <div className={styles.field}>
              <label htmlFor={fid("username")} className={styles.fieldLabel}>
                {t("channels.form.usernameLabel")}
              </label>
              <input
                ref={(el) => {
                  fieldRefs.current.username = el;
                }}
                id={fid("username")}
                type="text"
                className={styles.input}
                placeholder={t("channels.form.usernamePlaceholder")}
                value={username}
                aria-invalid={fieldErrors.username ? "true" : undefined}
                aria-describedby={
                  fieldErrors.username ? errId("username") : undefined
                }
                onChange={(event) => {
                  setUsername(event.target.value);
                  clearFieldError("username");
                }}
              />
              {renderFieldError("username")}
            </div>

            {renderSecretField({
              name: "password",
              required: true,
              label: t("channels.form.passwordLabel"),
            })}

            <div className={styles.field}>
              <label htmlFor={fid("from_addr")} className={styles.fieldLabel}>
                {t("channels.form.fromAddrLabel")}
              </label>
              <input
                ref={(el) => {
                  fieldRefs.current.from_addr = el;
                }}
                id={fid("from_addr")}
                type="email"
                className={styles.input}
                placeholder={t("channels.form.fromAddrPlaceholder")}
                value={fromAddr}
                aria-invalid={fieldErrors.from_addr ? "true" : undefined}
                aria-describedby={
                  fieldErrors.from_addr ? errId("from_addr") : undefined
                }
                onChange={(event) => {
                  setFromAddr(event.target.value);
                  clearFieldError("from_addr");
                }}
              />
              {renderFieldError("from_addr")}
            </div>

            <div className={styles.field}>
              <label htmlFor={fid("to_addrs")} className={styles.fieldLabel}>
                {t("channels.form.toAddrsLabel")}
              </label>
              <span className={styles.fieldHint}>
                {t("channels.form.toAddrsHint")}
              </span>
              {toAddrs.length > 0 ? (
                <div className={styles.chipList}>
                  {toAddrs.map((addr) => (
                    <span key={addr} className={styles.removableChip}>
                      <span>{addr}</span>
                      <button
                        type="button"
                        className={styles.chipRemoveBtn}
                        aria-label={t("channels.form.removeRecipient", {
                          item: addr,
                        })}
                        onClick={() => {
                          setToAddrs((prev) =>
                            prev.filter((item) => item !== addr),
                          );
                          clearFieldError("to_addrs");
                        }}
                      >
                        <X size={12} strokeWidth={1.75} aria-hidden />
                      </button>
                    </span>
                  ))}
                </div>
              ) : null}
              <div className={styles.inlineAddRow}>
                <input
                  ref={(el) => {
                    fieldRefs.current.to_addrs = el;
                  }}
                  id={fid("to_addrs")}
                  type="email"
                  className={styles.input}
                  placeholder={t("channels.form.toAddrPlaceholder")}
                  value={toAddrInput}
                  aria-invalid={fieldErrors.to_addrs ? "true" : undefined}
                  aria-describedby={
                    fieldErrors.to_addrs ? errId("to_addrs") : undefined
                  }
                  onChange={(event) => {
                    setToAddrInput(event.target.value);
                    clearFieldError("to_addrs");
                  }}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" || event.key === ",") {
                      event.preventDefault();
                      commitPendingToAddrs();
                    }
                  }}
                />
                <button
                  type="button"
                  className={`${controls.button} ${styles.compactBtn}`}
                  onClick={() => commitPendingToAddrs()}
                >
                  {t("channels.form.addRecipient")}
                </button>
              </div>
              {renderFieldError("to_addrs")}
            </div>
          </>
        ) : null}

        {channelType === "webpush" ? (
          <>
            <div className={styles.field}>
              <label
                htmlFor={fid("target_users")}
                className={styles.fieldLabel}
              >
                {t("channels.form.targetUsersLabel")}
              </label>
              <span className={styles.fieldHint}>
                {t("channels.form.targetUsersHint")}
              </span>
              {targetUsers.length > 0 ? (
                <div className={styles.chipList}>
                  {targetUsers.map((user) => (
                    <span key={user} className={styles.removableChip}>
                      <span>{user}</span>
                      <button
                        type="button"
                        className={styles.chipRemoveBtn}
                        aria-label={t("channels.form.removeUser", {
                          item: user,
                        })}
                        onClick={() => {
                          setTargetUsers((prev) =>
                            prev.filter((item) => item !== user),
                          );
                          clearFieldError("target_users");
                        }}
                      >
                        <X size={12} strokeWidth={1.75} aria-hidden />
                      </button>
                    </span>
                  ))}
                </div>
              ) : null}
              <div className={styles.inlineAddRow}>
                <input
                  ref={(el) => {
                    fieldRefs.current.target_users = el;
                  }}
                  id={fid("target_users")}
                  type="text"
                  className={styles.input}
                  placeholder={t("channels.form.targetUserPlaceholder")}
                  value={targetUserInput}
                  aria-invalid={fieldErrors.target_users ? "true" : undefined}
                  aria-describedby={
                    fieldErrors.target_users ? errId("target_users") : undefined
                  }
                  onChange={(event) => {
                    setTargetUserInput(event.target.value);
                    clearFieldError("target_users");
                  }}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" || event.key === ",") {
                      event.preventDefault();
                      commitPendingTargetUsers();
                    }
                  }}
                />
                <button
                  type="button"
                  className={`${controls.button} ${styles.compactBtn}`}
                  onClick={() => commitPendingTargetUsers()}
                >
                  {t("channels.form.addUser")}
                </button>
              </div>
              {renderFieldError("target_users")}
            </div>

            <WebPushStatusPanel />
          </>
        ) : null}
      </form>
    </Dialog>
  );
}
