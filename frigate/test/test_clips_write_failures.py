"""Tests that a failing clips volume never stops detection or recording.

Regression coverage for a clips disk that dropped off the bus. Every write below
the clips directory returned EIO, which ended the review and tracked object
threads and left the cameras without recordings.
"""

import builtins
import errno
import os
import queue
import tempfile
import threading
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import cv2
import numpy as np

from frigate.app import FrigateApp
from frigate.comms.detections_updater import DetectionTypeEnum
from frigate.config import FrigateConfig
from frigate.const import (
    CACHE_DIR,
    CLIPS_DIR,
    CONFIG_DIR,
    EXPORT_DIR,
    MODEL_CACHE_DIR,
    RECORD_DIR,
    THUMB_DIR,
    UPSERT_REVIEW_SEGMENT,
)
from frigate.debug_replay import cleanup_replay_cameras
from frigate.events.types import EventStateEnum
from frigate.output.output import move_preview_frames
from frigate.output.preview import FFMpegConverter, PreviewRecorder
from frigate.record.record import RecordProcess
from frigate.review.maintainer import PendingReviewSegment, ReviewSegmentMaintainer
from frigate.review.review import ReviewProcess
from frigate.review.types import SeverityEnum
from frigate.track.object_processing import TrackedObjectProcessor
from frigate.util.builtin import LogThrottle
from frigate.util.file import _log_media_error, write_media_file

CAMERA = "front_door"
PROCESSING = "frigate.track.object_processing"
WIDTH = 320
HEIGHT = 240

CONFIG = f"""
mqtt:
  enabled: False
cameras:
  {CAMERA}:
    ffmpeg:
      inputs:
        - path: rtsp://camera.example/video
          roles:
            - detect
            - record
    detect:
      width: {WIDTH}
      height: {HEIGHT}
      fps: 5
    record:
      enabled: True
    snapshots:
      enabled: True
"""


