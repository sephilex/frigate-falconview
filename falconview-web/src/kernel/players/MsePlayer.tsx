/**
 * Kernel copy, taken over from the classic web UI.
 * @upstream web/src/components/player/MsePlayer.tsx@6d19ca21fae234e3e564707b24dd5158e3c99716
 *
 * go2rtc MSE over WebSocket. Kept from upstream: codec negotiation, the
 * ManagedMediaSource path for iOS and Safari, the 2 MiB append buffer with
 * live seekable trimming, adaptive playback rate (jump to live on WebKit),
 * stall and buffer overrun detection, intentional-disconnect handling, and
 * non-Safari MEDIA_ERR_DECODE reconnect recovery. Changed: onConnectionLost
 * lets the caller take over reconnecting. Removed: Tailwind classes, user
 * persistence (now the fallbackTimeout prop), react-device-detect (see browser.ts)
 * and console logging (errors are passed to onError with a description instead).
 */
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type Ref,
} from "react";
import { getWsBaseUrl } from "@/api/baseUrl";
import { isSafariOrIOS, managedMediaSource } from "./browser";
import { MSE_CODECS } from "./mseCodecs";
import styles from "./Player.module.css";
import { useForwardedRef } from "./refs";
import type {
  PlayerErrorHandler,
  PlayerStatsType,
  PlayerStatus,
  VideoResolutionType,
} from "./types";

const RECONNECT_TIMEOUT = 10000;
const BUFFERING_COOLDOWN_TIMEOUT = 5000;
const MAX_BUFFER_ENTRIES = 10; // size of the rolling window of buffered times

export type MsePlayerProps = {
  /** go2rtc stream name, sent as ?src= */
  camera: string;
  className?: string;
  playbackEnabled?: boolean;
  audioEnabled?: boolean;
  volume?: number;
  playInBackground?: boolean;
  pip?: boolean;
  /** Seconds without data before a stall is reported (upstream default 3). */
  fallbackTimeout?: number;
  getStats?: boolean;
  /** Receives the underlying <video> element. */
  videoRef?: Ref<HTMLVideoElement>;
  setStats?: (stats: PlayerStatsType) => void;
  onPlaying?: () => void;
  onStatusChange?: (status: PlayerStatus) => void;
  /** Replaces the built-in reconnect, for streams that must be requested again. */
  onConnectionLost?: () => void;
  setFullResolution?: (resolution: VideoResolutionType) => void;
  onError?: PlayerErrorHandler;
};

