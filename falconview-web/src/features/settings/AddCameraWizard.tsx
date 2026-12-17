/**
 * Three-step Camera Onboarding Wizard (<Dialog size="880px">):
 *  Step 1: B5 LAN discovery (POST /api/falconview/cameras/discover, graceful
 *          404/429 fallback) + optional Reolink detect + manual RTSP/HTTP URLs
 *  Step 2: FFprobe check, snapshot preview, stream roles (detect/record/audio),
 *          and FFmpeg hwaccel / input presets from GET /api/ffmpeg/presets
 *  Step 3: Camera slug & display name -> PUT /api/config/set (config/cameras/<c>/add)
 */
import { Plus, Radio } from "lucide-react";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import useSWR from "swr";
import { getApiBase } from "@/api/baseUrl";
import { apiClient } from "@/api/client";
import { httpStatus } from "@/api/errors";
import controls from "@/components/controls.module.css";
import { Dialog } from "@/components/Dialog";
import { useToast } from "@/components/toastContext";
import type {
  DiscoveryDevice,
  DiscoveryResponse,
  FfprobeStreamResult,
} from "./types";
import styles from "./Settings.module.css";

type FfmpegPresets = {
  hwaccel_args?: string[];
  input_args?: string[];
  output_args?: { record?: string[]; detect?: string[] };
};

type WizardProps = {
  open: boolean;
  onClose: () => void;
  onAdded: () => Promise<void>;
};

const VALID_SLUG_RE = /^[a-z0-9_-]+$/i;

