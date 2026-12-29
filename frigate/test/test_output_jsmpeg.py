"""Tests for the jsmpeg encoder that only runs while somebody watches."""

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from frigate.config.auth import AuthConfig
from frigate.output import camera as camera_module
from frigate.output import output as output_module
from frigate.output.camera import (
    IDLE_STOP_SECONDS,
    RESTART_SECONDS,
    FFMpegConverter,
    JsmpegCamera,
)
from frigate.output.output import OutputProcess
from frigate.output.ws_auth import ws_has_camera_access

FRAME = b"0" * (640 * 540)


class TestJsmpegCamera(unittest.TestCase):
    def setUp(self) -> None:
        self.now = 1000.0
        self.stop_event = threading.Event()
        self.converters: list[MagicMock] = []
        self.converter_args: list[tuple[Any, ...]] = []

        def make_converter(*args: Any) -> MagicMock:
            converter = MagicMock()
            converter.is_alive.return_value = True
            converter.process.poll.return_value = 0
            self.converters.append(converter)
            self.converter_args.append(args)
            return converter

        for target in (
            patch.object(camera_module, "FFMpegConverter", side_effect=make_converter),
            patch.object(camera_module, "BroadcastThread"),
            patch.object(camera_module.time, "monotonic", side_effect=lambda: self.now),
        ):
            target.start()
            self.addCleanup(target.stop)

        config = SimpleNamespace(
            name="front",
            ffmpeg=MagicMock(),
            frame_shape=(360, 640),
            detect=SimpleNamespace(fps=2),
            live=SimpleNamespace(height=720, quality=8),
        )
        self.camera = JsmpegCamera(
            config,  # type: ignore[arg-type]
            MagicMock(),
            self.stop_event,
            MagicMock(),
        )

    def _run_stop_event(self, index: int) -> threading.Event:
        event: threading.Event = self.converter_args[index][3]
        return event

    def test_no_encoder_until_a_frame_is_written(self) -> None:
        self.camera.stop_if_idle()
        self.assertEqual(self.converters, [])

        self.camera.write_frame(b"frame")

        self.assertEqual(len(self.converters), 1)
        self.converters[0].start.assert_called_once_with()
        # name, ffmpeg, queue, event, input size, output size, quality
        self.assertEqual(self.converter_args[0][4:], (640, 360, 1280, 720, 8))
        self.assertEqual(self.camera.input.get_nowait(), b"frame")

    def test_encoder_is_kept_while_frames_are_written(self) -> None:
        for _ in range(5):
            self.camera.write_frame(b"frame")
            self.now += IDLE_STOP_SECONDS - 1
            self.camera.stop_if_idle()

        self.assertEqual(len(self.converters), 1)
        self.assertFalse(self._run_stop_event(0).is_set())

    def test_idle_encoder_stops_without_waiting_and_starts_again(self) -> None:
        self.camera.write_frame(b"old")
        old_queue = self.camera.input
        self.now += IDLE_STOP_SECONDS
        self.camera.stop_if_idle()

        self.assertTrue(self._run_stop_event(0).is_set())
        self.converters[0].process.kill.assert_called_once_with()
        self.converters[0].join.assert_not_called()
        # closing stdin could wait for a blocked write
        self.converters[0].terminate.assert_not_called()
        # the camera itself goes on
        self.assertFalse(self.stop_event.is_set())

        self.camera.write_frame(b"new")

        self.assertEqual(len(self.converters), 2)
        self.assertFalse(self._run_stop_event(1).is_set())
        self.assertIsNot(self.camera.input, old_queue)
        self.assertEqual(self.camera.input.get_nowait(), b"new")

    def test_failed_encoder_is_started_again_while_watched(self) -> None:
        self.camera.write_frame(b"frame")
        self.converters[0].is_alive.return_value = False

        self.now += RESTART_SECONDS - 1
        self.camera.write_frame(b"frame")
        self.assertEqual(len(self.converters), 1)

        self.now += 1
        self.camera.write_frame(b"frame")
        self.assertEqual(len(self.converters), 2)
        self.assertTrue(self._run_stop_event(0).is_set())
        self.assertFalse(self._run_stop_event(1).is_set())

    def test_stop_ends_a_running_encoder(self) -> None:
        self.camera.write_frame(b"frame")
        self.converters[0].is_alive.return_value = False
        self.camera.stop()

        self.assertTrue(self._run_stop_event(0).is_set())
        self.converters[0].terminate.assert_called_once_with()

    def test_stop_without_an_encoder(self) -> None:
        self.camera.stop()
        self.assertEqual(self.converters, [])

    def test_no_encoder_after_the_camera_stopped(self) -> None:
        self.stop_event.set()
        self.camera.write_frame(b"frame")
        self.assertEqual(self.converters, [])


