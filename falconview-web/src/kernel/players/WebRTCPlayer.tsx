/**
 * Kernel copy, taken over from the classic web UI.
 * @upstream web/src/components/player/WebRTCPlayer.tsx@6d19ca21fae234e3e564707b24dd5158e3c99716
 *
 * go2rtc WebRTC signaling over WebSocket: recvonly video and audio
 * transceivers (plus optional microphone), trickle ICE in both directions,
 * offer and answer exchange, a 5 s first-frame timeout, a 3 s stall watchdog
 * and inbound-rtp stats. Removed: Tailwind classes and console logging
 * (errors are passed to onError with a description instead).
 * Changed: a peer connection that resolves after unmount is closed instead
 * of leaking (StrictMode double mount), rejected signaling promises are
 * reported, and stats polling restarts per peer connection. The first-frame
 * timeout is a prop, for transcoded streams that take longer to start.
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
import styles from "./Player.module.css";
import { useForwardedRef } from "./refs";
import type {
  PlayerErrorHandler,
  PlayerStatsType,
  PlayerStatus,
} from "./types";

const FIRST_FRAME_TIMEOUT_MS = 5000;
const STALL_TIMEOUT_MS = 3000;

export type WebRtcPlayerProps = {
  className?: string;
  /** go2rtc stream name, sent as ?src= */
  camera: string;
  playbackEnabled?: boolean;
  audioEnabled?: boolean;
  volume?: number;
  microphoneEnabled?: boolean;
  /** iOS cannot fullscreen a div, so the video element shows controls. */
  iOSCompatFullScreen?: boolean;
  pip?: boolean;
  getStats?: boolean;
  /** How long to wait for the first frame before reporting "stalled". */
  firstFrameTimeoutMs?: number;
  /** Receives the underlying <video> element. */
  videoRef?: Ref<HTMLVideoElement>;
  setStats?: (stats: PlayerStatsType) => void;
  onPlaying?: () => void;
  onStatusChange?: (status: PlayerStatus) => void;
  onError?: PlayerErrorHandler;
};

async function getMediaTracks(
  media: string,
  constraints: MediaStreamConstraints,
): Promise<MediaStreamTrack[]> {
  try {
    const stream =
      media === "user"
        ? await navigator.mediaDevices.getUserMedia(constraints)
        : await navigator.mediaDevices.getDisplayMedia(constraints);
    return stream.getTracks();
  } catch {
    return [];
  }
}

