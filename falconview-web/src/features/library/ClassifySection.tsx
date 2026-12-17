/** Custom classification models section (`/library/classify`): model list, dataset browser, training. */
import { FolderOpen, Layers, Play, RotateCw, Trash2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { Dialog } from "@/components/Dialog";
import { LoadingState } from "@/components/LoadingState";
import { useToast } from "@/components/toastContext";
import { extractApiError } from "@/features/review/api";
import type { ExtendedShellConfig } from "@/features/review/types";
import { useWs } from "@/kernel/ws/hooks";
import {
  categorizeClassificationImage,
  classificationImageUrl,
  deleteClassificationDatasetImages,
  deleteClassificationTrainImages,
  extractCustomModels,
  fetchClassificationDataset,
  fetchClassificationTrainQueue,
  reclassifyClassificationImage,
  trainClassificationModel,
} from "./api";
import type {
  ClassificationDatasetResponse,
  CustomClassificationModel,
} from "./types";
import styles from "./Library.module.css";

type ModelRuntimeDetails = {
  dataset: ClassificationDatasetResponse | null;
  pending: string[];
};

export function ClassifySection() {
  const { t } = useTranslation(["fv/events", "fv/common"]);
  const toast = useToast();
  const { config, cameraLabel } = useAuth();
  const extConfig = config as ExtendedShellConfig | undefined;
  const models = useMemo(() => extractCustomModels(extConfig), [extConfig]);

  const [detailsByKey, setDetailsByKey] = useState<
    Record<string, ModelRuntimeDetails>
  >({});
  const [loading, setLoading] = useState(false);
  const [trainingKey, setTrainingKey] = useState<string | null>(null);

  // Dataset browser dialog state
  const [activeModel, setActiveModel] =
    useState<CustomClassificationModel | null>(null);
  const [activeCategory, setActiveCategory] = useState<string>("");

  const loadAllDatasets = useCallback(async () => {
    if (models.length === 0) {
      setDetailsByKey({});
      return;
    }
    setLoading(true);
    try {
      const entries = await Promise.all(
        models.map(async (model) => {
          const [dataset, pending] = await Promise.all([
            fetchClassificationDataset(model.key).catch(() => null),
            fetchClassificationTrainQueue(model.key).catch(() => []),
          ]);
          return [model.key, { dataset, pending }] as const;
        }),
      );
      setDetailsByKey(Object.fromEntries(entries));
    } finally {
      setLoading(false);
    }
  }, [models]);

  useEffect(() => {
    void loadAllDatasets();
  }, [loadAllDatasets]);

  // Live training state notifications
  const { value: modelState } = useWs("model_state", "");
  const initialModelStateRef = useRef(modelState.payload);
  useEffect(() => {
    if (modelState.payload === initialModelStateRef.current) return;
    void loadAllDatasets();
  }, [modelState.payload, loadAllDatasets]);

  const handleTrain = async (model: CustomClassificationModel) => {
    setTrainingKey(model.key);
    try {
      await trainClassificationModel(model.key);
      toast.success(
        t("fv/events:library.classify.trainingStarted", { name: model.name }),
      );
      await loadAllDatasets();
    } catch (err) {
      toast.error(
        t("fv/events:library.classify.trainingFailed", {
          reason: extractApiError(err, t("fv/events:common.loadError")),
        }),
      );
    } finally {
      setTrainingKey(null);
    }
  };

  const openDatasetDialog = (model: CustomClassificationModel) => {
    setActiveModel(model);
    const cats = Object.keys(
      detailsByKey[model.key]?.dataset?.categories ?? {},
    );
    setActiveCategory(cats[0] ?? "");
  };

  const activeDetails = activeModel ? detailsByKey[activeModel.key] : undefined;
  const activeCategories = useMemo(
    () =>
      Object.keys(activeDetails?.dataset?.categories ?? {}).sort((a, b) =>
        a.localeCompare(b),
      ),
    [activeDetails],
  );
  const resolvedCategory = activeCategories.includes(activeCategory)
    ? activeCategory
    : (activeCategories[0] ?? "");
  const activeCategoryImages = useMemo(
    () =>
      resolvedCategory
        ? (activeDetails?.dataset?.categories?.[resolvedCategory] ?? [])
        : [],
    [activeDetails, resolvedCategory],
  );

  const handleCategorizePending = async (
    modelKey: string,
    file: string,
    category: string,
  ) => {
    if (!category) return;
    try {
      await categorizeClassificationImage(modelKey, file, category);
      toast.success(
        t("fv/events:library.classify.categorizedToast", { category }),
      );
      await loadAllDatasets();
    } catch (err) {
      toast.error(extractApiError(err, t("fv/events:common.loadError")));
    }
  };

  const handleReclassifyDatasetImage = async (
    modelKey: string,
    fromCategory: string,
    file: string,
    toCategory: string,
  ) => {
    if (!toCategory || toCategory === fromCategory) return;
    try {
      await reclassifyClassificationImage(
        modelKey,
        fromCategory,
        file,
        toCategory,
      );
      toast.success(
        t("fv/events:library.classify.categorizedToast", {
          category: toCategory,
        }),
      );
      await loadAllDatasets();
    } catch (err) {
      toast.error(extractApiError(err, t("fv/events:common.loadError")));
    }
  };

  const handleDeleteDatasetImage = async (
    modelKey: string,
    category: string,
    file: string,
  ) => {
    try {
      await deleteClassificationDatasetImages(modelKey, category, [file]);
      toast.success(t("fv/events:library.classify.deletedImageToast"));
      await loadAllDatasets();
    } catch (err) {
      toast.error(extractApiError(err, t("fv/events:common.loadError")));
    }
  };

  const handleDeletePendingImage = async (modelKey: string, file: string) => {
    try {
      await deleteClassificationTrainImages(modelKey, [file]);
      toast.success(t("fv/events:library.classify.deletedImageToast"));
      await loadAllDatasets();
    } catch (err) {
      toast.error(extractApiError(err, t("fv/events:common.loadError")));
    }
  };

  return (
    <div className={styles.page}>
      <div className={styles.headerBar}>
        <h2 className={styles.sectionTitle}>
          {t("fv/common:sections.library.classify")}
        </h2>
        <div className={styles.sectionActions}>
          <button
            type="button"
            className={controls.button}
            onClick={() => void loadAllDatasets()}
          >
            <RotateCw size={15} aria-hidden />
            <span>{t("fv/events:common.refresh")}</span>
          </button>
        </div>
      </div>

      {loading && Object.keys(detailsByKey).length === 0 ? (
        <LoadingState label={t("fv/common:loading")} />
      ) : models.length === 0 ? (
        <div className={styles.emptyState}>
          <Layers size={28} aria-hidden />
          <p className={styles.emptyTitle}>
            {t("fv/events:library.classify.emptyTitle")}
          </p>
          <p className={styles.emptyBody}>
            {t("fv/events:library.classify.emptyBody")}
          </p>
        </div>
      ) : (
        <div className={styles.modelCardGrid}>
          {models.map((model) => {
            const details = detailsByKey[model.key];
            const meta = details?.dataset?.training_metadata;
            const totalImages = Object.values(
              details?.dataset?.categories ?? {},
            ).reduce((acc, arr) => acc + arr.length, 0);
            const pendingCount = details?.pending?.length ?? 0;

            return (
              <article key={model.key} className={styles.surfaceCard}>
                <div className={styles.cardHeader}>
                  <h2 className={styles.cardHeading}>{model.name}</h2>
                  <div className={styles.compactRow}>
                    <span className={`${styles.pill} ${styles.pillAccent}`}>
                      {model.type === "state"
                        ? t("fv/events:library.classify.typeState")
                        : t("fv/events:library.classify.typeObject", {
                            type: model.classificationType || "sub_label",
                          })}
                    </span>
                    <span className={styles.pill}>
                      {model.enabled
                        ? t("fv/events:library.classify.enabled")
                        : t("fv/events:library.classify.disabled")}
                    </span>
                  </div>
                </div>

                {meta?.dataset_changed ? (
                  <span className={`${styles.pill} ${styles.pillWarn}`}>
                    {t("fv/events:library.classify.datasetChanged")}
                  </span>
                ) : null}

                <dl className={styles.metaGrid}>
                  <div>
                    <dt className={styles.metaLabel}>
                      {t("fv/events:library.classify.threshold")}
                    </dt>
                    <dd className={styles.metaValue}>
                      {Math.round(model.threshold * 100)}%
                    </dd>
                  </div>
                  <div>
                    <dt className={styles.metaLabel}>
                      {t("fv/events:library.classify.datasetImages")}
                    </dt>
                    <dd className={styles.metaValue}>{totalImages}</dd>
                  </div>
                  <div>
                    <dt className={styles.metaLabel}>
                      {t("fv/events:library.classify.pendingImages")}
                    </dt>
                    <dd className={styles.metaValue}>{pendingCount}</dd>
                  </div>
                  <div>
                    <dt className={styles.metaLabel}>
                      {t("fv/events:library.classify.lastTrained")}
                    </dt>
                    <dd className={styles.metaValue}>
                      {meta?.has_trained && meta.last_training_date
                        ? meta.last_training_date
                        : t("fv/events:library.classify.neverTrained")}
                    </dd>
                  </div>
                  {model.objects.length > 0 ? (
                    <div>
                      <dt className={styles.metaLabel}>
                        {t("fv/events:library.classify.objects")}
                      </dt>
                      <dd className={styles.metaValue}>
                        {model.objects.join(", ")}
                      </dd>
                    </div>
                  ) : null}
                  {model.cameras.length > 0 ? (
                    <div>
                      <dt className={styles.metaLabel}>
                        {t("fv/events:library.classify.cameras")}
                      </dt>
                      <dd className={styles.metaValue}>
                        {model.cameras.map(cameraLabel).join(", ")}
                      </dd>
                    </div>
                  ) : null}
                </dl>

                <div className={styles.sectionActions}>
                  <button
                    type="button"
                    className={controls.button}
                    onClick={() => openDatasetDialog(model)}
                  >
                    <FolderOpen size={14} aria-hidden />
                    <span>{t("fv/events:library.classify.browseDataset")}</span>
                  </button>
                  <button
                    type="button"
                    className={`${controls.button} ${controls.primary}`}
                    disabled={trainingKey === model.key}
                    onClick={() => void handleTrain(model)}
                  >
                    <Play size={14} aria-hidden />
                    <span>{t("fv/events:library.classify.train")}</span>
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      )}

      {/* Dataset browser & training dialog */}
      <Dialog
        open={Boolean(activeModel)}
        onClose={() => setActiveModel(null)}
        size="form"
        title={
          activeModel
            ? t("fv/events:library.classify.datasetTitle", {
                name: activeModel.name,
              })
            : ""
        }
        footer={
          <>
            <button
              type="button"
              className={controls.button}
              onClick={() => setActiveModel(null)}
            >
              {t("fv/common:actions.close")}
            </button>
            {activeModel ? (
              <button
                type="button"
                className={`${controls.button} ${controls.primary}`}
                disabled={trainingKey === activeModel.key}
                onClick={() => void handleTrain(activeModel)}
              >
                <Play size={14} aria-hidden />
                <span>{t("fv/events:library.classify.train")}</span>
              </button>
            ) : null}
          </>
        }
      >
        {activeModel ? (
          <div className={styles.formStack}>
            {activeDetails && activeDetails.pending.length > 0 ? (
              <section className={styles.formStack}>
                <h3 className={styles.cardHeading}>
                  {t("fv/events:library.classify.pendingQueue", {
                    count: activeDetails.pending.length,
                  })}
                </h3>
                <div className={styles.samplesGrid}>
                  {activeDetails.pending.map((file) => (
                    <div key={file} className={styles.sampleCard}>
                      <div className={styles.sampleImgWrap}>
                        <img
                          src={classificationImageUrl(
                            activeModel.key,
                            "train",
                            file,
                          )}
                          alt={file}
                          className={styles.sampleImg}
                          loading="lazy"
                        />
                      </div>
                      <select
                        aria-label={`${t("fv/events:library.classify.categorizeAs")}: ${file}`}
                        className={`${controls.selectField} ${styles.compactSelect}`}
                        value=""
                        onChange={(e) =>
                          void handleCategorizePending(
                            activeModel.key,
                            file,
                            e.target.value,
                          )
                        }
                      >
                        <option value="">
                          {t("fv/events:library.classify.categorizeAs")}
                        </option>
                        {activeCategories.map((cat) => (
                          <option key={cat} value={cat}>
                            {cat}
                          </option>
                        ))}
                      </select>
                      <button
                        type="button"
                        className={styles.iconBtn}
                        aria-label={`${t("fv/events:library.classify.deleteImage")}: ${file}`}
                        onClick={() =>
                          void handleDeletePendingImage(activeModel.key, file)
                        }
                      >
                        <Trash2 size={13} aria-hidden />
                      </button>
                    </div>
                  ))}
                </div>
              </section>
            ) : null}

            {activeCategories.length === 0 ? (
              <p className={styles.mutedText}>
                {t("fv/events:library.classify.noDatasetImages")}
              </p>
            ) : (
              <>
                <div className={styles.categoryTabs} role="tablist">
                  {activeCategories.map((cat) => {
                    const count =
                      activeDetails?.dataset?.categories?.[cat]?.length ?? 0;
                    const selected = cat === resolvedCategory;
                    return (
                      <button
                        key={cat}
                        type="button"
                        role="tab"
                        aria-selected={selected}
                        className={`${controls.button} ${selected ? controls.primary : ""}`}
                        onClick={() => setActiveCategory(cat)}
                      >
                        {cat} ({count})
                      </button>
                    );
                  })}
                </div>

                {activeCategoryImages.length === 0 ? (
                  <p className={styles.mutedText}>
                    {t("fv/events:library.classify.noDatasetImages")}
                  </p>
                ) : (
                  <div className={styles.samplesGrid}>
                    {activeCategoryImages.map((file) => (
                      <div key={file} className={styles.sampleCard}>
                        <div className={styles.sampleImgWrap}>
                          <img
                            src={classificationImageUrl(
                              activeModel.key,
                              resolvedCategory,
                              file,
                            )}
                            alt={`${resolvedCategory} ${file}`}
                            className={styles.sampleImg}
                            loading="lazy"
                          />
                        </div>
                        {activeCategories.length > 1 ? (
                          <select
                            aria-label={`${t("fv/events:library.classify.categorizeAs")}: ${file}`}
                            className={`${controls.selectField} ${styles.compactSelect}`}
                            value=""
                            onChange={(e) =>
                              void handleReclassifyDatasetImage(
                                activeModel.key,
                                resolvedCategory,
                                file,
                                e.target.value,
                              )
                            }
                          >
                            <option value="">
                              {t("fv/events:library.classify.categorizeAs")}
                            </option>
                            {activeCategories
                              .filter((c) => c !== resolvedCategory)
                              .map((c) => (
                                <option key={c} value={c}>
                                  {c}
                                </option>
                              ))}
                          </select>
                        ) : null}
                        <button
                          type="button"
                          className={styles.iconBtn}
                          aria-label={`${t("fv/events:library.classify.deleteImage")}: ${file}`}
                          onClick={() =>
                            void handleDeleteDatasetImage(
                              activeModel.key,
                              resolvedCategory,
                              file,
                            )
                          }
                        >
                          <Trash2 size={13} aria-hidden />
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </>
            )}
          </div>
        ) : null}
      </Dialog>
    </div>
  );
}
