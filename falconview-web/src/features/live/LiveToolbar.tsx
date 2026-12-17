/**
 * Floating glass toolbar for the Live/Playback wall and single-camera view.
 * Contains group select, Live/Recorded segmented toggle, pagination or
 * prev/next camera switcher, tour countdown, layout/presets/blur menu,
 * organize button, fullscreen wall toggle, and event inspector toggle.
 */
import {
  Check,
  ChevronLeft,
  ChevronRight,
  Layers,
  LayoutGrid,
  Link2,
  ListVideo,
  Maximize,
  Minimize,
  Save,
  SlidersHorizontal,
  Trash2,
} from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Dialog } from "@/components/Dialog";
import { Popover } from "@/components/Popover";
import { Segmented } from "@/components/Segmented";
import controls from "@/components/controls.module.css";
import { useToast } from "@/components/toastContext";
import { ROTATION_INTERVALS, WALL_LAYOUTS } from "./packing";
import type {
  CameraGroupOption,
  WallLayout,
  WallMode,
  WallPreset,
} from "./types";
import styles from "./LiveWallView.module.css";

type LiveToolbarProps = {
  solo: boolean;
  groups: readonly CameraGroupOption[];
  activeGroup: string;
  onGroupChange: (groupId: string) => void;
  mode: WallMode;
  onModeChange: (mode: WallMode) => void;
  layout: WallLayout;
  onLayoutChange: (layout: WallLayout) => void;
  page: number;
  totalPages: number;
  onPageStep: (delta: -1 | 1) => void;
  canStepCamera: boolean;
  onCameraStep: (delta: -1 | 1) => void;
  rotationInterval: number;
  rotationRemaining: number;
  rotationPaused: boolean;
  onRotationIntervalChange: (seconds: number) => void;
  presets: readonly WallPreset[];
  onApplyPreset: (preset: WallPreset) => void;
  onSavePreset: (name: string) => void;
  onDeletePreset: (id: string) => void;
  buildShareUrl: () => string;
  reducedBlur: boolean;
  onReducedBlurChange: (reduced: boolean) => void;
  onOpenOrganize: () => void;
  fullscreen: boolean;
  onToggleFullscreen: () => void;
  inspectorOpen: boolean;
  onToggleInspector: () => void;
};

