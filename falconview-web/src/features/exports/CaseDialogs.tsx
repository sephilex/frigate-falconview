/** Dialogs for Case CRUD, Export rename, Move to case, and Export delete. */
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import controls from "@/components/controls.module.css";
import { Dialog } from "@/components/Dialog";
import type { ExportCase } from "./types";
import styles from "./Exports.module.css";

export function CaseFormDialog({
  open,
  mode,
  initialCase,
  busy,
  onClose,
  onSubmit,
}: {
  open: boolean;
  mode: "create" | "edit";
  initialCase: ExportCase | null;
  busy: boolean;
  onClose: () => void;
  onSubmit: (values: { name: string; description: string }) => Promise<void>;
}) {
  const { t } = useTranslation(["fv/events", "fv/common"]);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [error, setError] = useState("");
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!open) return;
    setName(mode === "edit" && initialCase ? initialCase.name : "");
    setDescription(
      mode === "edit" && initialCase ? initialCase.description || "" : "",
    );
    setError("");
  }, [open, mode, initialCase]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) {
      setError(t("fv/events:exports.dialogs.caseNameRequired"));
      return;
    }
    await onSubmit({ name: name.trim(), description: description.trim() });
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      size="form"
      initialFocus={() => inputRef.current}
      title={
        mode === "edit"
          ? t("fv/events:exports.dialogs.editCaseTitle")
          : t("fv/events:exports.dialogs.createCaseTitle")
      }
      footer={
        <>
          <button
            type="button"
            className={controls.button}
            onClick={onClose}
            disabled={busy}
          >
            {t("fv/common:actions.cancel")}
          </button>
          <button
            type="submit"
            form="fv-case-form"
            className={`${controls.button} ${controls.primary}`}
            disabled={busy}
          >
            {t("fv/events:common.save")}
          </button>
        </>
      }
    >
      <form
        id="fv-case-form"
        className={styles.formStack}
        onSubmit={handleSubmit}
      >
        <label className={styles.fieldLabel}>
          <span>{t("fv/events:exports.dialogs.caseName")}</span>
          <input
            ref={inputRef}
            type="text"
            className={styles.textInput}
            value={name}
            placeholder={t("fv/events:exports.dialogs.caseNamePlaceholder")}
            onChange={(e) => {
              setName(e.target.value);
              if (error) setError("");
            }}
          />
        </label>
        <label className={styles.fieldLabel}>
          <span>{t("fv/events:exports.dialogs.caseDescription")}</span>
          <textarea
            className={styles.textareaField}
            value={description}
            placeholder={t(
              "fv/events:exports.dialogs.caseDescriptionPlaceholder",
            )}
            onChange={(e) => setDescription(e.target.value)}
          />
        </label>
        {error ? <p className={styles.formError}>{error}</p> : null}
      </form>
    </Dialog>
  );
}

export function DeleteCaseDialog({
  targetCase,
  exportCount,
  busy,
  onClose,
  onConfirm,
}: {
  targetCase: ExportCase | null;
  exportCount: number;
  busy: boolean;
  onClose: () => void;
  onConfirm: (deleteExports: boolean) => Promise<void>;
}) {
  const { t } = useTranslation(["fv/events", "fv/common"]);
  const [deleteAlso, setDeleteAlso] = useState(false);
  const cancelRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    if (targetCase) {
      setDeleteAlso(false);
    }
  }, [targetCase]);

  return (
    <Dialog
      open={Boolean(targetCase)}
      onClose={onClose}
      size="confirm"
      initialFocus={() => cancelRef.current}
      title={
        targetCase
          ? t("fv/events:exports.dialogs.deleteCaseTitle", {
              name: targetCase.name,
            })
          : ""
      }
      footer={
        <>
          <button
            ref={cancelRef}
            type="button"
            className={controls.button}
            onClick={onClose}
            disabled={busy}
          >
            {t("fv/common:actions.cancel")}
          </button>
          <button
            type="button"
            className={`${controls.button} ${controls.danger}`}
            disabled={busy}
            onClick={() => void onConfirm(deleteAlso)}
          >
            {t("fv/events:common.delete")}
          </button>
        </>
      }
    >
      <div className={styles.formStack}>
        <p className={styles.emptyBody}>
          {exportCount > 0
            ? t("fv/events:exports.dialogs.deleteCaseBodyHasExports", {
                count: exportCount,
              })
            : t("fv/events:exports.dialogs.deleteCaseBodyEmpty")}
        </p>
        {exportCount > 0 ? (
          <label className={styles.checkOption}>
            <input
              type="checkbox"
              checked={deleteAlso}
              onChange={(e) => setDeleteAlso(e.target.checked)}
            />
            <span>
              {t("fv/events:exports.dialogs.deleteCaseAlsoExports", {
                count: exportCount,
              })}
            </span>
          </label>
        ) : null}
      </div>
    </Dialog>
  );
}