class TestJsmpegProcess(unittest.TestCase):
    """The threads and the process of an encoder, with a stand-in for ffmpeg."""

    def _camera(self, script: str) -> JsmpegCamera:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        ffmpeg = Path(directory.name) / "ffmpeg"
        ffmpeg.write_text(f"#!{sys.executable}\n{script}\n")
        ffmpeg.chmod(0o755)
        config = SimpleNamespace(
            name="front",
            ffmpeg=SimpleNamespace(ffmpeg_path=str(ffmpeg)),
            frame_shape=(360, 640),
            detect=SimpleNamespace(fps=5),
            live=SimpleNamespace(height=720, quality=8),
        )
        return JsmpegCamera(
            config,  # type: ignore[arg-type]
            MagicMock(),
            threading.Event(),
            MagicMock(),
        )

    def _run(self, camera: JsmpegCamera) -> tuple[FFMpegConverter, threading.Thread]:
        assert camera.converter is not None and camera.broadcaster is not None
        converter = camera.converter
        self.addCleanup(converter.process.kill)
        return converter, camera.broadcaster

    def _assert_cleaned_up(
        self, converter: FFMpegConverter, broadcaster: threading.Thread
    ) -> None:
        converter.join(timeout=10)
        broadcaster.join(timeout=10)
        self.assertFalse(converter.is_alive())
        self.assertFalse(broadcaster.is_alive())
        # set once the process was waited for
        self.assertIsNotNone(converter.process.returncode)

    def test_idle_stop_ends_a_stuck_process(self) -> None:
        # ignores SIGTERM and never reads, so the write of a frame blocks
        camera = self._camera(
            "import signal, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "print('ready', flush=True)\n"
            "time.sleep(60)"
        )
        camera.write_frame(FRAME)
        converter, broadcaster = self._run(camera)
        deadline = time.monotonic() + 5

        while converter.input_queue.qsize() and time.monotonic() < deadline:
            time.sleep(0.01)

        time.sleep(0.5)
        camera._last_write -= IDLE_STOP_SECONDS
        started = time.monotonic()
        camera.stop_if_idle()

        self.assertLess(time.monotonic() - started, 1)
        self._assert_cleaned_up(converter, broadcaster)

    def test_process_that_fails_is_cleaned_up(self) -> None:
        camera = self._camera("raise SystemExit(1)")
        camera.write_frame(FRAME)
        converter, broadcaster = self._run(camera)

        self._assert_cleaned_up(converter, broadcaster)

    def test_stop_during_a_write_is_cleaned_up(self) -> None:
        camera = self._camera("import time\ntime.sleep(60)")
        camera.write_frame(FRAME)
        converter, broadcaster = self._run(camera)
        camera.stop()

        self._assert_cleaned_up(converter, broadcaster)


class TestOutputLoop(unittest.TestCase):
    def test_idle_encoders_are_checked_without_detections(self) -> None:
        stop_event = threading.Event()
        jsmpeg = MagicMock()
        jsmpeg.stop_if_idle.side_effect = stop_event.set
        config = MagicMock()
        config.cameras = {"front": MagicMock(enabled_in_config=True)}
        config.birdseye.enabled = False
        output = OutputProcess(config, stop_event)  # type: ignore[arg-type]
        clock = iter(range(0, 100000, 3))
        polls = iter([(None, None)] * 50)

        def poll(timeout: float | None = None) -> tuple[None, None] | None:
            # the loop after the main one ends with None
            result = None if stop_event.is_set() else next(polls, None)

            if result is None:
                stop_event.set()

            return result

        with (
            patch.multiple(
                output_module,
                make_server=MagicMock(),
                CameraConfigUpdateSubscriber=MagicMock(),
                LoggerConfigSubscriber=MagicMock(),
                SharedMemoryFrameManager=MagicMock(),
                PreviewRecorder=MagicMock(),
                move_preview_frames=MagicMock(),
                check_disabled_camera_update=MagicMock(),
                JsmpegCamera=MagicMock(return_value=jsmpeg),
            ),
            patch.object(output_module, "DetectionSubscriber") as subscriber,
            patch.object(output_module, "ConfigSubscriber") as config_subscriber,
            patch.object(output_module, "datetime") as fake_datetime,
            patch.object(output, "pre_run_setup"),
        ):
            subscriber.return_value.check_for_update.side_effect = poll
            config_subscriber.return_value.check_for_update.return_value = (None, None)
            fake_datetime.datetime.now.return_value.timestamp.side_effect = lambda: (
                next(clock)
            )
            output.run()

        jsmpeg.stop_if_idle.assert_called_once_with()


class TestAuthUpdate(unittest.TestCase):
    def setUp(self) -> None:
        self.config = SimpleNamespace(
            auth=AuthConfig(roles={"house": ["front", "garage"]}),
            cameras={"front": None, "garage": None},
            proxy=SimpleNamespace(separator=","),
        )
        self.output = OutputProcess(self.config, threading.Event())  # type: ignore[arg-type]
        self.ws = SimpleNamespace(environ={"HTTP_REMOTE_ROLE": "house"})

    def _update(self, *payloads: Any) -> None:
        subscriber = MagicMock()
        subscriber.check_for_update.side_effect = [
            *(("config/auth", payload) for payload in payloads),
            (None, None),
        ]
        self.output.check_auth_update(subscriber)

    def _has_access(self, camera: str) -> bool:
        return ws_has_camera_access(self.ws, camera, self.config)  # type: ignore[arg-type]

    def test_a_camera_removed_from_a_role_can_no_longer_be_watched(self) -> None:
        self.assertTrue(self._has_access("garage"))

        # a change to a user is sent without a config
        self._update(None, AuthConfig(roles={"house": ["front"]}), None)

        self.assertTrue(self._has_access("front"))
        self.assertFalse(self._has_access("garage"))

    def test_a_removed_role_loses_access(self) -> None:
        self._update(AuthConfig(roles={}))

        self.assertFalse(self._has_access("front"))


if __name__ == "__main__":
    unittest.main()
