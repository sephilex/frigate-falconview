"""Handle outputting individual cameras via jsmpeg."""

import logging
import queue
import subprocess as sp
import threading
import time
from multiprocessing.synchronize import Event as MpEvent
from typing import Any

from frigate.config import CameraConfig, FfmpegConfig, FrigateConfig
from frigate.output.ws_auth import ws_has_camera_access

logger = logging.getLogger(__name__)

# keeps the encoder through a page reload or a short network interruption
IDLE_STOP_SECONDS = 30.0
# an encoder that keeps failing is not started more often than this
RESTART_SECONDS = 10.0


class FFMpegConverter(threading.Thread):
    def __init__(
        self,
        camera: str,
        ffmpeg: FfmpegConfig,
        input_queue: queue.Queue,
        stop_event: MpEvent | threading.Event,
        in_width: int,
        in_height: int,
        out_width: int,
        out_height: int,
        quality: int,
    ):
        super().__init__(name=f"{camera}_output_converter")
        self.camera = camera
        self.input_queue = input_queue
        self.stop_event = stop_event

        ffmpeg_cmd = [
            ffmpeg.ffmpeg_path,
            "-threads",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "yuv420p",
            "-video_size",
            f"{in_width}x{in_height}",
            "-i",
            "pipe:",
            "-threads",
            "1",
            "-f",
            "mpegts",
            "-s",
            f"{out_width}x{out_height}",
            "-codec:v",
            "mpeg1video",
            "-q",
            f"{quality}",
            "-bf",
            "0",
            "pipe:",
        ]

        self.process = sp.Popen(
            ffmpeg_cmd,
            stdout=sp.PIPE,
            stderr=sp.DEVNULL,
            stdin=sp.PIPE,
            start_new_session=True,
        )

    def __write(self, b: bytes) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(b)

    def read(self, length: int) -> Any:
        try:
            return self.process.stdout.read1(length)  # type: ignore[union-attr]
        except ValueError:
            return False

    def terminate(self) -> None:
        """Terminate the ffmpeg process and close stdin to unblock writers."""
        try:
            self.process.terminate()
        except (ProcessLookupError, OSError):
            pass

        if self.process.stdin is not None and not self.process.stdin.closed:
            try:
                self.process.stdin.close()
            except (OSError, ValueError):
                pass

    def exit(self) -> None:
        self.process.terminate()

        try:
            self.process.communicate(timeout=30)
        except sp.TimeoutExpired:
            self.process.kill()
            self.process.communicate()
        except ValueError:
            # terminate() has closed stdin, which communicate() does not accept
            try:
                self.process.wait(timeout=30)
            except sp.TimeoutExpired:
                self.process.kill()
                self.process.wait()

    def run(self) -> None:
        try:
            while not self.stop_event.is_set():
                try:
                    frame = self.input_queue.get(True, timeout=1)
                except queue.Empty:
                    continue

                try:
                    self.__write(frame)
                except (OSError, ValueError):
                    # expected when the process was stopped during the write
                    if not self.stop_event.is_set():
                        logger.warning(
                            "The jsmpeg encoder of %s ended unexpectedly", self.camera
                        )
                    break
        finally:
            self.exit()


class BroadcastThread(threading.Thread):
    def __init__(
        self,
        camera: str,
        converter: FFMpegConverter,
        websocket_server: Any,
        stop_event: MpEvent | threading.Event,
        config: FrigateConfig,
    ):
        super().__init__()
        self.camera = camera
        self.converter = converter
        self.websocket_server = websocket_server
        self.stop_event = stop_event
        self.config = config

    def run(self) -> None:
        while not self.stop_event.is_set():
            buf = self.converter.read(65536)
            if buf:
                manager = self.websocket_server.manager
                with manager.lock:
                    websockets = manager.websockets.copy()
                    ws_iter = iter(websockets.values())

                for ws in ws_iter:
                    if (
                        not ws.terminated
                        and ws.environ["PATH_INFO"] == f"/{self.camera}"
                        and ws_has_camera_access(ws, self.camera, self.config)
                    ):
                        try:
                            ws.send(buf, binary=True)
                        except ValueError:
                            pass
                        except (BrokenPipeError, ConnectionResetError) as e:
                            logger.debug(f"Websocket unexpectedly closed {e}")
            elif self.converter.process.poll() is not None:
                break


class JsmpegCamera:
    """The jsmpeg stream of a camera, encoded only while somebody watches."""

    def __init__(
        self,
        config: CameraConfig,
        frigate_config: FrigateConfig,
        stop_event: MpEvent | threading.Event,
        websocket_server: Any,
    ) -> None:
        self.config = config
        self.frigate_config = frigate_config
        self.stop_event = stop_event
        self.websocket_server = websocket_server
        self.input: queue.Queue[bytes] = queue.Queue(maxsize=config.detect.fps)
        self.converter: FFMpegConverter | None = None
        self.broadcaster: BroadcastThread | None = None
        # ends one run of the encoder, the camera can start another one later
        self._run_stop_event = threading.Event()
        self._last_write = 0.0
        self._started = 0.0

    def _start(self) -> None:
        config = self.config
        self._started = time.monotonic()
        width = int(
            config.live.height * (config.frame_shape[1] / config.frame_shape[0])
        )
        # threads of an earlier run may still be exiting, so nothing is shared
        # with them
        self._run_stop_event = threading.Event()
        self.input = queue.Queue(maxsize=config.detect.fps)
        self.converter = FFMpegConverter(
            config.name or "",
            config.ffmpeg,
            self.input,
            self._run_stop_event,
            config.frame_shape[1],
            config.frame_shape[0],
            width,
            config.live.height,
            config.live.quality,
        )
        self.broadcaster = BroadcastThread(
            config.name or "",
            self.converter,
            self.websocket_server,
            self._run_stop_event,
            self.frigate_config,
        )

        self.converter.start()
        self.broadcaster.start()

    def write_frame(self, frame_bytes: bytes) -> None:
        """Encode a frame for the viewers, starting the encoder if needed."""
        if self.stop_event.is_set():
            return

        self._last_write = time.monotonic()

        if self.converter is None:
            self._start()
        elif (
            not self.converter.is_alive()
            and self._last_write - self._started >= RESTART_SECONDS
        ):
            # the encoder failed while somebody watches
            self._end_run()
            self._start()

        try:
            self.input.put_nowait(frame_bytes)
        except queue.Full:
            # drop frames if queue is full
            pass

    def _end_run(self) -> None:
        """End the encoder without waiting, its threads clean up."""
        self._run_stop_event.set()

        if self.converter is not None:
            # A stuck process blocks the thread that writes to it, and closing
            # stdin would wait for that write. There is no output to complete.
            try:
                self.converter.process.kill()
            except OSError:
                pass

        self.converter = None
        self.broadcaster = None
        self.input = queue.Queue(maxsize=self.config.detect.fps)

    def stop_if_idle(self) -> None:
        """Stop the encoder once nobody has watched for a while."""
        if (
            self.converter is None
            or time.monotonic() - self._last_write < IDLE_STOP_SECONDS
        ):
            return

        self._end_run()

    def stop(self) -> None:
        self._run_stop_event.set()

        if self.converter is None or self.broadcaster is None:
            return

        self.converter.terminate()
        self.converter.join(timeout=5)
        self.broadcaster.join(timeout=5)

        if self.converter.is_alive() or self.converter.process.poll() is None:
            try:
                self.converter.process.kill()
            except (ProcessLookupError, OSError):
                pass
            self.converter.join(timeout=2)
