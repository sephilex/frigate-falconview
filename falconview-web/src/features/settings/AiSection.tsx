/**
 * AI & Enrichments section (/settings/ai): Semantic Search (with
 * text_model_idle_unload hot-reload and /reindex trigger), Face Recognition,
 * LPR, Audio events & transcription, provider-keyed GenAI (+ /genai/probe),
 * and Custom Classification.
 */
import { Plus, RefreshCw, Sparkles, Trash2 } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { apiClient } from "@/api/client";
import { httpStatus } from "@/api/errors";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { useToast } from "@/components/toastContext";
import { MASKED_CREDENTIAL_PLACEHOLDER } from "./configOps";
import { EffectBadge, SectionEffectSummary } from "./EffectBadge";
import {
  ConfigNumberField,
  ConfigSelectField,
  ConfigSwitchField,
  ConfigTagsField,
  ConfigTextField,
} from "./FieldRow";
import { useSettingsContext } from "./SettingsContext";
import type { GenAiProviderConfig } from "./types";
import styles from "./Settings.module.css";

const MODEL_SIZES = [
  { value: "small", label: "small" },
  { value: "large", label: "large" },
];

const SEMANTIC_MODELS = [
  { value: "jinav1", label: "jinav1" },
  { value: "jinav2", label: "jinav2" },
];

const GENAI_PROVIDERS = [
  { value: "openai", label: "OpenAI / Compatible" },
  { value: "gemini", label: "Google Gemini" },
  { value: "ollama", label: "Ollama" },
  { value: "azure_openai", label: "Azure OpenAI" },
  { value: "llamacpp", label: "llama.cpp" },
];

/**
 * Config paths of every field the section renders, in one place so the
 * SectionEffectSummary count cannot drift from the form. "genai" covers the
 * per-provider fields keyed under it.
 */
const GLOBAL_FIELDS = {
  semanticEnabled: "semantic_search.enabled",
  semanticModel: "semantic_search.model",
  semanticModelSize: "semantic_search.model_size",
  semanticDevice: "semantic_search.device",
  semanticIdleUnload: "semantic_search.text_model_idle_unload",
  faceEnabled: "face_recognition.enabled",
  faceModelSize: "face_recognition.model_size",
  faceThreshold: "face_recognition.recognition_threshold",
  faceUnknownScore: "face_recognition.unknown_score",
  lprEnabled: "lpr.enabled",
  lprModelSize: "lpr.model_size",
  lprThreshold: "lpr.recognition_threshold",
  lprEnhancement: "lpr.enhancement",
  audioEnabled: "audio.enabled",
  audioListen: "audio.listen",
  transcriptionEnabled: "audio_transcription.enabled",
  transcriptionLanguage: "audio_transcription.language",
  transcriptionModelSize: "audio_transcription.model_size",
  genai: "genai",
  birdClassification: "classification.bird.enabled",
} as const;

/** Per-camera overrides shown when a camera scope is selected. */
function cameraAiFields(camera: string) {
  return {
    faceEnabled: `cameras.${camera}.face_recognition.enabled`,
    faceMinArea: `cameras.${camera}.face_recognition.min_area`,
    lprEnabled: `cameras.${camera}.lpr.enabled`,
    lprEnhancement: `cameras.${camera}.lpr.enhancement`,
    audioEnabled: `cameras.${camera}.audio.enabled`,
    audioListen: `cameras.${camera}.audio.listen`,
    transcriptionEnabled: `cameras.${camera}.audio_transcription.enabled`,
  } as const;
}

