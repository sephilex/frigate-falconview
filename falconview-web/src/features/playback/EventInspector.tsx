/**
 * Side Event Inspector & Solo Controls drawer:
 * - Multi-cam: Alerts / Detections filter chips, count, hover MP4 preview,
 *   and click-to-jump (stays open when jumping the whole wall!).
 * - Solo: switches between Events list and CameraControlsPanel (PTZ, Two-Way Talk, Instant Switches).
 */
import { BellRing, Eye, RotateCw, ShieldAlert, X } from "lucide-react";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import type { ShellCameraConfig, ShellConfig } from "@/auth/types";
import controls from "@/components/controls.module.css";
import { LoadingState } from "@/components/LoadingState";
import { Segmented } from "@/components/Segmented";
import { reviewPreviewUrl, reviewThumbnailUrl } from "@/api/media";
import { useObjectLabel } from "@/i18n/objectLabel";
import { CameraControlsPanel } from "../live/CameraControlsPanel";
import { formatTimeHms } from "./timeFormat";
import type { ReviewSegment } from "./types";
import { useWallClockStore } from "./wallClockStore";
import styles from "./Playback.module.css";

type EventInspectorProps = {
  soloCamera?: string | null;
  cameraConfig?: ShellCameraConfig;
  config?: ShellConfig;
  isAdmin: boolean;
  visibleCameras: readonly string[];
  cameraLabel: (camera: string) => string;
  events: readonly ReviewSegment[];
  loading: boolean;
  error: boolean;
  onRetry: () => void;
  onClose: () => void;
  onSelectEvent: (event: ReviewSegment) => void;
  micEnabled?: boolean;
  onToggleMic?: () => void;
  clickMoveActive?: boolean;
  onToggleClickMove?: () => void;
};

