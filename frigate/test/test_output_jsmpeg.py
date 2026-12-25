"""Tests for the jsmpeg encoder that only runs while somebody watches."""

import threading
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from frigate.output import camera as camera_module
from frigate.output.camera import IDLE_STOP_SECONDS, JsmpegCamera


class TestJsmpegCamera(unittest.TestCase):
    def setUp(self) -> None:
        self.now = 1000.0
        self.stop_event = threading.Event()
        self.converters: list[MagicMock] = []
        self.converter_args: list[tuple[Any, ...]] = []

        def make_converter(*args: Any) -> MagicMock:
            converter = MagicMock()
            converter.is_alive.return_value = False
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
        self.converters[0].join.assert_not_called()
        # the camera itself goes on
        self.assertFalse(self.stop_event.is_set())

        self.camera.write_frame(b"new")

        self.assertEqual(len(self.converters), 2)
        self.assertFalse(self._run_stop_event(1).is_set())
        self.assertIsNot(self.camera.input, old_queue)
        self.assertEqual(self.camera.input.get_nowait(), b"new")

    def test_stop_ends_a_running_encoder(self) -> None:
        self.camera.write_frame(b"frame")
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


if __name__ == "__main__":
    unittest.main()
