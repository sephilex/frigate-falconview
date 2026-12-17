/**
 * Exports & Cases workspace (`/exports`) matching DESIGN.md section 7.5:
 * - 3-column layout (Cases rail / Exports grid / Player & Details), collapsing rail <1280px
 * - Admin-only Case CRUD, multi-select drag onto Case rows, Move to case dialog + Undo toast
 * - Multi-camera New Export dialog with Promise.allSettled partial recording handling
 * - Strict RBAC: non-admins can view, create new exports, and download clips/case ZIPs
 */
import {
  Check,
  CheckSquare,
  Download,
  Film,
  Folder,
  FolderInput,
  FolderPlus,
  LoaderCircle,
  Pencil,
  Plus,
  RotateCw,
  Search,
  Trash2,
} from "lucide-react";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type DragEvent,
} from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { LoadingState } from "@/components/LoadingState";
import { useToast } from "@/components/toastContext";
import { extractApiError } from "@/features/review/api";
import { formatTimestamp } from "@/features/review/time";
import type { ExtendedShellConfig } from "@/features/review/types";
import { useWs } from "@/kernel/ws/hooks";
import { useTopbarSlot } from "@/shell/topbarSlot";
import {
  caseDownloadUrl,
  createExportCase,
  deleteExportCase,
  deleteExports,
  exportMediaUrl,
  fetchExportCases,
  fetchExportJobs,
  fetchExports,
  getExportCaseId,
  reassignExports,
  renameExport,
  updateExportCase,
} from "./api";
import {
  CaseFormDialog,
  DeleteCaseDialog,
  DeleteExportsDialog,
  MoveToCaseDialog,
  RenameExportDialog,
} from "./CaseDialogs";
import { NewExportDialog } from "./NewExportDialog";
import {
  EXPORT_CASE_ALL,
  EXPORT_CASE_UNASSIGNED,
  type CaseFilterSelection,
  type ExportCase,
  type ExportJob,
  type ExportRecord,
  type MultiCameraExportOutcome,
} from "./types";
import styles from "./Exports.module.css";

const DRAG_MIME = "application/x-falconview-export-ids";

function parseDraggedIds(
  e: DragEvent<HTMLElement>,
  fallbackIds: string[],
): string[] {
  const raw =
    e.dataTransfer?.getData(DRAG_MIME) ||
    e.dataTransfer?.getData("text/plain") ||
    "";
  if (raw) {
    try {
      const parsed = JSON.parse(raw) as unknown;
      if (Array.isArray(parsed)) {
        const cleaned = parsed.filter(
          (item): item is string => typeof item === "string" && item.length > 0,
        );
        if (cleaned.length > 0) return cleaned;
      }
    } catch {
      // Fall back to ref if JSON parsing fails in constrained test drag events
    }
  }
  return fallbackIds;
}

function ExportThumbnail({ src, alt }: { src: string; alt: string }) {
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setFailed(false);
  }, [src]);

  if (!src || failed) {
    return <Film size={24} className={styles.thumbFallback} aria-hidden />;
  }

  return (
    <img
      src={src}
      alt={alt}
      className={styles.thumbImg}
      loading="lazy"
      onError={() => setFailed(true)}
    />
  );
}