export function AiSection() {
  const { t } = useTranslation(["fv/settings"]);
  const { cameraLabel } = useAuth();
  const { config, getValue, stagePatch } = useSettingsContext();
  const toast = useToast();

  const cameraNames = Object.keys(config?.cameras ?? {}).filter(
    (name) => !name.startsWith("_replay_"),
  );
  const [scope, setScope] = useState<string>("__global__");
  const isCam = scope !== "__global__" && cameraNames.includes(scope);

  const [reindexing, setReindexing] = useState(false);
  const [probingKey, setProbingKey] = useState<string | null>(null);
  const [newProviderName, setNewProviderName] = useState("openai");

  const genaiMap =
    getValue<Record<string, GenAiProviderConfig>>("genai", {}) ?? {};

  // The summary counts exactly the fields this section renders.
  const cameraFields = cameraAiFields(scope);
  const sectionPaths = Object.values(isCam ? cameraFields : GLOBAL_FIELDS);

  const triggerReindex = async () => {
    if (reindexing) return;
    setReindexing(true);
    try {
      await apiClient.post("reindex");
      toast.success(t("ai.reindexStarted"));
    } catch (err) {
      if (httpStatus(err) === 409) toast.info(t("ai.reindexConflict"));
      else toast.error(t("ai.reindexFailed"));
    } finally {
      setReindexing(false);
    }
  };

  const probeProvider = async (name: string, cfg: GenAiProviderConfig) => {
    if (probingKey) return;
    setProbingKey(name);
    try {
      const res = await apiClient.post<{
        success: boolean;
        models?: string[];
        message?: string;
      }>("genai/probe", {
        name,
        provider: cfg.provider || name,
        api_key: cfg.api_key || undefined,
        base_url: cfg.base_url || undefined,
      });
      if (res.data?.success) {
        toast.success(t("ai.probeOk", { count: res.data.models?.length ?? 0 }));
      } else {
        toast.error(res.data?.message || t("ai.probeFail"));
      }
    } catch {
      toast.error(t("ai.probeFail"));
    } finally {
      setProbingKey(null);
    }
  };

  return (
    <div className={styles.fieldList}>
      <div className={styles.sectionLead}>
        <div>
          <h2>{t("ai.heading")}</h2>
          <SectionEffectSummary paths={sectionPaths} />
        </div>

        <label className={styles.btnGroup}>
          <span className={styles.metaText}>{t("scope.target")}</span>
          <select
            className={controls.select}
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

      {!isCam ? (
        <section className={styles.card}>
          <div className={styles.cardHeader}>
            <h3>{t("ai.cards.semantic")}</h3>
            <button
              type="button"
              className={controls.button}
              disabled={reindexing}
              onClick={() => void triggerReindex()}
            >
              <RefreshCw size={14} strokeWidth={1.75} aria-hidden />
              {reindexing ? t("ai.reindexing") : t("ai.reindexBtn")}
            </button>
          </div>
          <ConfigSwitchField
            path={GLOBAL_FIELDS.semanticEnabled}
            label={t("ai.fields.semanticEnabled")}
          />
          <ConfigSelectField
            path={GLOBAL_FIELDS.semanticModel}
            label={t("ai.fields.semanticModel")}
            options={SEMANTIC_MODELS}
            fallback="jinav1"
          />
          <ConfigSelectField
            path={GLOBAL_FIELDS.semanticModelSize}
            label={t("ai.fields.semanticModelSize")}
            options={MODEL_SIZES}
            fallback="small"
          />
          <ConfigTextField
            path={GLOBAL_FIELDS.semanticDevice}
            label={t("ai.fields.semanticDevice")}
            placeholder="CPU / GPU"
          />
          <ConfigNumberField
            path={GLOBAL_FIELDS.semanticIdleUnload}
            label={t("ai.fields.textIdleUnload")}
            min={0}
            fallback={0}
          />
        </section>
      ) : null}

      <section className={styles.card}>
        <h3>{t("ai.cards.face")}</h3>
        {isCam ? (
          <>
            <ConfigSwitchField
              path={cameraFields.faceEnabled}
              globalPath="face_recognition.enabled"
              label={t("ai.fields.faceEnabled")}
            />
            <ConfigNumberField
              path={cameraFields.faceMinArea}
              globalPath="face_recognition.min_area"
              label={t("ai.fields.faceMinArea")}
              min={0}
              fallback={750}
            />
          </>
        ) : (
          <>
            <ConfigSwitchField
              path={GLOBAL_FIELDS.faceEnabled}
              label={t("ai.fields.faceEnabled")}
            />
            <ConfigSelectField
              path={GLOBAL_FIELDS.faceModelSize}
              label={t("ai.fields.faceModelSize")}
              options={MODEL_SIZES}
              fallback="small"
            />
            <ConfigNumberField
              path={GLOBAL_FIELDS.faceThreshold}
              label={t("ai.fields.faceThreshold")}
              step="0.01"
              min={0}
              max={1}
              fallback={0.9}
            />
            <ConfigNumberField
              path={GLOBAL_FIELDS.faceUnknownScore}
              label={t("ai.fields.faceUnknownScore")}
              step="0.01"
              min={0}
              max={1}
              fallback={0.8}
            />
          </>
        )}
      </section>

      <section className={styles.card}>
        <h3>{t("ai.cards.lpr")}</h3>
        {isCam ? (
          <>
            <ConfigSwitchField
              path={cameraFields.lprEnabled}
              globalPath="lpr.enabled"
              label={t("ai.fields.lprEnabled")}
            />
            <ConfigNumberField
              path={cameraFields.lprEnhancement}
              globalPath="lpr.enhancement"
              label={t("ai.fields.lprEnhancement")}
              min={0}
              max={10}
              fallback={0}
            />
          </>
        ) : (
          <>
            <ConfigSwitchField
              path={GLOBAL_FIELDS.lprEnabled}
              label={t("ai.fields.lprEnabled")}
            />
            <ConfigSelectField
              path={GLOBAL_FIELDS.lprModelSize}
              label={t("ai.fields.lprModelSize")}
              options={MODEL_SIZES}
              fallback="small"
            />
            <ConfigNumberField
              path={GLOBAL_FIELDS.lprThreshold}
              label={t("ai.fields.lprThreshold")}
              step="0.01"
              min={0}
              max={1}
              fallback={0.9}
            />
            <ConfigNumberField
              path={GLOBAL_FIELDS.lprEnhancement}
              label={t("ai.fields.lprEnhancement")}
              min={0}
              max={10}
              fallback={0}
            />
          </>
        )}
      </section>

      <section className={styles.card}>
        <h3>{t("ai.cards.audio")}</h3>
        {isCam ? (
          <>
            <ConfigSwitchField
              path={cameraFields.audioEnabled}
              globalPath="audio.enabled"
              label={t("ai.fields.audioEnabled")}
            />
            <ConfigTagsField
              path={cameraFields.audioListen}
              globalPath="audio.listen"
              label={t("ai.fields.audioListen")}
            />
            <ConfigSwitchField
              path={cameraFields.transcriptionEnabled}
              globalPath="audio_transcription.enabled"
              label={t("ai.fields.audioTranscribeEnabled")}
            />
          </>
        ) : (
          <>
            <ConfigSwitchField
              path={GLOBAL_FIELDS.audioEnabled}
              label={t("ai.fields.audioEnabled")}
            />
            <ConfigTagsField
              path={GLOBAL_FIELDS.audioListen}
              label={t("ai.fields.audioListen")}
            />
            <ConfigSwitchField
              path={GLOBAL_FIELDS.transcriptionEnabled}
              label={t("ai.fields.audioTranscribeEnabled")}
            />
            <ConfigTextField
              path={GLOBAL_FIELDS.transcriptionLanguage}
              label={t("ai.fields.audioTranscribeLang")}
              placeholder="en"
            />
            <ConfigSelectField
              path={GLOBAL_FIELDS.transcriptionModelSize}
              label={t("ai.fields.audioTranscribeSize")}
              options={MODEL_SIZES}
              fallback="small"
            />
          </>
        )}
      </section>

      {!isCam ? (
        <>
          <section className={styles.card}>
            <div className={styles.cardHeader}>
              <div>
                <h3>{t("ai.cards.genai")}</h3>
                <EffectBadge path={GLOBAL_FIELDS.genai} />
              </div>
              <div className={styles.btnGroup}>
                <input
                  type="text"
                  className={styles.input}
                  aria-label={t("ai.providerKey")}
                  value={newProviderName}
                  onChange={(e) => setNewProviderName(e.target.value)}
                  style={{ inlineSize: "140px" }}
                />
                <button
                  type="button"
                  className={controls.button}
                  onClick={() => {
                    const key = newProviderName.trim().toLowerCase();
                    if (!key || genaiMap[key]) return;
                    stagePatch(`genai.${key}`, {
                      provider: "openai",
                      model: "gpt-4o-mini",
                      roles: [],
                    });
                  }}
                >
                  <Plus size={14} strokeWidth={1.75} aria-hidden />
                  {t("ai.addProvider")}
                </button>
              </div>
            </div>

            {Object.keys(genaiMap).length === 0 ? (
              <p className={styles.metaText}>{t("ai.genaiEmpty")}</p>
            ) : (
              Object.entries(genaiMap).map(([key, providerCfg]) => (
                <div
                  key={key}
                  className={styles.card}
                  data-testid={`genai-${key}`}
                >
                  <div className={styles.cardHeader}>
                    <strong className="mono">{key}</strong>
                    <div className={styles.btnGroup}>
                      <button
                        type="button"
                        className={controls.button}
                        disabled={probingKey === key}
                        onClick={() => void probeProvider(key, providerCfg)}
                      >
                        <Sparkles size={14} strokeWidth={1.75} aria-hidden />
                        {t("ai.probeProviderBtn")}
                      </button>
                      <button
                        type="button"
                        className={controls.button}
                        onClick={() => stagePatch(`genai.${key}`, null)}
                      >
                        <Trash2 size={14} strokeWidth={1.75} aria-hidden />
                      </button>
                    </div>
                  </div>
                  <div className={styles.inlineGrid}>
                    <ConfigSelectField
                      path={`genai.${key}.provider`}
                      label={t("ai.providerType")}
                      options={GENAI_PROVIDERS}
                      fallback={providerCfg.provider ?? "openai"}
                    />
                    <ConfigTextField
                      path={`genai.${key}.model`}
                      label={t("ai.providerModel")}
                    />
                    <ConfigTextField
                      path={`genai.${key}.base_url`}
                      label={t("ai.providerBaseUrl")}
                    />
                    <ConfigTextField
                      path={`genai.${key}.api_key`}
                      type="password"
                      label={t("ai.providerApiKey")}
                      placeholder={MASKED_CREDENTIAL_PLACEHOLDER}
                    />
                  </div>
                </div>
              ))
            )}
          </section>

          <section className={styles.card}>
            <div className={styles.cardHeader}>
              <h3>{t("ai.cards.classify")}</h3>
              <Link to="/library/classify" className={styles.linkResetBtn}>
                {t("ai.openClassify")}
              </Link>
            </div>
            <ConfigSwitchField
              path={GLOBAL_FIELDS.birdClassification}
              label={t("ai.fields.birdClassify")}
            />
          </section>
        </>
      ) : null}
    </div>
  );
}
