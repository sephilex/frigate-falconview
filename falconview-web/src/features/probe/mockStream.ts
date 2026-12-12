/**
 * Local preview stream for checking the probe layout without a backend.
 * One canvas is drawn at 30 fps and shared by every tile through
 * captureStream(), so the video elements still decode and report playback
 * quality, but the result says nothing about live stream decoding.
 */

const WIDTH = 1280;
const HEIGHT = 720;
const FPS = 30;

type MockSource = {
  stream: MediaStream;
  release: () => void;
};

let shared: { stream: MediaStream; stop: () => void; users: number } | null =
  null;

function startCanvas(): { stream: MediaStream; stop: () => void } | null {
  const canvas = document.createElement("canvas");
  canvas.width = WIDTH;
  canvas.height = HEIGHT;
  const ctx = canvas.getContext("2d");
  if (!ctx || typeof canvas.captureStream !== "function") {
    return null;
  }

  const started = performance.now();
  const draw = () => {
    const t = (performance.now() - started) / 1000;
    const gradient = ctx.createLinearGradient(0, 0, WIDTH, HEIGHT);
    gradient.addColorStop(0, "#1b2028");
    gradient.addColorStop(1, "#2c69b3");
    ctx.fillStyle = gradient;
    ctx.fillRect(0, 0, WIDTH, HEIGHT);

    // moving bright and dark bars approximate high-contrast scene content
    const x = ((t * 240) % (WIDTH + 200)) - 200;
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(x, 0, 120, HEIGHT);
    ctx.fillStyle = "#050608";
    ctx.fillRect(WIDTH - x - 120, HEIGHT / 2, 160, HEIGHT / 2);

    ctx.fillStyle = "#e8eaed";
    ctx.font = "600 48px ui-monospace, monospace";
    ctx.fillText(t.toFixed(2), 48, 96);
  };

  draw();
  const timer = window.setInterval(draw, 1000 / FPS);
  const stream = canvas.captureStream(FPS);
  return {
    stream,
    stop: () => {
      window.clearInterval(timer);
      stream.getTracks().forEach((track) => track.stop());
    },
  };
}

/** Acquires the shared mock stream; call release() when done. */
export function acquireMockStream(): MockSource | null {
  if (!shared) {
    const started = startCanvas();
    if (!started) return null;
    shared = { ...started, users: 0 };
  }
  shared.users++;
  let released = false;
  return {
    stream: shared.stream,
    release: () => {
      if (released || !shared) return;
      released = true;
      shared.users--;
      if (shared.users <= 0) {
        shared.stop();
        shared = null;
      }
    },
  };
}
