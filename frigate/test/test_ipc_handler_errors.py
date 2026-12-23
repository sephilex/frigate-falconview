"""Tests that IPC handler errors cannot stall inter-process communication.

The PostgreSQL cases need FRIGATE_TEST_DB_URL, see test_postgres_integration.
"""

import gc
import os
import queue
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import zmq

from frigate.comms.dispatcher import Dispatcher
from frigate.comms.inter_process import InterProcessCommunicator, InterProcessRequestor
from frigate.const import INSERT_MANY_RECORDINGS, REQUEST_REGION_GRID
from frigate.db.sqlitevecq import SqliteVecQueueDatabase
from frigate.models import Recordings
from frigate.test.test_postgres_integration import TEST_DB_URL, PostgresTestCase
from frigate.video.detect import process_frames

REPLY_TIMEOUT_MS = 5000


def _recording(id: str, path: str) -> dict[str, Any]:
    return {
        Recordings.id.name: id,
        Recordings.camera.name: "front_door",
        Recordings.path.name: path,
        Recordings.start_time.name: 1000.0,
        Recordings.end_time.name: 1010.0,
        Recordings.duration.name: 10.0,
        Recordings.motion.name: 0,
        Recordings.objects.name: 0,
        Recordings.dBFS.name: 0,
        Recordings.segment_size.name: 1.0,
    }


def _dispatcher(communicators: list[Any]) -> Dispatcher:
    with (
        patch("frigate.comms.dispatcher.CameraActivityManager"),
        patch("frigate.comms.dispatcher.AudioActivityManager"),
    ):
        return Dispatcher(
            MagicMock(), MagicMock(), MagicMock(), {}, list(communicators)
        )


class IpcTestCase(unittest.TestCase):
    """Runs a real communicator and requestor on a private socket."""

    def setUp(self) -> None:
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp_dir = tmp.name
        address = f"ipc://{os.path.join(tmp.name, 'comms')}"

        with patch("frigate.comms.inter_process.SOCKET_REP_REQ", address):
            self.communicator = InterProcessCommunicator()
            self.requestor = InterProcessRequestor()

        # a missing reply becomes "" instead of blocking the test forever
        self.requestor.socket.setsockopt(zmq.RCVTIMEO, REPLY_TIMEOUT_MS)
        self.addCleanup(self.requestor.stop)

    def assert_still_serving(self) -> None:
        self.assertTrue(self.communicator.reader_thread.is_alive())


class TestInterProcessHandlerErrors(IpcTestCase):
    def test_handler_exception_still_replies_and_keeps_reading(self) -> None:
        def dispatcher(topic: str, value: Any) -> Any:
            if topic == "boom":
                raise ValueError("handler failed")
            return value

        self.communicator.subscribe(dispatcher)
        self.addCleanup(self.communicator.stop)

        with self.assertLogs("frigate.comms.inter_process", level="ERROR") as logs:
            self.assertEqual(self.requestor.send_data("boom", "private-payload"), [])

        self.assertIn("boom", logs.output[0])
        self.assertNotIn("private-payload", logs.output[0])
        self.assertEqual(self.requestor.send_data("echo", "ok"), "ok")
        self.assert_still_serving()


class RecordingInsertCases:
    """Recording insert behavior that must match on every database engine."""

    def _start_dispatcher(self) -> None:
        _dispatcher([self.communicator])
        self.addCleanup(self.communicator.stop)

    def _paths(self) -> set[str]:
        return {r.path for r in Recordings.select()}

    def test_repeated_batch_is_skipped_and_keeps_reading(self) -> None:
        self._start_dispatcher()
        batch = [_recording("a", "/rec/00.10.mp4")]

        self.assertEqual(self.requestor.send_data(INSERT_MANY_RECORDINGS, batch), [])

        with self.assertLogs("frigate.comms.dispatcher", level="WARNING"):
            self.assertEqual(
                self.requestor.send_data(INSERT_MANY_RECORDINGS, batch), []
            )

        self.assertEqual(
            self.requestor.send_data(
                INSERT_MANY_RECORDINGS, [_recording("b", "/rec/00.20.mp4")]
            ),
            [],
        )
        self.assertEqual(self._paths(), {"/rec/00.10.mp4", "/rec/00.20.mp4"})
        self.assert_still_serving()

    def test_batch_with_duplicate_keeps_the_other_rows(self) -> None:
        self._start_dispatcher()
        Recordings.insert(_recording("existing", "/rec/00.10.mp4")).execute()

        with self.assertLogs("frigate.comms.dispatcher", level="WARNING") as logs:
            reply = self.requestor.send_data(
                INSERT_MANY_RECORDINGS,
                [
                    _recording("a", "/rec/00.20.mp4"),
                    _recording("b", "/rec/00.10.mp4"),
                    _recording("c", "/rec/00.30.mp4"),
                ],
            )

        self.assertEqual(reply, [])
        self.assertEqual(len(logs.output), 2)
        self.assertIn("/rec/00.10.mp4", logs.output[1])
        self.assertEqual(
            {(r.id, r.path) for r in Recordings.select()},
            {
                ("existing", "/rec/00.10.mp4"),
                ("a", "/rec/00.20.mp4"),
                ("c", "/rec/00.30.mp4"),
            },
        )
        self.assert_still_serving()


