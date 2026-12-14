/**
 * Camera Management (/settings/cameras): camera selector sidebar + filter,
 * per-camera tabs (Basic & Detect, Streams & FFmpeg, Live & Timestamp, ONVIF
 * & PTZ), FFprobe/keyframe checks, Clone & Delete dialogs, and Add Wizard.
 */
import { Activity, Copy, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useSearchParams } from "react-router-dom";
import useSWR from "swr";
import { apiClient } from "@/api/client";
import controls from "@/components/controls.module.css";
import { Dialog } from "@/components/Dialog";
import { useToast } from "@/components/toastContext";
import { AddCameraWizard } from "./AddCameraWizard";
import { hasMaskedStreamCredentials } from "./configOps";
import {
  ConfigNumberField,
  ConfigSelectField,
  ConfigSwitchField,
  ConfigTextField,
  FieldRow,
} from "./FieldRow";
import { useSettingsContext } from "./SettingsContext";
import type { FfprobeStreamResult, KeyframeAnalysisResult } from "./types";
import styles from "./Settings.module.css";

type CameraTab = "basic" | "ffmpeg" | "live" | "onvif";

type FfmpegPresets = {
  hwaccel_args?: string[];
  input_args?: string[];
};

export function CamerasSection() {
  const { t } = useTranslation(["fv/settings", "fv/common"]);
  const { config, getSavedValue, getValue, stagePatch, refreshConfig } =
    useSettingsContext();
  const toast = useToast();
  const [searchParams] = useSearchParams();
  const initialCam = searchParams.get("camera") ?? "";

  const cameraNames = Object.keys(config?.cameras ?? {}).filter(
    (name) => !name.startsWith("_replay_"),
  );
  const [filter, setFilter] = useState("");
  const [selected, setSelected] = useState(initialCam);
  const activeCam = cameraNames.includes(selected)
    ? selected
    : (cameraNames[0] ?? "");

  const [tab, setTab] = useState<CameraTab>("basic");
  const [wizardOpen, setWizardOpen] = useState(false);
  const [cloneOpen, setCloneOpen] = useState(false);
  const [cloneName, setCloneName] = useState("");
  const [cloneInputs, setCloneInputs] = useState<
    { path: string; roles?: string[] }[]
  >([]);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [busyAction, setBusyAction] = useState(false);
  const [probeOut, setProbeOut] = useState<FfprobeStreamResult[] | null>(null);
  const [keyframeOut, setKeyframeOut] = useState<KeyframeAnalysisResult | null>(
    null,
  );

  const timestampPositions = [
    { value: "tl", label: t("cameras.timestampPos.tl") },
    { value: "tr", label: t("cameras.timestampPos.tr") },
    { value: "bl", label: t("cameras.timestampPos.bl") },
    { value: "br", label: t("cameras.timestampPos.br") },
  ];

  const { data: presets } = useSWR<FfmpegPresets>("ffmpeg/presets", {
    revalidateOnFocus: false,
  });

  const filteredCameras = cameraNames.filter((name) => {
    const needle = filter.trim().toLowerCase();
    if (!needle) return true;
    const friendly = config?.cameras?.[name]?.friendly_name ?? "";
    return (
      name.toLowerCase().includes(needle) ||
      friendly.toLowerCase().includes(needle)
    );
  });

  const runCameraFfprobe = async () => {
    if (!activeCam) return;
    const res = await apiClient.get<FfprobeStreamResult[]>("ffprobe", {
      params: { paths: `camera:${activeCam}`, detailed: true },
    });
    setProbeOut(Array.isArray(res.data) ? res.data : []);
  };

  const runKeyframeAnalysis = async () => {
    if (!activeCam) return;
    const res = await apiClient.get<KeyframeAnalysisResult>(
      "keyframe_analysis",
      {
        params: { camera: activeCam },
      },
    );
    setKeyframeOut(res.data);
  };

  const cloneHasMasked = cloneInputs.some((inp) =>
    hasMaskedStreamCredentials(inp.path),
  );

  const handleClone = async () => {
    const nextName = cloneName.trim().toLowerCase();
    if (!nextName || !activeCam || !config?.cameras?.[activeCam]) return;
    if (cloneHasMasked) return;
    setBusyAction(true);
    try {
      const src = config.cameras[activeCam];
      await apiClient.put("config/set", {
        config_data: {
          cameras: {
            [nextName]: {
              enabled: src.enabled ?? true,
              detect: src.detect,
              ffmpeg: {
                ...(src.ffmpeg?.hwaccel_args
                  ? { hwaccel_args: src.ffmpeg.hwaccel_args }
                  : {}),
                ...(src.ffmpeg?.input_args
                  ? { input_args: src.ffmpeg.input_args }
                  : {}),
                inputs: cloneInputs.map((inp) => ({
                  path: inp.path.trim(),
                  roles: inp.roles,
                })),
              },
            },
          },
        },
        requires_restart: 0,
        update_topic: `config/cameras/${nextName}/add`,
      });
      toast.success(t("saveBar.savedImmediate"));
      setCloneOpen(false);
      setCloneName("");
      setCloneInputs([]);
      await refreshConfig();
      setSelected(nextName);
    } catch {
      toast.error(t("cameras.cloneFailed"));
    } finally {
      setBusyAction(false);
    }
  };

  const handleDelete = async () => {
    if (!activeCam) return;
    setBusyAction(true);
    try {
      await apiClient.delete(`cameras/${encodeURIComponent(activeCam)}`);
      toast.info(t("saveBar.savedImmediate"));
      setDeleteOpen(false);
      await refreshConfig();
    } catch {
      toast.error(t("cameras.deleteFailed"));
    } finally {
      setBusyAction(false);
    }
  };

  const activeInputs = getValue<
    { path: string; roles?: string[] }[] | undefined
  >(`cameras.${activeCam}.ffmpeg.inputs`, []);
  const savedInputs = getSavedValue<
    { path: string; roles?: string[] }[] | undefined
  >(`cameras.${activeCam}.ffmpeg.inputs`, []);

  return (
    <div className={styles.fieldList}>
      <div className={styles.sectionLead}>
        <h2>{t("cameras.heading")}</h2>
        <button
          type="button"
          className={`${controls.button} ${controls.primary}`}
          data-testid="open-camera-wizard"
          onClick={() => setWizardOpen(true)}
        >
          <Plus size={15} strokeWidth={1.75} aria-hidden />
          {t("cameras.addWizardBtn")}
        </button>
      </div>

      {cameraNames.length === 0 ? (
        <div className={styles.card}>
          <p className={styles.metaText}>{t("cameras.noCameras")}</p>
        </div>
      ) : (
        <div className={styles.split}>
          <aside className={styles.card}>
            <input
              type="search"
              className={styles.input}
              placeholder={t("cameras.searchPlaceholder")}
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            />
            <div className={styles.camList} role="listbox">
              {filteredCameras.map((name) => {
                const friendly = config?.cameras?.[name]?.friendly_name;
                return (
                  <button
                    key={name}
                    type="button"
                    role="option"
                    aria-selected={name === activeCam}
                    className={styles.camItem}
                    data-active={name === activeCam}
                    onClick={() => {
                      setSelected(name);
                      setProbeOut(null);
                      setKeyframeOut(null);
                    }}
                  >
                    <span>{friendly || name}</span>
                    <span className={`${styles.metaText} mono`}>{name}</span>
                  </button>
                );
              })}
            </div>
          </aside>

          {activeCam ? (
            <div className={styles.card}>
              <div className={styles.cardHeader}>
                <div>
                  <h3>
                    {config?.cameras?.[activeCam]?.friendly_name || activeCam}
                  </h3>
                  <span className={`${styles.metaText} mono`}>
                    cameras.{activeCam}
                  </span>
                </div>
                <div className={styles.btnGroup}>
                  <button
                    type="button"
                    className={controls.button}
                    onClick={() => {
                      setCloneName(`${activeCam}_copy`);
                      setCloneInputs(
                        (
                          config?.cameras?.[activeCam]?.ffmpeg?.inputs ?? []
                        ).map((inp) => ({
                          path: inp.path,
                          roles: inp.roles,
                        })),
                      );
                      setCloneOpen(true);
                    }}
                  >
                    <Copy size={14} strokeWidth={1.75} aria-hidden />
                    {t("cameras.cloneBtn")}
                  </button>
                  <button
                    type="button"
                    className={controls.button}
                    onClick={() => setDeleteOpen(true)}
                  >
                    <Trash2 size={14} strokeWidth={1.75} aria-hidden />
                    {t("cameras.deleteBtn")}
                  </button>
                </div>
              </div>

              <div className={controls.segmented} role="tablist">
                {(["basic", "ffmpeg", "live", "onvif"] as const).map((key) => (
                  <button
                    key={key}
                    type="button"
                    role="tab"
                    aria-selected={tab === key}
                    className={controls.segment}
                    onClick={() => setTab(key)}
                    style={
                      tab === key
                        ? {
                            background: "var(--accent-soft)",
                            color: "var(--accent-text)",
                            fontWeight: 600,
                          }
                        : undefined
                    }
                  >
                    {t(`cameras.tabs.${key}`)}
                  </button>
                ))}
              </div>

              {tab === "basic" ? (
                <div className={styles.fieldList}>
                  <ConfigSwitchField
                    path={`cameras.${activeCam}.enabled`}
                    label={t("cameras.fields.enabled")}
                    fallback
                  />
                  <ConfigTextField
                    path={`cameras.${activeCam}.friendly_name`}
                    label={t("cameras.fields.friendlyName")}
                    placeholder={activeCam}
                  />
                  <ConfigSwitchField
                    path={`cameras.${activeCam}.detect.enabled`}
                    globalPath="detect.enabled"
                    label={t("cameras.fields.detectEnabled")}
                    fallback
                  />
                  <ConfigNumberField
                    path={`cameras.${activeCam}.detect.width`}
                    globalPath="detect.width"
                    label={t("cameras.fields.detectWidth")}
                  />
                  <ConfigNumberField
                    path={`cameras.${activeCam}.detect.height`}
                    globalPath="detect.height"
                    label={t("cameras.fields.detectHeight")}
                  />
                  <ConfigNumberField
                    path={`cameras.${activeCam}.detect.fps`}
                    globalPath="detect.fps"
                    label={t("cameras.fields.detectFps")}
                    fallback={5}
                  />
                  <ConfigNumberField
                    path={`cameras.${activeCam}.detect.annotation_offset`}
                    globalPath="detect.annotation_offset"
                    label={t("cameras.fields.annotationOffset")}
                    fallback={0}
                  />
                </div>
              ) : null}

              {tab === "ffmpeg" ? (
                <div className={styles.fieldList}>
                  <ConfigTextField
                    path={`cameras.${activeCam}.ffmpeg.hwaccel_args`}
                    globalPath="ffmpeg.hwaccel_args"
                    label={t("cameras.fields.hwaccel")}
                    placeholder={(presets?.hwaccel_args ?? [])[0] ?? "auto"}
                  />

                  {(activeInputs ?? []).map((inp, idx) => {
                    const isMasked = hasMaskedStreamCredentials(inp.path);
                    const savedPath = savedInputs?.[idx]?.path;
                    const changedWhileMasked =
                      isMasked && inp.path !== savedPath;
                    return (
                      <FieldRow
                        key={idx}
                        path={`cameras.${activeCam}.ffmpeg.inputs`}
                        label={`${t("cameras.fields.inputPath")} #${idx + 1} (${(inp.roles ?? []).join(", ")})`}
                        hint={
                          !changedWhileMasked && isMasked
                            ? t("cameras.maskedPathHint")
                            : undefined
                        }
                      >
                        <input
                          type="text"
                          className={styles.input}
                          value={inp.path}
                          onChange={(e) => {
                            const next = (activeInputs ?? []).map((item, i) =>
                              i === idx
                                ? { ...item, path: e.target.value }
                                : item,
                            );
                            stagePatch(
                              `cameras.${activeCam}.ffmpeg.inputs`,
                              next,
                            );
                          }}
                        />
                        {changedWhileMasked ? (
                          <span className={styles.fieldError} role="alert">
                            {t("cameras.maskedPathChangedWarning")}
                          </span>
                        ) : null}
                      </FieldRow>
                    );
                  })}

                  <div className={styles.btnGroup}>
                    <button
                      type="button"
                      className={controls.button}
                      onClick={() => void runCameraFfprobe()}
                    >
                      <Activity size={14} strokeWidth={1.75} aria-hidden />
                      {t("cameras.probeBtn")}
                    </button>
                    <button
                      type="button"
                      className={controls.button}
                      onClick={() => void runKeyframeAnalysis()}
                    >
                      {t("cameras.keyframeBtn")}
                    </button>
                  </div>

                  {probeOut ? (
                    <div className={styles.notice} role="status">
                      <div className="mono" style={{ fontSize: "12px" }}>
                        {probeOut.map((item, i) => (
                          <div key={i}>
                            {item.return_code === 0
                              ? `${item.metadata?.video?.codec ?? "video"} ${item.metadata?.video?.resolution ?? ""} @ ${item.metadata?.video?.fps ?? "?"} fps`
                              : item.stderr.join(" ") ||
                                t("cameras.probeFailed")}
                          </div>
                        ))}
                      </div>
                    </div>
                  ) : null}

                  {keyframeOut ? (
                    <div className={styles.notice} role="status">
                      <span className="mono" style={{ fontSize: "12px" }}>
                        {t("cameras.keyframeResult")}: {keyframeOut.severity}
                        {keyframeOut.max_gap != null
                          ? ` (${t("cameras.keyframeMaxGap", { gap: keyframeOut.max_gap })})`
                          : ""}
                      </span>
                    </div>
                  ) : null}
                </div>
              ) : null}

              {tab === "live" ? (
                <div className={styles.fieldList}>
                  <ConfigNumberField
                    path={`cameras.${activeCam}.live.height`}
                    label={t("cameras.fields.liveHeight")}
                    fallback={720}
                  />
                  <ConfigNumberField
                    path={`cameras.${activeCam}.live.quality`}
                    label={t("cameras.fields.liveQuality")}
                    fallback={8}
                  />
                  <ConfigSwitchField
                    path={`cameras.${activeCam}.timestamp_style.enabled`}
                    globalPath="timestamp_style.enabled"
                    label={t("cameras.fields.timestampEnabled")}
                  />
                  <ConfigTextField
                    path={`cameras.${activeCam}.timestamp_style.format`}
                    globalPath="timestamp_style.format"
                    label={t("cameras.fields.timestampFormat")}
                  />
                  <ConfigSelectField
                    path={`cameras.${activeCam}.timestamp_style.position`}
                    globalPath="timestamp_style.position"
                    label={t("cameras.fields.timestampPosition")}
                    options={timestampPositions}
                  />
                </div>
              ) : null}

              {tab === "onvif" ? (
                <div className={styles.fieldList}>
                  <ConfigTextField
                    path={`cameras.${activeCam}.onvif.host`}
                    label={t("cameras.fields.onvifHost")}
                  />
                  <ConfigNumberField
                    path={`cameras.${activeCam}.onvif.port`}
                    label={t("cameras.fields.onvifPort")}
                    fallback={8000}
                  />
                  <ConfigTextField
                    path={`cameras.${activeCam}.onvif.user`}
                    label={t("cameras.fields.onvifUser")}
                  />
                  <ConfigTextField
                    path={`cameras.${activeCam}.onvif.password`}
                    type="password"
                    label={t("cameras.fields.onvifPass")}
                  />
                  <ConfigSwitchField
                    path={`cameras.${activeCam}.onvif.autotracking.enabled`}
                    label={t("cameras.fields.autotrackingEnabled")}
                  />
                  <ConfigSwitchField
                    path={`cameras.${activeCam}.onvif.autotracking.calibrate_on_startup`}
                    label={t("cameras.fields.calibrateOnStartup")}
                  />
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      )}

      <AddCameraWizard
        open={wizardOpen}
        onClose={() => setWizardOpen(false)}
        onAdded={refreshConfig}
      />

      <Dialog
        open={cloneOpen}
        onClose={() => setCloneOpen(false)}
        size="confirm"
        title={t("cameras.cloneTitle", { name: activeCam })}
        footer={
          <>
            <button
              type="button"
              className={controls.button}
              onClick={() => setCloneOpen(false)}
            >
              {t("fv/common:actions.cancel")}
            </button>
            <button
              type="button"
              className={`${controls.button} ${controls.primary}`}
              disabled={busyAction || !cloneName.trim() || cloneHasMasked}
              data-testid="confirm-clone-btn"
              onClick={() => void handleClone()}
            >
              {t("cameras.cloneBtn")}
            </button>
          </>
        }
      >
        <div className={styles.fieldList}>
          <label className={styles.fieldControlWrap}>
            <span className={styles.fieldLabel}>
              {t("cameras.cloneNameLabel")}
            </span>
            <input
              type="text"
              className={styles.input}
              value={cloneName}
              onChange={(e) => setCloneName(e.target.value)}
            />
          </label>
          {cloneHasMasked ? (
            <div className={styles.notice} data-kind="attention" role="alert">
              <span>{t("cameras.cloneMaskedNotice")}</span>
            </div>
          ) : null}
          {cloneInputs.map((inp, idx) => (
            <label key={idx} className={styles.fieldControlWrap}>
              <span className={styles.fieldLabel}>
                {t("cameras.fields.inputPath")} #{idx + 1} (
                {(inp.roles ?? []).join(", ")})
              </span>
              <input
                type="text"
                className={styles.input}
                data-testid={`clone-input-${idx}`}
                value={inp.path}
                onChange={(e) =>
                  setCloneInputs((prev) =>
                    prev.map((item, i) =>
                      i === idx ? { ...item, path: e.target.value } : item,
                    ),
                  )
                }
              />
            </label>
          ))}
        </div>
      </Dialog>

      <Dialog
        open={deleteOpen}
        onClose={() => setDeleteOpen(false)}
        size="confirm"
        title={t("cameras.deleteTitle", { name: activeCam })}
        footer={
          <>
            <button
              type="button"
              className={controls.button}
              data-autofocus
              onClick={() => setDeleteOpen(false)}
            >
              {t("fv/common:actions.cancel")}
            </button>
            <button
              type="button"
              className={`${controls.button} ${controls.danger}`}
              disabled={busyAction}
              onClick={() => void handleDelete()}
            >
              {t("cameras.deleteBtn")}
            </button>
          </>
        }
      >
        <p>{t("cameras.deleteBody")}</p>
      </Dialog>
    </div>
  );
}
