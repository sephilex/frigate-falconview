/**
 * Integrations & Network section (/settings/network):
 *  - go2rtc live stream monitor (GET /api/go2rtc/streams with credential masking)
 *    and runtime add/remove (PUT/DELETE /api/go2rtc/streams/{name})
 *  - MQTT broker + per-camera MQTT options
 *  - Birdseye global + per-camera options
 *  - Networking (IPv6, listen ports)
 *  - UI preferences (timezone, time_format, unit_system) + local theme/lang
 *  - Frigate+ card when configured
 */
import { Globe, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import useSWR from "swr";
import { apiClient } from "@/api/client";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { useToast } from "@/components/toastContext";
import { redactStreamUrl } from "@/features/system/format";
import { setLanguage, type FvLanguage } from "@/i18n";
import { useUiStore } from "@/state/uiStore";
import { MASKED_CREDENTIAL_PLACEHOLDER } from "./configOps";
import { EffectBadge, SectionEffectSummary } from "./EffectBadge";
import {
  ConfigNumberField,
  ConfigSelectField,
  ConfigSwitchField,
  ConfigTextField,
} from "./FieldRow";
import { useSettingsContext } from "./SettingsContext";
import type { Go2rtcStreamsMap } from "./types";
import styles from "./Settings.module.css";

const BIRDSEYE_MODES = [
  { value: "objects", label: "objects" },
  { value: "motion", label: "motion" },
  { value: "continuous", label: "continuous" },
];

const TIME_FORMATS = [
  { value: "browser", label: "browser" },
  { value: "12hour", label: "12hour" },
  { value: "24hour", label: "24hour" },
];

const UNIT_SYSTEMS = [
  { value: "metric", label: "metric" },
  { value: "imperial", label: "imperial" },
];

export function NetworkSection() {
  const { t, i18n } = useTranslation(["fv/settings", "fv/common"]);
  const { cameraLabel } = useAuth();
  const { config } = useSettingsContext();
  const toast = useToast();
  const themePref = useUiStore((s) => s.theme);
  const setThemePref = useUiStore((s) => s.setTheme);

  const { data: go2rtcStreams, mutate: mutateStreams } =
    useSWR<Go2rtcStreamsMap>("go2rtc/streams", { revalidateOnFocus: false });

  const cameraNames = Object.keys(config?.cameras ?? {}).filter(
    (name) => !name.startsWith("_replay_"),
  );
  const [selectedCam, setSelectedCam] = useState(() => cameraNames[0] ?? "");
  const activeCam = cameraNames.includes(selectedCam)
    ? selectedCam
    : (cameraNames[0] ?? "");

  const [streamName, setStreamName] = useState("");
  const [streamSrc, setStreamSrc] = useState("");
  const [streamBusy, setStreamBusy] = useState(false);

  const handleAddRuntimeStream = async () => {
    if (!streamName.trim() || !streamSrc.trim() || streamBusy) return;
    setStreamBusy(true);
    try {
      await apiClient.put(
        `go2rtc/streams/${encodeURIComponent(streamName.trim())}`,
        null,
        { params: { src: streamSrc.trim() } },
      );
      setStreamName("");
      setStreamSrc("");
      await mutateStreams();
      toast.success(t("saveBar.savedImmediate"));
    } catch {
      toast.error(t("network.streamAddFailed"));
    } finally {
      setStreamBusy(false);
    }
  };

  const handleDeleteRuntimeStream = async (name: string) => {
    setStreamBusy(true);
    try {
      await apiClient.delete(`go2rtc/streams/${encodeURIComponent(name)}`);
      await mutateStreams();
      toast.info(t("saveBar.savedImmediate"));
    } catch {
      toast.error(t("network.streamRemoveFailed"));
    } finally {
      setStreamBusy(false);
    }
  };

  return (
    <div className={styles.fieldList}>
      <div className={styles.sectionLead}>
        <h2>{t("network.heading")}</h2>
        <SectionEffectSummary
          paths={["mqtt.enabled", "networking.ipv6.enabled", "ui.timezone"]}
        />
      </div>

      <section className={styles.card}>
        <div className={styles.cardHeader}>
          <h3>{t("network.go2rtcHeading")}</h3>
          <EffectBadge tier="immediate" />
        </div>

        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>{t("network.streamName")}</th>
                <th>{t("network.streamSrc")}</th>
                <th>{t("common.actions")}</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(go2rtcStreams ?? {}).map(([name, entry]) => {
                const producers = entry.producers ?? [];
                const consumers = entry.consumers ?? [];
                const firstUrl = producers[0]?.url
                  ? redactStreamUrl(producers[0].url)
                  : "-";
                return (
                  <tr key={name}>
                    <td className="mono">
                      <strong>{name}</strong>
                    </td>
                    <td className="mono" style={{ fontSize: "12px" }}>
                      <div>{firstUrl}</div>
                      <div className={styles.metaText}>
                        {t("network.producers", { count: producers.length })} ·{" "}
                        {t("network.consumers", { count: consumers.length })}
                      </div>
                    </td>
                    <td>
                      <button
                        type="button"
                        className={controls.button}
                        disabled={streamBusy}
                        onClick={() => void handleDeleteRuntimeStream(name)}
                      >
                        <Trash2 size={14} strokeWidth={1.75} aria-hidden />
                        {t("network.deleteRuntimeStream")}
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        <div className={styles.inlineGrid}>
          <label className={styles.fieldControlWrap}>
            <span className={styles.fieldLabel}>{t("network.streamName")}</span>
            <input
              type="text"
              className={styles.input}
              placeholder="front_door_sub"
              value={streamName}
              onChange={(e) => setStreamName(e.target.value)}
            />
          </label>
          <label className={styles.fieldControlWrap}>
            <span className={styles.fieldLabel}>{t("network.streamSrc")}</span>
            <input
              type="text"
              className={styles.input}
              placeholder="rtsp://..."
              value={streamSrc}
              onChange={(e) => setStreamSrc(e.target.value)}
            />
          </label>
        </div>
        <div>
          <button
            type="button"
            className={controls.button}
            disabled={streamBusy || !streamName.trim() || !streamSrc.trim()}
            onClick={() => void handleAddRuntimeStream()}
          >
            <Plus size={14} strokeWidth={1.75} aria-hidden />
            {t("network.addRuntimeStream")}
          </button>
        </div>
      </section>

      <section className={styles.card}>
        <h3>{t("network.mqttHeading")}</h3>
        <ConfigSwitchField
          path="mqtt.enabled"
          label={t("network.fields.mqttEnabled")}
        />
        <ConfigTextField
          path="mqtt.host"
          label={t("network.fields.mqttHost")}
        />
        <ConfigNumberField
          path="mqtt.port"
          label={t("network.fields.mqttPort")}
          fallback={1883}
        />
        <ConfigTextField
          path="mqtt.topic_prefix"
          label={t("network.fields.mqttPrefix")}
          fallback="frigate"
        />
        <ConfigTextField
          path="mqtt.user"
          label={t("network.fields.mqttUser")}
        />
        <ConfigTextField
          path="mqtt.password"
          type="password"
          label={t("network.fields.mqttPassword")}
          placeholder={MASKED_CREDENTIAL_PLACEHOLDER}
        />

        {activeCam ? (
          <>
            <div className={styles.sectionLead}>
              <span className={styles.metaText}>{cameraLabel(activeCam)}</span>
              <select
                className={controls.select}
                value={activeCam}
                onChange={(e) => setSelectedCam(e.target.value)}
                style={{ inlineSize: "auto" }}
              >
                {cameraNames.map((cam) => (
                  <option key={cam} value={cam}>
                    {cameraLabel(cam)}
                  </option>
                ))}
              </select>
            </div>
            <ConfigSwitchField
              path={`cameras.${activeCam}.mqtt.timestamp`}
              label={t("network.fields.mqttCameraTimestamp")}
              fallback
            />
            <ConfigSwitchField
              path={`cameras.${activeCam}.mqtt.bounding_box`}
              label={t("network.fields.mqttCameraBox")}
              fallback
            />
          </>
        ) : null}
      </section>

      <section className={styles.card}>
        <h3>{t("network.birdseyeHeading")}</h3>
        <ConfigSwitchField
          path="birdseye.enabled"
          label={t("network.fields.birdseyeEnabled")}
        />
        <ConfigSwitchField
          path="birdseye.restream"
          label={t("network.fields.birdseyeRestream")}
        />
        <ConfigSelectField
          path="birdseye.mode"
          label={t("network.fields.birdseyeMode")}
          options={BIRDSEYE_MODES}
          fallback="objects"
        />
        <ConfigNumberField
          path="birdseye.width"
          label={t("network.fields.birdseyeWidth")}
          fallback={1280}
        />
        <ConfigNumberField
          path="birdseye.height"
          label={t("network.fields.birdseyeHeight")}
          fallback={720}
        />
      </section>

      <section className={styles.card}>
        <div className={styles.btnGroup}>
          <Globe size={16} strokeWidth={1.75} aria-hidden />
          <h3>{t("network.networkingHeading")}</h3>
        </div>
        <ConfigSwitchField
          path="networking.ipv6.enabled"
          label={t("network.fields.ipv6Enabled")}
        />
        <ConfigTextField
          path="networking.listen.internal"
          label={t("network.fields.listenInternal")}
          fallback="5000"
        />
        <ConfigTextField
          path="networking.listen.external"
          label={t("network.fields.listenExternal")}
          fallback="8971"
        />
      </section>

      <section className={styles.card}>
        <h3>{t("network.uiHeading")}</h3>
        <ConfigTextField
          path="ui.timezone"
          label={t("network.fields.uiTimezone")}
          placeholder="UTC / America/Los_Angeles"
        />
        <ConfigSelectField
          path="ui.time_format"
          label={t("network.fields.uiTimeFormat")}
          options={TIME_FORMATS}
          fallback="browser"
        />
        <ConfigSelectField
          path="ui.unit_system"
          label={t("network.fields.uiUnitSystem")}
          options={UNIT_SYSTEMS}
          fallback="metric"
        />

        <div className={styles.inlineGrid}>
          <label className={styles.fieldControlWrap}>
            <span className={styles.fieldLabel}>
              {t("network.fields.localTheme")}
            </span>
            <select
              className={`${controls.selectField} ${styles.selectFull}`}
              value={themePref}
              onChange={(e) =>
                setThemePref(e.target.value as "system" | "light" | "dark")
              }
            >
              <option value="system">{t("fv/common:theme.system")}</option>
              <option value="light">{t("fv/common:theme.light")}</option>
              <option value="dark">{t("fv/common:theme.dark")}</option>
            </select>
          </label>
          <label className={styles.fieldControlWrap}>
            <span className={styles.fieldLabel}>
              {t("network.fields.localLang")}
            </span>
            <select
              className={`${controls.selectField} ${styles.selectFull}`}
              value={i18n.language.startsWith("zh") ? "zh-CN" : "en"}
              onChange={(e) => void setLanguage(e.target.value as FvLanguage)}
            >
              <option value="en">{t("fv/common:language.en")}</option>
              <option value="zh-CN">{t("fv/common:language.zh-CN")}</option>
            </select>
          </label>
        </div>
      </section>

      {config?.plus?.enabled ? (
        <section className={styles.card}>
          <h3>{t("network.plusHeading")}</h3>
          <p className={styles.metaText}>{t("network.plusConfigured")}</p>
        </section>
      ) : null}
    </div>
  );
}
