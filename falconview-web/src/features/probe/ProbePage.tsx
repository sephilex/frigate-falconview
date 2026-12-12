/**
 * /fv/probe: 9-stream Liquid Glass performance probe (decision D8).
 *
 * Live mode reads the enabled cameras from GET /api/config and plays them
 * through the MSE or WebRTC kernel players; fewer than 9 cameras are
 * repeated to fill the wall. Mock mode only exists to check the layout
 * without a backend and can never produce a PASS.
 */
import {
  CheckCircle2,
  CircleDashed,
  ClipboardCopy,
  RotateCcw,
  TriangleAlert,
  XCircle,
} from "lucide-react";
import { useCallback, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import useSWR from "swr";
import { swrFetcher } from "@/api/client";
import { Segmented } from "@/components/Segmented";
import controls from "@/components/controls.module.css";
import {
  PROBE_BLUR_OPTIONS,
  useUiStore,
  type ProbeBlurBlocks,
  type ProbeProtocol,
  type ProbeSource,
} from "@/state/uiStore";
import {
  fillTiles,
  PROBE_TILE_COUNT,
  selectProbeStreams,
  type ProbeFrigateConfig,
  type ProbeStream,
} from "./cameras";
import {
  buildMarkdownReport,
  formatNumber,
  formatPercent,
  MIN_SAMPLE_SECONDS,
  PROBE_THRESHOLDS,
  type ProbeVerdict,
} from "./metrics";
import styles from "./ProbePage.module.css";
import { ProbeTile } from "./ProbeTile";
import { useProbeMetrics, type ProbeSnapshot } from "./useProbeMetrics";

const MOCK_STREAMS: ProbeStream[] = Array.from(
  { length: PROBE_TILE_COUNT },
  (_, i) => ({ camera: `mock_${i + 1}`, stream: "mock", restreamed: true }),
);

const VERDICT_ICONS: Record<ProbeVerdict, typeof CheckCircle2> = {
  pending: CircleDashed,
  pass: CheckCircle2,
  fail: XCircle,
  incomplete: TriangleAlert,
};

function blurSupported(): boolean {
  return (
    typeof CSS !== "undefined" &&
    (CSS.supports("backdrop-filter", "blur(1px)") ||
      CSS.supports("-webkit-backdrop-filter", "blur(1px)"))
  );
}

function reducedTransparency(): boolean {
  return (
    window.matchMedia?.("(prefers-reduced-transparency: reduce)").matches ??
    false
  );
}

function errorReason(error: unknown): string {
  if (error && typeof error === "object" && "response" in error) {
    const status = (error as { response?: { status?: number } }).response
      ?.status;
    if (status) return `HTTP ${status}`;
  }
  return error instanceof Error ? error.message : String(error);
}

export default function ProbePage() {
  const { t } = useTranslation(["fv/probe"]);
  const probe = useUiStore((s) => s.probe);
  const setProbe = useUiStore((s) => s.setProbe);
  const live = probe.source === "live";

  const {
    data: config,
    error: configError,
    isLoading,
  } = useSWR<ProbeFrigateConfig>(live ? "config" : null, swrFetcher, {
    revalidateOnFocus: false,
  });

  const streams = useMemo(
    () => (live ? (config ? selectProbeStreams(config) : []) : MOCK_STREAMS),
    [live, config],
  );
  const tiles = useMemo(() => fillTiles(streams), [streams]);
  const distinctCameras = useMemo(
    () => streams.map((s) => s.camera),
    [streams],
  );
  const notRestreamed = streams
    .filter((s) => !s.restreamed)
    .map((s) => s.camera);

  const videoEls = useRef<(HTMLVideoElement | null)[]>([]);
  const videoRefs = useMemo(
    () =>
      Array.from(
        { length: PROBE_TILE_COUNT },
        (_, i) => (el: HTMLVideoElement | null) => {
          videoEls.current[i] = el;
        },
      ),
    [],
  );
  const getVideos = useCallback(
    () => videoEls.current.slice(0, tiles.length),
    [tiles.length],
  );

  const [tileErrors, setTileErrors] = useState<(string | null)[]>([]);
  const onTileError = useCallback((index: number, error: string | null) => {
    setTileErrors((prev) => {
      if ((prev[index] ?? null) === error) return prev;
      const next = [...prev];
      next[index] = error;
      return next;
    });
  }, []);

  const resetKey = `${probe.source}|${probe.protocol}|${probe.blurBlocks}|${tiles
    .map((tile) => tile.stream)
    .join(",")}`;
  const { snapshot, reset, takeSnapshot } = useProbeMetrics({
    getVideos,
    mockSource: !live,
    resetKey,
  });

  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">(
    "idle",
  );
  const [reportText, setReportText] = useState<string | null>(null);

  const copyReport = useCallback(async () => {
    const snap = takeSnapshot();
    const text = buildMarkdownReport(
      {
        generatedAt: new Date(),
        userAgent: navigator.userAgent,
        viewport: {
          width: window.innerWidth,
          height: window.innerHeight,
          dpr: window.devicePixelRatio,
        },
        source: probe.source,
        protocol: live ? probe.protocol : "mock",
        blurBlocks: probe.blurBlocks,
        blurSupported: blurSupported(),
        reducedTransparency: reducedTransparency(),
        cameras: distinctCameras,
        elapsedMs: snap.elapsedMs,
        playback: snap.playback,
        longTaskSupported: snap.longTaskSupported,
        longTaskCount: snap.longTaskCount,
        longTasksPerSecond: snap.longTasksPerSecond,
        frames: snap.frames,
        verdict: snap.verdict,
        tiles: tiles.map((tile, index) => ({
          index,
          stream: tile.stream,
          frames: snap.perTile[index] ?? null,
          error: tileErrors[index] ?? null,
        })),
      },
      (key, options) => t(key, options),
    );
    try {
      await navigator.clipboard.writeText(text);
      setCopyState("copied");
      setReportText(null);
    } catch {
      setCopyState("failed");
      setReportText(text);
    }
  }, [takeSnapshot, probe, live, distinctCameras, tiles, tileErrors, t]);

  return (
    <div className={styles.page}>
      <header className={styles.header}>
        <h1>{t("title")}</h1>
        <p className={styles.intro}>{t("intro")}</p>
      </header>

      <section className={styles.controls} aria-label={t("controls.label")}>
        <Segmented<ProbeSource>
          legend={t("controls.source")}
          value={probe.source}
          options={[
            { value: "live", label: t("controls.sourceLive") },
            { value: "mock", label: t("controls.sourceMock") },
          ]}
          onChange={(source) => setProbe({ source })}
        />
        <Segmented<ProbeProtocol>
          legend={t("controls.protocol")}
          value={probe.protocol}
          options={[
            { value: "mse", label: "MSE" },
            { value: "webrtc", label: "WebRTC" },
          ]}
          onChange={(protocol) => setProbe({ protocol })}
        />
        <Segmented<ProbeBlurBlocks>
          legend={t("controls.blur")}
          value={probe.blurBlocks}
          options={PROBE_BLUR_OPTIONS.map((value) => ({
            value,
            label: t(`controls.blurOptions.${value}`),
          }))}
          onChange={(blurBlocks) => setProbe({ blurBlocks })}
        />
        <div className={styles.actions}>
          <button type="button" className={controls.button} onClick={reset}>
            <RotateCcw size={16} strokeWidth={1.75} aria-hidden />
            {t("controls.reset")}
          </button>
          <button
            type="button"
            className={`${controls.button} ${controls.primary}`}
            onClick={copyReport}
          >
            <ClipboardCopy size={16} strokeWidth={1.75} aria-hidden />
            {t("controls.copy")}
          </button>
          <span role="status" className={styles.copyStatus}>
            {copyState === "copied"
              ? t("controls.copied")
              : copyState === "failed"
                ? t("controls.copyFailed")
                : ""}
          </span>
        </div>
      </section>

      {!live && <p className={styles.notice}>{t("status.mockNotice")}</p>}
      {live && isLoading && (
        <p className={styles.notice}>{t("status.loadingConfig")}</p>
      )}
      {live && configError && (
        <p className={styles.noticeError} role="alert">
          {t("status.configError", { reason: errorReason(configError) })}
        </p>
      )}
      {live && config && streams.length === 0 && (
        <p className={styles.noticeError} role="alert">
          {t("status.noCameras")}
        </p>
      )}
      {live && streams.length > 0 && streams.length < PROBE_TILE_COUNT && (
        <p className={styles.notice}>
          {t("status.cycled", {
            cameras: streams.length,
            tiles: PROBE_TILE_COUNT,
          })}
        </p>
      )}
      {live && notRestreamed.length > 0 && (
        <p className={styles.notice}>
          {t("status.notRestreamed", { cameras: notRestreamed.join(", ") })}
        </p>
      )}

      <div className={styles.body}>
        <div className={styles.wall}>
          {tiles.map((tile, index) => (
            <ProbeTile
              key={`${probe.source}-${probe.protocol}-${index}-${tile.stream}`}
              index={index}
              camera={tile.camera}
              stream={tile.stream}
              source={probe.source}
              protocol={probe.protocol}
              blurBlocks={probe.blurBlocks}
              videoRef={videoRefs[index]}
              onTileError={onTileError}
            />
          ))}
        </div>
        <Hud snapshot={snapshot} />
      </div>

      {reportText && (
        <textarea
          className={styles.report}
          readOnly
          value={reportText}
          rows={16}
        />
      )}
    </div>
  );
}