export function MsePlayer({
  camera,
  className,
  playbackEnabled = true,
  audioEnabled = false,
  volume,
  playInBackground = false,
  pip = false,
  fallbackTimeout = 3,
  getStats = false,
  videoRef: externalVideoRef,
  setStats,
  onPlaying,
  onStatusChange,
  onConnectionLost,
  setFullResolution,
  onError,
}: MsePlayerProps) {
  const visibilityCheck = !pip;
  const [isPlaying, setIsPlaying] = useState(false);
  const lastJumpTimeRef = useRef(0);

  const bufferTimes = useRef<number[]>([]);
  const bufferIndex = useRef(0);

  const [wsState, setWsState] = useState<number>(WebSocket.CLOSED);
  const [connectTS, setConnectTS] = useState<number>(0);
  const [bufferTimeout, setBufferTimeout] =
    useState<ReturnType<typeof setTimeout>>();
  const errorCountRef = useRef<number>(0);
  const totalBytesLoaded = useRef(0);

  const videoRef = useRef<HTMLVideoElement | null>(null);
  const setVideoRef = useForwardedRef(videoRef, externalVideoRef);
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTIDRef = useRef<number | null>(null);
  const intentionalDisconnectRef = useRef<boolean>(false);
  const onCloseRef = useRef<(() => void) | null>(null);
  const ondataRef = useRef<((data: ArrayBuffer) => void) | null>(null);
  const onmessageRef = useRef<{
    [key: string]: (msg: { value: string; type: string }) => void;
  }>({});
  const msRef = useRef<MediaSource | null>(null);
  const mseCodecRef = useRef<string | null>(null);
  const mseTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mseResponseReceivedRef = useRef<boolean>(false);
  const statusRef = useRef(onStatusChange);
  // sockets keep the listeners of the render that opened them
  const connectionLostRef = useRef(onConnectionLost);
  connectionLostRef.current = onConnectionLost;

  useEffect(() => {
    statusRef.current = onStatusChange;
  }, [onStatusChange]);

  const wsURL = useMemo(
    () => `${getWsBaseUrl()}live/mse/api/ws?src=${encodeURIComponent(camera)}`,
    [camera],
  );

  const handleError = useCallback(
    (
      error: Parameters<PlayerErrorHandler>[0],
      description: string = "Unknown error",
    ) => {
      const codecInfo = mseCodecRef.current
        ? ` Browser negotiated codecs: ${mseCodecRef.current}. Supported codecs: ${MSE_CODECS.join(", ")}.`
        : "";
      statusRef.current?.("error");
      onError?.(error, `${description}${codecInfo}`);
    },
    [onError],
  );

  const handleLoadedMetadata = useCallback(() => {
    if (videoRef.current && setFullResolution) {
      setFullResolution({
        width: videoRef.current.videoWidth,
        height: videoRef.current.videoHeight,
      });
    }
  }, [setFullResolution]);

  const play = () => {
    const currentVideo = videoRef.current;

    if (currentVideo) {
      currentVideo.play().catch((er: { name: string }) => {
        if (er.name === "NotAllowedError" && !currentVideo.muted) {
          currentVideo.muted = true;
          currentVideo.play().catch(() => {});
        }
      });
    }
  };

  const send = useCallback((value: object) => {
    if (wsRef.current) wsRef.current.send(JSON.stringify(value));
  }, []);

  const codecs = useCallback(
    (isSupported: (type: string) => boolean) =>
      MSE_CODECS.filter((codec) =>
        isSupported(`video/mp4; codecs="${codec}"`),
      ).join(),
    [],
  );

  const onConnect = useCallback(() => {
    if (!videoRef.current?.isConnected || !wsURL || wsRef.current) {
      return false;
    }

    intentionalDisconnectRef.current = false;
    setWsState(WebSocket.CONNECTING);
    statusRef.current?.("connecting");

    setConnectTS(Date.now());

    wsRef.current = new WebSocket(wsURL);
    wsRef.current.binaryType = "arraybuffer";
    wsRef.current.addEventListener("open", onOpen);
    // Capture the current onClose identity so removeEventListener finds it
    onCloseRef.current = onClose;
    wsRef.current.addEventListener("close", onClose);
    // we know that these deps are correct (upstream)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wsURL]);

  const onDisconnect = useCallback(() => {
    if (bufferTimeout) {
      clearTimeout(bufferTimeout);
      setBufferTimeout(undefined);
    }

    // Clear any pending MSE timeout
    if (mseTimeoutRef.current !== null) {
      clearTimeout(mseTimeoutRef.current);
      mseTimeoutRef.current = null;
    }

    // Clear any pending reconnect attempts
    if (reconnectTIDRef.current !== null) {
      clearTimeout(reconnectTIDRef.current);
      reconnectTIDRef.current = null;
    }

    setIsPlaying(false);

    if (wsRef.current) {
      const ws = wsRef.current;
      wsRef.current = null;
      const currentReadyState = ws.readyState;

      intentionalDisconnectRef.current = true;
      setWsState(WebSocket.CLOSED);

      // Remove listeners so they do not fire during close. onCloseRef holds
      // the exact function attached in onConnect.
      try {
        ws.removeEventListener("open", onOpen);
        if (onCloseRef.current) {
          ws.removeEventListener("close", onCloseRef.current);
          onCloseRef.current = null;
        }
      } catch {
        // Ignore errors removing listeners
      }

      // Close in any non-CLOSED state, including CONNECTING: a CONNECTING
      // socket that is not closed completes its handshake and leaks.
      if (currentReadyState !== WebSocket.CLOSED) {
        try {
          ws.close();
        } catch {
          // Ignore close errors
        }
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [bufferTimeout]);

  const handlePause = useCallback(() => {
    // don't let the user pause the live stream
    if (isPlaying && playbackEnabled) {
      videoRef.current?.play();
    }
  }, [isPlaying, playbackEnabled]);

  const onOpen = useCallback(() => {
    // If marked for intentional disconnect while connecting, close now
    if (intentionalDisconnectRef.current) {
      wsRef.current?.close();
      wsRef.current = null;
      return;
    }

    setWsState(WebSocket.OPEN);

    wsRef.current?.addEventListener("message", (ev) => {
      if (typeof ev.data === "string") {
        const msg = JSON.parse(ev.data);
        for (const mode in onmessageRef.current) {
          onmessageRef.current[mode](msg);
        }
      } else {
        ondataRef.current?.(ev.data);
      }
    });

    ondataRef.current = null;
    onmessageRef.current = {};

    // Reset the MSE response flag for this new connection
    mseResponseReceivedRef.current = false;

    // A fresh MediaSource per connection avoids stale sourceopen events from
    // previous connections
    const MediaSourceConstructor = managedMediaSource() ?? MediaSource;
    msRef.current = new MediaSourceConstructor();

    onMse();
    // onMse is defined below and stable
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const reconnect = (timeout?: number) => {
    // Don't reconnect if intentional disconnect was flagged
    if (intentionalDisconnectRef.current) {
      return;
    }

    setWsState(WebSocket.CONNECTING);
    statusRef.current?.("connecting");
    wsRef.current = null;

    if (connectionLostRef.current) {
      connectionLostRef.current();
      return;
    }

    const delay =
      timeout ?? Math.max(RECONNECT_TIMEOUT - (Date.now() - connectTS), 0);

    reconnectTIDRef.current = window.setTimeout(() => {
      reconnectTIDRef.current = null;
      onConnect();
    }, delay);
  };

  const onClose = useCallback(() => {
    // Don't reconnect if this was an intentional disconnect
    if (intentionalDisconnectRef.current) {
      // Reset the flag so future connects are allowed
      intentionalDisconnectRef.current = false;
      return;
    }

    if (connectionLostRef.current) {
      wsRef.current = null;
      connectionLostRef.current();
      return;
    }

    if (wsState === WebSocket.CLOSED) return;
    reconnect();
    // reconnect is defined below and stable
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wsState]);

  const sendWithTimeout = (value: object, timeout: number) => {
    return new Promise<void>((resolve, reject) => {
      // sourceopen can fire from a previous connection after a disconnect;
      // do not start a timeout without an open socket
      if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) {
        reject(new Error("WebSocket not connected"));
        return;
      }

      // Already answered for this connection
      if (mseResponseReceivedRef.current) {
        resolve();
        return;
      }

      // Clear any existing MSE timeout from a previous attempt
      if (mseTimeoutRef.current !== null) {
        clearTimeout(mseTimeoutRef.current);
        mseTimeoutRef.current = null;
      }

      const timeoutId = setTimeout(() => {
        if (!mseResponseReceivedRef.current) {
          mseTimeoutRef.current = null;
          reject(new Error("Timeout waiting for response"));
        }
      }, timeout);

      mseTimeoutRef.current = timeoutId;

      // Wrap the mse handler so the promise resolves on the response
      const originalHandler = onmessageRef.current["mse"];
      onmessageRef.current["mse"] = (msg) => {
        if (msg.type === "mse") {
          mseResponseReceivedRef.current = true;

          if (mseTimeoutRef.current !== null) {
            clearTimeout(mseTimeoutRef.current);
            mseTimeoutRef.current = null;
          }

          // Errors in the handler must not block promise resolution
          if (originalHandler) {
            try {
              originalHandler(msg);
            } catch {
              // the response arrived; let playback errors surface elsewhere
            }
          }

          resolve();
        }
      };

      send(value);
    });
  };

  const reportOpenFailure = () => {
    if (isSafariOrIOS()) {
      handleError("mse-decode", "Safari cannot open MediaSource.");
    } else {
      handleError("startup", "Error opening MediaSource.");
    }
  };

  const onMse = () => {
    const ManagedMediaSource = managedMediaSource();

    if (ManagedMediaSource) {
      // Safari and iOS
      msRef.current?.addEventListener(
        "sourceopen",
        () => {
          sendWithTimeout(
            {
              type: "mse",
              value: codecs((type) => ManagedMediaSource.isTypeSupported(type)),
            },
            fallbackTimeout * 1000,
          ).catch(() => {
            if (wsRef.current) {
              onDisconnect();
            }
            reportOpenFailure();
          });
        },
        { once: true },
      );

      if (videoRef.current) {
        videoRef.current.disableRemotePlayback = true;
        videoRef.current.srcObject = msRef.current;
      }
    } else {
      // everything else
      msRef.current?.addEventListener(
        "sourceopen",
        () => {
          URL.revokeObjectURL(videoRef.current?.src || "");
          sendWithTimeout(
            {
              type: "mse",
              value: codecs((type) => MediaSource.isTypeSupported(type)),
            },
            fallbackTimeout * 1000,
          ).catch(() => {
            // Only report when a real connection failed; without a socket
            // this is a stale sourceopen from a previous connection
            if (wsRef.current) {
              onDisconnect();
              reportOpenFailure();
            }
          });
        },
        { once: true },
      );
      if (videoRef.current && msRef.current) {
        videoRef.current.src = URL.createObjectURL(msRef.current);
        videoRef.current.srcObject = null;
      }
    }
    play();

    onmessageRef.current["mse"] = (msg) => {
      if (msg.type !== "mse") return;

      // Store the codec value for error reports
      mseCodecRef.current = msg.value;

      let sb: SourceBuffer | undefined;
      try {
        sb = msRef.current?.addSourceBuffer(msg.value);
        if (sb?.mode) {
          sb.mode = "segments";
        }
      } catch (e) {
        // Safari sometimes throws this error
        if (e instanceof DOMException && e.name === "InvalidStateError") {
          if (wsRef.current) {
            onDisconnect();
          }
          handleError("mse-decode", "Safari reported InvalidStateError.");
          return;
        }
        throw e;
      }

      const buf = new Uint8Array(2 * 1024 * 1024);
      let bufLen = 0;

      sb?.addEventListener("updateend", () => {
        if (!sb || sb.updating) return;

        try {
          if (bufLen > 0) {
            const data = buf.slice(0, bufLen);
            bufLen = 0;
            sb.appendBuffer(data);
          } else if (sb.buffered && sb.buffered.length) {
            const end = sb.buffered.end(sb.buffered.length - 1) - 15;
            const start = sb.buffered.start(0);
            if (end - start > 1) {
              sb.remove(start, end);
              msRef.current?.setLiveSeekableRange(end, end + 15);
            }
          }
        } catch {
          // no-op (upstream)
        }
      });

      ondataRef.current = (data) => {
        totalBytesLoaded.current += data.byteLength;

        if (sb?.updating || bufLen > 0) {
          const b = new Uint8Array(data);
          buf.set(b, bufLen);
          bufLen += b.byteLength;
        } else {
          try {
            sb?.appendBuffer(data);
          } catch {
            // no-op (upstream)
          }
        }
      };
    };
  };

  const getBufferedTime = (video: HTMLVideoElement | null) => {
    if (!video || video.buffered.length === 0) return 0;
    return video.buffered.end(video.buffered.length - 1) - video.currentTime;
  };

  const jumpToLive = () => {
    if (!videoRef.current) return;

    const buffered = videoRef.current.buffered;
    if (buffered.length > 0) {
      const liveEdge = buffered.end(buffered.length - 1);
      videoRef.current.currentTime = liveEdge - 0.75;
      lastJumpTimeRef.current = Date.now();
    }
  };

  const calculateAdaptiveBufferThreshold = () => {
    const filledEntries = bufferTimes.current.length;
    const sum = bufferTimes.current.reduce((a, b) => a + b, 0);
    const averageBufferTime = filledEntries ? sum / filledEntries : 0;
    return averageBufferTime * (isSafariOrIOS() ? 3 : 1.5);
  };

  const calculateAdaptivePlaybackRate = (
    bufferTime: number,
    bufferThreshold: number,
  ) => {
    const alpha = 0.2; // aggressiveness of playback rate increase
    const beta = 0.5; // steepness of exponential growth

    // don't adjust playback rate if we're close enough to live
    // or if we just started streaming
    if (
      ((bufferTime <= bufferThreshold && bufferThreshold < 3) ||
        bufferTime < 3) &&
      bufferTimes.current.length <= MAX_BUFFER_ENTRIES
    ) {
      return 1;
    }
    const rate = 1 + alpha * Math.exp(beta * bufferTime - bufferThreshold);
    return Math.min(rate, 2);
  };

  const onProgress = useCallback(() => {
    const bufferTime = getBufferedTime(videoRef.current);

    if (
      videoRef.current &&
      (videoRef.current.playbackRate === 1 || bufferTime < 3)
    ) {
      if (bufferTimes.current.length < MAX_BUFFER_ENTRIES) {
        bufferTimes.current.push(bufferTime);
      } else {
        bufferTimes.current[bufferIndex.current] = bufferTime;
        bufferIndex.current = (bufferIndex.current + 1) % MAX_BUFFER_ENTRIES;
      }
    }

    const bufferThreshold = calculateAdaptiveBufferThreshold();

    // > 3 s buffered but still not playing may be a codec issue; mark as
    // playing so the error handlers below can fire
    if (!isPlaying && playbackEnabled && bufferTime > 3) {
      setIsPlaying(true);
      lastJumpTimeRef.current = Date.now();
      onPlaying?.();
    }

    // more than 10 s of buffer means the browser is not playing correctly
    if (
      isPlaying &&
      playbackEnabled &&
      (bufferThreshold > 10 || bufferTime > 10)
    ) {
      onDisconnect();
      handleError(
        "stalled",
        "Buffer time (10 seconds) exceeded, browser may not be playing media correctly.",
      );
    }

    const playbackRate = calculateAdaptivePlaybackRate(
      bufferTime,
      bufferThreshold,
    );

    // Above the rolling threshold or > 3 s buffered while playing: drifted
    // from live
    if (videoRef.current && isPlaying && playbackEnabled) {
      if (
        isSafariOrIOS() &&
        bufferTime > 3 &&
        Date.now() - lastJumpTimeRef.current > BUFFERING_COOLDOWN_TIMEOUT
      ) {
        // Changing playback rate re-buffers on WebKit, so jump instead
        jumpToLive();
      } else if (videoRef.current.playbackRate !== playbackRate) {
        videoRef.current.playbackRate = playbackRate;
      }
    }

    if (onError != undefined) {
      if (videoRef.current?.paused) {
        return;
      }

      if (bufferTimeout) {
        clearTimeout(bufferTimeout);
        setBufferTimeout(undefined);
      }

      const timeoutDuration =
        bufferTime == 0 ? fallbackTimeout * 2 * 1000 : fallbackTimeout * 1000;
      setBufferTimeout(
        setTimeout(() => {
          if (
            document.visibilityState === "visible" &&
            wsRef.current != null &&
            videoRef.current
          ) {
            onDisconnect();
            handleError(
              "stalled",
              `Media playback has stalled after ${timeoutDuration / 1000} seconds due to insufficient buffering or a network interruption.`,
            );
          }
        }, timeoutDuration),
      );
    }
  }, [
    bufferTimeout,
    isPlaying,
    onDisconnect,
    handleError,
    onError,
    onPlaying,
    playbackEnabled,
    fallbackTimeout,
  ]);

  useEffect(() => {
    if (!playbackEnabled) {
      return;
    }

    onConnect();

    return () => {
      onDisconnect();
    };
    // we know that these deps are correct (upstream)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playbackEnabled]);

  // check visibility

  useEffect(() => {
    if (!playbackEnabled || !visibilityCheck) {
      return;
    }

    if (!("hidden" in document)) {
      return;
    }

    const listener = () => {
      if (document.hidden) {
        onDisconnect();
      } else if (videoRef.current?.isConnected) {
        onConnect();
      }
    };

    if (!playInBackground) {
      document.addEventListener("visibilitychange", listener);
    }

    return () => {
      if (!playInBackground) {
        document.removeEventListener("visibilitychange", listener);
      }
    };
  }, [
    playbackEnabled,
    visibilityCheck,
    playInBackground,
    onConnect,
    onDisconnect,
  ]);

  // control pip

  useEffect(() => {
    if (!videoRef.current || !pip) {
      return;
    }

    videoRef.current.requestPictureInPicture().catch(() => {});
  }, [pip]);

  // control volume

  useEffect(() => {
    if (!videoRef.current || volume == undefined) {
      return;
    }

    videoRef.current.volume = volume;
  }, [volume]);

  // ensure we disconnect for slower connections

  useEffect(() => {
    if (wsRef.current?.readyState === WebSocket.OPEN && !playbackEnabled) {
      if (bufferTimeout) {
        clearTimeout(bufferTimeout);
        setBufferTimeout(undefined);
      }

      setTimeout(() => {
        if (!playbackEnabled) onDisconnect();
      }, 10000);
    }
    // we know that these deps are correct (upstream)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playbackEnabled]);

  // stats

  useEffect(() => {
    const video = videoRef.current;
    let lastLoadedBytes = totalBytesLoaded.current;
    let lastTimestamp = Date.now();

    if (!getStats) return;

    const updateStats = () => {
      if (video) {
        const now = Date.now();
        const bytesLoaded = totalBytesLoaded.current;
        const timeElapsed = (now - lastTimestamp) / 1000; // seconds
        const bandwidth = (bytesLoaded - lastLoadedBytes) / timeElapsed / 1000; // kBps

        lastLoadedBytes = bytesLoaded;
        lastTimestamp = now;

        const latency =
          video.seekable.length > 0
            ? Math.max(
                0,
                video.seekable.end(video.seekable.length - 1) -
                  video.currentTime,
              )
            : 0;

        const { totalVideoFrames, droppedVideoFrames } =
          video.getVideoPlaybackQuality();
        const droppedFrameRate = totalVideoFrames
          ? (droppedVideoFrames / totalVideoFrames) * 100
          : 0;

        setStats?.({
          streamType: "MSE",
          bandwidth,
          latency,
          totalFrames: totalVideoFrames,
          droppedFrames: droppedVideoFrames || undefined,
          decodedFrames: totalVideoFrames - droppedVideoFrames,
          droppedFrameRate,
        });
      }
    };

    const interval = setInterval(updateStats, 1000);

    return () => {
      clearInterval(interval);
      setStats?.({
        streamType: "-",
        bandwidth: 0,
        latency: undefined,
        totalFrames: 0,
        droppedFrames: undefined,
        decodedFrames: 0,
        droppedFrameRate: 0,
      });
    };
  }, [setStats, getStats]);

  return (
    <video
      ref={setVideoRef}
      className={className ? `${styles.video} ${className}` : styles.video}
      playsInline
      preload="auto"
      onLoadedData={() => {
        errorCountRef.current = 0;
        handleLoadedMetadata();
        onPlaying?.();
        statusRef.current?.("playing");
        setIsPlaying(true);
        lastJumpTimeRef.current = Date.now();
      }}
      muted={!audioEnabled}
      onPause={handlePause}
      onProgress={onProgress}
      onError={(e) => {
        const code = e.currentTarget.error?.code;

        if (code == MediaError.MEDIA_ERR_NETWORK) {
          if (wsRef.current) {
            onDisconnect();
          }
          handleError("startup", "Browser reported a network error.");
        }

        if (code == MediaError.MEDIA_ERR_DECODE && isSafariOrIOS()) {
          if (wsRef.current) {
            onDisconnect();
          }
          handleError("mse-decode", "Safari reported decoding errors.");
        }

        const nextErrorCount = errorCountRef.current + 1;
        errorCountRef.current = nextErrorCount;

        if (wsRef.current) {
          onDisconnect();
          if (nextErrorCount >= 3) {
            // too many mse errors, the caller should fall back
            handleError(
              "startup",
              `Max error count ${nextErrorCount} exceeded.`,
            );
          } else {
            // Clear the intentional disconnect flag set by onDisconnect so reconnect proceeds.
            intentionalDisconnectRef.current = false;
            reconnect(5000);
          }
        }
      }}
    />
  );
}

export default MsePlayer;
