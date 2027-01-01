"""Tests for the thread that reads the frames of a camera from ffmpeg."""

import io
import queue
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from frigate.video.ffmpeg import capture_frames

FRAME_SHAPE = (4, 4)
FRAME_SIZE = FRAME_SHAPE[0] * FRAME_SHAPE[1]


class TestCaptureFrames(unittest.TestCase):
    def setUp(self) -> None:
        self.config: Any = SimpleNamespace(name="front", enabled=True)
        self.frame_queue: queue.Queue = queue.Queue()

    def _capture(self, frames: int, frame_queue: Any = None) -> None:
        """Run the capture loop for an ffmpeg that exits after some frames."""
        ffmpeg = MagicMock()
        ffmpeg.stdout = io.BytesIO(bytes(FRAME_SIZE * frames))
        ffmpeg.poll.return_value = 1
        frame_manager = MagicMock()
        frame_manager.write.side_effect = lambda _: memoryview(bytearray(FRAME_SIZE))
        stop_event = MagicMock()
        stop_event.is_set.return_value = False

        capture_frames(
            ffmpeg,
            self.config,
            10,
            0,
            FRAME_SHAPE,
            frame_manager,
            frame_queue or self.frame_queue,
            SimpleNamespace(value=0.0),  # type: ignore[arg-type]
            SimpleNamespace(value=0.0),  # type: ignore[arg-type]
            SimpleNamespace(value=0.0),  # type: ignore[arg-type]
            stop_event,
        )

    def test_opens_no_zmq_socket(self):
        # The loop runs again after every ffmpeg restart, and the main process
        # keeps what a closed config subscriber leaves behind
        with patch("zmq.Context") as context:
            for _ in range(3):
                self._capture(frames=2)

        context.assert_not_called()
        self.assertEqual(self.frame_queue.qsize(), 6)

    def test_reads_nothing_while_the_camera_is_disabled(self):
        self.config.enabled = False

        self._capture(frames=2)

        self.assertTrue(self.frame_queue.empty())

    def test_stops_when_the_watchdog_disables_the_camera(self):
        frame_queue = MagicMock()

        def disable(*_: Any) -> None:
            self.config.enabled = False

        frame_queue.put.side_effect = disable

        self._capture(frames=5, frame_queue=frame_queue)

        frame_queue.put.assert_called_once()


if __name__ == "__main__":
    unittest.main()