export function WebRtcPlayer({
  className,
  camera,
  playbackEnabled = true,
  audioEnabled = false,
  volume,
  microphoneEnabled = false,
  iOSCompatFullScreen = false,
  pip = false,
  getStats = false,
  firstFrameTimeoutMs = FIRST_FRAME_TIMEOUT_MS,
  videoRef: externalVideoRef,
  setStats,
  onPlaying,
  onStatusChange,
  onError,
}: WebRtcPlayerProps) {
  const wsURL = useMemo(
    () =>
      `${getWsBaseUrl()}live/webrtc/api/ws?src=${encodeURIComponent(camera)}`,
    [camera],
  );

  const statusRef = useRef(onStatusChange);
  useEffect(() => {
    statusRef.current = onStatusChange;
  }, [onStatusChange]);

  const handleError = useCallback(
    (
      error: Parameters<PlayerErrorHandler>[0],
      description: string = "Unknown error",
    ) => {
      statusRef.current?.("error");
      onError?.(error, description);
    },
    [onError],
  );

  const pcRef = useRef<RTCPeerConnection | undefined>(undefined);
  const wsRef = useRef<WebSocket | null>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const setVideoRef = useForwardedRef(videoRef, externalVideoRef);
  const [bufferTimeout, setBufferTimeout] =
    useState<ReturnType<typeof setTimeout>>();
  const videoLoadTimeoutRef = useRef<ReturnType<typeof setTimeout>>(undefined);
  // pcRef is not state, so stats polling keys off this counter instead
  const [peerGeneration, setPeerGeneration] = useState(0);

  const createPeerConnection = useCallback(async (media: string) => {
    if (!videoRef.current) {
      return;
    }

    const pc = new RTCPeerConnection({
      bundlePolicy: "max-bundle",
      iceServers: [{ urls: "stun:stun.l.google.com:19302" }],
    });

    const localTracks: MediaStreamTrack[] = [];

    if (/camera|microphone/.test(media)) {
      const tracks = await getMediaTracks("user", {
        video: media.indexOf("camera") >= 0,
        audio: media.indexOf("microphone") >= 0,
      });
      tracks.forEach((track) => {
        pc.addTransceiver(track, { direction: "sendonly" });
        if (track.kind === "video") localTracks.push(track);
      });
    }

    if (media.indexOf("display") >= 0) {
      const tracks = await getMediaTracks("display", {
        video: true,
        audio: media.indexOf("speaker") >= 0,
      });
      tracks.forEach((track) => {
        pc.addTransceiver(track, { direction: "sendonly" });
        if (track.kind === "video") localTracks.push(track);
      });
    }

    if (/video|audio/.test(media)) {
      const tracks = ["video", "audio"]
        .filter((kind) => media.indexOf(kind) >= 0)
        .map(
          (kind) =>
            pc.addTransceiver(kind, { direction: "recvonly" }).receiver.track,
        );
      localTracks.push(...tracks);
    }

    if (videoRef.current) {
      videoRef.current.srcObject = new MediaStream(localTracks);
    }
    return pc;
  }, []);

  const connect = useCallback(
    async (
      aPc: Promise<RTCPeerConnection | undefined>,
      isStale: () => boolean,
    ) => {
      const pc = await aPc;
      if (!pc) {
        return;
      }
      if (isStale()) {
        pc.close();
        return;
      }

      pcRef.current = pc;
      setPeerGeneration((g) => g + 1);
      statusRef.current?.("connecting");
      wsRef.current = new WebSocket(wsURL);
      const ws = wsRef.current;

      ws.addEventListener("open", () => {
        pc.addEventListener("icecandidate", (ev) => {
          if (!ev.candidate) return;
          const msg = {
            type: "webrtc/candidate",
            value: ev.candidate.candidate,
          };
          ws.send(JSON.stringify(msg));
        });

        pc.createOffer()
          .then((offer) => pc.setLocalDescription(offer))
          .then(() => {
            const msg = {
              type: "webrtc/offer",
              value: pc.localDescription?.sdp,
            };
            ws.send(JSON.stringify(msg));
          })
          .catch(() => {
            handleError("startup", "Failed to create the WebRTC offer.");
          });
      });

      ws.addEventListener("message", (ev) => {
        const msg = JSON.parse(ev.data);
        if (msg.type === "webrtc/candidate") {
          pc.addIceCandidate({ candidate: msg.value, sdpMid: "0" }).catch(
            () => {},
          );
        } else if (msg.type === "webrtc/answer") {
          pc.setRemoteDescription({
            type: "answer",
            sdp: msg.value,
          }).catch(() => {
            handleError("startup", "go2rtc returned an unusable SDP answer.");
          });
        }
      });
    },
    [wsURL, handleError],
  );

  useEffect(() => {
    if (!videoRef.current) {
      return;
    }

    if (!playbackEnabled) {
      return;
    }

    let stale = false;
    const aPc = createPeerConnection(
      microphoneEnabled ? "video+audio+microphone" : "video+audio",
    );
    connect(aPc, () => stale);

    return () => {
      stale = true;
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
      if (pcRef.current) {
        pcRef.current.close();
        pcRef.current = undefined;
      }
    };
  }, [
    camera,
    connect,
    createPeerConnection,
    playbackEnabled,
    microphoneEnabled,
  ]);

  // ios compat

  const [iOSCompatControls, setiOSCompatControls] = useState(false);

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

  useEffect(() => {
    videoLoadTimeoutRef.current = setTimeout(() => {
      handleError("stalled", "WebRTC connection timed out.");
    }, firstFrameTimeoutMs);

    return () => {
      if (videoLoadTimeoutRef.current) {
        clearTimeout(videoLoadTimeoutRef.current);
      }
    };
    // only armed once per mount (upstream)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(
    () => () => {
      if (bufferTimeout) clearTimeout(bufferTimeout);
    },
    [bufferTimeout],
  );

  const handleLoadedData = () => {
    if (videoLoadTimeoutRef.current) {
      clearTimeout(videoLoadTimeoutRef.current);
    }
    statusRef.current?.("playing");
    onPlaying?.();
  };

  // stats

  useEffect(() => {
    if (!pcRef.current || !getStats) return;

    let lastBytesReceived = 0;
    let lastTimestamp = 0;

    const interval = setInterval(async () => {
      if (pcRef.current && videoRef.current && !videoRef.current.paused) {
        const report = await pcRef.current.getStats();
        let bytesReceived = 0;
        let timestamp = 0;
        let roundTripTime = 0;
        let framesReceived = 0;
        let framesDropped = 0;
        let framesDecoded = 0;

        report.forEach((stat) => {
          if (stat.type === "inbound-rtp" && stat.kind === "video") {
            bytesReceived = stat.bytesReceived;
            timestamp = stat.timestamp;
            framesReceived = stat.framesReceived;
            framesDropped = stat.framesDropped;
            framesDecoded = stat.framesDecoded;
          }
          if (stat.type === "candidate-pair" && stat.state === "succeeded") {
            roundTripTime = stat.currentRoundTripTime;
          }
        });

        const timeDiff = (timestamp - lastTimestamp) / 1000; // seconds
        const bitrate =
          timeDiff > 0
            ? (bytesReceived - lastBytesReceived) / timeDiff / 1000
            : 0; // kBps

        setStats?.({
          streamType: "WebRTC",
          bandwidth: Math.round(bitrate),
          latency: roundTripTime,
          totalFrames: framesReceived,
          droppedFrames: framesDropped,
          decodedFrames: framesDecoded,
          droppedFrameRate:
            framesReceived > 0 ? (framesDropped / framesReceived) * 100 : 0,
        });

        lastBytesReceived = bytesReceived;
        lastTimestamp = timestamp;
      }
    }, 1000);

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
  }, [peerGeneration, getStats, setStats]);

  return (
    <video
      ref={setVideoRef}
      className={className ? `${styles.video} ${className}` : styles.video}
      controls={iOSCompatControls}
      autoPlay
      playsInline
      muted={!audioEnabled}
      onLoadedData={handleLoadedData}
      onProgress={
        onError != undefined
          ? () => {
              if (videoRef.current?.paused) {
                return;
              }

              if (bufferTimeout) {
                clearTimeout(bufferTimeout);
                setBufferTimeout(undefined);
              }

              setBufferTimeout(
                setTimeout(() => {
                  if (
                    document.visibilityState === "visible" &&
                    pcRef.current != undefined
                  ) {
                    handleError(
                      "stalled",
                      "Media playback has stalled after 3 seconds due to insufficient buffering or a network interruption.",
                    );
                  }
                }, STALL_TIMEOUT_MS),
              );
            }
          : undefined
      }
      onClick={
        iOSCompatFullScreen
          ? () => setiOSCompatControls(!iOSCompatControls)
          : undefined
      }
      onError={(e) => {
        if (e.currentTarget.error?.code == MediaError.MEDIA_ERR_NETWORK) {
          handleError("startup", "Browser reported a network error.");
        }
      }}
    />
  );
}

export default WebRtcPlayer;
