/**
 * Kernel copy, taken over from the classic web UI.
 * @upstream web/src/components/player/JSMpegPlayer.tsx@6d19ca21fae234e3e564707b24dd5158e3c99716
 *
 * jsmpeg over /live/jsmpeg/<camera>. Kept from upstream: the delayed init
 * that survives StrictMode, the 4 MiB video buffer, WebGL and WASM toggles,
 * first-decode detection and the per-second bandwidth stats. Removed: the
 * resize-observer sizing (the canvas now uses CSS object-fit: contain) and
 * Tailwind classes. Changed: cleanup keeps the React-owned canvas attached.
 */
import JSMpeg, { type VideoElement } from "@cycjimmy/jsmpeg-player";
import { useEffect, useRef, useState } from "react";
import { getWsBaseUrl } from "@/api/baseUrl";
import styles from "./Player.module.css";
import type { PlayerStatsType, PlayerStatus } from "./types";

export type JSMpegPlayerProps = {
  className?: string;
  camera: string;
  playbackEnabled: boolean;
  useWebGL?: boolean;
  setStats?: (stats: PlayerStatsType) => void;
  onPlaying?: () => void;
  onStatusChange?: (status: PlayerStatus) => void;
};

export function JSMpegPlayer({
  camera,
  className,
  playbackEnabled,
  useWebGL = false,
  setStats,
  onPlaying,
  onStatusChange,
}: JSMpegPlayerProps) {
  const url = `${getWsBaseUrl()}live/jsmpeg/${encodeURIComponent(camera)}`;
  const videoRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const onPlayingRef = useRef(onPlaying);
  const statusRef = useRef(onStatusChange);
  const setStatsRef = useRef(setStats);
  const [hasData, setHasData] = useState(false);
  const hasDataRef = useRef(false);

  useEffect(() => {
    onPlayingRef.current = onPlaying;
    statusRef.current = onStatusChange;
    setStatsRef.current = setStats;
  }, [onPlaying, onStatusChange, setStats]);

  useEffect(() => {
    const videoWrapper = videoRef.current;
    const canvas = canvasRef.current;
    if (!videoWrapper || !playbackEnabled) {
      return;
    }

    let videoElement: VideoElement | null = null;
    let socket: WebSocket | null = null;
    let socketMessageHandler: ((event: MessageEvent) => void) | null = null;
    let statsInterval: ReturnType<typeof setInterval> | null = null;
    let frameCount = 0;
    let bytesReceived = 0;
    let lastTimestamp = Date.now();

    hasDataRef.current = false;
    setHasData(false);
    statusRef.current?.("connecting");

    // Delayed init to avoid issues with react strict mode (upstream)
    const initPlayer = setTimeout(() => {
      videoElement = new JSMpeg.VideoElement(
        videoWrapper,
        url,
        { canvas },
        {
          protocols: [],
          audio: false,
          disableGl: !useWebGL,
          disableWebAssembly: !useWebGL,
          videoBufferSize: 1024 * 1024 * 4,
          onVideoDecode: () => {
            if (!hasDataRef.current) {
              hasDataRef.current = true;
              setHasData(true);
              statusRef.current?.("playing");
              onPlayingRef.current?.();
            }
            frameCount++;
          },
        },
      );

      const playerSocket = videoElement.player?.source?.socket;
      if (playerSocket) {
        const handler = (event: MessageEvent) => {
          if (event.data instanceof ArrayBuffer) {
            bytesReceived += event.data.byteLength;
          }
        };
        playerSocket.addEventListener("message", handler);
        socket = playerSocket;
        socketMessageHandler = handler;
      }

      statsInterval = setInterval(() => {
        const now = Date.now();
        const timeDiff = (now - lastTimestamp) / 1000; // seconds
        const bitrate = bytesReceived / timeDiff / 1000; // kBps

        setStatsRef.current?.({
          streamType: "jsmpeg",
          bandwidth: Math.round(bitrate),
          totalFrames: frameCount,
          latency: undefined,
          droppedFrames: undefined,
          decodedFrames: undefined,
          droppedFrameRate: undefined,
        });

        bytesReceived = 0;
        lastTimestamp = now;
      }, 1000);
    }, 0);

    return () => {
      clearTimeout(initPlayer);
      if (statsInterval) {
        clearInterval(statsInterval);
      }
      if (socket && socketMessageHandler) {
        socket.removeEventListener("message", socketMessageHandler);
      }
      if (videoElement) {
        try {
          videoElement.player?.destroy();
        } catch {
          // jsmpeg throws when destroyed before the socket opened
        }
        // Upstream cleared innerHTML, which also detached the React-owned
        // canvas; only remove what jsmpeg added
        for (const child of Array.from(videoWrapper.children)) {
          if (child !== canvas) child.remove();
        }
        (
          videoWrapper as HTMLDivElement & { playerInstance?: unknown }
        ).playerInstance = null;
      }
    };
  }, [playbackEnabled, url, useWebGL]);

  return (
    <div
      className={
        className ? `${styles.canvasWrap} ${className}` : styles.canvasWrap
      }
    >
      <div ref={videoRef} className={hasData ? undefined : styles.hidden}>
        <canvas ref={canvasRef} className={styles.canvas} />
      </div>
    </div>
  );
}

export default JSMpegPlayer;
