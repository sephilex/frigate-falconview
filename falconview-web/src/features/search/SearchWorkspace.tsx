/**
 * Search & Cross-Camera Trajectory workspace (`/search`).
 * - Search Home when no active query parameters or uploaded image
 * - Search Results sharing 3-column EventDesk (NO unread indicators, NEVER marks viewed)
 * - URL-synced query parameters (?q=, ?event=, ?label=, ?face=, ?plate=, ?camera=, ?mode=, ?like=, ?time=, ?sort=)
 * - Image search + Cross-Camera Trajectory via FileReader base64 -> POST /api/falconview/search/trajectory
 */
import {
  ArrowLeft,
  ImageUp,
  RotateCw,
  Route,
  Search as SearchIcon,
  Video,
} from "lucide-react";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
} from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router-dom";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { LoadingState } from "@/components/LoadingState";
import { Segmented } from "@/components/Segmented";
import { useToast } from "@/components/toastContext";
import {
  extractApiError,
  fetchAvailableLabels,
  getApiErrorStatus,
} from "@/features/review/api";
import { DeskThumbnail, EventDesk } from "@/features/review/EventDesk";
import deskStyles from "@/features/review/EventDesk.module.css";
import { safeStorage } from "@/features/review/pins";
import { formatTimestamp, isSameDayInTimeZone } from "@/features/review/time";
import type {
  EventDeskItem,
  ExtendedShellConfig,
} from "@/features/review/types";
import { useObjectLabel } from "@/i18n/objectLabel";
import { useTopbarSlot } from "@/shell/topbarSlot";
import {
  backendEventToDeskItem,
  clearRecentSearches,
  fetchEventById,
  fetchEventsBrowse,
  fetchEventsExplore,
  fetchEventsSemantic,
  pushRecentSearch,
  readImageAsBase64,
  readRecentSearches,
  SEARCH_RESULT_LIMIT,
} from "./api";
import { SearchHome } from "./SearchHome";
import { TrajectoryView, type TrajectoryWindowMinutes } from "./TrajectoryView";
import type {
  BackendEventRecord,
  SearchSortKey,
  SearchTimeRangeKey,
  UploadedSearchImage,
} from "./types";
import styles from "./Search.module.css";

const SEARCH_WINDOW_SECONDS: Record<
  Exclude<SearchTimeRangeKey, "all">,
  number
> = {
  "1d": 24 * 3600,
  "7d": 7 * 24 * 3600,
  "14d": 14 * 24 * 3600,
  "30d": 30 * 24 * 3600,
};

