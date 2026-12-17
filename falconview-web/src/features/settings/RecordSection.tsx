/**
 * Recording, Snapshots, Review & Detection Policy section (/settings/record).
 * Global defaults plus per-camera overrides showing "Inherited from global" vs
 * "Overridden" and one-click "Reset to global" (DESIGN.md section 6.8).
 */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { SectionEffectSummary } from "./EffectBadge";
import {
  ConfigNumberField,
  ConfigSelectField,
  ConfigSwitchField,
  ConfigTagsField,
} from "./FieldRow";
import { useSettingsContext } from "./SettingsContext";
import styles from "./Settings.module.css";

const RETAIN_MODES = [
  { value: "all", label: "all" },
  { value: "motion", label: "motion" },
  { value: "active_objects", label: "active_objects" },
];

export function RecordSection() {
  const { t } = useTranslation(["fv/settings"]);
  const { cameraLabel } = useAuth();
  const { config } = useSettingsContext();
  const cameraNames = Object.keys(config?.cameras ?? {}).filter(
    (name) => !name.startsWith("_replay_"),
  );

  const [scope, setScope] = useState<string>("__global__");
  const isCam = scope !== "__global__" && cameraNames.includes(scope);
  const prefix = isCam ? `cameras.${scope}.` : "";
  const globalPrefix = isCam ? (p: string) => p : () => undefined;

  const sectionPaths = [
    `${prefix}detect.fps`,
    `${prefix}detect.width`,
    `${prefix}detect.height`,
    `${prefix}record.enabled`,
    `${prefix}record.continuous.days`,
    `${prefix}snapshots.enabled`,
    `${prefix}review.alerts.labels`,
  ];

  return (
    <div className={styles.fieldList}>
      <div className={styles.sectionLead}>
        <div>
          <h2>{t("record.heading")}</h2>
          <SectionEffectSummary paths={sectionPaths} />
        </div>

        <label className={styles.btnGroup}>
          <span className={styles.metaText}>{t("scope.target")}</span>
          <select
            className={controls.select}
            aria-label={t("scope.target")}
            data-testid="record-scope-select"
            value={scope}
            onChange={(e) => setScope(e.target.value)}
            style={{ inlineSize: "auto" }}
          >
            <option value="__global__">{t("scope.global")}</option>
            {cameraNames.map((cam) => (
              <option key={cam} value={cam}>
                {t("scope.camera", { name: cameraLabel(cam) })}
              </option>
            ))}
          </select>
        </label>
      </div>

      <section className={styles.card}>
        <h3>{t("record.cards.detectDefaults")}</h3>
        <ConfigNumberField
          path={`${prefix}detect.fps`}
          globalPath={globalPrefix("detect.fps")}
          label={t("record.fields.detectFps")}
          fallback={5}
        />
        <ConfigNumberField
          path={`${prefix}detect.width`}
          globalPath={globalPrefix("detect.width")}
          label={t("record.fields.detectWidth")}
          fallback={1280}
        />
        <ConfigNumberField
          path={`${prefix}detect.height`}
          globalPath={globalPrefix("detect.height")}
          label={t("record.fields.detectHeight")}
          fallback={720}
        />
      </section>

      <section className={styles.card}>
        <h3>{t("record.cards.recording")}</h3>
        <ConfigSwitchField
          path={`${prefix}record.enabled`}
          globalPath={globalPrefix("record.enabled")}
          label={t("record.fields.recordEnabled")}
          fallback
        />
        <ConfigNumberField
          path={`${prefix}record.continuous.days`}
          globalPath={globalPrefix("record.continuous.days")}
          label={t("record.fields.retainDays")}
          fallback={0}
        />
        <ConfigNumberField
          path={`${prefix}record.motion.days`}
          globalPath={globalPrefix("record.motion.days")}
          label={t("record.fields.motionRetainDays")}
          fallback={0}
        />
        <ConfigSelectField
          path={`${prefix}record.alerts.retain.mode`}
          globalPath={globalPrefix("record.alerts.retain.mode")}
          label={t("record.fields.retainMode")}
          options={RETAIN_MODES}
          fallback="motion"
        />
        <ConfigNumberField
          path={`${prefix}record.alerts.retain.days`}
          globalPath={globalPrefix("record.alerts.retain.days")}
          label={t("record.fields.alertsRetainDays")}
          fallback={30}
        />
        <ConfigNumberField
          path={`${prefix}record.alerts.pre_capture`}
          globalPath={globalPrefix("record.alerts.pre_capture")}
          label={t("record.fields.alertsPreCapture")}
          fallback={5}
        />
        <ConfigNumberField
          path={`${prefix}record.alerts.post_capture`}
          globalPath={globalPrefix("record.alerts.post_capture")}
          label={t("record.fields.alertsPostCapture")}
          fallback={5}
        />
        <ConfigNumberField
          path={`${prefix}record.detections.retain.days`}
          globalPath={globalPrefix("record.detections.retain.days")}
          label={t("record.fields.detectionsRetainDays")}
          fallback={30}
        />
      </section>

      <section className={styles.card}>
        <h3>{t("record.cards.snapshots")}</h3>
        <ConfigSwitchField
          path={`${prefix}snapshots.enabled`}
          globalPath={globalPrefix("snapshots.enabled")}
          label={t("record.fields.snapEnabled")}
        />
        <ConfigSwitchField
          path={`${prefix}snapshots.bounding_box`}
          globalPath={globalPrefix("snapshots.bounding_box")}
          label={t("record.fields.snapBoundingBox")}
          fallback
        />
        <ConfigSwitchField
          path={`${prefix}snapshots.timestamp`}
          globalPath={globalPrefix("snapshots.timestamp")}
          label={t("record.fields.snapTimestamp")}
        />
        <ConfigSwitchField
          path={`${prefix}snapshots.crop`}
          globalPath={globalPrefix("snapshots.crop")}
          label={t("record.fields.snapCrop")}
        />
        <ConfigNumberField
          path={`${prefix}snapshots.quality`}
          globalPath={globalPrefix("snapshots.quality")}
          label={t("record.fields.snapQuality")}
          min={0}
          max={100}
          fallback={70}
        />
        <ConfigNumberField
          path={`${prefix}snapshots.retain.default`}
          globalPath={globalPrefix("snapshots.retain.default")}
          label={t("record.fields.snapRetainDays")}
          fallback={10}
        />
      </section>

      <section className={styles.card}>
        <h3>{t("record.cards.review")}</h3>
        <ConfigTagsField
          path={`${prefix}review.alerts.labels`}
          globalPath={globalPrefix("review.alerts.labels")}
          label={t("record.fields.reviewAlertsLabels")}
        />
        <ConfigTagsField
          path={`${prefix}review.detections.labels`}
          globalPath={globalPrefix("review.detections.labels")}
          label={t("record.fields.reviewDetectionsLabels")}
        />
        <ConfigTagsField
          path={`${prefix}review.alerts.required_zones`}
          globalPath={globalPrefix("review.alerts.required_zones")}
          label={t("record.fields.reviewRequiredZones")}
        />
      </section>
    </div>
  );
}