export function AddCameraWizard({ open, onClose, onAdded }: WizardProps) {
  const { t } = useTranslation(["fv/settings", "fv/common"]);
  const toast = useToast();
  const { data: presets } = useSWR<FfmpegPresets>(
    open ? "ffmpeg/presets" : null,
    {
      revalidateOnFocus: false,
    },
  );

  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [discovering, setDiscovering] = useState(false);
  const [devices, setDevices] = useState<DiscoveryDevice[]>([]);
  const [discoverNotice, setDiscoverNotice] = useState<string | null>(null);

  const [primaryUrl, setPrimaryUrl] = useState("");
  const [detectUrl, setDetectUrl] = useState("");
  const [roles, setRoles] = useState<string[]>(["detect", "record"]);
  const [hwaccel, setHwaccel] = useState("");
  const [inputPreset, setInputPreset] = useState("preset-rtsp-generic");
  const [probing, setProbing] = useState(false);
  const [probeResults, setProbeResults] = useState<
    FfprobeStreamResult[] | null
  >(null);
  const [snapshotUrl, setSnapshotUrl] = useState<string | null>(null);

  const [reolinkHost, setReolinkHost] = useState("");
  const [reolinkUser, setReolinkUser] = useState("");
  const [reolinkPass, setReolinkPass] = useState("");
  const [reolinkDetecting, setReolinkDetecting] = useState(false);
  const reolinkDetectingRef = useRef(false);
  const [reolinkNote, setReolinkNote] = useState<string | null>(null);

  const [slug, setSlug] = useState("");
  const [friendlyName, setFriendlyName] = useState("");
  const [slugError, setSlugError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const runDiscover = async () => {
    if (discovering) return;
    setDiscovering(true);
    setDiscoverNotice(null);
    try {
      const res = await apiClient.post<DiscoveryResponse>(
        "falconview/cameras/discover",
        {},
      );
      const found = res.data?.devices ?? [];
      setDevices(found);
      if (found.length === 0) {
        setDiscoverNotice(t("cameras.wizard.noDevicesFound"));
      }
    } catch (err) {
      const code = httpStatus(err);
      if (code === 404) {
        setDiscoverNotice(t("cameras.wizard.discoverUnavailable"));
      } else if (code === 429) {
        setDiscoverNotice(
          t("cameras.wizard.discoverRateLimited", { retry: 15 }),
        );
      } else {
        setDiscoverNotice(t("cameras.wizard.discoverUnavailable"));
      }
    } finally {
      setDiscovering(false);
    }
  };

  const runReolinkDetect = async () => {
    if (
      reolinkDetectingRef.current ||
      !reolinkHost.trim() ||
      !reolinkUser.trim() ||
      !reolinkPass
    ) {
      return;
    }
    reolinkDetectingRef.current = true;
    setReolinkDetecting(true);
    try {
      const res = await apiClient.get<{
        recommended_protocol?: string;
        resolution?: string;
      }>("reolink/detect", {
        params: {
          host: reolinkHost.trim(),
          username: reolinkUser.trim(),
          password: reolinkPass,
        },
      });
      setReolinkNote(
        `${res.data?.recommended_protocol ?? "rtsp"} (${res.data?.resolution ?? ""})`,
      );
    } catch {
      setReolinkNote(t("cameras.wizard.reolinkFailed"));
    } finally {
      reolinkDetectingRef.current = false;
      setReolinkDetecting(false);
    }
  };

  const runProbe = async () => {
    if (!primaryUrl.trim() || probing) return;
    setProbing(true);
    try {
      const paths = [primaryUrl.trim(), detectUrl.trim()]
        .filter(Boolean)
        .join(",");
      const res = await apiClient.get<FfprobeStreamResult[]>("ffprobe", {
        params: { paths, detailed: true },
      });
      setProbeResults(Array.isArray(res.data) ? res.data : []);
    } catch {
      setProbeResults([]);
    } finally {
      setProbing(false);
    }
  };

  const loadSnapshot = () => {
    if (!primaryUrl.trim()) return;
    setSnapshotUrl(
      `${getApiBase()}ffprobe/snapshot?url=${encodeURIComponent(primaryUrl.trim())}&_ts=${Date.now()}`,
    );
  };

  const toggleRole = (role: string) => {
    setRoles((prev) =>
      prev.includes(role) ? prev.filter((r) => r !== role) : [...prev, role],
    );
  };

  const handleSave = async () => {
    const trimmedSlug = slug.trim().toLowerCase();
    if (!trimmedSlug || !VALID_SLUG_RE.test(trimmedSlug)) {
      setSlugError(t("cameras.wizard.invalidSlug"));
      return;
    }
    if (!primaryUrl.trim()) return;

    setSlugError(null);
    setSaving(true);
    try {
      const inputs = detectUrl.trim()
        ? [
            { path: detectUrl.trim(), roles: ["detect"] },
            {
              path: primaryUrl.trim(),
              roles: roles.filter((r) => r !== "detect").length
                ? roles.filter((r) => r !== "detect")
                : ["record"],
            },
          ]
        : [
            {
              path: primaryUrl.trim(),
              roles: roles.length ? roles : ["detect", "record"],
            },
          ];

      await apiClient.put("config/set", {
        config_data: {
          cameras: {
            [trimmedSlug]: {
              enabled: true,
              ...(friendlyName.trim()
                ? { friendly_name: friendlyName.trim() }
                : {}),
              ffmpeg: {
                ...(hwaccel ? { hwaccel_args: hwaccel } : {}),
                ...(inputPreset ? { input_args: inputPreset } : {}),
                inputs,
              },
            },
          },
        },
        requires_restart: 0,
        update_topic: `config/cameras/${trimmedSlug}/add`,
      });
      toast.success(t("saveBar.savedImmediate"));
      await onAdded();
      onClose();
    } catch {
      toast.error(t("cameras.wizard.createFailed"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={t("cameras.wizard.title")}
      className={styles.wideDialog}
      footer={
        <>
          {step > 1 ? (
            <button
              type="button"
              className={controls.button}
              onClick={() => setStep((s) => (s === 3 ? 2 : 1))}
            >
              {t("cameras.wizard.back")}
            </button>
          ) : (
            <button type="button" className={controls.button} onClick={onClose}>
              {t("fv/common:actions.cancel")}
            </button>
          )}

          {step < 3 ? (
            <button
              type="button"
              className={`${controls.button} ${controls.primary}`}
              disabled={!primaryUrl.trim()}
              onClick={() => setStep((s) => (s === 1 ? 2 : 3))}
            >
              {t("cameras.wizard.next")}
            </button>
          ) : (
            <button
              type="button"
              className={`${controls.button} ${controls.primary}`}
              disabled={saving || !primaryUrl.trim() || !slug.trim()}
              aria-busy={saving || undefined}
              onClick={() => void handleSave()}
            >
              <Plus size={15} strokeWidth={1.75} aria-hidden />
              {t("cameras.wizard.createBtn")}
            </button>
          )}
        </>
      }
    >
      <div className={styles.wizardStepBar}>
        <span className={styles.wizardStep} data-active={step === 1}>
          {t("cameras.wizard.step1")}
        </span>
        <span className={styles.wizardStep} data-active={step === 2}>
          {t("cameras.wizard.step2")}
        </span>
        <span className={styles.wizardStep} data-active={step === 3}>
          {t("cameras.wizard.step3")}
        </span>
      </div>

      {step === 1 ? (
        <div className={styles.fieldList}>
          <div className={styles.btnGroup}>
            <button
              type="button"
              className={controls.button}
              disabled={discovering}
              data-testid="discover-cameras-btn"
              onClick={() => void runDiscover()}
            >
              <Radio size={15} strokeWidth={1.75} aria-hidden />
              {discovering
                ? t("cameras.wizard.scanning")
                : t("cameras.wizard.discoverBtn")}
            </button>
          </div>

          {discoverNotice ? (
            <div className={styles.notice} data-kind="info" role="status">
              <span>{discoverNotice}</span>
            </div>
          ) : null}

          {devices.length > 0 ? (
            <div className={styles.fieldList}>
              {devices.map((dev, idx) => {
                const candidateUrl = dev.rtsp_urls?.[0] ?? "";
                return (
                  <div key={`${dev.ip ?? idx}`} className={styles.notice}>
                    <div style={{ flex: 1 }}>
                      <strong>{dev.name || dev.model || dev.ip}</strong>
                      <div className={styles.metaText}>
                        {[dev.manufacturer, dev.ip].filter(Boolean).join(" · ")}
                      </div>
                    </div>
                    {candidateUrl ? (
                      <button
                        type="button"
                        className={controls.button}
                        onClick={() => {
                          setPrimaryUrl(candidateUrl);
                          if (!slug && dev.name) {
                            setSlug(
                              dev.name
                                .toLowerCase()
                                .replace(/[^a-z0-9_]+/g, "_"),
                            );
                          }
                          if (!friendlyName && dev.name) {
                            setFriendlyName(dev.name);
                          }
                        }}
                      >
                        {t("common.add")}
                      </button>
                    ) : null}
                  </div>
                );
              })}
            </div>
          ) : null}

          <label className={styles.fieldControlWrap}>
            <span className={styles.fieldLabel}>
              {t("cameras.wizard.streamUrlLabel")}
            </span>
            <input
              type="text"
              autoComplete="off"
              className={styles.input}
              placeholder="rtsp://user:password@192.168.1.50:554/stream1"
              value={primaryUrl}
              onChange={(e) => setPrimaryUrl(e.target.value)}
            />
          </label>

          <label className={styles.fieldControlWrap}>
            <span className={styles.fieldLabel}>
              {t("cameras.wizard.subStreamUrlLabel")}
            </span>
            <input
              type="text"
              autoComplete="off"
              className={styles.input}
              placeholder="rtsp://user:password@192.168.1.50:554/stream2"
              value={detectUrl}
              onChange={(e) => setDetectUrl(e.target.value)}
            />
          </label>

          <details>
            <summary className={styles.metaText}>
              {t("cameras.wizard.reolinkHeading")}
            </summary>
            <form
              autoComplete="off"
              className={styles.inlineGrid}
              style={{ marginBlockStart: "var(--space-2)" }}
              onSubmit={(e) => {
                e.preventDefault();
                void runReolinkDetect();
              }}
            >
              <input
                type="text"
                autoComplete="off"
                className={styles.input}
                placeholder="Host"
                value={reolinkHost}
                onChange={(e) => setReolinkHost(e.target.value)}
              />
              <input
                type="text"
                autoComplete="off"
                className={styles.input}
                placeholder="Username"
                value={reolinkUser}
                onChange={(e) => setReolinkUser(e.target.value)}
              />
              <input
                type="password"
                autoComplete="new-password"
                className={styles.input}
                placeholder="Password"
                value={reolinkPass}
                onChange={(e) => setReolinkPass(e.target.value)}
              />
              <button
                type="submit"
                className={controls.button}
                disabled={reolinkDetecting}
              >
                {t("cameras.wizard.reolinkDetectBtn")}
              </button>
            </form>
            {reolinkNote ? (
              <p className={styles.metaText}>{reolinkNote}</p>
            ) : null}
          </details>
        </div>
      ) : null}

      {step === 2 ? (
        <div className={styles.fieldList}>
          <div className={styles.btnGroup}>
            <button
              type="button"
              className={controls.button}
              disabled={probing}
              onClick={() => void runProbe()}
            >
              {t("cameras.wizard.testStreamBtn")}
            </button>
            <button
              type="button"
              className={controls.button}
              onClick={loadSnapshot}
            >
              {t("cameras.wizard.previewBtn")}
            </button>
          </div>

          {probeResults ? (
            <div className={styles.notice} role="status">
              <div className="mono" style={{ fontSize: "12px" }}>
                {probeResults.map((res, idx) => (
                  <div key={idx}>
                    {res.return_code === 0
                      ? `${res.metadata?.video?.codec ?? "video"} ${res.metadata?.video?.resolution ?? ""} @ ${res.metadata?.video?.fps ?? "?"} fps`
                      : res.stderr.join(" ") || "Probe error"}
                  </div>
                ))}
              </div>
            </div>
          ) : null}

          {snapshotUrl ? (
            <img
              src={snapshotUrl}
              alt="Stream preview"
              className={styles.snapshotThumb}
            />
          ) : null}

          <div>
            <span className={styles.fieldLabel}>
              {t("cameras.wizard.rolesLabel")}
            </span>
            <div
              className={styles.pillGrid}
              style={{ marginBlockStart: "6px" }}
            >
              {["detect", "record", "audio"].map((role) => (
                <label key={role} className={styles.checkLabel}>
                  <input
                    type="checkbox"
                    checked={roles.includes(role)}
                    onChange={() => toggleRole(role)}
                  />
                  {role}
                </label>
              ))}
            </div>
          </div>

          <div className={styles.inlineGrid}>
            <label className={styles.fieldControlWrap}>
              <span className={styles.fieldLabel}>
                {t("cameras.wizard.presetHwaccel")}
              </span>
              <select
                className={`${controls.selectField} ${styles.selectFull}`}
                value={hwaccel}
                onChange={(e) => setHwaccel(e.target.value)}
              >
                <option value="">{t("common.unset")}</option>
                {(presets?.hwaccel_args ?? []).map((p) => (
                  <option key={p} value={p}>
                    {p}
                  </option>
                ))}
              </select>
            </label>

            <label className={styles.fieldControlWrap}>
              <span className={styles.fieldLabel}>
                {t("cameras.wizard.presetInput")}
              </span>
              <select
                className={`${controls.selectField} ${styles.selectFull}`}
                value={inputPreset}
                onChange={(e) => setInputPreset(e.target.value)}
              >
                <option value="">{t("common.unset")}</option>
                {(presets?.input_args ?? []).map((p) => (
                  <option key={p} value={p}>
                    {p}
                  </option>
                ))}
              </select>
            </label>
          </div>
        </div>
      ) : null}

      {step === 3 ? (
        <div className={styles.fieldList}>
          <label className={styles.fieldControlWrap}>
            <span className={styles.fieldLabel}>
              {t("cameras.wizard.cameraSlugLabel")}
            </span>
            <input
              type="text"
              className={styles.input}
              placeholder="front_door"
              value={slug}
              onChange={(e) => setSlug(e.target.value)}
            />
            {slugError ? (
              <span className={styles.fieldError}>{slugError}</span>
            ) : null}
          </label>

          <label className={styles.fieldControlWrap}>
            <span className={styles.fieldLabel}>
              {t("cameras.wizard.friendlyNameLabel")}
            </span>
            <input
              type="text"
              className={styles.input}
              placeholder="Front Door"
              value={friendlyName}
              onChange={(e) => setFriendlyName(e.target.value)}
            />
          </label>
        </div>
      ) : null}
    </Dialog>
  );
}
