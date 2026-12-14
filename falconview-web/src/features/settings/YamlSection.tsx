/**
 * Raw YAML Editor (/settings/yaml): escape hatch preserving config.yml
 * comments & formatting. Loads GET /api/config/raw, validates via
 * POST /api/config/save?save_option=saveonly|restart (content-type text/plain),
 * and surfaces line-numbered validation errors on 400 without clearing edits.
 */
import { CircleAlert, RotateCw, Save, Undo2 } from "lucide-react";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { apiClient } from "@/api/client";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { Dialog } from "@/components/Dialog";
import { useToast } from "@/components/toastContext";
import { EffectBadge } from "./EffectBadge";
import { useSettingsContext } from "./SettingsContext";
import styles from "./Settings.module.css";

function normalizeRawYaml(payload: unknown): string {
  if (typeof payload !== "string") return String(payload ?? "");
  const trimmed = payload.trimStart();
  if (trimmed.startsWith('"') && trimmed.endsWith('"')) {
    try {
      const decoded = JSON.parse(payload);
      if (typeof decoded === "string") return decoded;
    } catch {
      // fall through and return original text
    }
  }
  return payload;
}

export function YamlSection() {
  const { t } = useTranslation(["fv/settings", "fv/common"]);
  const { allowedCameras } = useAuth();
  const { refreshConfig } = useSettingsContext();
  const toast = useToast();

  const [savedText, setSavedText] = useState("");
  const [draftText, setDraftText] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);

  const loadRaw = async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const res = await apiClient.get<string>("config/raw", {
        transformResponse: [(raw: unknown) => raw],
      });
      const text = normalizeRawYaml(res.data);
      setSavedText(text);
      setDraftText(text);
    } catch {
      setErrorMsg("Unable to load raw config.yml");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadRaw();
  }, []);

  const lineCount = Math.max(1, draftText.split("\n").length);
  const dirty = draftText !== savedText;

  const submitYaml = async (option: "saveonly" | "restart") => {
    if (saving || !draftText.trim()) return;
    setSaving(true);
    setErrorMsg(null);
    try {
      await apiClient.post("config/save", draftText, {
        params: { save_option: option },
        headers: { "Content-Type": "text/plain" },
      });
      setSavedText(draftText);
      setConfirmOpen(false);
      await refreshConfig();
      toast.success(
        option === "restart" ? t("yaml.savedRestart") : t("yaml.savedOnly"),
      );
    } catch (err) {
      const message =
        err &&
        typeof err === "object" &&
        "response" in err &&
        (err as { response?: { data?: { message?: string } } }).response?.data
          ?.message
          ? String(
              (err as { response: { data: { message: string } } }).response.data
                .message,
            )
          : t("yaml.validationError");
      setErrorMsg(message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className={styles.fieldList}>
      <section className={styles.card}>
        <div className={styles.cardHeader}>
          <div className={styles.btnGroup}>
            <h2>{t("yaml.heading")}</h2>
            <EffectBadge tier="restart" />
          </div>
          <div className={styles.btnGroup}>
            <button
              type="button"
              className={controls.button}
              disabled={loading || saving}
              onClick={() => void loadRaw()}
            >
              <Undo2 size={14} strokeWidth={1.75} aria-hidden />
              {t("yaml.revertBtn")}
            </button>
            <button
              type="button"
              className={controls.button}
              disabled={loading || saving || !dirty}
              data-testid="yaml-save-only"
              onClick={() => void submitYaml("saveonly")}
            >
              <Save size={14} strokeWidth={1.75} aria-hidden />
              {t("yaml.saveOnlyBtn")}
            </button>
            <button
              type="button"
              className={`${controls.button} ${controls.primary}`}
              disabled={loading || saving}
              data-testid="yaml-save-restart"
              onClick={() => setConfirmOpen(true)}
            >
              <RotateCw size={14} strokeWidth={1.75} aria-hidden />
              {t("yaml.saveRestartBtn")}
            </button>
          </div>
        </div>

        <div className={styles.notice} data-kind="attention" role="note">
          <CircleAlert size={16} strokeWidth={1.75} aria-hidden />
          <span>{t("yaml.warning")}</span>
        </div>

        {errorMsg ? (
          <div
            className={styles.notice}
            data-kind="danger"
            role="alert"
            data-testid="yaml-validation-error"
          >
            <pre className="mono" style={{ whiteSpace: "pre-wrap", margin: 0 }}>
              {errorMsg}
            </pre>
          </div>
        ) : null}

        <div className={styles.yamlFrame}>
          <div className={styles.yamlGutter} aria-hidden>
            {Array.from({ length: lineCount }, (_, idx) => (
              <div key={idx}>{idx + 1}</div>
            ))}
          </div>
          <textarea
            aria-label={t("yaml.heading")}
            className={styles.yamlInput}
            data-testid="yaml-editor"
            spellCheck={false}
            value={draftText}
            onChange={(e) => setDraftText(e.target.value)}
          />
        </div>
      </section>

      <Dialog
        open={confirmOpen}
        onClose={() => setConfirmOpen(false)}
        size="confirm"
        title={t("yaml.confirmRestartTitle")}
        footer={
          <>
            <button
              type="button"
              className={controls.button}
              data-autofocus
              onClick={() => setConfirmOpen(false)}
            >
              {t("fv/common:actions.cancel")}
            </button>
            <button
              type="button"
              className={`${controls.button} ${controls.danger}`}
              disabled={saving}
              onClick={() => void submitYaml("restart")}
            >
              {t("yaml.saveRestartBtn")}
            </button>
          </>
        }
      >
        <p>{t("yaml.confirmRestartBody")}</p>
        <p className={styles.metaText} style={{ marginBlockStart: "8px" }}>
          {t("fv/common:banners.restart.confirmBody", {
            count: allowedCameras.length,
          })}
        </p>
      </Dialog>
    </div>
  );
}
