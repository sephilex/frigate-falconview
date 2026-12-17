/** Faces library section (`/library/faces`): manage registered faces and training queue. */
import {
  Check,
  ExternalLink,
  Pencil,
  RefreshCw,
  RotateCw,
  Trash2,
  UserPlus,
  Users,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { Dialog } from "@/components/Dialog";
import { LoadingState } from "@/components/LoadingState";
import { useToast } from "@/components/toastContext";
import { extractApiError } from "@/features/review/api";
import type { ExtendedShellConfig } from "@/features/review/types";
import {
  classifyPendingFace,
  createFacePerson,
  deleteFaceImages,
  faceImageUrl,
  fetchFaces,
  reclassifyFaceImage,
  registerFaceImage,
  renameFacePerson,
  reprocessPendingFace,
} from "./api";
import type { FaceLibraryData } from "./types";
import styles from "./Library.module.css";

function parsePendingDisplay(filename: string): {
  title: string;
  hint: string;
} {
  const base = filename.replace(/\.[^.]+$/, "");
  const parts = base.split("-");
  if (parts.length >= 3) {
    const scoreRaw = Number(parts[parts.length - 1]);
    const predicted = parts[parts.length - 2];
    if (Number.isFinite(scoreRaw) && predicted) {
      return {
        title: predicted,
        hint: `${Math.round(scoreRaw * (scoreRaw <= 1 ? 100 : 1))}%`,
      };
    }
  }
  return { title: base, hint: "" };
}

export function FacesSection() {
  const { t } = useTranslation(["fv/events", "fv/common"]);
  const toast = useToast();
  const { config } = useAuth();
  const extConfig = config as ExtendedShellConfig | undefined;
  const faceEnabled = extConfig?.face_recognition?.enabled !== false;

  const [faces, setFaces] = useState<FaceLibraryData>({});
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);

  // Assign selection per pending training filename
  const [pendingTargets, setPendingTargets] = useState<Record<string, string>>(
    {},
  );
  const [busyKey, setBusyKey] = useState<string | null>(null);

  // Dialog states
  const [registerOpen, setRegisterOpen] = useState(false);
  const [registerName, setRegisterName] = useState("");
  const [registerFile, setRegisterFile] = useState<File | null>(null);
  const [registerError, setRegisterError] = useState("");

  const [createOpen, setCreateOpen] = useState(false);
  const [createName, setCreateName] = useState("");
  const [createError, setCreateError] = useState("");

  const [renameTarget, setRenameTarget] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [renameError, setRenameError] = useState("");

  const [deletePersonTarget, setDeletePersonTarget] = useState<string | null>(
    null,
  );
  const cancelDeleteRef = useRef<HTMLButtonElement | null>(null);

  const loadFaces = useCallback(async (silent = false) => {
    if (!silent) {
      setLoading(true);
      setLoadError(false);
    }
    try {
      const data = await fetchFaces();
      setFaces(data);
    } catch {
      if (!silent) setLoadError(true);
    } finally {
      if (!silent) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadFaces(false);
  }, [loadFaces]);

  const pendingFiles = useMemo(() => faces.train ?? [], [faces]);
  const personNames = useMemo(
    () =>
      Object.keys(faces)
        .filter((k) => k !== "train")
        .sort((a, b) => a.localeCompare(b)),
    [faces],
  );

  const handleCreatePerson = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = createName.trim();
    if (!trimmed) {
      setCreateError(t("fv/events:library.faces.dialogs.personNameRequired"));
      return;
    }
    setBusyKey("create");
    try {
      await createFacePerson(trimmed);
      setCreateOpen(false);
      setCreateName("");
      toast.success(
        t("fv/events:library.faces.toasts.created", { name: trimmed }),
      );
      await loadFaces(true);
    } catch (err) {
      setCreateError(extractApiError(err, t("fv/events:common.loadError")));
    } finally {
      setBusyKey(null);
    }
  };

  const handleRegisterFace = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = registerName.trim();
    if (!trimmed) {
      setRegisterError(t("fv/events:library.faces.dialogs.personNameRequired"));
      return;
    }
    if (!registerFile) {
      setRegisterError(t("fv/events:library.faces.dialogs.imageFileRequired"));
      return;
    }
    setBusyKey("register");
    try {
      await registerFaceImage(trimmed, registerFile);
      setRegisterOpen(false);
      setRegisterName("");
      setRegisterFile(null);
      toast.success(
        t("fv/events:library.faces.toasts.registered", { name: trimmed }),
      );
      await loadFaces(true);
    } catch (err) {
      setRegisterError(
        t("fv/events:library.faces.toasts.registerFailed", {
          reason: extractApiError(err, t("fv/events:common.loadError")),
        }),
      );
    } finally {
      setBusyKey(null);
    }
  };

  const handleRenamePerson = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!renameTarget) return;
    const trimmed = renameValue.trim();
    if (!trimmed) {
      setRenameError(t("fv/events:library.faces.dialogs.personNameRequired"));
      return;
    }
    setBusyKey("rename");
    try {
      await renameFacePerson(renameTarget, trimmed);
      setRenameTarget(null);
      toast.success(
        t("fv/events:library.faces.toasts.renamed", { name: trimmed }),
      );
      await loadFaces(true);
    } catch (err) {
      setRenameError(
        t("fv/events:library.faces.toasts.renameFailed", {
          reason: extractApiError(err, t("fv/events:common.loadError")),
        }),
      );
    } finally {
      setBusyKey(null);
    }
  };

  const handleDeletePerson = async () => {
    if (!deletePersonTarget) return;
    const files = faces[deletePersonTarget] ?? [];
    setBusyKey("delete-person");
    try {
      await deleteFaceImages(deletePersonTarget, files);
      setDeletePersonTarget(null);
      toast.success(t("fv/events:library.faces.toasts.deleted"));
      await loadFaces(true);
    } catch (err) {
      toast.error(extractApiError(err, t("fv/events:common.loadError")));
    } finally {
      setBusyKey(null);
    }
  };

  const handleDeleteSample = async (folder: string, filename: string) => {
    setBusyKey(`del:${folder}:${filename}`);
    try {
      await deleteFaceImages(folder, [filename]);
      toast.success(t("fv/events:library.faces.toasts.deleted"));
      await loadFaces(true);
    } catch (err) {
      toast.error(extractApiError(err, t("fv/events:common.loadError")));
    } finally {
      setBusyKey(null);
    }
  };

  const handleReprocess = async (filename: string) => {
    setBusyKey(`reprocess:${filename}`);
    try {
      const res = await reprocessPendingFace(filename);
      const scorePct =
        typeof res.score === "number"
          ? Math.round(res.score * (res.score <= 1 ? 100 : 1))
          : 0;
      toast.success(
        t("fv/events:library.faces.toasts.reprocessed", {
          name: res.face_name || "unknown",
          score: scorePct,
        }),
      );
      await loadFaces(true);
    } catch (err) {
      toast.error(
        t("fv/events:library.faces.toasts.reprocessFailed", {
          reason: extractApiError(err, t("fv/events:common.loadError")),
        }),
      );
    } finally {
      setBusyKey(null);
    }
  };

  const handleAssignPending = async (filename: string) => {
    const targetName = pendingTargets[filename];
    if (!targetName) return;
    setBusyKey(`classify:${filename}`);
    try {
      await classifyPendingFace(targetName, filename);
      toast.success(
        t("fv/events:library.faces.toasts.classified", { name: targetName }),
      );
      await loadFaces(true);
    } catch (err) {
      toast.error(extractApiError(err, t("fv/events:common.loadError")));
    } finally {
      setBusyKey(null);
    }
  };

  const handleReclassifySample = async (
    currentName: string,
    filename: string,
    targetName: string,
  ) => {
    if (!targetName || targetName === currentName) return;
    setBusyKey(`reclassify:${currentName}:${filename}`);
    try {
      await reclassifyFaceImage(currentName, filename, targetName);
      toast.success(
        t("fv/events:library.faces.toasts.classified", { name: targetName }),
      );
      await loadFaces(true);
    } catch (err) {
      toast.error(extractApiError(err, t("fv/events:common.loadError")));
    } finally {
      setBusyKey(null);
    }
  };

  return (
    <div className={styles.page}>
      <div className={styles.headerBar}>
        <h2 className={styles.sectionTitle}>
          {t("fv/common:sections.library.faces")}
        </h2>
        <div className={styles.sectionActions}>
          <button
            type="button"
            className={controls.button}
            onClick={() => void loadFaces(false)}
          >
            <RotateCw size={15} aria-hidden />
            <span>{t("fv/events:common.refresh")}</span>
          </button>
          <button
            type="button"
            className={controls.button}
            onClick={() => {
              setCreateName("");
              setCreateError("");
              setCreateOpen(true);
            }}
          >
            <Users size={15} aria-hidden />
            <span>{t("fv/events:library.faces.createPersonAction")}</span>
          </button>
          <button
            type="button"
            className={`${controls.button} ${controls.primary}`}
            onClick={() => {
              setRegisterName(personNames[0] ?? "");
              setRegisterFile(null);
              setRegisterError("");
              setRegisterOpen(true);
            }}
          >
            <UserPlus size={15} aria-hidden />
            <span>{t("fv/events:library.faces.registerAction")}</span>
          </button>
        </div>
      </div>

      {!faceEnabled ? (
        <div className={styles.warningBanner}>
          <span>{t("fv/events:library.faces.disabledBanner")}</span>
          <Link to="/settings/ai" className={styles.bannerLink}>
            {t("fv/events:library.chat.openAiSettings")}
          </Link>
        </div>
      ) : null}

      {loading ? (
        <LoadingState label={t("fv/common:loading")} />
      ) : loadError ? (
        <div className={styles.emptyState}>
          <p className={styles.emptyTitle}>{t("fv/events:common.loadError")}</p>
          <button
            type="button"
            className={`${controls.button} ${controls.primary}`}
            onClick={() => void loadFaces(false)}
          >
            {t("fv/common:actions.retry")}
          </button>
        </div>
      ) : (
        <>
          {/* Pending training queue */}
          <section className={styles.surfaceCard}>
            <div className={styles.cardHeader}>
              <div>
                <h2 className={styles.cardHeading}>
                  {t("fv/events:library.faces.pendingHeading")}
                </h2>
                <p className={styles.mutedText}>
                  {t("fv/events:library.faces.pendingHint")}
                </p>
              </div>
              <span className={styles.pill}>{pendingFiles.length}</span>
            </div>

            {pendingFiles.length === 0 ? (
              <p className={styles.mutedText}>
                {t("fv/events:library.faces.pendingEmpty")}
              </p>
            ) : (
              <div className={styles.samplesGrid}>
                {pendingFiles.map((file) => {
                  const info = parsePendingDisplay(file);
                  const chosen = pendingTargets[file] ?? "";
                  return (
                    <div key={file} className={styles.sampleCard}>
                      <div className={styles.sampleImgWrap}>
                        <img
                          src={faceImageUrl("train", file)}
                          alt={file}
                          className={styles.sampleImg}
                          loading="lazy"
                        />
                      </div>
                      <span className={styles.sampleName} title={file}>
                        {info.hint
                          ? `${info.title} (${info.hint})`
                          : info.title}
                      </span>
                      <div className={styles.sampleControls}>
                        <select
                          aria-label={`${t("fv/events:library.faces.assignTo")}: ${file}`}
                          className={`${controls.selectField} ${styles.compactSelect}`}
                          value={chosen}
                          onChange={(e) =>
                            setPendingTargets((prev) => ({
                              ...prev,
                              [file]: e.target.value,
                            }))
                          }
                        >
                          <option value="">
                            {t("fv/events:library.faces.choosePerson")}
                          </option>
                          {personNames.map((name) => (
                            <option key={name} value={name}>
                              {name}
                            </option>
                          ))}
                        </select>

                        <div className={styles.compactRow}>
                          <button
                            type="button"
                            className={styles.iconBtn}
                            disabled={!chosen || busyKey === `classify:${file}`}
                            onClick={() => void handleAssignPending(file)}
                            aria-label={`${t("fv/events:library.faces.assignTo")} ${chosen || ""}`}
                          >
                            <Check size={13} aria-hidden />
                          </button>
                          <button
                            type="button"
                            className={styles.iconBtn}
                            disabled={busyKey === `reprocess:${file}`}
                            onClick={() => void handleReprocess(file)}
                            aria-label={`${t("fv/events:library.faces.reprocess")}: ${file}`}
                          >
                            <RefreshCw size={13} aria-hidden />
                          </button>
                          <button
                            type="button"
                            className={styles.iconBtn}
                            disabled={busyKey === `del:train:${file}`}
                            onClick={() =>
                              void handleDeleteSample("train", file)
                            }
                            aria-label={`${t("fv/events:library.faces.deleteSample")}: ${file}`}
                          >
                            <Trash2 size={13} aria-hidden />
                          </button>
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </section>

          {/* Registered people */}
          <section className={styles.surfaceCard}>
            <div className={styles.cardHeader}>
              <h2 className={styles.cardHeading}>
                {t("fv/events:library.faces.registeredHeading")}
              </h2>
              <span className={styles.pill}>{personNames.length}</span>
            </div>

            {personNames.length === 0 ? (
              <div className={styles.emptyState}>
                <Users size={28} aria-hidden />
                <p className={styles.emptyTitle}>
                  {t("fv/events:library.faces.emptyTitle")}
                </p>
                <p className={styles.emptyBody}>
                  {t("fv/events:library.faces.emptyBody")}
                </p>
              </div>
            ) : (
              <div className={styles.peopleGrid}>
                {personNames.map((person) => {
                  const files = faces[person] ?? [];
                  return (
                    <article key={person} className={styles.surfaceCard}>
                      <div className={styles.cardHeader}>
                        <div>
                          <h3 className={styles.cardHeading}>{person}</h3>
                          <span className={styles.pill}>
                            {t("fv/events:library.faces.samplesCount", {
                              count: files.length,
                            })}
                          </span>
                        </div>
                        <div className={styles.compactRow}>
                          <Link
                            to={`/search?face=${encodeURIComponent(person)}`}
                            className={controls.button}
                          >
                            <ExternalLink size={13} aria-hidden />
                            <span>
                              {t("fv/events:library.faces.viewEvents")}
                            </span>
                          </Link>
                          <button
                            type="button"
                            className={styles.iconBtn}
                            aria-label={`${t("fv/events:common.rename")}: ${person}`}
                            onClick={() => {
                              setRenameTarget(person);
                              setRenameValue(person);
                              setRenameError("");
                            }}
                          >
                            <Pencil size={13} aria-hidden />
                          </button>
                          <button
                            type="button"
                            className={styles.iconBtn}
                            aria-label={`${t("fv/events:library.faces.deletePerson")}: ${person}`}
                            onClick={() => setDeletePersonTarget(person)}
                          >
                            <Trash2 size={13} aria-hidden />
                          </button>
                        </div>
                      </div>

                      <div className={styles.samplesGrid}>
                        {files.map((file) => (
                          <div key={file} className={styles.sampleCard}>
                            <div className={styles.sampleImgWrap}>
                              <img
                                src={faceImageUrl(person, file)}
                                alt={`${person} ${file}`}
                                className={styles.sampleImg}
                                loading="lazy"
                              />
                            </div>
                            <div className={styles.compactRow}>
                              {personNames.length > 1 ? (
                                <select
                                  aria-label={`${t("fv/events:library.faces.assignTo")}: ${file}`}
                                  className={`${controls.selectField} ${styles.compactSelect}`}
                                  value=""
                                  onChange={(e) => {
                                    if (e.target.value) {
                                      void handleReclassifySample(
                                        person,
                                        file,
                                        e.target.value,
                                      );
                                    }
                                  }}
                                >
                                  <option value="">
                                    {t("fv/events:library.faces.assignTo")}
                                  </option>
                                  {personNames
                                    .filter((other) => other !== person)
                                    .map((other) => (
                                      <option key={other} value={other}>
                                        {other}
                                      </option>
                                    ))}
                                </select>
                              ) : null}
                              <button
                                type="button"
                                className={styles.iconBtn}
                                aria-label={`${t("fv/events:library.faces.deleteSample")}: ${file}`}
                                onClick={() =>
                                  void handleDeleteSample(person, file)
                                }
                              >
                                <Trash2 size={13} aria-hidden />
                              </button>
                            </div>
                          </div>
                        ))}
                      </div>
                    </article>
                  );
                })}
              </div>
            )}
          </section>
        </>
      )}

      {/* Create person dialog */}
      <Dialog
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        size="form"
        title={t("fv/events:library.faces.createPersonAction")}
        footer={
          <>
            <button
              type="button"
              className={controls.button}
              onClick={() => setCreateOpen(false)}
            >
              {t("fv/common:actions.cancel")}
            </button>
            <button
              type="submit"
              form="fv-create-face-form"
              className={`${controls.button} ${controls.primary}`}
              disabled={busyKey === "create"}
            >
              {t("fv/events:common.save")}
            </button>
          </>
        }
      >
        <form
          id="fv-create-face-form"
          className={styles.formStack}
          onSubmit={handleCreatePerson}
        >
          <label className={styles.fieldLabel}>
            <span>{t("fv/events:library.faces.dialogs.personName")}</span>
            <input
              type="text"
              className={styles.textInput}
              value={createName}
              placeholder={t(
                "fv/events:library.faces.dialogs.personNamePlaceholder",
              )}
              onChange={(e) => {
                setCreateName(e.target.value);
                setCreateError("");
              }}
            />
          </label>
          {createError ? (
            <p className={styles.formError}>{createError}</p>
          ) : null}
        </form>
      </Dialog>

      {/* Register face image dialog */}
      <Dialog
        open={registerOpen}
        onClose={() => setRegisterOpen(false)}
        size="form"
        title={t("fv/events:library.faces.dialogs.registerTitle")}
        footer={
          <>
            <button
              type="button"
              className={controls.button}
              onClick={() => setRegisterOpen(false)}
            >
              {t("fv/common:actions.cancel")}
            </button>
            <button
              type="submit"
              form="fv-register-face-form"
              className={`${controls.button} ${controls.primary}`}
              disabled={busyKey === "register"}
            >
              {t("fv/events:common.save")}
            </button>
          </>
        }
      >
        <form
          id="fv-register-face-form"
          className={styles.formStack}
          onSubmit={handleRegisterFace}
        >
          <label className={styles.fieldLabel}>
            <span>{t("fv/events:library.faces.dialogs.personName")}</span>
            <input
              type="text"
              className={styles.textInput}
              value={registerName}
              placeholder={t(
                "fv/events:library.faces.dialogs.personNamePlaceholder",
              )}
              onChange={(e) => {
                setRegisterName(e.target.value);
                setRegisterError("");
              }}
            />
          </label>
          <label className={styles.fieldLabel}>
            <span>{t("fv/events:library.faces.dialogs.imageFile")}</span>
            <input
              type="file"
              accept="image/*"
              onChange={(e) => {
                setRegisterFile(e.target.files?.[0] ?? null);
                setRegisterError("");
              }}
            />
          </label>
          {registerError ? (
            <p className={styles.formError}>{registerError}</p>
          ) : null}
        </form>
      </Dialog>

      {/* Rename person dialog */}
      <Dialog
        open={Boolean(renameTarget)}
        onClose={() => setRenameTarget(null)}
        size="form"
        title={
          renameTarget
            ? t("fv/events:library.faces.dialogs.renameTitle", {
                name: renameTarget,
              })
            : ""
        }
        footer={
          <>
            <button
              type="button"
              className={controls.button}
              onClick={() => setRenameTarget(null)}
            >
              {t("fv/common:actions.cancel")}
            </button>
            <button
              type="submit"
              form="fv-rename-face-form"
              className={`${controls.button} ${controls.primary}`}
              disabled={busyKey === "rename"}
            >
              {t("fv/events:common.save")}
            </button>
          </>
        }
      >
        <form
          id="fv-rename-face-form"
          className={styles.formStack}
          onSubmit={handleRenamePerson}
        >
          <label className={styles.fieldLabel}>
            <span>{t("fv/events:library.faces.dialogs.newName")}</span>
            <input
              type="text"
              className={styles.textInput}
              value={renameValue}
              onChange={(e) => {
                setRenameValue(e.target.value);
                setRenameError("");
              }}
            />
          </label>
          {renameError ? (
            <p className={styles.formError}>{renameError}</p>
          ) : null}
        </form>
      </Dialog>

      {/* Delete person confirm dialog */}
      <Dialog
        open={Boolean(deletePersonTarget)}
        onClose={() => setDeletePersonTarget(null)}
        size="confirm"
        initialFocus={() => cancelDeleteRef.current}
        title={
          deletePersonTarget
            ? t("fv/events:library.faces.dialogs.deletePersonTitle", {
                name: deletePersonTarget,
              })
            : ""
        }
        footer={
          <>
            <button
              ref={cancelDeleteRef}
              type="button"
              className={controls.button}
              onClick={() => setDeletePersonTarget(null)}
            >
              {t("fv/common:actions.cancel")}
            </button>
            <button
              type="button"
              className={`${controls.button} ${controls.danger}`}
              disabled={busyKey === "delete-person"}
              onClick={() => void handleDeletePerson()}
            >
              {t("fv/events:common.delete")}
            </button>
          </>
        }
      >
        <p className={styles.emptyBody}>
          {deletePersonTarget
            ? t("fv/events:library.faces.dialogs.deletePersonBody", {
                name: deletePersonTarget,
                count: (faces[deletePersonTarget] ?? []).length,
              })
            : ""}
        </p>
      </Dialog>
    </div>
  );
}