export function ExportsWorkspace() {
  const { t, i18n } = useTranslation(["fv/events", "fv/common"]);
  const toast = useToast();
  const topbarSlot = useTopbarSlot();
  const { allowedCameras, canAccessCamera, cameraLabel, isAdmin, config } =
    useAuth();
  const extConfig = config as ExtendedShellConfig | undefined;
  const timeZone = extConfig?.ui?.timezone;
  const timeFormat = extConfig?.ui?.time_format;
  const numberFmt = useMemo(
    () => new Intl.NumberFormat(i18n.language),
    [i18n.language],
  );

  const [exportsList, setExportsList] = useState<ExportRecord[]>([]);
  const [casesList, setCasesList] = useState<ExportCase[]>([]);
  const [jobsList, setJobsList] = useState<ExportJob[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);

  const [activeCaseFilter, setActiveCaseFilter] =
    useState<CaseFilterSelection>(EXPORT_CASE_ALL);
  const [searchQuery, setSearchQuery] = useState("");
  const [selectedExportId, setSelectedExportId] = useState<string | null>(null);

  // Admin selection & drag state
  const [selectionMode, setSelectionMode] = useState(false);
  const [selectedBatchIds, setSelectedBatchIds] = useState<Set<string>>(
    () => new Set(),
  );
  const draggingIdsRef = useRef<string[]>([]);
  const [dropTargetId, setDropTargetId] = useState<string | null>(null);

  // Dialog states
  const [caseFormState, setCaseFormState] = useState<{
    open: boolean;
    mode: "create" | "edit";
    target: ExportCase | null;
  }>({ open: false, mode: "create", target: null });
  const [deleteCaseTarget, setDeleteCaseTarget] = useState<ExportCase | null>(
    null,
  );
  const [renameTarget, setRenameTarget] = useState<ExportRecord | null>(null);
  const [moveIds, setMoveIds] = useState<string[] | null>(null);
  const [deleteExportIds, setDeleteExportIds] = useState<string[]>([]);
  const [newExportOpen, setNewExportOpen] = useState(false);
  const [dialogBusy, setDialogBusy] = useState(false);

  const loadData = useCallback(async (silent = false) => {
    if (!silent) {
      setLoading(true);
      setLoadError(false);
    }
    try {
      const [exps, cases, jobs] = await Promise.all([
        fetchExports(),
        fetchExportCases().catch(() => [] as ExportCase[]),
        fetchExportJobs().catch(() => [] as ExportJob[]),
      ]);
      setExportsList(exps);
      setCasesList(cases);
      setJobsList(jobs);
    } catch {
      if (!silent) setLoadError(true);
    } finally {
      if (!silent) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData(false);
  }, [loadData]);

  // Live updates via job_state WS topic
  const { value: jobState } = useWs("job_state", "");
  const initialJobStateRef = useRef(jobState.payload);
  useEffect(() => {
    if (jobState.payload === initialJobStateRef.current) return;
    void loadData(true);
  }, [jobState.payload, loadData]);

  // Camera RBAC filtering
  const visibleExports = useMemo(
    () => exportsList.filter((exp) => canAccessCamera(exp.camera)),
    [exportsList, canAccessCamera],
  );

  const casesById = useMemo(() => {
    const map = new Map<string, ExportCase>();
    for (const c of casesList) {
      map.set(c.id, c);
    }
    return map;
  }, [casesList]);

  const sortedCases = useMemo(
    () => [...casesList].sort((a, b) => a.name.localeCompare(b.name)),
    [casesList],
  );

  const caseCounts = useMemo(() => {
    const counts = new Map<string, number>();
    let unassigned = 0;
    for (const exp of visibleExports) {
      const cid = getExportCaseId(exp);
      if (!cid || !casesById.has(cid)) {
        unassigned += 1;
      } else {
        counts.set(cid, (counts.get(cid) ?? 0) + 1);
      }
    }
    return { total: visibleExports.length, unassigned, counts };
  }, [visibleExports, casesById]);

  const jobByExportId = useMemo(() => {
    const map = new Map<string, ExportJob>();
    for (const job of jobsList) {
      const expId = job.results?.export_id || job.id;
      if (expId) map.set(expId, job);
    }
    return map;
  }, [jobsList]);

  // Active case falls back to All if the active case was deleted
  const resolvedCaseFilter = useMemo(() => {
    if (
      activeCaseFilter === EXPORT_CASE_ALL ||
      activeCaseFilter === EXPORT_CASE_UNASSIGNED
    ) {
      return activeCaseFilter;
    }
    return casesById.has(activeCaseFilter) ? activeCaseFilter : EXPORT_CASE_ALL;
  }, [activeCaseFilter, casesById]);

  const activeCase = useMemo(
    () =>
      resolvedCaseFilter !== EXPORT_CASE_ALL &&
      resolvedCaseFilter !== EXPORT_CASE_UNASSIGNED
        ? (casesById.get(resolvedCaseFilter) ?? null)
        : null,
    [resolvedCaseFilter, casesById],
  );

  const filteredExports = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();
    return visibleExports.filter((exp) => {
      const cid = getExportCaseId(exp);
      if (resolvedCaseFilter === EXPORT_CASE_UNASSIGNED) {
        if (cid && casesById.has(cid)) return false;
      } else if (resolvedCaseFilter !== EXPORT_CASE_ALL) {
        if (cid !== resolvedCaseFilter) return false;
      }
      if (query) {
        const hay =
          `${exp.name} ${exp.camera} ${cameraLabel(exp.camera)}`.toLowerCase();
        if (!hay.includes(query)) return false;
      }
      return true;
    });
  }, [visibleExports, resolvedCaseFilter, casesById, searchQuery, cameraLabel]);

  // Keep selectedExportId aligned with filtered list
  useEffect(() => {
    if (filteredExports.length === 0) {
      setSelectedExportId(null);
      return;
    }
    if (
      !selectedExportId ||
      !filteredExports.some((e) => e.id === selectedExportId)
    ) {
      setSelectedExportId(filteredExports[0].id);
    }
  }, [filteredExports, selectedExportId]);

  const selectedExport = useMemo(
    () => filteredExports.find((e) => e.id === selectedExportId) ?? null,
    [filteredExports, selectedExportId],
  );

  // Poll gently only while an export is in progress
  const hasInProgress = useMemo(
    () => visibleExports.some((e) => e.in_progress),
    [visibleExports],
  );
  useEffect(() => {
    if (!hasInProgress) return;
    const timer = window.setInterval(() => {
      void loadData(true);
    }, 5000);
    return () => window.clearInterval(timer);
  }, [hasInProgress, loadData]);

  // Clear batch selection when leaving selection mode or non-admin
  useEffect(() => {
    if (!isAdmin && selectionMode) {
      setSelectionMode(false);
      setSelectedBatchIds(new Set());
    }
  }, [isAdmin, selectionMode]);

  const toggleSelection = useCallback((id: string) => {
    setSelectedBatchIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);

  const undoReassign = useCallback(
    async (previousById: Map<string, string | null>) => {
      const groups = new Map<string, string[]>();
      for (const [id, prevCaseId] of previousById.entries()) {
        const key = prevCaseId ?? "__unassigned__";
        const arr = groups.get(key) ?? [];
        arr.push(id);
        groups.set(key, arr);
      }
      try {
        await Promise.all(
          [...groups.entries()].map(([key, ids]) =>
            reassignExports(ids, key === "__unassigned__" ? null : key),
          ),
        );
        await loadData(true);
        toast.info(t("fv/events:exports.toasts.moveReverted"));
      } catch (err) {
        toast.error(
          t("fv/events:exports.toasts.moveFailed", {
            reason: extractApiError(err, t("fv/events:common.loadError")),
          }),
        );
      }
    },
    [loadData, t, toast],
  );

  const performMoveToCase = useCallback(
    async (ids: string[], targetCaseId: string | null, targetLabel: string) => {
      if (!isAdmin || ids.length === 0) return;
      const previousById = new Map<string, string | null>();
      for (const id of ids) {
        const rec = exportsList.find((e) => e.id === id);
        if (rec) {
          previousById.set(id, getExportCaseId(rec));
        }
      }
      try {
        await reassignExports(ids, targetCaseId);
        await loadData(true);
        setSelectedBatchIds(new Set());
        toast.success(
          t("fv/events:exports.toasts.movedToCase", {
            count: ids.length,
            target: targetLabel,
          }),
          {
            action: {
              label: t("fv/events:common.undo"),
              onClick: () => {
                void undoReassign(previousById);
              },
            },
          },
        );
      } catch (err) {
        toast.error(
          t("fv/events:exports.toasts.moveFailed", {
            reason: extractApiError(err, t("fv/events:common.loadError")),
          }),
        );
      }
    },
    [exportsList, isAdmin, loadData, t, toast, undoReassign],
  );

  const handleSaveCase = async (values: {
    name: string;
    description: string;
  }) => {
    if (!isAdmin) return;
    setDialogBusy(true);
    try {
      if (caseFormState.mode === "edit" && caseFormState.target) {
        await updateExportCase(caseFormState.target.id, values);
        toast.success(t("fv/events:exports.toasts.caseUpdated"));
      } else {
        const created = await createExportCase(values);
        if (created?.id) {
          setActiveCaseFilter(created.id);
        }
        toast.success(t("fv/events:exports.toasts.caseCreated"));
      }
      setCaseFormState({ open: false, mode: "create", target: null });
      await loadData(true);
    } catch (err) {
      toast.error(extractApiError(err, t("fv/events:common.loadError")));
    } finally {
      setDialogBusy(false);
    }
  };

  const handleDeleteCase = async (deleteContainedExports: boolean) => {
    if (!isAdmin || !deleteCaseTarget) return;
    setDialogBusy(true);
    try {
      await deleteExportCase(deleteCaseTarget.id, deleteContainedExports);
      if (activeCaseFilter === deleteCaseTarget.id) {
        setActiveCaseFilter(EXPORT_CASE_ALL);
      }
      setDeleteCaseTarget(null);
      toast.success(t("fv/events:exports.toasts.caseDeleted"));
      await loadData(true);
    } catch (err) {
      toast.error(extractApiError(err, t("fv/events:common.loadError")));
    } finally {
      setDialogBusy(false);
    }
  };

  const handleRenameExport = async (newName: string) => {
    if (!isAdmin || !renameTarget) return;
    setDialogBusy(true);
    try {
      await renameExport(renameTarget.id, newName);
      setRenameTarget(null);
      toast.success(t("fv/events:exports.toasts.exportRenamed"));
      await loadData(true);
    } catch (err) {
      toast.error(extractApiError(err, t("fv/events:common.loadError")));
    } finally {
      setDialogBusy(false);
    }
  };

  const handleDeleteExports = async () => {
    if (!isAdmin || deleteExportIds.length === 0) return;
    setDialogBusy(true);
    try {
      await deleteExports(deleteExportIds);
      toast.success(
        t("fv/events:exports.toasts.deleted", {
          count: deleteExportIds.length,
        }),
      );
      setDeleteExportIds([]);
      setSelectedBatchIds(new Set());
      await loadData(true);
    } catch (err) {
      toast.error(
        t("fv/events:exports.toasts.deleteFailed", {
          reason: extractApiError(err, t("fv/events:common.loadError")),
        }),
      );
    } finally {
      setDialogBusy(false);
    }
  };

  const handleCreateAndMove = async (name: string) => {
    if (!isAdmin || !moveIds || moveIds.length === 0) return;
    setDialogBusy(true);
    try {
      const created = await createExportCase({ name });
      await performMoveToCase(moveIds, created.id, created.name);
      setMoveIds(null);
    } catch (err) {
      toast.error(extractApiError(err, t("fv/events:common.loadError")));
    } finally {
      setDialogBusy(false);
    }
  };

  const handleMoveToExisting = async (targetCaseId: string | null) => {
    if (!isAdmin || !moveIds || moveIds.length === 0) return;
    setDialogBusy(true);
    try {
      const targetName =
        targetCaseId === null
          ? t("fv/events:exports.unassigned")
          : (casesById.get(targetCaseId)?.name ?? targetCaseId);
      await performMoveToCase(moveIds, targetCaseId, targetName);
      setMoveIds(null);
    } finally {
      setDialogBusy(false);
    }
  };

  const handleNewExportsCompleted = (outcomes: MultiCameraExportOutcome[]) => {
    const ok = outcomes.filter((o) => o.ok);
    const failed = outcomes.filter((o) => !o.ok);
    if (ok.length > 0 && failed.length === 0) {
      toast.success(
        t("fv/events:exports.toasts.exportQueued", { count: ok.length }),
      );
    } else if (ok.length > 0 && failed.length > 0) {
      toast.info(
        t("fv/events:exports.toasts.exportPartial", {
          succeeded: ok.length,
          failed: failed.length,
          cameras: failed.map((f) => cameraLabel(f.camera)).join(", "),
        }),
      );
    } else {
      toast.error(
        t("fv/events:exports.toasts.exportAllFailed", {
          reason: failed[0]?.error || t("fv/events:common.loadError"),
        }),
      );
    }
    void loadData(true);
  };

  const handleDragStartCard = (e: DragEvent<HTMLElement>, exportId: string) => {
    if (!isAdmin) return;
    const ids =
      selectedBatchIds.has(exportId) && selectedBatchIds.size > 0
        ? [...selectedBatchIds]
        : [exportId];
    draggingIdsRef.current = ids;
    try {
      e.dataTransfer?.setData(DRAG_MIME, JSON.stringify(ids));
      e.dataTransfer?.setData("text/plain", JSON.stringify(ids));
      if (e.dataTransfer) e.dataTransfer.effectAllowed = "move";
    } catch {
      // Ignore synthetic DragEvent environments without writable dataTransfer
    }
  };

  const handleDropOnTarget = (
    e: DragEvent<HTMLElement>,
    targetId: string | null,
    targetLabel: string,
  ) => {
    e.preventDefault();
    setDropTargetId(null);
    if (!isAdmin) return;
    const ids = parseDraggedIds(e, draggingIdsRef.current);
    draggingIdsRef.current = [];
    if (ids.length === 0) return;
    void performMoveToCase(ids, targetId, targetLabel);
  };

  const activeTitle =
    resolvedCaseFilter === EXPORT_CASE_ALL
      ? t("fv/events:exports.allExports")
      : resolvedCaseFilter === EXPORT_CASE_UNASSIGNED
        ? t("fv/events:exports.unassigned")
        : (activeCase?.name ?? t("fv/events:exports.allExports"));

  const toolbarContent = (
    <div className={styles.topbarActions}>
      <div className={styles.searchWrap}>
        <Search size={14} className={styles.searchIcon} aria-hidden />
        <input
          type="search"
          className={styles.searchInput}
          value={searchQuery}
          placeholder={t("fv/events:exports.searchPlaceholder")}
          aria-label={t("fv/events:exports.searchAria")}
          onChange={(e) => setSearchQuery(e.target.value)}
        />
      </div>

      <button
        type="button"
        className={controls.button}
        onClick={() => void loadData(false)}
        aria-label={t("fv/events:common.refresh")}
      >
        <RotateCw size={15} aria-hidden />
        <span>{t("fv/events:common.refresh")}</span>
      </button>

      {allowedCameras.length > 0 ? (
        <button
          type="button"
          className={`${controls.button} ${controls.primary}`}
          onClick={() => setNewExportOpen(true)}
        >
          <Plus size={15} aria-hidden />
          <span>{t("fv/events:exports.newExport")}</span>
        </button>
      ) : null}
    </div>
  );

  return (
    <div className={styles.workspace}>
      {topbarSlot ? createPortal(toolbarContent, topbarSlot) : toolbarContent}

      {loading ? (
        <LoadingState label={t("fv/common:loading")} />
      ) : loadError ? (
        <div className={styles.emptyState}>
          <p className={styles.emptyTitle}>{t("fv/events:common.loadError")}</p>
          <button
            type="button"
            className={`${controls.button} ${controls.primary}`}
            onClick={() => void loadData(false)}
          >
            {t("fv/common:actions.retry")}
          </button>
        </div>
      ) : (
        <div className={styles.desk}>
          {/* Left rail: Cases */}
          <aside
            className={styles.casesRail}
            aria-label={t("fv/events:exports.casesHeading")}
          >
            <div className={styles.railHeader}>
              <h2 className={styles.railHeading}>
                {t("fv/events:exports.casesHeading")}
              </h2>
              {isAdmin ? (
                <button
                  type="button"
                  className={controls.button}
                  onClick={() =>
                    setCaseFormState({
                      open: true,
                      mode: "create",
                      target: null,
                    })
                  }
                >
                  <FolderPlus size={14} aria-hidden />
                  <span>{t("fv/events:exports.newCase")}</span>
                </button>
              ) : null}
            </div>

            <div
              className={styles.casesList}
              data-admin={isAdmin ? "true" : undefined}
            >
              <div
                className={styles.caseRowWrap}
                data-active={resolvedCaseFilter === EXPORT_CASE_ALL}
              >
                <button
                  type="button"
                  className={styles.caseBtn}
                  onClick={() => setActiveCaseFilter(EXPORT_CASE_ALL)}
                >
                  <span className={styles.caseNameWrap}>
                    <Folder size={14} aria-hidden />
                    <span className={styles.caseNameText}>
                      {t("fv/events:exports.allExports")}
                    </span>
                  </span>
                  <span className={styles.countBadge}>
                    {numberFmt.format(caseCounts.total)}
                  </span>
                </button>
              </div>

              <div
                className={styles.caseRowWrap}
                data-active={resolvedCaseFilter === EXPORT_CASE_UNASSIGNED}
                data-drop-target={
                  isAdmin && dropTargetId === EXPORT_CASE_UNASSIGNED
                }
                onDragOver={(e) => {
                  if (!isAdmin) return;
                  e.preventDefault();
                  setDropTargetId(EXPORT_CASE_UNASSIGNED);
                }}
                onDragLeave={() => {
                  if (dropTargetId === EXPORT_CASE_UNASSIGNED) {
                    setDropTargetId(null);
                  }
                }}
                onDrop={(e) =>
                  handleDropOnTarget(e, null, t("fv/events:exports.unassigned"))
                }
              >
                <button
                  type="button"
                  className={styles.caseBtn}
                  onClick={() => setActiveCaseFilter(EXPORT_CASE_UNASSIGNED)}
                >
                  <span className={styles.caseNameWrap}>
                    <Folder size={14} aria-hidden />
                    <span className={styles.caseNameText}>
                      {t("fv/events:exports.unassigned")}
                    </span>
                  </span>
                  <span className={styles.countBadge}>
                    {numberFmt.format(caseCounts.unassigned)}
                  </span>
                </button>
              </div>

              {sortedCases.map((c) => {
                const count = caseCounts.counts.get(c.id) ?? 0;
                return (
                  <div
                    key={c.id}
                    className={styles.caseRowWrap}
                    data-active={resolvedCaseFilter === c.id}
                    data-drop-target={isAdmin && dropTargetId === c.id}
                    onDragOver={(e) => {
                      if (!isAdmin) return;
                      e.preventDefault();
                      setDropTargetId(c.id);
                    }}
                    onDragLeave={() => {
                      if (dropTargetId === c.id) setDropTargetId(null);
                    }}
                    onDrop={(e) => handleDropOnTarget(e, c.id, c.name)}
                  >
                    <button
                      type="button"
                      className={styles.caseBtn}
                      onClick={() => setActiveCaseFilter(c.id)}
                    >
                      <span className={styles.caseNameWrap}>
                        <Folder size={14} aria-hidden />
                        <span className={styles.caseNameText}>{c.name}</span>
                      </span>
                      <span className={styles.countBadge}>
                        {numberFmt.format(count)}
                      </span>
                    </button>

                    {isAdmin ? (
                      <div className={styles.caseRowActions}>
                        <button
                          type="button"
                          className={styles.iconBtn}
                          aria-label={`${t("fv/events:exports.editCase")}: ${c.name}`}
                          onClick={() =>
                            setCaseFormState({
                              open: true,
                              mode: "edit",
                              target: c,
                            })
                          }
                        >
                          <Pencil size={13} aria-hidden />
                        </button>
                        <button
                          type="button"
                          className={styles.iconBtn}
                          aria-label={`${t("fv/events:exports.deleteCase")}: ${c.name}`}
                          onClick={() => setDeleteCaseTarget(c)}
                        >
                          <Trash2 size={13} aria-hidden />
                        </button>
                      </div>
                    ) : null}
                  </div>
                );
              })}
            </div>
          </aside>

          {/* Center pane: Exports grid */}
          <section className={styles.gridPane}>
            <div className={styles.paneHeader}>
              <div>
                <h2 className={styles.paneHeading}>{activeTitle}</h2>
                <p className={styles.paneSub}>
                  {t("fv/events:exports.caseSummary", {
                    count: filteredExports.length,
                  })}
                  {activeCase?.description
                    ? ` / ${activeCase.description}`
                    : ""}
                </p>
              </div>
              <div className={styles.paneActions}>
                {activeCase &&
                (caseCounts.counts.get(activeCase.id) ?? 0) > 0 ? (
                  <a
                    href={caseDownloadUrl(activeCase.id)}
                    download={`${activeCase.name}.zip`}
                    className={controls.button}
                  >
                    <Download size={14} aria-hidden />
                    <span>{t("fv/events:exports.downloadCaseZip")}</span>
                  </a>
                ) : null}

                {isAdmin && filteredExports.length > 0 ? (
                  <button
                    type="button"
                    className={controls.button}
                    aria-pressed={selectionMode}
                    onClick={() => {
                      setSelectionMode((prev) => !prev);
                      setSelectedBatchIds(new Set());
                    }}
                  >
                    <CheckSquare size={14} aria-hidden />
                    <span>
                      {selectionMode
                        ? t("fv/events:exports.exitSelect")
                        : t("fv/events:exports.selectExports")}
                    </span>
                  </button>
                ) : null}
              </div>
            </div>

            {isAdmin && (selectionMode || selectedBatchIds.size > 0) ? (
              <div className={styles.batchBar}>
                <span className={styles.batchCount}>
                  {t("fv/events:common.selectedCount", {
                    count: selectedBatchIds.size,
                  })}
                </span>
                <button
                  type="button"
                  className={controls.button}
                  onClick={() =>
                    setSelectedBatchIds(
                      new Set(filteredExports.map((e) => e.id)),
                    )
                  }
                >
                  {t("fv/events:common.selectAll")}
                </button>
                <button
                  type="button"
                  className={controls.button}
                  disabled={selectedBatchIds.size === 0}
                  onClick={() => setMoveIds([...selectedBatchIds])}
                >
                  <FolderInput size={14} aria-hidden />
                  <span>{t("fv/events:exports.moveToCase")}</span>
                </button>
                <button
                  type="button"
                  className={controls.button}
                  disabled={selectedBatchIds.size === 0}
                  onClick={() => setDeleteExportIds([...selectedBatchIds])}
                >
                  <Trash2 size={14} aria-hidden />
                  <span>{t("fv/events:common.delete")}</span>
                </button>
              </div>
            ) : null}

            <div className={styles.gridScroll}>
              {filteredExports.length === 0 ? (
                <div className={styles.emptyState}>
                  <Film size={28} aria-hidden />
                  {searchQuery.trim() ? (
                    <>
                      <p className={styles.emptyTitle}>
                        {t("fv/events:exports.emptyFilterTitle")}
                      </p>
                      <p className={styles.emptyBody}>
                        {t("fv/events:exports.emptyFilterBody")}
                      </p>
                    </>
                  ) : resolvedCaseFilter === EXPORT_CASE_UNASSIGNED ? (
                    <>
                      <p className={styles.emptyTitle}>
                        {t("fv/events:exports.emptyUnassignedTitle")}
                      </p>
                      <p className={styles.emptyBody}>
                        {t("fv/events:exports.emptyUnassignedBody")}
                      </p>
                    </>
                  ) : activeCase ? (
                    <>
                      <p className={styles.emptyTitle}>
                        {t("fv/events:exports.emptyCaseTitle")}
                      </p>
                      <p className={styles.emptyBody}>
                        {isAdmin
                          ? t("fv/events:exports.emptyCaseBodyAdmin")
                          : t("fv/events:exports.emptyCaseBodyViewer")}
                      </p>
                    </>
                  ) : (
                    <>
                      <p className={styles.emptyTitle}>
                        {t("fv/events:exports.emptyAllTitle")}
                      </p>
                      <p className={styles.emptyBody}>
                        {t("fv/events:exports.emptyAllBody")}
                      </p>
                    </>
                  )}
                </div>
              ) : (
                <div
                  className={styles.cardsGrid}
                  data-selecting={selectionMode ? "true" : undefined}
                >
                  {filteredExports.map((exp) => {
                    const checked = selectedBatchIds.has(exp.id);
                    const isSelected = selectedExport?.id === exp.id;
                    const expCaseId = getExportCaseId(exp);
                    const expCase = expCaseId
                      ? (casesById.get(expCaseId) ?? null)
                      : null;
                    const job = jobByExportId.get(exp.id);
                    const progress =
                      job?.progress_percent !== undefined
                        ? Math.round(job.progress_percent)
                        : null;
                    const thumbSrc = exportMediaUrl(exp.thumb_path);

                    return (
                      <div
                        key={exp.id}
                        className={styles.card}
                        data-selected={isSelected}
                        data-checked={checked}
                        draggable={isAdmin}
                        onDragStart={(e) => handleDragStartCard(e, exp.id)}
                      >
                        {isAdmin ? (
                          <button
                            type="button"
                            className={styles.cardSelectToggle}
                            aria-pressed={checked}
                            aria-label={`${t("fv/events:exports.selectExports")}: ${exp.name || cameraLabel(exp.camera)}`}
                            onClick={() => toggleSelection(exp.id)}
                          >
                            {checked ? <Check size={14} aria-hidden /> : null}
                          </button>
                        ) : null}

                        <button
                          type="button"
                          className={styles.cardBtn}
                          onClick={() => {
                            if (selectionMode && isAdmin) {
                              toggleSelection(exp.id);
                            } else {
                              setSelectedExportId(exp.id);
                            }
                          }}
                        >
                          <div className={styles.thumbWrap}>
                            <ExportThumbnail
                              src={thumbSrc}
                              alt={exp.name || cameraLabel(exp.camera)}
                            />
                            {exp.in_progress ? (
                              <span className={styles.statusPill}>
                                <LoaderCircle size={12} aria-hidden />
                                <span>
                                  {progress !== null
                                    ? t(
                                        "fv/events:exports.detail.statusInProgress",
                                        {
                                          progress,
                                        },
                                      )
                                    : t("fv/events:exports.processing")}
                                </span>
                              </span>
                            ) : null}
                          </div>

                          <div className={styles.cardBody}>
                            <span className={styles.cardTitle}>
                              {exp.name || cameraLabel(exp.camera)}
                            </span>
                            <span className={styles.cardMeta}>
                              <span className={styles.cardCamera}>
                                {cameraLabel(exp.camera)}
                              </span>
                              <span className={styles.cardTime}>
                                {formatTimestamp(exp.date, {
                                  timeZone,
                                  timeFormat,
                                  locale: i18n.language,
                                  includeDate: true,
                                })}
                              </span>
                            </span>
                            {resolvedCaseFilter === EXPORT_CASE_ALL &&
                            expCase ? (
                              <span className={styles.cardCaseTag}>
                                {expCase.name}
                              </span>
                            ) : null}
                          </div>
                        </button>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </section>

          {/* Right pane: Player & Details */}
          <aside className={styles.playerPane}>
            {selectedExport ? (
              <div className={styles.playerStage}>
                {selectedExport.in_progress ? (
                  <div className={styles.processingBanner}>
                    {t("fv/events:exports.processingHint")}
                  </div>
                ) : (
                  <div className={styles.videoFrame}>
                    <video
                      key={selectedExport.id}
                      className={styles.videoEl}
                      src={exportMediaUrl(selectedExport.video_path)}
                      poster={
                        exportMediaUrl(selectedExport.thumb_path) || undefined
                      }
                      controls
                      playsInline
                      preload="metadata"
                    />
                  </div>
                )}

                <h3 className={styles.detailTitle}>
                  {selectedExport.name || cameraLabel(selectedExport.camera)}
                </h3>

                <dl className={styles.detailGrid}>
                  <div className={styles.detailItem}>
                    <dt className={styles.detailLabel}>
                      {t("fv/events:common.camera")}
                    </dt>
                    <dd className={styles.detailValue}>
                      {cameraLabel(selectedExport.camera)}
                    </dd>
                  </div>
                  <div className={styles.detailItem}>
                    <dt className={styles.detailLabel}>
                      {t("fv/events:exports.detail.createdAt")}
                    </dt>
                    <dd className={styles.detailValue}>
                      {formatTimestamp(selectedExport.date, {
                        timeZone,
                        timeFormat,
                        locale: i18n.language,
                        includeDate: true,
                      })}
                    </dd>
                  </div>
                  <div className={styles.detailItem}>
                    <dt className={styles.detailLabel}>
                      {t("fv/events:exports.detail.case")}
                    </dt>
                    <dd className={styles.detailValue}>
                      {(() => {
                        const cid = getExportCaseId(selectedExport);
                        return (
                          (cid && casesById.get(cid)?.name) ||
                          t("fv/events:exports.unassigned")
                        );
                      })()}
                    </dd>
                  </div>
                  <div className={styles.detailItem}>
                    <dt className={styles.detailLabel}>
                      {t("fv/events:exports.detail.status")}
                    </dt>
                    <dd className={styles.detailValue}>
                      {selectedExport.in_progress
                        ? t("fv/events:exports.processing")
                        : t("fv/events:exports.detail.statusReady")}
                    </dd>
                  </div>
                </dl>

                <div className={styles.detailActions}>
                  {!selectedExport.in_progress && selectedExport.video_path ? (
                    <a
                      href={exportMediaUrl(selectedExport.video_path)}
                      download={`${selectedExport.name || selectedExport.id}.mp4`}
                      className={`${controls.button} ${controls.primary}`}
                    >
                      <Download size={14} aria-hidden />
                      <span>{t("fv/events:common.download")}</span>
                    </a>
                  ) : null}

                  {isAdmin ? (
                    <>
                      <button
                        type="button"
                        className={controls.button}
                        onClick={() => setRenameTarget(selectedExport)}
                      >
                        <Pencil size={14} aria-hidden />
                        <span>{t("fv/events:common.rename")}</span>
                      </button>
                      <button
                        type="button"
                        className={controls.button}
                        onClick={() => setMoveIds([selectedExport.id])}
                      >
                        <FolderInput size={14} aria-hidden />
                        <span>{t("fv/events:exports.moveToCase")}</span>
                      </button>
                      <button
                        type="button"
                        className={controls.button}
                        onClick={() => setDeleteExportIds([selectedExport.id])}
                      >
                        <Trash2 size={14} aria-hidden />
                        <span>{t("fv/events:common.delete")}</span>
                      </button>
                    </>
                  ) : null}
                </div>
              </div>
            ) : (
              <div className={styles.emptyState}>
                <Film size={28} aria-hidden />
                <p className={styles.emptyBody}>
                  {t("fv/events:exports.selectClipPrompt")}
                </p>
              </div>
            )}
          </aside>
        </div>
      )}

      {/* Admin Dialogs */}
      {isAdmin ? (
        <>
          <CaseFormDialog
            open={caseFormState.open}
            mode={caseFormState.mode}
            initialCase={caseFormState.target}
            busy={dialogBusy}
            onClose={() =>
              setCaseFormState({ open: false, mode: "create", target: null })
            }
            onSubmit={handleSaveCase}
          />
          <DeleteCaseDialog
            targetCase={deleteCaseTarget}
            exportCount={
              deleteCaseTarget
                ? (caseCounts.counts.get(deleteCaseTarget.id) ?? 0)
                : 0
            }
            busy={dialogBusy}
            onClose={() => setDeleteCaseTarget(null)}
            onConfirm={handleDeleteCase}
          />
          <RenameExportDialog
            open={Boolean(renameTarget)}
            initialName={renameTarget?.name ?? ""}
            busy={dialogBusy}
            onClose={() => setRenameTarget(null)}
            onConfirm={handleRenameExport}
          />
          <DeleteExportsDialog
            count={deleteExportIds.length}
            busy={dialogBusy}
            onClose={() => setDeleteExportIds([])}
            onConfirm={handleDeleteExports}
          />
          <MoveToCaseDialog
            open={Boolean(moveIds && moveIds.length > 0)}
            exportIds={moveIds ?? []}
            cases={sortedCases}
            busy={dialogBusy}
            onClose={() => setMoveIds(null)}
            onMoveToExisting={handleMoveToExisting}
            onCreateAndMove={handleCreateAndMove}
          />
        </>
      ) : null}

      <NewExportDialog
        open={newExportOpen}
        allowedCameras={allowedCameras}
        cameraLabel={cameraLabel}
        cases={sortedCases}
        isAdmin={isAdmin}
        defaultCaseId={activeCase?.id}
        onClose={() => setNewExportOpen(false)}
        onCompleted={handleNewExportsCompleted}
      />
    </div>
  );
}
