/**
 * Cross-Camera Trajectory view powered by POST /api/falconview/search/trajectory.
 * Always shows the permanent appearance-inference disclaimer, engine badge + elapsed_ms,
 * truncation notice when truncated, chronological hops with camera_changed and gap_seconds,
 * and Play chain sequential playback. Never marks items as reviewed.
 */
import {
  AlertTriangle,
  ArrowRightLeft,
  Database,
  Play,
  RotateCw,
  Route,
} from "lucide-react";
import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { Dialog } from "@/components/Dialog";
import { LoadingState } from "@/components/LoadingState";
import { extractApiError, getApiErrorStatus } from "@/features/review/api";
import { DeskThumbnail, EventDesk } from "@/features/review/EventDesk";
import deskStyles from "@/features/review/EventDesk.module.css";
import {
  formatDurationCompact,
  formatTimestamp,
  isSameDayInTimeZone,
} from "@/features/review/time";
import type {
  EventDeskItem,
  ExtendedShellConfig,
} from "@/features/review/types";
import { useObjectLabel } from "@/i18n/objectLabel";
import {
  fetchEventById,
  fetchTrajectory,
  normalizeEngineBadge,
  trajectoryItemToDeskItem,
} from "./api";
import type {
  TrajectoryRequest,
  TrajectoryResponse,
  UploadedSearchImage,
} from "./types";
import styles from "./Search.module.css";

export type TrajectoryWindowMinutes = 30 | 60 | 180 | 1440;

type TrajectoryViewProps = {
  seedEventId?: string | null;
  textQuery?: string | null;
  face?: string | null;
  plate?: string | null;
  uploadedImage?: UploadedSearchImage | null;
  windowMinutes: TrajectoryWindowMinutes;
  selectedCameras: string[] | null;
  minSimilarity: number | null;
  onOpenCameraPicker?: () => void;
  cameraPickerOpen: boolean;
  onCloseCameraPicker: () => void;
  onApplyCameraPicker: (cameras: string[] | null) => void;
};

