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

  const sectionPaths = isCam
    ? [
        `cameras.${scope}.face_recognition.enabled`,
        `cameras.${scope}.face_recognition.min_area`,
        `cameras.${scope}.lpr.enabled`,
        `cameras.${scope}.lpr.enhancement`,
        `cameras.${scope}.audio.enabled`,
        `cameras.${scope}.audio.listen`,
        `cameras.${scope}.audio_transcription.enabled`,
      ]
    : [
        "semantic_search.enabled",
        "semantic_search.model",
        "semantic_search.model_size",
        "semantic_search.device",
        "semantic_search.text_model_idle_unload",
        "face_recognition.enabled",
        "face_recognition.model_size",
        "face_recognition.recognition_threshold",
        "face_recognition.unknown_score",
        "lpr.enabled",
        "lpr.model_size",
        "lpr.recognition_threshold",
        "lpr.enhancement",
        "audio.enabled",
        "audio.listen",
        "audio_transcription.enabled",
        "audio_transcription.language",
        "audio_transcription.model_size",
        "genai",
        "classification.bird.enabled",
      ];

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
            path="semantic_search.enabled"
            label={t("ai.fields.semanticEnabled")}
          />
          <ConfigSelectField
            path="semantic_search.model"
            label={t("ai.fields.semanticModel")}
            options={SEMANTIC_MODELS}
            fallback="jinav1"
          />
          <ConfigSelectField
            path="semantic_search.model_size"
            label={t("ai.fields.semanticModelSize")}
            options={MODEL_SIZES}
            fallback="small"
          />
          <ConfigTextField
            path="semantic_search.device"
            label={t("ai.fields.semanticDevice")}
            placeholder="CPU / GPU"
          />
          <ConfigNumberField
            path="semantic_search.text_model_idle_unload"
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
              path={`cameras.${scope}.face_recognition.enabled`}
              globalPath="face_recognition.enabled"
              label={t("ai.fields.faceEnabled")}
            />
            <ConfigNumberField
              path={`cameras.${scope}.face_recognition.min_area`}
              globalPath="face_recognition.min_area"
              label={t("ai.fields.faceMinArea")}
              min={0}
              fallback={750}
            />
          </>
        ) : (
          <>
            <ConfigSwitchField
              path="face_recognition.enabled"
              label={t("ai.fields.faceEnabled")}
            />
            <ConfigSelectField
              path="face_recognition.model_size"
              label={t("ai.fields.faceModelSize")}
              options={MODEL_SIZES}
              fallback="small"
            />
            <ConfigNumberField
              path="face_recognition.recognition_threshold"
              label={t("ai.fields.faceThreshold")}
              step="0.01"
              min={0}
              max={1}
              fallback={0.9}
            />
            <ConfigNumberField
              path="face_recognition.unknown_score"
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
              path={`cameras.${scope}.lpr.enabled`}
              globalPath="lpr.enabled"
              label={t("ai.fields.lprEnabled")}
            />
            <ConfigNumberField
              path={`cameras.${scope}.lpr.enhancement`}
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
              path="lpr.enabled"
              label={t("ai.fields.lprEnabled")}
            />
            <ConfigSelectField
              path="lpr.model_size"
              label={t("ai.fields.lprModelSize")}
              options={MODEL_SIZES}
              fallback="small"
            />
            <ConfigNumberField
              path="lpr.recognition_threshold"
              label={t("ai.fields.lprThreshold")}
              step="0.01"
              min={0}
              max={1}
              fallback={0.9}
            />
            <ConfigNumberField
              path="lpr.enhancement"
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
              path={`cameras.${scope}.audio.enabled`}
              globalPath="audio.enabled"
              label={t("ai.fields.audioEnabled")}
            />
            <ConfigTagsField
              path={`cameras.${scope}.audio.listen`}
              globalPath="audio.listen"
              label={t("ai.fields.audioListen")}
            />
            <ConfigSwitchField
              path={`cameras.${scope}.audio_transcription.enabled`}
              globalPath="audio_transcription.enabled"
              label={t("ai.fields.audioTranscribeEnabled")}
            />
          </>
        ) : (
          <>
            <ConfigSwitchField
              path="audio.enabled"
              label={t("ai.fields.audioEnabled")}
            />
            <ConfigTagsField
              path="audio.listen"
              label={t("ai.fields.audioListen")}
            />
            <ConfigSwitchField
              path="audio_transcription.enabled"
              label={t("ai.fields.audioTranscribeEnabled")}
            />
            <ConfigTextField
              path="audio_transcription.language"
              label={t("ai.fields.audioTranscribeLang")}
              placeholder="en"
            />
            <ConfigSelectField
              path="audio_transcription.model_size"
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
                <EffectBadge path="genai" />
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
              path="classification.bird.enabled"
              label={t("ai.fields.birdClassify")}
            />
          </section>
        </>
      ) : null}
    </div>
  );
}