function Hud({ snapshot }: { snapshot: ProbeSnapshot | null }) {
  const { t } = useTranslation(["fv/probe"]);
  const na = t("hud.notAvailable");
  const verdict = snapshot?.verdict.verdict ?? "pending";
  const reasons = snapshot?.verdict.reasons ?? ["warmup"];
  const Icon = VERDICT_ICONS[verdict];

  const dropped = snapshot?.playback.droppedRate ?? null;
  const droppedOk =
    dropped === null ? null : dropped < PROBE_THRESHOLDS.maxDroppedFrameRate;
  const longTasks = snapshot?.longTasksPerSecond ?? null;
  const longTasksOk =
    longTasks === null
      ? null
      : longTasks < PROBE_THRESHOLDS.maxLongTasksPerSecond;

  return (
    <aside className={styles.hud} aria-label={t("hud.label")}>
      <div className={styles.verdict} data-verdict={verdict}>
        <Icon size={20} strokeWidth={1.75} aria-hidden />
        <span>
          {t("hud.verdict")}:{" "}
          <strong>{t(`hud.verdictValue.${verdict}`)}</strong>
        </span>
      </div>
      <ul className={styles.reasons}>
        {reasons.map((reason) => (
          <li key={reason}>
            {t(`hud.reason.${reason}`, { seconds: MIN_SAMPLE_SECONDS })}
          </li>
        ))}
      </ul>
      {verdict === "fail" && (
        <p className={styles.advice}>{t("hud.fallbackAdvice")}</p>
      )}

      <dl className={styles.metrics}>
        <Metric
          label={t("hud.elapsed")}
          value={snapshot ? `${(snapshot.elapsedMs / 1000).toFixed(0)} s` : na}
        />
        <Metric
          label={t("hud.droppedRate")}
          value={formatPercent(dropped) ?? na}
          target={t("hud.threshold", { value: "< 1%" })}
          ok={droppedOk}
        />
        <Metric
          label={t("hud.frames")}
          value={
            snapshot
              ? `${snapshot.playback.droppedFrames} / ${snapshot.playback.totalFrames}`
              : na
          }
        />
        <Metric
          label={t("hud.longTasks")}
          value={
            snapshot && !snapshot.longTaskSupported
              ? t("hud.unsupported")
              : (formatNumber(longTasks, 2) ?? na)
          }
          target={t("hud.threshold", { value: "< 2" })}
          ok={longTasksOk}
        />
        <Metric
          label={t("hud.longTaskCount")}
          value={
            snapshot?.longTaskSupported ? String(snapshot.longTaskCount) : na
          }
        />
        <Metric
          label={t("hud.fps")}
          value={formatNumber(snapshot?.frames.fps ?? null) ?? na}
        />
        <Metric
          label={t("hud.fpsNow")}
          value={formatNumber(snapshot?.fpsLastSecond ?? null) ?? na}
        />
        <Metric
          label={t("hud.p95")}
          value={
            snapshot?.frames.p95FrameMs != null
              ? `${snapshot.frames.p95FrameMs.toFixed(1)} ms`
              : na
          }
        />
      </dl>
    </aside>
  );
}

function Metric({
  label,
  value,
  target,
  ok,
}: {
  label: string;
  value: string;
  target?: string;
  ok?: boolean | null;
}) {
  return (
    <div
      className={styles.metric}
      data-ok={ok == null ? undefined : String(ok)}
    >
      <dt>{label}</dt>
      <dd className="mono">
        {ok === true && (
          <CheckCircle2 size={16} strokeWidth={1.75} aria-hidden />
        )}
        {ok === false && <XCircle size={16} strokeWidth={1.75} aria-hidden />}
        {value}
        {target && <span className={styles.target}>{target}</span>}
      </dd>
    </div>
  );
}
