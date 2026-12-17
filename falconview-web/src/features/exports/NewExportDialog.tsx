/** Multi-camera New Export dialog with clip summary, recording coverage, and Promise.allSettled handling. */
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import controls from "@/components/controls.module.css";
import { Dialog } from "@/components/Dialog";
import { formatDurationCompact } from "@/features/review/time";
import { fetchCameraRecordings, startMultiCameraExports } from "./api";
import type { ExportCase, MultiCameraExportOutcome } from "./types";
import styles from "./Exports.module.css";

function pad2(value: number): string {
  return String(value).padStart(2, "0");
}

function defaultDateParts(): {
  dateStr: string;
  startStr: string;
  endStr: string;
} {
  const now = new Date();
  const end = new Date(now.getTime() - 60_000);
  const start = new Date(end.getTime() - 5 * 60_000);
  const dateStr = `${end.getFullYear()}-${pad2(end.getMonth() + 1)}-${pad2(end.getDate())}`;
  const startStr = `${pad2(start.getHours())}:${pad2(start.getMinutes())}`;
  const endStr = `${pad2(end.getHours())}:${pad2(end.getMinutes())}`;
  return { dateStr, startStr, endStr };
}

function parseLocalDateTime(dateStr: string, timeStr: string): number | null {
  if (!dateStr || !timeStr) return null;
  const normalizedTime = timeStr.length === 5 ? `${timeStr}:00` : timeStr;
  const parsed = new Date(`${dateStr}T${normalizedTime}`);
  const ms = parsed.getTime();
  if (!Number.isFinite(ms)) return null;
  return Math.floor(ms / 1000);
}