export function EventInspector({
  soloCamera = null,
  cameraConfig,
  config,
  isAdmin,
  visibleCameras,
  cameraLabel,
  events,
  loading,
  error,
  onRetry,
  onClose,
  onSelectEvent,
  micEnabled = false,
  onToggleMic,
  clickMoveActive = false,
  onToggleClickMove,
}: EventInspectorProps) {
  const { t } = useTranslation(["fv/live", "fv/common"]);
  const objectLabel = useObjectLabel();
  const [soloTab, setSoloTab] = useState<"events" | "controls">("events");
  const [hoveredEventId, setHoveredEventId] = useState<string | null>(null);

  const mode = useWallClockStore((s) => s.mode);
  const clockTime = useWallClockStore((s) => s.t);
  const anchorCamera = useWallClockStore((s) => s.anchorCamera);
  const layers = useWallClockStore((s) => s.layers);
  const toggleLayer = useWallClockStore((s) => s.toggleLayer);

  const scopedCameras = useMemo(
    () =>
      soloCamera
        ? [soloCamera]
        : anchorCamera
          ? [anchorCamera]
          : visibleCameras,
    [anchorCamera, soloCamera, visibleCameras],
  );

  const filteredEvents = useMemo(
    () =>
      events
        .filter((ev) => scopedCameras.includes(ev.camera))
        .filter((ev) => {
          if (ev.severity === "alert") return layers.alert;
          if (ev.severity === "detection") return layers.detection;
          return false;
        })
        .sort((a, b) => b.start_time - a.start_time),
    [events, layers.alert, layers.detection, scopedCameras],
  );

  return (
    <aside
      className={styles.insp}
      role="region"
      aria-label={t("inspector.panelAria")}
      data-testid="event-inspector"
    >
      <div className={styles.inspHead}>
        {soloCamera ? (
          <Segmented<"events" | "controls">
            legend={t("inspector.panelAria")}
            hideLegend
            value={soloTab}
            onChange={setSoloTab}
            options={[
              { value: "events", label: t("controls.tabEvents") },
              { value: "controls", label: t("controls.tabControls") },
            ]}
          />
        ) : (
          <span className={styles.inspTitle}>{t("inspector.recentTitle")}</span>
        )}
        <div className={styles.dockSpacer} />
        <button
          type="button"
          className={`${styles.ghostBtn} ${styles.ghostIconBtn}`}
          aria-label={t("inspector.collapse")}
          onClick={onClose}
        >
          <X size={16} aria-hidden="true" />
        </button>
      </div>

      {soloCamera && soloTab === "controls" ? (
        <CameraControlsPanel
          camera={soloCamera}
          cameraConfig={cameraConfig}
          config={config}
          isAdmin={isAdmin}
          micEnabled={micEnabled}
          onToggleMic={() => onToggleMic?.()}
          clickMoveActive={clickMoveActive}
          onToggleClickMove={() => onToggleClickMove?.()}
        />
      ) : (
        <>
          <div className={styles.inspFilters}>
            <button
              type="button"
              className={styles.filterChip}
              aria-pressed={layers.alert}
              onClick={() => toggleLayer("alert")}
            >
              <ShieldAlert size={13} aria-hidden="true" />
              <span>{t("inspector.filterAlerts")}</span>
            </button>
            <button
              type="button"
              className={styles.filterChip}
              aria-pressed={layers.detection}
              onClick={() => toggleLayer("detection")}
            >
              <Eye size={13} aria-hidden="true" />
              <span>{t("inspector.filterDetections")}</span>
            </button>
            <span className={styles.inspCount}>
              {t("inspector.countAria", { count: filteredEvents.length })}
            </span>
          </div>

          {error ? (
            <div className={styles.inspEmpty} role="alert">
              <p>{t("inspector.loadError")}</p>
              <button
                type="button"
                className={controls.button}
                onClick={onRetry}
              >
                <RotateCw size={14} aria-hidden="true" />
                <span>{t("fv/common:actions.retry")}</span>
              </button>
            </div>
          ) : loading ? (
            <LoadingState label={t("fv/common:loading")} />
          ) : filteredEvents.length === 0 ? (
            <div className={styles.inspEmpty}>
              <p>{t("inspector.emptyTitle")}</p>
              <p>{t("inspector.emptyBody")}</p>
            </div>
          ) : (
            <div className={styles.inspList}>
              {filteredEvents.map((ev) => {
                const evEnd = ev.end_time ?? ev.start_time + 15;
                const isActive =
                  mode === "rec" &&
                  clockTime >= ev.start_time - 4 &&
                  clockTime <= evEnd + 4;
                const translatedObjects = (ev.data?.objects ?? [])
                  .map((obj) => objectLabel(obj))
                  .filter(Boolean);
                const objects =
                  translatedObjects.join(", ") ||
                  (ev.severity === "alert"
                    ? t("inspector.filterAlerts")
                    : t("inspector.filterDetections"));
                const camName = cameraLabel(ev.camera);
                const timeStr = formatTimeHms(ev.start_time, {
                  timeZone: config?.ui?.timezone,
                  timeFormat: config?.ui?.time_format,
                });
                const severityLabel = t(`inspector.severity.${ev.severity}`);
                const thumbUrl = ev.thumb_path
                  ? reviewThumbnailUrl(ev.thumb_path)
                  : "";

                return (
                  <button
                    key={ev.id}
                    type="button"
                    className={styles.inspRow}
                    aria-current={isActive ? "true" : undefined}
                    aria-label={t("inspector.rowAria", {
                      severity: severityLabel,
                      label: objects,
                      context: camName,
                      time: timeStr,
                    })}
                    data-event-id={ev.id}
                    onMouseEnter={() => setHoveredEventId(ev.id)}
                    onMouseLeave={() =>
                      setHoveredEventId((prev) =>
                        prev === ev.id ? null : prev,
                      )
                    }
                    onClick={() => onSelectEvent(ev)}
                  >
                    <div className={styles.inspThumbWrap}>
                      {hoveredEventId === ev.id ? (
                        <video
                          className={styles.inspThumb}
                          src={reviewPreviewUrl(ev.id)}
                          autoPlay
                          muted
                          loop
                          playsInline
                        />
                      ) : thumbUrl ? (
                        <img
                          className={styles.inspThumb}
                          src={thumbUrl}
                          alt=""
                          loading="lazy"
                        />
                      ) : null}
                    </div>
                    <div className={styles.inspBody}>
                      <span className={styles.inspRowTitle}>
                        {ev.severity === "alert" ? (
                          <BellRing
                            size={13}
                            className={styles.inspAlertIcon}
                            aria-hidden="true"
                          />
                        ) : (
                          <Eye
                            size={13}
                            className={styles.inspDetectionIcon}
                            aria-hidden="true"
                          />
                        )}
                        <span>{objects}</span>
                      </span>
                      <span className={styles.inspSub}>
                        {soloCamera ? timeStr : `${camName} · ${timeStr}`}
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </>
      )}
    </aside>
  );
}
