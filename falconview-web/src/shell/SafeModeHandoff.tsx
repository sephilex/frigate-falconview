/**
 * Native safe_mode YAML recovery page (DESIGN.md sections 7.7 and 7.8):
 * single-column layout usable at 390px, no navigation, no WebSocket, action bar
 * at top, validation error directly above the editor, keeping user edits.
 */
import {
  CheckCircle2,
  CircleAlert,
  RotateCw,
  Save,
  ShieldAlert,
  Undo2,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { getBasePath } from "@/api/baseUrl";
import { apiClient } from "@/api/client";
import { httpStatus } from "@/api/errors";
import controls from "@/components/controls.module.css";
import { Dialog } from "@/components/Dialog";
import { normalizeRawYaml } from "@/features/settings/rawYaml";
import { useUiStore } from "@/state/uiStore";
import { switchToClassic } from "./classicUi";
import styles from "./SafeModeHandoff.module.css";

type SaveOutcome = "saveonly" | "restart" | null;

export function SafeModeHandoff() {
  const { t } = useTranslation();
  const scheme = useUiStore((s) => s.resolvedScheme);

  const [savedText, setSavedText] = useState("");
  const [draftText, setDraftText] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [forbidden, setForbidden] = useState(false);
  const [revertConfirmOpen, setRevertConfirmOpen] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [saveOutcome, setSaveOutcome] = useState<SaveOutcome>(null);

  const tRef = useRef(t);
  tRef.current = t;

  const loadRaw = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    setForbidden(false);
    setSaveOutcome(null);
    try {
      const res = await apiClient.get<string>("config/raw", {
        transformResponse: [(raw: unknown) => raw],
      });
      const text = normalizeRawYaml(res.data);
      setSavedText(text);
      setDraftText(text);
    } catch (err) {
      if (httpStatus(err) === 403) {
        setForbidden(true);
        setErrorMsg(tRef.current("safeMode.adminRequired"));
      } else {
        setErrorMsg(tRef.current("safeMode.loadFailed"));
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadRaw();
  }, [loadRaw]);

  const submitYaml = async (option: "saveonly" | "restart") => {
    if (saving || loading || forbidden || !draftText.trim()) return;
    setSaving(true);
    setErrorMsg(null);
    setSaveOutcome(null);
    try {
      await apiClient.post("config/save", draftText, {
        params: { save_option: option },
        headers: { "Content-Type": "text/plain" },
      });
      setSavedText(draftText);
      setSaveOutcome(option);
    } catch (err) {
      const responseMsg =
        err &&
        typeof err === "object" &&
        "response" in err &&
        (err as { response?: { data?: { message?: unknown } } }).response?.data
          ?.message;
      if (responseMsg) {
        setErrorMsg(String(responseMsg));
      } else {
        const code = httpStatus(err);
        if (code === 403) {
          setErrorMsg(t("safeMode.adminRequired"));
        } else if (code === 400) {
          setErrorMsg(t("safeMode.validationError"));
        } else {
          setErrorMsg(t("safeMode.saveFailed"));
        }
      }
    } finally {
      setSaving(false);
    }
  };

  const lineCount = Math.max(1, draftText.split("\n").length);
  const dirty = draftText !== savedText;

  return (
    <main className={styles.page} data-testid="safe-mode">
      <div className={styles.topRow}>
        <header className={styles.header}>
          <img
            src={`${getBasePath()}fv/assets/${scheme === "dark" ? "falcon-dark" : "falcon"}.png`}
            alt=""
            width={36}
            height={36}
            className={styles.logo}
          />
          <h1>{t("safeMode.title")}</h1>
        </header>

        <div className={styles.actions}>
          <button
            type="button"
            className={controls.button}
            disabled={loading || saving || forbidden}
            data-testid="safe-mode-revert"
            onClick={() => {
              if (dirty) setRevertConfirmOpen(true);
              else void loadRaw();
            }}
          >
            <Undo2 size={16} strokeWidth={1.75} aria-hidden />
            {t("safeMode.revert")}
          </button>
          <button
            type="button"
            className={controls.button}
            disabled={loading || saving || forbidden || !dirty}
            data-testid="safe-mode-save-only"
            onClick={() => void submitYaml("saveonly")}
          >
            <Save size={16} strokeWidth={1.75} aria-hidden />
            {t("safeMode.saveOnly")}
          </button>
          <button
            type="button"
            className={`${controls.button} ${controls.primary}`}
            disabled={loading || saving || forbidden || !draftText.trim()}
            data-testid="safe-mode-save-restart"
            onClick={() => void submitYaml("restart")}
          >
            <RotateCw size={16} strokeWidth={1.75} aria-hidden />
            {saving ? t("safeMode.saving") : t("safeMode.saveRestart")}
          </button>
          <button
            type="button"
            className={controls.button}
            onClick={() => switchToClassic("config")}
          >
            {t("actions.openInClassic")}
          </button>
        </div>
      </div>

      <div className={styles.note} role="status">
        <ShieldAlert size={20} strokeWidth={1.75} aria-hidden />
        <div>
          <p className={styles.strong}>{t("safeMode.lead")}</p>
          <p>{t("safeMode.body")}</p>
        </div>
      </div>

      {saveOutcome ? (
        <div
          className={styles.savedBanner}
          role="status"
          data-testid="safe-mode-saved"
        >
          <CheckCircle2 size={18} strokeWidth={1.75} aria-hidden />
          <div className={styles.savedBody}>
            <span>
              {saveOutcome === "restart"
                ? t("safeMode.restarting")
                : t("safeMode.savedOnly")}
            </span>
            {saveOutcome === "restart" ? (
              <a
                href={`${getBasePath()}fv/`}
                className={controls.button}
                data-testid="safe-mode-reload"
              >
                {t("safeMode.reloadApp")}
              </a>
            ) : null}
          </div>
        </div>
      ) : null}

      {errorMsg ? (
        <div
          className={styles.errorBanner}
          role="alert"
          data-testid="safe-mode-error"
        >
          <CircleAlert size={18} strokeWidth={1.75} aria-hidden />
          <pre className={styles.errorPre}>{errorMsg}</pre>
        </div>
      ) : null}

      <div className={styles.yamlFrame}>
        <div className={styles.yamlGutter} aria-hidden>
          {Array.from({ length: lineCount }, (_, idx) => (
            <div key={idx}>{idx + 1}</div>
          ))}
        </div>
        <textarea
          aria-label={t("safeMode.editorLabel")}
          className={styles.yamlInput}
          data-testid="safe-mode-yaml"
          spellCheck={false}
          disabled={loading || forbidden}
          value={draftText}
          onChange={(e) => setDraftText(e.target.value)}
        />
      </div>

      <Dialog
        open={revertConfirmOpen}
        onClose={() => setRevertConfirmOpen(false)}
        size="confirm"
        title={t("safeMode.confirmRevertTitle")}
        footer={
          <>
            <button
              type="button"
              className={controls.button}
              data-autofocus
              data-testid="safe-mode-revert-cancel"
              onClick={() => setRevertConfirmOpen(false)}
            >
              {t("actions.cancel")}
            </button>
            <button
              type="button"
              className={`${controls.button} ${controls.danger}`}
              data-testid="safe-mode-revert-confirm"
              onClick={() => {
                setRevertConfirmOpen(false);
                void loadRaw();
              }}
            >
              {t("safeMode.revert")}
            </button>
          </>
        }
      >
        <p>{t("safeMode.confirmRevertBody")}</p>
      </Dialog>
    </main>
  );
}