class FailingClipsTestCase(unittest.TestCase):
    """Make every filesystem call below the clips directory raise EIO."""

    def allow_directories(self) -> None:
        """Let directories succeed, so that writing the files themselves fails."""
        patcher = patch("frigate.util.file.os.makedirs")
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_attempted(self, *names: str) -> None:
        for name in names:
            self.assertTrue(any(name in path for path in self.failed_calls), name)

    def setUp(self) -> None:
        self.failed_calls: list[str] = []

        for target, name in (
            (builtins, "open"),
            (os, "mkdir"),
            (os, "stat"),
            (os, "unlink"),
        ):
            patcher = patch.object(target, name, self._failing(getattr(target, name)))
            patcher.start()
            self.addCleanup(patcher.stop)

        # OpenCV reports a failed write through its return value
        patcher = patch("cv2.imwrite", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.config = FrigateConfig.parse_yaml(CONFIG)

    def _failing(self, original: Any) -> Any:
        def wrapper(path: Any, *args: Any, **kwargs: Any) -> Any:
            if isinstance(path, (str, os.PathLike)) and os.fspath(path).startswith(
                CLIPS_DIR
            ):
                self.failed_calls.append(os.fspath(path))
                raise OSError(errno.EIO, os.strerror(errno.EIO), os.fspath(path))
            return original(path, *args, **kwargs)

        return wrapper


def yuv_frame() -> np.ndarray:
    return np.full((HEIGHT * 3 // 2, WIDTH), 128, np.uint8)


def detection(frame_time: float) -> dict[str, Any]:
    return {
        "id": "1000.0-abcdef",
        "label": "person",
        "sub_label": None,
        "score": 0.9,
        "score_history": [0.9, 0.9, 0.9],
        "box": (100, 60, 160, 180),
        "area": 7200,
        "ratio": 0.5,
        "region": (0, 0, 240, 240),
        "centroid": (130, 120),
        "frame_time": frame_time,
        "start_time": 1000.0,
        "motionless_count": 0,
        "position_changes": 2,
        "attributes": [],
        "false_positive": False,
        "pending_loitering": False,
        "current_zones": [],
    }


class TestReviewMaintainer(FailingClipsTestCase):
    def _run(self, frames: list[tuple[float, list[dict[str, Any]]]]) -> MagicMock:
        """Run the maintainer loop over the frames and return its requestor."""
        stop_event = threading.Event()
        pending = [
            (
                DetectionTypeEnum.video.value,
                (CAMERA, "frame", frame_time, objects, [], []),
            )
            for frame_time, objects in frames
        ]

        def next_detection(timeout: float) -> Any:
            if pending:
                return pending.pop(0)
            stop_event.set()
            return None

        module = "frigate.review.maintainer"
        with (
            patch(f"{module}.InterProcessRequestor"),
            patch(f"{module}.CameraConfigUpdateSubscriber") as config_subscriber,
            patch(f"{module}.DetectionSubscriber") as detections,
            patch(f"{module}.ReviewDataPublisher"),
            patch(f"{module}.LoggerConfigSubscriber"),
            patch(f"{module}.SharedMemoryFrameManager") as frame_manager,
        ):
            config_subscriber.return_value.check_for_updates.return_value = {}
            detections.return_value.check_for_update.side_effect = next_detection
            frame_manager.return_value.get.return_value = yuv_frame()

            maintainer = ReviewSegmentMaintainer(self.config, stop_event)
            maintainer.run()

        self.assertEqual(pending, [])
        return maintainer.requestor

    def test_segments_are_published_without_directory(self) -> None:
        self._check_segments()

    def test_segments_are_published_without_thumbnails(self) -> None:
        self.allow_directories()
        self._check_segments()
        self.assert_attempted("review/thumb-")

    def _check_segments(self) -> None:
        requestor = self._run(
            [
                (1000.0, [detection(1000.0)]),
                # a second active object rewrites the thumbnail
                (1001.0, [detection(1001.0), detection(1001.0) | {"id": "other"}]),
                (2000.0, []),
            ]
        )

        segments = [
            call.args[1]
            for call in requestor.send_data.call_args_list
            if call.args[0] == UPSERT_REVIEW_SEGMENT
        ]
        self.assertEqual(len(segments), 3)
        self.assertIsNone(segments[0]["end_time"])
        self.assertIsNotNone(segments[-1]["end_time"])
        self.assertTrue(self.failed_calls)


class ProcessorTestCase(FailingClipsTestCase):
    def _create_processor(self) -> TrackedObjectProcessor:
        module = PROCESSING
        with (
            patch(f"{module}.CameraConfigUpdateSubscriber") as config_subscriber,
            patch(f"{module}.InterProcessRequestor"),
            patch(f"{module}.DetectionPublisher"),
            patch(f"{module}.EventUpdatePublisher"),
            patch(f"{module}.EventEndSubscriber") as event_end,
            patch(f"{module}.EventMetadataSubscriber") as metadata,
            patch(f"{module}.ConfigSubscriber") as ui_config,
            patch(f"{module}.SharedMemoryFrameManager") as frame_manager,
        ):
            config_subscriber.return_value.check_for_updates.return_value = {}
            event_end.return_value.check_for_update.return_value = None
            metadata.return_value.check_for_update.return_value = None
            ui_config.return_value.check_for_update.return_value = (None, None)
            frame_manager.return_value.get.return_value = yuv_frame()

            return TrackedObjectProcessor(
                self.config, MagicMock(), MagicMock(), MagicMock(), threading.Event()
            )

    def _queue_frames(
        self, processor: TrackedObjectProcessor, frames: list[tuple[float, Any]]
    ) -> None:
        """Queue the frames and stop the processor once they are used up."""

        def next_frame(block: bool, timeout: float) -> Any:
            if frames:
                frame_time, objects = frames.pop(0)
                return (CAMERA, f"frame{frame_time}", frame_time, objects, [], [])
            processor.stop_event.set()
            raise queue.Empty

        processor.tracked_objects_queue.get.side_effect = next_frame


class TestTrackedObjectProcessor(ProcessorTestCase):
    def test_loop_continues_without_directories(self) -> None:
        self._check_ended_object()

    def test_loop_continues_without_files(self) -> None:
        self.allow_directories()
        self._check_ended_object()
        self.assert_attempted("thumbs", "-clean.webp")

    def _check_ended_object(self) -> None:
        processor = self._create_processor()
        frames = [(t, {"1000.0-abcdef": detection(t)}) for t in (1000.0, 1000.2)]
        # the object ends on the first empty frame, the second one has to follow
        frames += [(1000.4, {}), (1000.6, {})]

        self._queue_frames(processor, frames)
        processor.run()

        self.assertEqual(processor.detection_publisher.publish.call_count, 4)
        states = [
            call.args[0][1] for call in processor.event_sender.publish.call_args_list
        ]
        self.assertEqual(states.count(EventStateEnum.end), 1)
        self.assertTrue(self.failed_calls)

    def test_failing_update_still_publishes_every_frame(self) -> None:
        processor = self._create_processor()
        self._queue_frames(processor, [(1000.0 + i, {}) for i in range(3)])

        with (
            patch.object(
                processor.camera_states[CAMERA], "update", side_effect=ValueError
            ),
            patch(f"{PROCESSING}._error_throttle", LogThrottle(60)),
            self.assertLogs(PROCESSING, "ERROR") as logs,
        ):
            processor.run()

        # recordings are only kept while frames keep arriving for them
        self.assertEqual(processor.detection_publisher.publish.call_count, 3)
        self.assertEqual(len(logs.records), 1)
        self.assertIn(CAMERA, logs.output[0])

    def test_bad_metadata_does_not_stop_the_loop(self) -> None:
        processor = self._create_processor()
        self._queue_frames(processor, [(1000.0, {})])
        # an event for a camera that was removed meanwhile
        updates = [("manual_event_create", (1000.0, "gone") + (None,) * 9)]
        processor.sub_label_subscriber.check_for_update.side_effect = lambda timeout: (
            updates.pop() if updates else None
        )

        with (
            patch(f"{PROCESSING}._error_throttle", LogThrottle(60)),
            self.assertLogs(PROCESSING, "ERROR"),
        ):
            processor.run()

        self.assertEqual(updates, [])
        self.assertEqual(processor.detection_publisher.publish.call_count, 1)

    def test_manual_event_is_still_created(self) -> None:
        self.allow_directories()
        processor = self._create_processor()
        processor.camera_states[CAMERA]._current_frame = yuv_frame()

        processor.create_manual_event(
            (1000.0, CAMERA, "bell", "id", True, 0, None, 30, "api", {}, None)
        )

        self.assertEqual(processor.event_sender.publish.call_count, 1)
        self.assertEqual(processor.detection_publisher.publish.call_count, 1)
        self.assert_attempted("thumbs", "-clean.webp")

    def test_shutdown_finishes(self) -> None:
        processor = self._create_processor()
        camera_state = processor.camera_states[CAMERA]
        camera_state.update("frame", 1000.0, {"a": detection(1000.0)}, [], [])

        self.allow_directories()
        camera_state.shutdown()

        self.assert_attempted("thumbs")


class TestPreviews(FailingClipsTestCase):
    def test_recorder_starts(self) -> None:
        with (
            tempfile.TemporaryDirectory() as cache_dir,
            patch("frigate.output.preview.InterProcessRequestor"),
            patch("frigate.output.preview.CACHE_DIR", cache_dir),
            patch(
                "frigate.output.preview.PREVIEW_CACHE_DIR",
                os.path.join(cache_dir, "preview_frames"),
            ),
        ):
            recorder = PreviewRecorder(self.config.cameras[CAMERA])

        self.assertEqual(recorder.camera_name, CAMERA)

    def test_converter_still_clears_cached_frames(self) -> None:
        requestor = MagicMock()
        converter = FFMpegConverter(
            self.config.cameras[CAMERA], [1.0, 2.0, 3.0], requestor
        )

        with (
            patch("frigate.output.preview.sp.run") as run,
            patch("frigate.output.preview.Path.unlink") as unlink,
        ):
            converter.run()

        run.assert_not_called()
        requestor.send_data.assert_not_called()
        self.assertEqual(unlink.call_count, 2)

    def test_restart_cache_move_failure_is_ignored(self) -> None:
        error = OSError(errno.EIO, os.strerror(errno.EIO))
        with (
            patch("frigate.output.output.os.path.exists", return_value=True),
            patch("frigate.output.output.shutil.move", side_effect=error),
        ):
            move_preview_frames("cache")
            move_preview_frames("clips")


class TestStartup(FailingClipsTestCase):
    def test_starts_while_the_clips_disk_is_unavailable(self) -> None:
        app = SimpleNamespace(config=self.config)

        with patch("frigate.app.os.makedirs", side_effect=self._makedirs):
            FrigateApp.ensure_dirs(app)  # type: ignore[arg-type]

        self.assertTrue(self.failed_calls)
        cleanup_replay_cameras()

    def test_other_directories_are_still_required(self) -> None:
        app = SimpleNamespace(config=self.config)
        error = OSError(errno.EIO, os.strerror(errno.EIO))

        for missing, required in (
            (CONFIG_DIR, True),
            (RECORD_DIR, True),
            (CACHE_DIR, True),
            (MODEL_CACHE_DIR, True),
            (THUMB_DIR, False),
            (EXPORT_DIR, False),
        ):
            with (
                self.subTest(missing=missing),
                patch("frigate.app.os.path.exists", lambda path: path != missing),
                patch("frigate.app.os.makedirs", side_effect=error),
                self.assertRaises(OSError) if required else nullcontext(),
            ):
                FrigateApp.ensure_dirs(app)  # type: ignore[arg-type]

    def _makedirs(self, path: str, exist_ok: bool) -> None:
        # only the clips directory is relevant, do not create the others
        if path.startswith(CLIPS_DIR):
            os.mkdir(path)


class TestWorkingClips(ProcessorTestCase):
    """The images are complete and readable when the disk works."""

    def setUp(self) -> None:
        super().setUp()
        self.clips = tempfile.TemporaryDirectory()
        self.addCleanup(self.clips.cleanup)
        for module in (
            "camera.state",
            "track.tracked_object",
            "review.maintainer",
        ):
            for name, path in (
                ("CLIPS_DIR", self.clips.name),
                ("THUMB_DIR", os.path.join(self.clips.name, "thumbs")),
            ):
                patcher = patch(f"frigate.{module}.{name}", path, create=True)
                patcher.start()
                self.addCleanup(patcher.stop)

    def _shape(self, name: str) -> tuple[int, ...]:
        image = cv2.imread(os.path.join(self.clips.name, name))
        self.assertIsNotNone(image, name)
        return image.shape

    def test_ended_object_images(self) -> None:
        processor = self._create_processor()
        frames = [(t, {"id": detection(t) | {"id": "id"}}) for t in (1000.0, 1000.2)]
        self._queue_frames(processor, [*frames, (1000.4, {})])
        processor.run()

        self.assertEqual(self._shape(f"{CAMERA}-id-clean.webp"), (HEIGHT, WIDTH, 3))
        self.assertEqual(self._shape(f"thumbs/{CAMERA}/id.webp")[0], 175)

    def test_manual_event_images(self) -> None:
        processor = self._create_processor()
        camera_state = processor.camera_states[CAMERA]
        frame = np.zeros((HEIGHT, WIDTH, 3), np.uint8)
        camera_state.save_manual_event_image(frame, "manual", "bell", {})

        self.assertEqual(self._shape(f"{CAMERA}-manual-clean.webp"), frame.shape)
        self.assertEqual(self._shape(f"thumbs/{CAMERA}/manual.webp")[0], 175)

    def test_review_thumbnails(self) -> None:
        camera_config = self.config.cameras[CAMERA]
        for full_frame in (False, True):
            segment = PendingReviewSegment(
                CAMERA, 1000.0, SeverityEnum.alert, {}, {}, [], set()
            )
            if full_frame:
                segment.save_full_frame(camera_config, yuv_frame())
            else:
                segment.update_frame(camera_config, yuv_frame(), [detection(1000.0)])
            self.assertEqual(self._shape(segment.frame_path)[0], 180)


class TestMediaFiles(unittest.TestCase):
    def test_write_without_a_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            previous = os.getcwd()
            os.chdir(directory)
            try:
                self.assertTrue(write_media_file("id.webp", b"data"))
                self.assertEqual(os.listdir(directory), ["id.webp"])
            finally:
                os.chdir(previous)

    def test_write_creates_missing_directories(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "thumbs", CAMERA, "id.webp")

            self.assertTrue(write_media_file(path, b"data"))
            with open(path, "rb") as f:
                self.assertEqual(f.read(), b"data")

    def test_same_error_is_logged_once_per_interval(self) -> None:
        io_error = OSError(errno.EIO, os.strerror(errno.EIO))
        full = OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

        with (
            patch("frigate.util.file._media_error_throttle", LogThrottle(60)),
            patch("frigate.util.builtin.time.monotonic") as monotonic,
            self.assertLogs("frigate.util.file", "ERROR") as logs,
        ):
            monotonic.return_value = 5.0
            for _ in range(3):
                _log_media_error("a.webp", io_error)
            _log_media_error("b.webp", full)
            self.assertEqual(len(logs.records), 2)

            monotonic.return_value = 65.0
            _log_media_error("c.webp", io_error)

        self.assertEqual(len(logs.records), 3)
        self.assertIn("(2 similar errors not logged)", logs.output[-1])


class TestMaintainerThreadDeath(unittest.TestCase):
    """A dead maintainer thread has to end its process with a failure.

    The watchdog restarts a process only for a non-zero exit code.
    """

    def _run_process(self, process_type: Any, maintainer: str, stopping: bool) -> None:
        stop_event = threading.Event()
        if stopping:
            stop_event.set()

        process = process_type(FrigateConfig.parse_yaml(CONFIG), stop_event)
        thread = threading.Thread(target=lambda: None)

        with (
            patch.object(process, "pre_run_setup"),
            patch(maintainer, return_value=thread),
            patch("frigate.record.record.create_database"),
        ):
            process.run()

    def test_unexpected_exit_is_a_failure(self) -> None:
        for process_type, maintainer in (
            (ReviewProcess, "frigate.review.review.ReviewSegmentMaintainer"),
            (RecordProcess, "frigate.record.record.RecordingMaintainer"),
        ):
            with self.subTest(process=process_type.__name__):
                with self.assertRaises(SystemExit) as context:
                    self._run_process(process_type, maintainer, stopping=False)
                self.assertEqual(context.exception.code, 1)

    def test_requested_shutdown_is_clean(self) -> None:
        for process_type, maintainer in (
            (ReviewProcess, "frigate.review.review.ReviewSegmentMaintainer"),
            (RecordProcess, "frigate.record.record.RecordingMaintainer"),
        ):
            with self.subTest(process=process_type.__name__):
                self._run_process(process_type, maintainer, stopping=True)


if __name__ == "__main__":
    unittest.main()