export function LiveToolbar({
  solo,
  groups,
  activeGroup,
  onGroupChange,
  mode,
  onModeChange,
  layout,
  onLayoutChange,
  page,
  totalPages,
  onPageStep,
  canStepCamera,
  onCameraStep,
  rotationInterval,
  rotationRemaining,
  rotationPaused,
  onRotationIntervalChange,
  presets,
  onApplyPreset,
  onSavePreset,
  onDeletePreset,
  buildShareUrl,
  reducedBlur,
  onReducedBlurChange,
  onOpenOrganize,
  fullscreen,
  onToggleFullscreen,
  inspectorOpen,
  onToggleInspector,
}: LiveToolbarProps) {
  const { t } = useTranslation(["fv/live", "fv/common"]);
  const toast = useToast();
  const [presetDialogOpen, setPresetDialogOpen] = useState(false);
  const [presetName, setPresetName] = useState("");
  const [presetError, setPresetError] = useState<string | null>(null);
  const [linkDialogUrl, setLinkDialogUrl] = useState<string | null>(null);

  const handleCopyLink = async (close: () => void) => {
    const url = buildShareUrl();
    close();
    try {
      await navigator.clipboard.writeText(url);
      toast.success(t("layoutMenu.linkCopied"));
    } catch {
      setLinkDialogUrl(url);
    }
  };

  const handleSavePresetSubmit = () => {
    const trimmed = presetName.trim();
    if (!trimmed) {
      setPresetError(t("layoutMenu.presetNameRequired"));
      return;
    }
    onSavePreset(trimmed);
    setPresetName("");
    setPresetError(null);
    setPresetDialogOpen(false);
    toast.success(t("layoutMenu.presetSaved"));
  };

  return (
    <div className={styles.toolbar}>
      {!solo && groups.length > 0 ? (
        <select
          className={`${controls.select} ${styles.groupSelect}`}
          aria-label={t("toolbar.groupLabel")}
          value={activeGroup}
          onChange={(event) => onGroupChange(event.target.value)}
        >
          {groups.map((group) => (
            <option key={group.id} value={group.id}>
              {group.isAll ? t("toolbar.allCameras") : group.id}
            </option>
          ))}
        </select>
      ) : null}

      <Segmented<WallMode>
        legend={t("toolbar.modeLegend")}
        hideLegend
        value={mode}
        options={[
          { value: "live", label: t("toolbar.modeLive") },
          { value: "rec", label: t("toolbar.modeRecorded") },
        ]}
        onChange={onModeChange}
      />

      {solo && canStepCamera ? (
        <div className={controls.capsule}>
          <button
            type="button"
            className={styles.capsuleIconBtn}
            aria-label={t("toolbar.prevCamera")}
            title={t("toolbar.prevCamera")}
            onClick={() => onCameraStep(-1)}
          >
            <ChevronLeft size={16} strokeWidth={1.75} aria-hidden />
          </button>
          <button
            type="button"
            className={styles.capsuleIconBtn}
            aria-label={t("toolbar.nextCamera")}
            title={t("toolbar.nextCamera")}
            onClick={() => onCameraStep(1)}
          >
            <ChevronRight size={16} strokeWidth={1.75} aria-hidden />
          </button>
        </div>
      ) : null}

      {!solo && layout !== "birdseye" && totalPages > 1 ? (
        <div className={controls.capsule}>
          <button
            type="button"
            className={styles.capsuleIconBtn}
            aria-label={t("toolbar.prevPage")}
            title={t("toolbar.prevPage")}
            onClick={() => onPageStep(-1)}
          >
            <ChevronLeft size={16} strokeWidth={1.75} aria-hidden />
          </button>
          <span className={`mono ${styles.pageLabel}`}>
            {t("toolbar.pageIndicator", {
              page: page + 1,
              total: totalPages,
            })}
          </span>
          <button
            type="button"
            className={styles.capsuleIconBtn}
            aria-label={t("toolbar.nextPage")}
            title={t("toolbar.nextPage")}
            onClick={() => onPageStep(1)}
          >
            <ChevronRight size={16} strokeWidth={1.75} aria-hidden />
          </button>
        </div>
      ) : null}

      {!solo && rotationInterval > 0 && layout !== "birdseye" ? (
        <span className={`mono ${styles.rotationStatus}`} aria-live="off">
          {rotationPaused
            ? t("toolbar.rotationPaused")
            : t("toolbar.rotationCountdown", { seconds: rotationRemaining })}
        </span>
      ) : null}

      <span className={styles.toolbarSpacer} />

      <div className={controls.capsule}>
        {!solo ? (
          <>
            <Popover
              kind="menu"
              label={t("toolbar.layout")}
              panelLabel={t("toolbar.layout")}
              triggerClassName={styles.capsuleIconBtn}
              trigger={<LayoutGrid size={16} strokeWidth={1.75} aria-hidden />}
            >
              {(close) => (
                <div className={styles.layoutMenuBody}>
                  <p className={styles.menuHeader}>{t("layoutMenu.perPage")}</p>
                  {WALL_LAYOUTS.map((item) => {
                    const checked = layout === item;
                    return (
                      <button
                        key={item}
                        type="button"
                        role="menuitemradio"
                        aria-checked={checked}
                        className={styles.menuItem}
                        onClick={() => {
                          onLayoutChange(item);
                          close();
                        }}
                      >
                        <span className={styles.menuLabel}>
                          {t(`layoutMenu.layouts.${item}.label`)}
                        </span>
                        {checked ? (
                          <Check size={14} strokeWidth={1.75} aria-hidden />
                        ) : null}
                      </button>
                    );
                  })}

                  <div className={styles.menuDivider} />
                  <p className={styles.menuHeader}>{t("layoutMenu.tour")}</p>
                  {ROTATION_INTERVALS.map((sec) => {
                    const checked = rotationInterval === sec;
                    const label =
                      sec === 0
                        ? t("layoutMenu.tourOff")
                        : sec === 60
                          ? t("layoutMenu.tourMinute")
                          : t("layoutMenu.tourSeconds", { seconds: sec });
                    return (
                      <button
                        key={sec}
                        type="button"
                        role="menuitemradio"
                        aria-checked={checked}
                        className={styles.menuItem}
                        onClick={() => {
                          onRotationIntervalChange(sec);
                          close();
                        }}
                      >
                        <span className={styles.menuLabel}>{label}</span>
                        {checked ? (
                          <Check size={14} strokeWidth={1.75} aria-hidden />
                        ) : null}
                      </button>
                    );
                  })}

                  <div className={styles.menuDivider} />
                  <p className={styles.menuHeader}>{t("layoutMenu.presets")}</p>
                  {presets.length === 0 ? (
                    <p className={styles.menuMuted}>
                      {t("layoutMenu.noPresets")}
                    </p>
                  ) : (
                    presets.map((preset) => (
                      <div key={preset.id} className={styles.presetRow}>
                        <button
                          type="button"
                          role="menuitem"
                          className={styles.menuItem}
                          onClick={() => {
                            onApplyPreset(preset);
                            close();
                          }}
                        >
                          <Layers size={14} strokeWidth={1.75} aria-hidden />
                          <span className={styles.menuLabel}>
                            {preset.name}
                          </span>
                        </button>
                        <button
                          type="button"
                          className={styles.presetDelete}
                          aria-label={t("layoutMenu.deletePreset", {
                            name: preset.name,
                          })}
                          onClick={() => onDeletePreset(preset.id)}
                        >
                          <Trash2 size={14} strokeWidth={1.75} aria-hidden />
                        </button>
                      </div>
                    ))
                  )}
                  <button
                    type="button"
                    role="menuitem"
                    className={styles.menuItem}
                    onClick={() => {
                      close();
                      setPresetName("");
                      setPresetError(null);
                      setPresetDialogOpen(true);
                    }}
                  >
                    <Save size={14} strokeWidth={1.75} aria-hidden />
                    <span className={styles.menuLabel}>
                      {t("layoutMenu.savePreset")}
                    </span>
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    className={styles.menuItem}
                    onClick={() => void handleCopyLink(close)}
                  >
                    <Link2 size={14} strokeWidth={1.75} aria-hidden />
                    <span className={styles.menuLabel}>
                      {t("layoutMenu.copyLink")}
                    </span>
                  </button>

                  <div className={styles.menuDivider} />
                  <p className={styles.menuHeader}>
                    {t("layoutMenu.blurHeader")}
                  </p>
                  <button
                    type="button"
                    role="menuitemcheckbox"
                    aria-checked={reducedBlur}
                    className={styles.menuItem}
                    onClick={() => onReducedBlurChange(!reducedBlur)}
                  >
                    <span className={styles.menuLabel}>
                      {t("layoutMenu.reducedBlur")}
                    </span>
                    {reducedBlur ? (
                      <Check size={14} strokeWidth={1.75} aria-hidden />
                    ) : null}
                  </button>
                </div>
              )}
            </Popover>

            <button
              type="button"
              className={styles.capsuleIconBtn}
              aria-label={t("toolbar.organize")}
              title={t("toolbar.organize")}
              onClick={onOpenOrganize}
            >
              <SlidersHorizontal size={16} strokeWidth={1.75} aria-hidden />
            </button>
          </>
        ) : null}

        <button
          type="button"
          className={styles.capsuleIconBtn}
          aria-label={
            fullscreen
              ? t("toolbar.exitFullscreen")
              : solo
                ? t("toolbar.fullscreenSingle")
                : t("toolbar.fullscreenWall")
          }
          title={
            fullscreen
              ? t("toolbar.exitFullscreen")
              : solo
                ? t("toolbar.fullscreenSingle")
                : t("toolbar.fullscreenWall")
          }
          aria-pressed={fullscreen}
          onClick={onToggleFullscreen}
        >
          {fullscreen ? (
            <Minimize size={16} strokeWidth={1.75} aria-hidden />
          ) : (
            <Maximize size={16} strokeWidth={1.75} aria-hidden />
          )}
        </button>

        <button
          type="button"
          className={styles.capsuleIconBtn}
          aria-label={t("toolbar.inspector")}
          title={t("toolbar.inspector")}
          aria-pressed={inspectorOpen}
          onClick={onToggleInspector}
        >
          <ListVideo size={16} strokeWidth={1.75} aria-hidden />
        </button>
      </div>

      {/* Save preset dialog */}
      <Dialog
        open={presetDialogOpen}
        size="confirm"
        title={t("layoutMenu.savePreset")}
        onClose={() => setPresetDialogOpen(false)}
        footer={
          <>
            <button
              type="button"
              className={controls.button}
              onClick={() => setPresetDialogOpen(false)}
            >
              {t("fv/common:actions.cancel")}
            </button>
            <button
              type="button"
              className={`${controls.button} ${controls.primary}`}
              onClick={handleSavePresetSubmit}
            >
              {t("layoutMenu.savePreset")}
            </button>
          </>
        }
      >
        <p className={styles.dialogDescription}>
          {t("layoutMenu.presetPrompt")}
        </p>
        <label className={styles.fieldLabel} htmlFor="fv-preset-name">
          {t("layoutMenu.presetNameLabel")}
        </label>
        <input
          id="fv-preset-name"
          type="text"
          className={styles.textInput}
          placeholder={t("layoutMenu.presetNamePlaceholder")}
          value={presetName}
          onChange={(event) => {
            setPresetName(event.target.value);
            setPresetError(null);
          }}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.preventDefault();
              handleSavePresetSubmit();
            }
          }}
        />
        {presetError ? (
          <p className={styles.dialogError} role="alert">
            {presetError}
          </p>
        ) : null}
      </Dialog>

      {/* Shareable link fallback dialog if clipboard is unavailable */}
      <Dialog
        open={linkDialogUrl !== null}
        size="confirm"
        title={t("layoutMenu.linkDialogTitle")}
        onClose={() => setLinkDialogUrl(null)}
        footer={
          <button
            type="button"
            className={`${controls.button} ${controls.primary}`}
            onClick={() => setLinkDialogUrl(null)}
          >
            {t("fv/common:actions.close")}
          </button>
        }
      >
        <label className={styles.fieldLabel} htmlFor="fv-share-url">
          {t("layoutMenu.linkFieldLabel")}
        </label>
        <input
          id="fv-share-url"
          type="text"
          readOnly
          className={`${styles.textInput} mono`}
          value={linkDialogUrl ?? ""}
          onFocus={(event) => event.currentTarget.select()}
        />
      </Dialog>
    </div>
  );
}