export function SearchWorkspace() {
  const { t, i18n } = useTranslation(["fv/events", "fv/common"]);
  const toast = useToast();
  const topbarSlot = useTopbarSlot();
  const [searchParams, setSearchParams] = useSearchParams();
  const { allowedCameras, canAccessCamera, cameraLabel, isAdmin, config } =
    useAuth();
  const objectLabel = useObjectLabel();
  const numberFmt = useMemo(
    () => new Intl.NumberFormat(i18n.language),
    [i18n.language],
  );
  const extConfig = config as ExtendedShellConfig | undefined;
  const timeZone = extConfig?.ui?.timezone;
  const timeFormat = extConfig?.ui?.time_format;
  const storage = useMemo(() => safeStorage(), []);

  const qParam = searchParams.get("q") ?? "";
  const eventParam = searchParams.get("event") ?? "";
  const likeParam = searchParams.get("like") ?? "";
  const labelParam = searchParams.get("label") ?? "";
  const faceParam = searchParams.get("face") ?? "";
  const plateParam = searchParams.get("plate") ?? "";
  const cameraParam = searchParams.get("camera") ?? "";
  const modeParam = searchParams.get("mode") ?? "";
  const timeParam = (searchParams.get("time") as SearchTimeRangeKey) || "7d";
  const sortParam = (searchParams.get("sort") as SearchSortKey) || "score";

  const [draftQuery, setDraftQuery] = useState(qParam);
  useEffect(() => {
    setDraftQuery(qParam);
  }, [qParam]);

  const [recentSearches, setRecentSearches] = useState<string[]>(() =>
    readRecentSearches(storage),
  );
  const [uploadedImage, setUploadedImage] =
    useState<UploadedSearchImage | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const prevModeRef = useRef(modeParam);
  useEffect(() => {
    if (prevModeRef.current === "trajectory" && modeParam !== "trajectory") {
      setUploadedImage(null);
    }
    prevModeRef.current = modeParam;
  }, [modeParam]);

  // Trajectory local controls
  const [trajWindowMin, setTrajWindowMin] =
    useState<TrajectoryWindowMinutes>(60);
  const [trajCameras, setTrajCameras] = useState<string[] | null>(null);
  const [trajMinSim, setTrajMinSim] = useState<number | null>(null);
  const [trajCamPickerOpen, setTrajCamPickerOpen] = useState(false);

  // Results state
  const [results, setResults] = useState<BackendEventRecord[]>([]);
  const [totalAvailable, setTotalAvailable] = useState<number | null>(null);
  const [loading, setLoading] = useState(false);
  const [errorState, setErrorState] = useState<{
    status?: number;
    message: string;
  } | null>(null);
  const [reloadTick, setReloadTick] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [availableLabels, setAvailableLabels] = useState<string[]>([]);

  useEffect(() => {
    let cancelled = false;
    fetchAvailableLabels(cameraParam)
      .then((lbls) => {
        if (!cancelled) setAvailableLabels(lbls);
      })
      .catch(() => {
        if (!cancelled) setAvailableLabels([]);
      });
    return () => {
      cancelled = true;
    };
  }, [cameraParam]);

  // Clean up object URLs on unmount/replacement
  useEffect(() => {
    return () => {
      if (uploadedImage?.previewUrl.startsWith("blob:")) {
        URL.revokeObjectURL(uploadedImage.previewUrl);
      }
    };
  }, [uploadedImage]);

  const isTrajectory = modeParam === "trajectory" || Boolean(uploadedImage);
  const hasSearchQuery = Boolean(
    qParam ||
    eventParam ||
    likeParam ||
    labelParam ||
    faceParam ||
    plateParam ||
    cameraParam,
  );
  const viewKind: "home" | "results" | "trajectory" = isTrajectory
    ? "trajectory"
    : hasSearchQuery
      ? "results"
      : "home";

  // Clear stale selection/results when returning to Search Home
  useEffect(() => {
    if (viewKind === "home") {
      setSelectedId(null);
      setResults([]);
    }
  }, [viewKind]);

  const isSemanticQuery = Boolean(qParam || likeParam);

  const updateParams = useCallback(
    (
      updates: Record<string, string | null>,
      options: { replace?: boolean; clearImage?: boolean } = {},
    ) => {
      if (options.clearImage) {
        setUploadedImage(null);
      }
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          for (const [k, v] of Object.entries(updates)) {
            if (!v) next.delete(k);
            else next.set(k, v);
          }
          return next;
        },
        { replace: options.replace ?? false },
      );
    },
    [setSearchParams],
  );

  // Fetch Search Results when in "results" viewKind
  useEffect(() => {
    if (viewKind !== "results") return;

    let cancelled = false;
    setLoading(true);
    setErrorState(null);

    const run = async () => {
      try {
        const nowSec = Math.floor(Date.now() / 1000);
        const afterSec =
          timeParam !== "all" && timeParam in SEARCH_WINDOW_SECONDS
            ? nowSec - SEARCH_WINDOW_SECONDS[timeParam]
            : undefined;
        const safeCamera =
          cameraParam && canAccessCamera(cameraParam) ? cameraParam : "all";

        if (qParam || likeParam) {
          const semanticItems = await fetchEventsSemantic({
            query: qParam || undefined,
            eventId: likeParam || undefined,
            searchType: likeParam ? "similarity" : "thumbnail,description",
            cameras: safeCamera,
            labels: labelParam || "all",
            after: afterSec,
            before: afterSec !== undefined ? nowSec + 60 : undefined,
            limit: SEARCH_RESULT_LIMIT,
            sort: sortParam === "newest" ? "date_desc" : "relevance",
          });
          if (cancelled) return;
          setResults(semanticItems);
          setTotalAvailable(semanticItems.length);
          setLoading(false);
          setSelectedId((prev) =>
            prev && semanticItems.some((i) => i.id === prev)
              ? prev
              : (semanticItems[0]?.id ?? null),
          );
          return;
        }

        // Structured browse (?label=, ?face=, ?plate=, ?camera=, ?event=)
        let linkedEvent: BackendEventRecord | null = null;
        if (eventParam) {
          try {
            const ev = await fetchEventById(eventParam);
            if (canAccessCamera(ev.camera)) {
              linkedEvent = ev;
            }
          } catch (err) {
            if (!cancelled && getApiErrorStatus(err) === 404) {
              toast.info(t("fv/events:search.deepLinkMissing"));
            }
          }
        }

        if (cancelled) return;

        const targetLabel = labelParam || linkedEvent?.label || "all";
        const browseItems = await fetchEventsBrowse({
          cameras: safeCamera,
          labels: targetLabel,
          subLabels: faceParam || "all",
          plate: plateParam || "all",
          after: afterSec,
          before: afterSec !== undefined ? nowSec + 60 : undefined,
          limit: SEARCH_RESULT_LIMIT,
          sort: "date_desc",
        });

        if (cancelled) return;

        const merged =
          linkedEvent && !browseItems.some((item) => item.id === linkedEvent.id)
            ? [linkedEvent, ...browseItems]
            : browseItems;

        setResults(merged);
        setLoading(false);
        setSelectedId((prev) => {
          if (linkedEvent && merged.some((i) => i.id === linkedEvent.id)) {
            return linkedEvent.id;
          }
          if (prev && merged.some((i) => i.id === prev)) return prev;
          return merged[0]?.id ?? null;
        });

        // Estimate total count when label-only browsing hits the 500 cap
        if (
          targetLabel !== "all" &&
          !faceParam &&
          !plateParam &&
          safeCamera === "all" &&
          merged.length >= SEARCH_RESULT_LIMIT
        ) {
          fetchEventsExplore(1)
            .then((exploreList) => {
              if (cancelled) return;
              const match = exploreList.find((e) => e.label === targetLabel);
              if (match && typeof match.event_count === "number") {
                setTotalAvailable(Math.max(merged.length, match.event_count));
              } else {
                setTotalAvailable(merged.length);
              }
            })
            .catch(() => {
              if (!cancelled) setTotalAvailable(merged.length);
            });
        } else {
          setTotalAvailable(merged.length);
        }
      } catch (err) {
        if (cancelled) return;
        setErrorState({
          status: getApiErrorStatus(err),
          message: extractApiError(err, t("fv/events:common.loadError")),
        });
        setLoading(false);
      }
    };

    void run();
    return () => {
      cancelled = true;
    };
  }, [
    viewKind,
    qParam,
    eventParam,
    likeParam,
    labelParam,
    faceParam,
    plateParam,
    cameraParam,
    timeParam,
    sortParam,
    reloadTick,
    canAccessCamera,
    t,
    toast,
  ]);

  const handleImageFile = useCallback(
    async (file: File | undefined | null) => {
      if (!file) return;
      if (!file.type.startsWith("image/")) {
        toast.error(t("fv/events:search.invalidImageType"));
        return;
      }
      try {
        const { base64, previewUrl } = await readImageAsBase64(file);
        setUploadedImage({ name: file.name, base64, previewUrl });
        updateParams({
          mode: "trajectory",
          event: null,
          like: null,
          q: null,
          face: null,
          plate: null,
        });
      } catch {
        toast.error(t("fv/events:search.invalidImageType"));
      }
    },
    [t, toast, updateParams],
  );

  // Page-wide drag and drop image search
  useEffect(() => {
    const onDragOver = (event: DragEvent) => {
      if (event.dataTransfer?.types?.includes("Files")) {
        event.preventDefault();
      }
    };
    const onDrop = (event: DragEvent) => {
      const file = event.dataTransfer?.files?.[0];
      if (!file) return;
      event.preventDefault();
      void handleImageFile(file);
    };
    window.addEventListener("dragover", onDragOver);
    window.addEventListener("drop", onDrop);
    return () => {
      window.removeEventListener("dragover", onDragOver);
      window.removeEventListener("drop", onDrop);
    };
  }, [handleImageFile]);

  const submitTextSearch = useCallback(
    (queryText: string) => {
      const trimmed = queryText.trim();
      if (!trimmed) {
        setUploadedImage(null);
        setSearchParams({});
        return;
      }
      setRecentSearches(pushRecentSearch(storage, trimmed));
      setUploadedImage(null);
      updateParams({
        q: trimmed,
        event: null,
        like: null,
        face: null,
        plate: null,
        mode: modeParam === "trajectory" ? "trajectory" : null,
      });
    },
    [modeParam, setSearchParams, storage, updateParams],
  );

  const handleFormSubmit = (e: FormEvent) => {
    e.preventDefault();
    submitTextSearch(draftQuery);
  };

  const distanceMode = qParam && !likeParam ? "zscore" : "cosine";
  const deskItems = useMemo<EventDeskItem[]>(
    () => results.map((ev) => backendEventToDeskItem(ev, { distanceMode })),
    [results, distanceMode],
  );

  const resultsHeading = useMemo(() => {
    if (qParam) {
      return t("fv/events:search.resultsTitle.text", { query: qParam });
    }
    if (likeParam) return t("fv/events:search.resultsTitle.similar");
    if (faceParam) {
      return t("fv/events:search.resultsTitle.face", { name: faceParam });
    }
    if (plateParam) {
      return t("fv/events:search.resultsTitle.plate", { plate: plateParam });
    }
    if (labelParam) return objectLabel(labelParam);
    if (eventParam) {
      return t("fv/events:search.resultsTitle.event", { id: eventParam });
    }
    return t("fv/events:search.resultsTitle.all");
  }, [
    qParam,
    likeParam,
    faceParam,
    plateParam,
    labelParam,
    eventParam,
    objectLabel,
    t,
  ]);

  const toolbarNode = (
    <div className={deskStyles.toolbar}>
      {viewKind === "results" ? (
        <button
          type="button"
          className={deskStyles.capsuleBtn}
          data-testid="back-to-search-btn"
          onClick={() => {
            setDraftQuery("");
            setUploadedImage(null);
            setSearchParams({});
          }}
        >
          <ArrowLeft size={14} strokeWidth={1.75} aria-hidden />
          <span>{t("fv/events:search.backToSearch")}</span>
        </button>
      ) : null}

      <form
        className={styles.searchForm}
        role="search"
        onSubmit={handleFormSubmit}
      >
        <div className={styles.searchInputWrap}>
          <SearchIcon
            size={15}
            strokeWidth={1.75}
            className={styles.searchIcon}
            aria-hidden
          />
          <input
            type="search"
            className={styles.searchInput}
            aria-label={t("fv/events:search.inputAria")}
            placeholder={t("fv/events:search.placeholder")}
            value={draftQuery}
            onChange={(e) => setDraftQuery(e.target.value)}
          />
        </div>
        <button
          type="button"
          className={deskStyles.capsuleBtn}
          aria-label={t("fv/events:search.uploadImage")}
          title={t("fv/events:search.uploadImageHint")}
          onClick={() => fileInputRef.current?.click()}
        >
          <ImageUp size={16} strokeWidth={1.75} aria-hidden />
        </button>
        <input
          ref={fileInputRef}
          type="file"
          accept="image/*"
          hidden
          data-testid="search-image-input"
          onChange={(e) => {
            void handleImageFile(e.target.files?.[0]);
            e.target.value = "";
          }}
        />
      </form>

      {isTrajectory ? (
        <>
          <Segmented<TrajectoryWindowMinutes>
            legend={t("fv/events:search.trajectory.windowLegend")}
            hideLegend
            value={trajWindowMin}
            onChange={setTrajWindowMin}
            options={[
              { value: 30, label: t("fv/events:search.trajectory.win30m") },
              { value: 60, label: t("fv/events:search.trajectory.win1h") },
              { value: 180, label: t("fv/events:search.trajectory.win3h") },
              { value: 1440, label: t("fv/events:search.trajectory.win24h") },
            ]}
          />
          <button
            type="button"
            className={deskStyles.capsuleBtn}
            onClick={() => setTrajCamPickerOpen(true)}
          >
            <Video size={14} strokeWidth={1.75} aria-hidden />
            <span>
              {trajCameras
                ? t("fv/events:search.trajectory.camerasButton", {
                    count: trajCameras.length,
                  })
                : t("fv/events:search.trajectory.allCameras")}
            </span>
          </button>
          <select
            className={`${controls.select} ${deskStyles.selectInput}`}
            aria-label={t("fv/events:search.trajectory.minSimilarity")}
            value={trajMinSim == null ? "" : String(trajMinSim)}
            onChange={(e) =>
              setTrajMinSim(e.target.value ? Number(e.target.value) : null)
            }
          >
            <option value="">
              {t("fv/events:search.trajectory.minSimilarity")}:{" "}
              {t("fv/events:search.trajectory.anySimilarity")}
            </option>
            <option value="0.5">50%</option>
            <option value="0.65">65%</option>
            <option value="0.8">80%</option>
          </select>
          <button
            type="button"
            className={deskStyles.capsuleBtn}
            data-testid="exit-trajectory-btn"
            onClick={() => updateParams({ mode: null })}
          >
            <ArrowLeft size={14} strokeWidth={1.75} aria-hidden />
            <span>{t("fv/events:search.trajectory.exit")}</span>
          </button>
        </>
      ) : (
        <>
          <select
            className={`${controls.select} ${deskStyles.selectInput}`}
            aria-label={t("fv/events:search.filters.camera")}
            value={cameraParam}
            onChange={(e) => updateParams({ camera: e.target.value || null })}
          >
            <option value="">{t("fv/events:common.allCameras")}</option>
            {allowedCameras.map((cam) => (
              <option key={cam} value={cam}>
                {cameraLabel(cam)}
              </option>
            ))}
          </select>

          {viewKind === "results" ? (
            <select
              className={`${controls.select} ${deskStyles.selectInput}`}
              aria-label={t("fv/events:search.filters.label")}
              value={labelParam}
              onChange={(e) => updateParams({ label: e.target.value || null })}
            >
              <option value="">{t("fv/events:common.allLabels")}</option>
              {availableLabels.map((lbl) => (
                <option key={lbl} value={lbl}>
                  {objectLabel(lbl)}
                </option>
              ))}
            </select>
          ) : null}

          <select
            className={`${controls.select} ${deskStyles.selectInput}`}
            aria-label={t("fv/events:search.filters.time")}
            value={timeParam}
            onChange={(e) =>
              updateParams({
                time: e.target.value === "7d" ? null : e.target.value,
              })
            }
          >
            <option value="1d">{t("fv/events:search.filters.d1")}</option>
            <option value="7d">{t("fv/events:search.filters.d7")}</option>
            <option value="14d">{t("fv/events:search.filters.d14")}</option>
            <option value="30d">{t("fv/events:search.filters.d30")}</option>
            <option value="all">{t("fv/events:search.filters.allTime")}</option>
          </select>

          <button
            type="button"
            className={deskStyles.capsuleBtn}
            onClick={() =>
              updateParams({
                mode: "trajectory",
                event: selectedId || eventParam || null,
              })
            }
          >
            <Route size={15} strokeWidth={1.75} aria-hidden />
            <span>{t("fv/events:search.trajectory.button")}</span>
          </button>
        </>
      )}
    </div>
  );

  const nowSec = Date.now() / 1000;

  return (
    <div
      className={viewKind === "home" ? styles.homePage : deskStyles.workspace}
      data-testid="search-workspace"
    >
      {topbarSlot ? createPortal(toolbarNode, topbarSlot) : toolbarNode}

      {viewKind === "home" ? (
        <SearchHome
          recentSearches={recentSearches}
          onRunQuery={submitTextSearch}
          onClearRecent={() => {
            clearRecentSearches(storage);
            setRecentSearches([]);
          }}
          onSelectLabel={(label) =>
            updateParams({
              label,
              q: null,
              event: null,
              like: null,
              face: null,
              plate: null,
            })
          }
          onPickEvent={(ev) =>
            updateParams({
              label: ev.label,
              event: ev.id,
              q: null,
              like: null,
              face: null,
              plate: null,
            })
          }
          cameraFilter={cameraParam}
        />
      ) : viewKind === "trajectory" ? (
        <TrajectoryView
          seedEventId={eventParam || likeParam || null}
          textQuery={qParam || null}
          face={faceParam || null}
          plate={plateParam || null}
          uploadedImage={uploadedImage}
          windowMinutes={trajWindowMin}
          selectedCameras={trajCameras}
          minSimilarity={trajMinSim}
          cameraPickerOpen={trajCamPickerOpen}
          onCloseCameraPicker={() => setTrajCamPickerOpen(false)}
          onApplyCameraPicker={setTrajCameras}
        />
      ) : (
        <EventDesk
          mode="search"
          items={deskItems}
          selectedId={selectedId}
          onSelectId={(id) => setSelectedId(id)}
          directLinkPath={(item) =>
            `/search?event=${encodeURIComponent(item.id)}`
          }
          listHeader={
            <>
              <div className={styles.resultHeadRow}>
                <h2 className={styles.resultTitle}>{resultsHeading}</h2>
                {!loading ? (
                  <span className={`${styles.labelGroupCount} ${styles.mono}`}>
                    {t("fv/events:search.resultCount", {
                      count: results.length,
                    })}
                  </span>
                ) : null}
              </div>

              {eventParam ? (
                <div
                  className={styles.metaBadgeRow}
                  data-testid="deep-link-params"
                >
                  <span className={`${styles.metaBadge} ${styles.mono}`}>
                    {t("fv/events:search.deepLinkLabel")}: {eventParam}
                  </span>
                </div>
              ) : null}

              {isSemanticQuery && !loading ? (
                <Segmented<SearchSortKey>
                  legend={t("fv/events:search.sort.legend")}
                  hideLegend
                  value={sortParam}
                  onChange={(sort) =>
                    updateParams({ sort: sort === "score" ? null : sort })
                  }
                  options={[
                    { value: "score", label: t("fv/events:search.sort.score") },
                    {
                      value: "newest",
                      label: t("fv/events:search.sort.newest"),
                    },
                  ]}
                />
              ) : null}

              {!loading &&
              totalAvailable != null &&
              totalAvailable > SEARCH_RESULT_LIMIT ? (
                <p className={deskStyles.rowSub}>
                  {t("fv/events:search.cappedNote", {
                    limit: numberFmt.format(SEARCH_RESULT_LIMIT),
                    total: numberFmt.format(totalAvailable),
                  })}
                </p>
              ) : null}
            </>
          }
          renderListContent={(ctx) => {
            if (errorState) {
              const isSemanticDisabled = errorState.status === 400;
              return (
                <div className={deskStyles.emptyCenter} role="alert">
                  <h3>
                    {isSemanticDisabled
                      ? t("fv/events:search.semanticDisabledTitle")
                      : t("fv/events:common.loadError")}
                  </h3>
                  <p>
                    {isSemanticDisabled
                      ? t("fv/events:search.semanticDisabledBody")
                      : errorState.message}
                  </p>
                  {isSemanticDisabled && isAdmin ? (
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
                  <h3>{t("fv/events:search.noResultsTitle")}</h3>
                  <p>{t("fv/events:search.noResultsBody")}</p>
                  <button
                    type="button"
                    className={controls.button}
                    onClick={() => {
                      setUploadedImage(null);
                      setSelectedId(null);
                      setResults([]);
                      setSearchParams({});
                    }}
                  >
                    {t("fv/events:search.backHome")}
                  </button>
                </div>
              );
            }

            return deskItems.map((item) => {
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
                <button
                  key={item.id}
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
                        {item.subLabel || objectLabel(item.label)}
                      </span>
                    </span>
                    <span className={deskStyles.rowSub}>
                      {cameraLabel(item.camera)}
                      {item.zones.length > 0
                        ? ` · ${item.zones.join(", ")}`
                        : ""}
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
              );
            });
          }}
        />
      )}
    </div>
  );
}