export function RenameExportDialog({
  open,
  initialName,
  busy,
  onClose,
  onConfirm,
}: {
  open: boolean;
  initialName: string;
  busy: boolean;
  onClose: () => void;
  onConfirm: (name: string) => Promise<void>;
}) {
  const { t } = useTranslation(["fv/events", "fv/common"]);
  const [name, setName] = useState(initialName);
  const [error, setError] = useState("");
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!open) return;
    setName(initialName);
    setError("");
  }, [open, initialName]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) {
      setError(t("fv/events:exports.dialogs.exportNameRequired"));
      return;
    }
    await onConfirm(name.trim());
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      size="form"
      initialFocus={() => inputRef.current}
      title={t("fv/events:exports.dialogs.renameExportTitle")}
      footer={
        <>
          <button
            type="button"
            className={controls.button}
            onClick={onClose}
            disabled={busy}
          >
            {t("fv/common:actions.cancel")}
          </button>
          <button
            type="submit"
            form="fv-rename-export-form"
            className={`${controls.button} ${controls.primary}`}
            disabled={busy}
          >
            {t("fv/events:common.save")}
          </button>
        </>
      }
    >
      <form
        id="fv-rename-export-form"
        className={styles.formStack}
        onSubmit={handleSubmit}
      >
        <label className={styles.fieldLabel}>
          <span>{t("fv/events:exports.dialogs.exportName")}</span>
          <input
            ref={inputRef}
            type="text"
            className={styles.textInput}
            value={name}
            onChange={(e) => {
              setName(e.target.value);
              if (error) setError("");
            }}
          />
        </label>
        {error ? <p className={styles.formError}>{error}</p> : null}
      </form>
    </Dialog>
  );
}

export function DeleteExportsDialog({
  count,
  busy,
  onClose,
  onConfirm,
}: {
  count: number;
  busy: boolean;
  onClose: () => void;
  onConfirm: () => Promise<void>;
}) {
  const { t } = useTranslation(["fv/events", "fv/common"]);
  const cancelRef = useRef<HTMLButtonElement | null>(null);

  return (
    <Dialog
      open={count > 0}
      onClose={onClose}
      size="confirm"
      initialFocus={() => cancelRef.current}
      title={t("fv/events:exports.dialogs.deleteExportsTitle", { count })}
      footer={
        <>
          <button
            ref={cancelRef}
            type="button"
            className={controls.button}
            onClick={onClose}
            disabled={busy}
          >
            {t("fv/common:actions.cancel")}
          </button>
          <button
            type="button"
            className={`${controls.button} ${controls.danger}`}
            disabled={busy}
            onClick={() => void onConfirm()}
          >
            {t("fv/events:common.delete")}
          </button>
        </>
      }
    >
      <p className={styles.emptyBody}>
        {t("fv/events:exports.dialogs.deleteExportsBody")}
      </p>
    </Dialog>
  );
}

export function MoveToCaseDialog({
  open,
  exportIds,
  cases,
  busy,
  onClose,
  onMoveToExisting,
  onCreateAndMove,
}: {
  open: boolean;
  exportIds: string[];
  cases: ExportCase[];
  busy: boolean;
  onClose: () => void;
  onMoveToExisting: (targetCaseId: string | null) => Promise<void>;
  onCreateAndMove: (name: string) => Promise<void>;
}) {
  const { t } = useTranslation(["fv/events", "fv/common"]);
  const [selectedTarget, setSelectedTarget] = useState<string>("unassigned");
  const [createMode, setCreateMode] = useState(false);
  const [newCaseName, setNewCaseName] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    setSelectedTarget("unassigned");
    setCreateMode(false);
    setNewCaseName("");
    setError("");
  }, [open]);

  const handleConfirm = async () => {
    if (createMode) {
      if (!newCaseName.trim()) {
        setError(t("fv/events:exports.dialogs.caseNameRequired"));
        return;
      }
      await onCreateAndMove(newCaseName.trim());
      return;
    }
    await onMoveToExisting(
      selectedTarget === "unassigned" ? null : selectedTarget,
    );
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      size="form"
      title={t("fv/events:exports.dialogs.moveTitle", {
        count: exportIds.length,
      })}
      footer={
        <>
          <button
            type="button"
            className={controls.button}
            onClick={onClose}
            disabled={busy}
          >
            {t("fv/common:actions.cancel")}
          </button>
          <button
            type="button"
            className={`${controls.button} ${controls.primary}`}
            disabled={busy}
            onClick={() => void handleConfirm()}
          >
            {t("fv/events:exports.moveToCase")}
          </button>
        </>
      }
    >
      <div className={styles.formStack}>
        <div className={styles.moveTargets} role="radiogroup">
          <button
            type="button"
            className={styles.moveTargetBtn}
            aria-pressed={!createMode && selectedTarget === "unassigned"}
            onClick={() => {
              setCreateMode(false);
              setSelectedTarget("unassigned");
              setError("");
            }}
          >
            <span>{t("fv/events:exports.unassigned")}</span>
          </button>
          {cases.map((c) => (
            <button
              key={c.id}
              type="button"
              className={styles.moveTargetBtn}
              aria-pressed={!createMode && selectedTarget === c.id}
              onClick={() => {
                setCreateMode(false);
                setSelectedTarget(c.id);
                setError("");
              }}
            >
              <span>{c.name}</span>
            </button>
          ))}
          <button
            type="button"
            className={styles.moveTargetBtn}
            aria-pressed={createMode}
            onClick={() => {
              setCreateMode(true);
              setError("");
            }}
          >
            <span>{t("fv/events:exports.dialogs.createAndMove")}</span>
          </button>
        </div>

        {createMode ? (
          <label className={styles.fieldLabel}>
            <span>{t("fv/events:exports.dialogs.caseName")}</span>
            <input
              type="text"
              className={styles.textInput}
              value={newCaseName}
              placeholder={t("fv/events:exports.dialogs.caseNamePlaceholder")}
              onChange={(e) => {
                setNewCaseName(e.target.value);
                if (error) setError("");
              }}
            />
          </label>
        ) : null}

        {error ? <p className={styles.formError}>{error}</p> : null}
      </div>
    </Dialog>
  );
}