class TestSqliteRecordingInserts(RecordingInsertCases, IpcTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.db = SqliteVecQueueDatabase(os.path.join(self.tmp_dir, "frigate.db"))
        self.addCleanup(self._close_db)

        previous = Recordings._meta.database
        self.addCleanup(Recordings.bind, previous)
        self.db.bind([Recordings])
        self.db.create_tables([Recordings])

    def _close_db(self) -> None:
        # A failed write leaves its statement in a reference cycle. Collecting it
        # after the connection is closed crashes pysqlite3, so do it before.
        gc.collect()
        self.db.stop()
        self.db.close()

    def test_full_disk_logs_the_error_and_keeps_reading(self) -> None:
        self._start_dispatcher()
        # SQLite clamps this to the current size, so the file can not grow
        self.db.execute_write("PRAGMA max_page_count = 1")
        oversized = "/rec/" + "x" * 1_000_000

        with self.assertLogs("frigate.comms.inter_process", level="ERROR") as logs:
            reply = self.requestor.send_data(
                INSERT_MANY_RECORDINGS, [_recording("a", oversized)]
            )

        self.assertEqual(reply, [])
        self.assertIn(INSERT_MANY_RECORDINGS, logs.output[0])
        self.assertIn("database or disk is full", logs.output[0])
        self.assertNotIn("xxxx", logs.output[0])

        self.db.execute_write("PRAGMA max_page_count = 100000")
        self.requestor.send_data(
            INSERT_MANY_RECORDINGS, [_recording("b", "/rec/00.20.mp4")]
        )
        self.assertEqual(self._paths(), {"/rec/00.20.mp4"})
        self.assert_still_serving()


@unittest.skipUnless(TEST_DB_URL, "FRIGATE_TEST_DB_URL is not set")
class TestPostgresRecordingInserts(RecordingInsertCases, IpcTestCase, PostgresTestCase):
    """An IntegrityError must not leave the reader's connection aborted."""


class TestDispatcherPublishErrors(unittest.TestCase):
    def test_failing_communicator_does_not_block_the_others(self) -> None:
        failing = MagicMock()
        failing.publish.side_effect = ValueError("publish failed")
        healthy = MagicMock()
        dispatcher = _dispatcher([failing, healthy])

        with self.assertLogs("frigate.comms.dispatcher", level="ERROR") as logs:
            dispatcher.publish("reviews", "private-payload")

        healthy.publish.assert_called_once_with("reviews", "private-payload", False)
        self.assertNotIn("private-payload", logs.output[0])


class TestRegionGridRefresh(unittest.TestCase):
    def _startup_grid_after_refresh(self, current: list, reply: Any) -> list:
        """Return the grid used for the first frame after a due refresh."""
        camera_config = MagicMock(type="standard")
        camera_config.name = "front_door"
        camera_config.detect.stationary.interval = 1
        object_tracker = MagicMock(tracked_objects={}, untracked_object_boxes=[])
        motion_detector = MagicMock()
        motion_detector.detect.return_value = []
        ptz_metrics = MagicMock()
        ptz_metrics.autotracker_enabled.value = False
        requestor = MagicMock()
        requestor.send_data.return_value = reply
        frame_queue: queue.Queue = queue.Queue()
        frame_queue.put(("frame", 1.0))
        now = datetime.now(UTC)

        with (
            patch("frigate.video.detect.CameraConfigUpdateSubscriber") as subscriber,
            patch("frigate.video.detect.LoggerConfigSubscriber"),
            patch(
                "frigate.video.detect.get_tomorrow_at_time",
                side_effect=[now - timedelta(days=1), now + timedelta(days=1)],
            ),
            patch(
                "frigate.video.detect.get_startup_regions", return_value=[]
            ) as startup_regions,
        ):
            subscriber.return_value.check_for_updates.return_value = {}
            process_frames(
                requestor=requestor,
                frame_queue=frame_queue,
                frame_shape=(100, 100),
                model_config=MagicMock(
                    attributes_map={}, all_attributes=[], width=320, height=320
                ),
                camera_config=camera_config,
                frame_manager=MagicMock(),
                motion_detector=motion_detector,
                object_detector=MagicMock(),
                object_tracker=object_tracker,
                detected_objects_queue=queue.Queue(),
                camera_metrics=MagicMock(),
                stop_event=MagicMock(is_set=MagicMock(return_value=False)),
                ptz_metrics=ptz_metrics,
                region_grid=current,
                exit_on_empty=True,
            )

        requestor.send_data.assert_called_once_with(REQUEST_REGION_GRID, "front_door")
        startup_regions.assert_called_once()
        return startup_regions.call_args.args[2]

    def test_empty_reply_keeps_the_current_grid(self) -> None:
        current = [[{"x": 0, "y": 0, "sizes": []}]]

        for reply in ([], ""):
            with self.subTest(reply=reply):
                self.assertIs(self._startup_grid_after_refresh(current, reply), current)

    def test_refreshed_grid_replaces_the_current_one(self) -> None:
        current = [[{"x": 0, "y": 0, "sizes": []}]]
        updated = [[{"x": 0, "y": 0, "sizes": [0.5]}]]

        self.assertIs(self._startup_grid_after_refresh(current, updated), updated)


if __name__ == "__main__":
    unittest.main()