export function NewExportDialog({
  open,
  allowedCameras,
  cameraLabel,
  cases,
  isAdmin,
  defaultCaseId,
  onClose,
  onCompleted,
}: {
  open: boolean;
  allowedCameras: string[];
  cameraLabel: (camera: string) => string;
  cases: ExportCase[];
  isAdmin: boolean;
  defaultCaseId?: string | null;
  onClose: () => void;
  onCompleted: (outcomes: MultiCameraExportOutcome[]) => void;
}) {
  const { t } = useTranslation(["fv/events", "fv/common"]);
  const [selectedCameras, setSelectedCameras] = useState<string[]>([]);
  const [dateStr, setDateStr] = useState("");
  const [startStr, setStartStr] = useState("");
  const [endStr, setEndStr] = useState("");
  const [friendlyName, setFriendlyName] = useState("");
  const [caseId, setCaseId] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [validationError, setValidationError] = useState("");
  const [coverageCount, setCoverageCount] = useState<number | null>(null);

  useEffect(() => {
    if (!open) return;
    const defaults = defaultDateParts();
    setDateStr(defaults.dateStr);
    setStartStr(defaults.startStr);
    setEndStr(defaults.endStr);
    setSelectedCameras(allowedCameras.length > 0 ? [allowedCameras[0]] : []);
    setFriendlyName("");
    setCaseId(isAdmin && defaultCaseId ? defaultCaseId : "");
    setValidationError("");
    setCoverageCount(null);
  }, [open, allowedCameras, defaultCaseId, isAdmin]);

  const parsedRange = useMemo(() => {
    const startEpoch = parseLocalDateTime(dateStr, startStr);
    const endEpoch = parseLocalDateTime(dateStr, endStr);
    if (startEpoch === null || endEpoch === null) return null;
    if (endEpoch <= startEpoch) return null;
    return { startEpoch, endEpoch, durationSec: endEpoch - startEpoch };
  }, [dateStr, startStr, endStr]);

  // Probe recording coverage across selected cameras
  useEffect(() => {
    if (!open || !parsedRange || selectedCameras.length === 0) {
      setCoverageCount(null);
      return;
    }
    let cancelled = false;
    const timer = window.setTimeout(() => {
      void Promise.allSettled(
        selectedCameras.map((cam) =>
          fetchCameraRecordings(
            cam,
            parsedRange.startEpoch,
            parsedRange.endEpoch,
          ),
        ),
      ).then((results) => {
        if (cancelled) return;
        let withRecordings = 0;
        for (const r of results) {
          if (r.status === "fulfilled" && r.value.length > 0) {
            withRecordings += 1;
          }
        }
        setCoverageCount(withRecordings);
      });
    }, 120);

    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [open, parsedRange, selectedCameras]);

  const toggleCamera = (camera: string) => {
    setValidationError("");
    setSelectedCameras((prev) =>
      prev.includes(camera)
        ? prev.filter((c) => c !== camera)
        : [...prev, camera],
    );
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (selectedCameras.length === 0) {
      setValidationError(t("fv/events:exports.dialogs.newExportPickCamera"));
      return;
    }
    const startEpoch = parseLocalDateTime(dateStr, startStr);
    const endEpoch = parseLocalDateTime(dateStr, endStr);
    if (startEpoch === null || endEpoch === null || endEpoch <= startEpoch) {
      setValidationError(t("fv/events:exports.dialogs.newExportInvalidRange"));
      return;
    }
    const nowEpoch = Math.floor(Date.now() / 1000) + 60;
    if (endEpoch > nowEpoch) {
      setValidationError(t("fv/events:exports.dialogs.newExportFuture"));
      return;
    }

    setValidationError("");
    setSubmitting(true);
    try {
      const outcomes = await startMultiCameraExports({
        cameras: selectedCameras,
        startTime: startEpoch,
        endTime: endEpoch,
        friendlyName,
        cameraLabel,
        caseId: isAdmin && caseId ? caseId : undefined,
        isAdmin,
        fallbackError: t("fv/events:common.loadError"),
      });
      onCompleted(outcomes);
      onClose();
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      size="form"
      title={t("fv/events:exports.dialogs.newExportTitle")}
      footer={
        <>
          <button
            type="button"
            className={controls.button}
            onClick={onClose}
            disabled={submitting}
          >
            {t("fv/common:actions.cancel")}
          </button>
          <button
            type="submit"
            form="fv-new-export-form"
            className={`${controls.button} ${controls.primary}`}
            disabled={submitting}
          >
            {submitting
              ? t("fv/events:exports.dialogs.newExportSubmitting")
              : t("fv/events:exports.dialogs.newExportSubmit")}
          </button>
        </>
      }
    >
      <form
        id="fv-new-export-form"
        className={styles.formStack}
        onSubmit={handleSubmit}
      >
        <div className={styles.fieldLabel}>
          <span>{t("fv/events:exports.dialogs.newExportCameras")}</span>
          <div className={styles.cameraChecklist}>
            {allowedCameras.map((cam) => (
              <label key={cam} className={styles.checkOption}>
                <input
                  type="checkbox"
                  checked={selectedCameras.includes(cam)}
                  onChange={() => toggleCamera(cam)}
                />
                <span>{cameraLabel(cam)}</span>
              </label>
            ))}
          </div>
        </div>

        <label className={styles.fieldLabel}>
          <span>{t("fv/events:exports.dialogs.newExportDate")}</span>
          <input
            type="date"
            className={styles.textInput}
            value={dateStr}
            onChange={(e) => {
              setDateStr(e.target.value);
              setValidationError("");
            }}
          />
        </label>

        <div className={styles.fieldRow}>
          <label className={styles.fieldLabel}>
            <span>{t("fv/events:exports.dialogs.newExportStart")}</span>
            <input
              type="time"
              className={styles.textInput}
              value={startStr}
              onChange={(e) => {
                setStartStr(e.target.value);
                setValidationError("");
              }}
            />
          </label>
          <label className={styles.fieldLabel}>
            <span>{t("fv/events:exports.dialogs.newExportEnd")}</span>
            <input
              type="time"
              className={styles.textInput}
              value={endStr}
              onChange={(e) => {
                setEndStr(e.target.value);
                setValidationError("");
              }}
            />
          </label>
        </div>

        <label className={styles.fieldLabel}>
          <span>{t("fv/events:exports.dialogs.newExportName")}</span>
          <input
            type="text"
            className={styles.textInput}
            value={friendlyName}
            placeholder={t(
              "fv/events:exports.dialogs.newExportNamePlaceholder",
            )}
            onChange={(e) => setFriendlyName(e.target.value)}
          />
        </label>

        {isAdmin ? (
          <label className={styles.fieldLabel}>
            <span>{t("fv/events:exports.dialogs.newExportCase")}</span>
            <select
              className={`${controls.selectField} ${styles.selectField}`}
              value={caseId}
              onChange={(e) => setCaseId(e.target.value)}
            >
              <option value="">
                {t("fv/events:exports.dialogs.newExportNoCase")}
              </option>
              {cases.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </select>
          </label>
        ) : null}

        {parsedRange && selectedCameras.length > 0 ? (
          <div className={styles.formSummary}>
            <div>
              {t("fv/events:exports.dialogs.newExportSummary", {
                count: selectedCameras.length,
                duration: formatDurationCompact(parsedRange.durationSec, t),
              })}
            </div>
            {coverageCount !== null ? (
              <div>
                {t("fv/events:exports.dialogs.newExportCoverage", {
                  withRec: coverageCount,
                  total: selectedCameras.length,
                })}
              </div>
            ) : null}
          </div>
        ) : null}

        {validationError ? (
          <p className={styles.formError}>{validationError}</p>
        ) : null}
      </form>
    </Dialog>
  );
}