export function TrajectoryView({
  seedEventId,
  textQuery,
  face,
  plate,
  uploadedImage,
  windowMinutes,
  selectedCameras,
  minSimilarity,
  cameraPickerOpen,
  onCloseCameraPicker,
  onApplyCameraPicker,
}: TrajectoryViewProps) {
  const { t, i18n } = useTranslation(["fv/events", "fv/common"]);
  const { allowedCameras, cameraLabel, isAdmin, config } = useAuth();
  const extConfig = config as ExtendedShellConfig | undefined;
  const timeZone = extConfig?.ui?.timezone;
  const timeFormat = extConfig?.ui?.time_format;
  const objectLabel = useObjectLabel();

  const [response, setResponse] = useState<TrajectoryResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [errorState, setErrorState] = useState<{
    status?: number;
    message: string;
  } | null>(null);
  const [reloadTick, setReloadTick] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [autoplayToken, setAutoplayToken] = useState(0);
  const [draftCameras, setDraftCameras] = useState<string[]>(
    selectedCameras ?? allowedCameras,
  );

  useEffect(() => {
    setDraftCameras(selectedCameras ?? allowedCameras);
  }, [selectedCameras, allowedCameras]);

  const hasSelector = Boolean(
    seedEventId || textQuery || face || plate || uploadedImage?.base64,
  );

  useEffect(() => {
    if (!hasSelector) {
      setResponse(null);
      setErrorState(null);
      setLoading(false);
      return;
    }

    let cancelled = false;
    setLoading(true);
    setErrorState(null);

    const run = async () => {
      try {
        const nowSec = Math.floor(Date.now() / 1000);
        const halfWindowSec = windowMinutes * 60;
        let after = nowSec - windowMinutes * 60;
        let before = nowSec;

        if (seedEventId) {
          // Center window around seed event when available
          try {
            const seedEv = await fetchEventById(seedEventId);
            after = Math.floor(seedEv.start_time - halfWindowSec);
            before = Math.ceil(
              (seedEv.end_time ?? seedEv.start_time) + halfWindowSec,
            );
          } catch {
            // Fall back to trailing window from now if seed metadata fetch fails
          }
        }

        if (cancelled) return;

        // Build request with mutually exclusive selector
        const baseFilters: Partial<TrajectoryRequest> = {
          after,
          before,
          ...(selectedCameras && selectedCameras.length > 0
            ? { cameras: selectedCameras }
            : {}),
          ...(minSimilarity != null ? { min_similarity: minSimilarity } : {}),
          limit: 100,
        };

        let reqBody: TrajectoryRequest;
        if (seedEventId) {
          reqBody = { event_id: seedEventId, ...baseFilters };
        } else if (uploadedImage?.base64) {
          reqBody = { image_base64: uploadedImage.base64, ...baseFilters };
        } else if (face) {
          reqBody = { face, ...baseFilters };
        } else if (plate) {
          reqBody = { plate, ...baseFilters };
        } else {
          reqBody = { text: textQuery ?? "", ...baseFilters };
        }

        const data = await fetchTrajectory(reqBody);
        if (cancelled) return;
        setResponse(data);
        setLoading(false);
        const firstId =
          data.seed_event_id &&
          data.items.some((i) => i.id === data.seed_event_id)
            ? data.seed_event_id
            : (data.items[0]?.id ?? null);
        setSelectedId(firstId);
      } catch (err) {
        if (cancelled) return;
        const status = getApiErrorStatus(err);
        const message = extractApiError(
          err,
          t("fv/events:search.trajectory.errorUnreachable"),
        );
        setErrorState({ status, message });
        setLoading(false);
      }
    };

    void run();
    return () => {
      cancelled = true;
    };
  }, [
    hasSelector,
    seedEventId,
    textQuery,
    face,
    plate,
    uploadedImage?.base64,
    windowMinutes,
    selectedCameras,
    minSimilarity,
    reloadTick,
    t,
  ]);

  const deskItems = useMemo<EventDeskItem[]>(() => {
    if (!response?.items) return [];
    return response.items.map(trajectoryItemToDeskItem);
  }, [response?.items]);

  const handlePlayChain = useCallback(() => {
    if (deskItems.length === 0) return;
    setSelectedId(deskItems[0].id);
    setAutoplayToken((n) => n + 1);
  }, [deskItems]);

  const nowSec = Date.now() / 1000;
  const distinctCamerasCount = useMemo(
    () => new Set(deskItems.map((i) => i.camera)).size,
    [deskItems],
  );

  if (!hasSelector) {
    return (
      <div className={styles.homePage}>
        <div
          className={styles.disclaimerBanner}
          role="note"
          data-testid="trajectory-disclaimer"
        >
          <AlertTriangle size={16} strokeWidth={1.75} aria-hidden />
          <span>{t("fv/events:search.trajectory.disclaimer")}</span>
        </div>
        <div className={styles.emptyCard}>
          <Route size={28} strokeWidth={1.75} aria-hidden />
          <h2>{t("fv/events:search.trajectory.pickSeedTitle")}</h2>
          <p>{t("fv/events:search.trajectory.pickSeedBody")}</p>
        </div>
      </div>
    );
  }

  return (
    <>
      <EventDesk
        mode="trajectory"
        items={deskItems}
        selectedId={selectedId}
        onSelectId={(id) => setSelectedId(id)}
        autoplayToken={autoplayToken}
        directLinkPath={(item) =>
          `/search?mode=trajectory&event=${encodeURIComponent(item.id)}`
        }
        listHeader={
          <>
            <div
              className={styles.disclaimerBanner}
              role="note"
              data-testid="trajectory-disclaimer"
            >
              <AlertTriangle size={16} strokeWidth={1.75} aria-hidden />
              <span>{t("fv/events:search.trajectory.disclaimer")}</span>
            </div>

            {uploadedImage ? (
              <div className={styles.queryPreviewRow}>
                <img
                  src={uploadedImage.previewUrl}
                  alt={uploadedImage.name}
                  className={styles.queryPreviewImg}
                />
                <span className={deskStyles.rowSub}>{uploadedImage.name}</span>
              </div>
            ) : null}

            <div className={styles.resultHeadRow}>
              <h2 className={styles.resultTitle}>
                {t("fv/events:search.trajectory.title")}
              </h2>
              {deskItems.length > 0 ? (
                <button
                  type="button"
                  className={`${controls.button} ${controls.primary}`}
                  data-testid="trajectory-play-chain"
                  onClick={handlePlayChain}
                >
                  <Play size={14} strokeWidth={1.75} aria-hidden />
                  <span>{t("fv/events:search.trajectory.playChain")}</span>
                </button>
              ) : null}
            </div>

            {response ? (
              <>
                <div className={styles.metaBadgeRow}>
                  <span
                    className={`${styles.metaBadge} ${styles.mono}`}
                    data-testid="trajectory-engine"
                  >
                    <Database size={12} strokeWidth={1.75} aria-hidden />
                    <span>{normalizeEngineBadge(response.engine)}</span>
                  </span>
                  <span
                    className={`${styles.metaBadge} ${styles.mono}`}
                    data-testid="trajectory-elapsed"
                  >
                    {t("fv/events:search.trajectory.elapsedMs", {
                      ms: Math.round(response.elapsed_ms),
                    })}
                  </span>
                  <span className={styles.metaBadge}>
                    {t("fv/events:search.trajectory.candidatesTotal", {
                      count: response.total_candidates,
                    })}
                  </span>
                </div>
                <p className={deskStyles.rowSub}>
                  {t("fv/events:search.trajectory.summary", {
                    hops: deskItems.length,
                    cameras: distinctCamerasCount,
                  })}
                </p>
                {response.truncated ? (
                  <div
                    className={styles.truncatedBanner}
                    role="status"
                    data-testid="trajectory-truncated"
                  >
                    <span>
                      {t("fv/events:search.trajectory.truncatedNotice", {
                        count: response.total_candidates,
                      })}
                    </span>
                  </div>
                ) : null}
              </>
            ) : null}
          </>
        }
        renderListContent={(ctx) => {
          if (errorState) {
            const isDisabled = errorState.status === 400;
            const isUnsupported = errorState.status === 404;
            return (
              <div className={deskStyles.emptyCenter} role="alert">
                <h3>{t("fv/events:search.trajectory.errorTitle")}</h3>
                <p>
                  {isDisabled
                    ? errorState.message ||
                      t("fv/events:search.trajectory.errorDisabled")
                    : isUnsupported
                      ? t("fv/events:search.trajectory.errorUnsupported")
                      : errorState.message}
                </p>
                {isDisabled && isAdmin ? (
                  <Link
                    to="/settings/ai"
                    className={`${controls.button} ${controls.primary}`}
                  >
                    {t("fv/events:search.openAiSettings")}
                  </Link>
                ) : (
                  <button
                    type="button"
                    className={controls.button}
                    onClick={() => setReloadTick((n) => n + 1)}
                  >
                    <RotateCw size={14} strokeWidth={1.75} aria-hidden />
                    <span>{t("fv/common:actions.retry")}</span>
                  </button>
                )}
              </div>
            );
          }

          if (loading) {
            return <LoadingState label={t("fv/common:loading")} />;
          }

          if (deskItems.length === 0) {
            return (
              <div className={deskStyles.emptyCenter}>
                <h3>{t("fv/events:search.trajectory.emptyTitle")}</h3>
                <p>{t("fv/events:search.trajectory.emptyBody")}</p>
              </div>
            );
          }

          return deskItems.map((item, idx) => {
            const isSelected = ctx.selectedId === item.id;
            const timeStr = formatTimestamp(item.startTime, {
              timeZone,
              timeFormat,
              locale: i18n.language,
              includeDate: !isSameDayInTimeZone(
                item.startTime,
                nowSec,
                timeZone,
              ),
            });
            const dur =
              item.endTime !== null ? item.endTime - item.startTime : null;

            return (
              <Fragment key={item.id}>
                {idx > 0 ? (
                  <div
                    className={styles.hopSeparator}
                    data-testid="trajectory-hop-gap"
                  >
                    <span className={styles.mono}>
                      {item.gapSeconds != null && item.gapSeconds > 0
                        ? t("fv/events:search.trajectory.gapAfter", {
                            duration: formatDurationCompact(item.gapSeconds, t),
                          })
                        : t("fv/events:search.trajectory.simultaneous")}
                    </span>
                    {item.cameraChanged ? (
                      <span
                        className={styles.hopBadge}
                        data-testid="trajectory-camera-changed"
                      >
                        <ArrowRightLeft
                          size={11}
                          strokeWidth={1.75}
                          aria-hidden
                        />
                        <span>
                          {t("fv/events:search.trajectory.cameraChanged")}
                        </span>
                      </span>
                    ) : null}
                  </div>
                ) : null}

                <button
                  type="button"
                  data-desk-row="true"
                  data-desk-item-id={item.id}
                  className={deskStyles.rowBtn}
                  aria-current={isSelected ? "true" : undefined}
                  onClick={() => ctx.selectItem(item.id)}
                >
                  <DeskThumbnail
                    src={item.thumbUrl}
                    durationSeconds={dur}
                    inProgress={item.endTime === null}
                  />

                  <span className={deskStyles.rowBody}>
                    <span className={deskStyles.rowTitleLine}>
                      <span className={deskStyles.rowTitle}>
                        {cameraLabel(item.camera)}
                      </span>
                      {item.isSeed ? (
                        <span
                          className={`${deskStyles.tag} ${deskStyles.tagAccent}`}
                        >
                          {t("fv/events:search.trajectory.seedBadge")}
                        </span>
                      ) : null}
                    </span>
                    <span className={deskStyles.rowSub}>
                      {objectLabel(item.label)}
                      {item.subLabel ? ` · ${item.subLabel}` : ""}
                      {item.plate ? ` · ${item.plate}` : ""}
                    </span>
                    <span className={deskStyles.rowMetaLine}>
                      <span className={deskStyles.mono}>{timeStr}</span>
                      {item.similarity != null &&
                      Math.round(item.similarity * 100) > 0 ? (
                        <span className={deskStyles.mono}>
                          {Math.round(item.similarity * 100)}%
                        </span>
                      ) : null}
                    </span>
                  </span>
                </button>
              </Fragment>
            );
          });
        }}
      />

      <Dialog
        open={cameraPickerOpen}
        title={t("fv/events:search.filters.camera")}
        size="confirm"
        onClose={onCloseCameraPicker}
        footer={
          <>
            <button
              type="button"
              className={controls.button}
              onClick={() => setDraftCameras(allowedCameras)}
            >
              {t("fv/events:common.selectAll")}
            </button>
            <button
              type="button"
              className={`${controls.button} ${controls.primary}`}
              onClick={() => {
                const next =
                  draftCameras.length === 0 ||
                  draftCameras.length === allowedCameras.length
                    ? null
                    : draftCameras;
                onApplyCameraPicker(next);
                onCloseCameraPicker();
              }}
            >
              {t("fv/events:common.save")}
            </button>
          </>
        }
      >
        <div className={styles.camChecklist}>
          {allowedCameras.map((cam) => {
            const checked = draftCameras.includes(cam);
            return (
              <label key={cam} className={styles.checkLabel}>
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={(e) =>
                    setDraftCameras((prev) =>
                      e.target.checked
                        ? [...prev, cam]
                        : prev.filter((c) => c !== cam),
                    )
                  }
                />
                <span>{cameraLabel(cam)}</span>
              </label>
            );
          })}
        </div>
      </Dialog>
    </>
  );
}
