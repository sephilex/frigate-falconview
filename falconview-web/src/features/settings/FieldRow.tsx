/**
 * Reusable FieldRow + typed config input controls wired to SettingsContext.
 */
import { useId, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import {
  getConfigPath,
  isRedactedCredentialValue,
  MASKED_CREDENTIAL_PLACEHOLDER,
  resolveInheritance,
} from "./configOps";
import { EffectBadge } from "./EffectBadge";
import { InheritanceChip } from "./InheritanceChip";
import { useSettingsContext } from "./SettingsContext";
import type { EffectTier } from "./types";
import styles from "./Settings.module.css";

type BaseFieldProps = {
  path: string;
  label: string;
  hint?: string;
  globalPath?: string;
  effectTier?: EffectTier;
  explicitTopic?: string;
  explicitRequiresRestart?: boolean;
};

export function FieldRow({
  path,
  label,
  hint,
  globalPath,
  effectTier,
  children,
}: {
  path: string;
  label: string;
  hint?: string;
  globalPath?: string;
  effectTier?: EffectTier;
  children: ReactNode;
}) {
  const { t } = useTranslation(["fv/settings"]);
  const {
    config,
    isDirty,
    fieldErrors,
    recentlySavedPaths,
    getValue,
    stagePatch,
  } = useSettingsContext();

  const dirty = isDirty(path);
  const error = fieldErrors[path];
  const saved = recentlySavedPaths.has(path);

  let inheritNode: ReactNode = null;
  if (globalPath) {
    const camVal = getValue(path, undefined);
    const globalVal = getConfigPath(config, globalPath);
    const state = resolveInheritance(camVal, globalVal);
    inheritNode = (
      <InheritanceChip
        state={state}
        globalValue={globalVal}
        onResetToGlobal={() => stagePatch(path, undefined)}
      />
    );
  }

  return (
    <div className={styles.fieldRow} data-path={path}>
      <div className={styles.fieldHeader}>
        <div className={styles.fieldTitleGroup}>
          <span className={styles.fieldLabel}>{label}</span>
          <EffectBadge path={path} tier={effectTier} recentlySaved={saved} />
          {dirty ? (
            <span className={styles.modifiedPill}>
              <span className={styles.modifiedDot} aria-hidden />
              {t("inheritance.modified")}
            </span>
          ) : null}
        </div>
        {inheritNode}
      </div>

      <div className={styles.fieldControlWrap}>
        {children}
        {hint ? <span className={styles.metaText}>{hint}</span> : null}
        {error ? (
          <span className={styles.fieldError} role="alert">
            {error}
          </span>
        ) : null}
      </div>
    </div>
  );
}

export function ConfigSwitchField({
  path,
  label,
  hint,
  globalPath,
  fallback = false,
  effectTier,
  explicitTopic,
  explicitRequiresRestart,
}: BaseFieldProps & { fallback?: boolean }) {
  const { t } = useTranslation(["fv/settings"]);
  const { config, getValue, stagePatch } = useSettingsContext();
  const effectiveFallback = globalPath
    ? Boolean(getConfigPath(config, globalPath) ?? fallback)
    : fallback;
  const checked = Boolean(getValue(path, effectiveFallback));

  return (
    <FieldRow
      path={path}
      label={label}
      hint={hint}
      globalPath={globalPath}
      effectTier={effectTier}
    >
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        aria-label={label}
        className={styles.switchBtn}
        onClick={() =>
          stagePatch(path, !checked, { explicitTopic, explicitRequiresRestart })
        }
      >
        <span className={styles.switchTrack} aria-hidden />
        <span>{checked ? t("common.enabled") : t("common.disabled")}</span>
      </button>
    </FieldRow>
  );
}

export function ConfigTextField({
  path,
  label,
  hint,
  globalPath,
  placeholder,
  type = "text",
  fallback = "",
  effectTier,
  explicitTopic,
  explicitRequiresRestart,
}: BaseFieldProps & {
  placeholder?: string;
  type?: "text" | "password";
  fallback?: string;
}) {
  const id = useId();
  const { config, getValue, getSavedValue, stagePatch } = useSettingsContext();
  const effectiveFallback = globalPath
    ? String(getConfigPath(config, globalPath) ?? fallback)
    : fallback;
  const raw = getValue<string | null | undefined>(path, undefined);
  const isRedacted = type === "password" && isRedactedCredentialValue(raw);
  const display =
    raw === undefined || raw === null || isRedacted ? "" : String(raw);
  const resolvedPlaceholder =
    (isRedacted ? MASKED_CREDENTIAL_PLACEHOLDER : placeholder) ||
    effectiveFallback ||
    undefined;

  return (
    <FieldRow
      path={path}
      label={label}
      hint={hint}
      globalPath={globalPath}
      effectTier={effectTier}
    >
      <input
        id={id}
        type={type}
        autoComplete={type === "password" ? "new-password" : "off"}
        className={styles.input}
        aria-label={label}
        placeholder={resolvedPlaceholder}
        value={display}
        onChange={(e) => {
          const val = e.target.value;
          const savedRaw = getSavedValue(path);
          if (
            type === "password" &&
            val === "" &&
            isRedactedCredentialValue(savedRaw)
          ) {
            stagePatch(path, savedRaw, {
              explicitTopic,
              explicitRequiresRestart,
            });
            return;
          }
          stagePatch(path, val === "" && globalPath ? undefined : val, {
            explicitTopic,
            explicitRequiresRestart,
          });
        }}
      />
    </FieldRow>
  );
}

export function ConfigNumberField({
  path,
  label,
  hint,
  globalPath,
  step = "1",
  min,
  max,
  fallback,
  effectTier,
  explicitTopic,
  explicitRequiresRestart,
}: BaseFieldProps & {
  step?: string;
  min?: number;
  max?: number;
  fallback?: number;
}) {
  const id = useId();
  const { config, getValue, stagePatch } = useSettingsContext();
  const globalVal = globalPath ? getConfigPath(config, globalPath) : undefined;
  const effectiveFallback =
    typeof globalVal === "number" ? globalVal : fallback;
  const raw = getValue<number | null | undefined>(path, undefined);

  return (
    <FieldRow
      path={path}
      label={label}
      hint={hint}
      globalPath={globalPath}
      effectTier={effectTier}
    >
      <input
        id={id}
        type="number"
        step={step}
        min={min}
        max={max}
        className={`${styles.input} tabular`}
        aria-label={label}
        placeholder={
          effectiveFallback !== undefined
            ? String(effectiveFallback)
            : undefined
        }
        value={typeof raw === "number" ? String(raw) : ""}
        onChange={(e) => {
          const val = e.target.value;
          if (val === "") {
            stagePatch(path, undefined, {
              explicitTopic,
              explicitRequiresRestart,
            });
            return;
          }
          const num = Number(val);
          if (Number.isFinite(num)) {
            stagePatch(path, num, { explicitTopic, explicitRequiresRestart });
          }
        }}
      />
    </FieldRow>
  );
}

export function ConfigSelectField({
  path,
  label,
  hint,
  globalPath,
  options,
  fallback = "",
  effectTier,
  explicitTopic,
  explicitRequiresRestart,
}: BaseFieldProps & {
  options: readonly { value: string; label: string }[];
  fallback?: string;
}) {
  const id = useId();
  const { config, getValue, stagePatch } = useSettingsContext();
  const globalVal = globalPath ? getConfigPath(config, globalPath) : undefined;
  const current = getValue<string | undefined>(
    path,
    typeof globalVal === "string" ? globalVal : fallback,
  );

  return (
    <FieldRow
      path={path}
      label={label}
      hint={hint}
      globalPath={globalPath}
      effectTier={effectTier}
    >
      <select
        id={id}
        className={styles.select}
        aria-label={label}
        value={current ?? ""}
        onChange={(e) =>
          stagePatch(path, e.target.value, {
            explicitTopic,
            explicitRequiresRestart,
          })
        }
      >
        {options.map((opt) => (
          <option key={opt.value} value={opt.value}>
            {opt.label}
          </option>
        ))}
      </select>
    </FieldRow>
  );
}

export function ConfigTagsField({
  path,
  label,
  hint,
  globalPath,
  effectTier,
  explicitTopic,
  explicitRequiresRestart,
}: BaseFieldProps) {
  const { t } = useTranslation(["fv/settings"]);
  const { config, getValue, stagePatch } = useSettingsContext();
  const globalVal = globalPath ? getConfigPath(config, globalPath) : undefined;
  const val = getValue<string[] | undefined>(
    path,
    Array.isArray(globalVal) ? (globalVal as string[]) : undefined,
  );
  const text = Array.isArray(val) ? val.join(", ") : "";

  return (
    <FieldRow
      path={path}
      label={label}
      hint={hint ?? t("common.commaSeparated")}
      globalPath={globalPath}
      effectTier={effectTier}
    >
      <input
        type="text"
        className={styles.input}
        aria-label={label}
        value={text}
        onChange={(e) => {
          const items = e.target.value
            .split(",")
            .map((s) => s.trim())
            .filter(Boolean);
          stagePatch(path, items, { explicitTopic, explicitRequiresRestart });
        }}
      />
    </FieldRow>
  );
}
