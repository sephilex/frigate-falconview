"""Tests for detecting cameras that stopped storing recordings."""

import json
import os
import tempfile
import threading
import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from peewee import OperationalError, SqliteDatabase
from pydantic import ValidationError

from frigate.api.config_util import swap_runtime_config
from frigate.app import FrigateApp
from frigate.comms.dispatcher import Dispatcher
from frigate.config import FrigateConfig
from frigate.config.holder import ConfigHolder
from frigate.models import Recordings
from frigate.record.outage_monitor import RecordingOutageMonitor
from frigate.test.test_postgres_integration import TEST_DB_URL, PostgresTestCase

START_TIME = 1_800_000_000.0
MINUTE = 60
HOUR = 3600


def _config(
    cameras: tuple[str, ...] = ("front", "back", "garage"),
    record: dict[str, Any] | None = None,
    overrides: dict[str, dict[str, Any]] | None = None,
) -> FrigateConfig:
    """Build a config that records continuously and alerts on outages."""
    return FrigateConfig(
        mqtt={"enabled": False},
        record=record
        if record is not None
        else {
            "enabled": True,
            "continuous": {"days": 7},
            "outage_alert": {"enabled": True},
        },
        cameras={
            name: {
                "ffmpeg": {
                    "inputs": [
                        {
                            "path": f"rtsp://10.0.0.1:554/{name}",
                            "roles": ["detect", "record"],
                        }
                    ]
                },
                "detect": {"height": 1080, "width": 1920, "fps": 5},
                **(overrides or {}).get(name, {}),
            }
            for name in cameras
        },
    )


class FakeDispatcher:
    """Collects published messages, or fails while an error is set."""

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.attempts = 0
        self.error: Exception | None = None

    def publish(self, topic: str, payload: Any, retain: bool = False) -> None:
        self.attempts += 1

        if self.error is not None:
            raise self.error

        assert topic == "recording_outage"
        assert retain is False
        self.messages.append(json.loads(payload))


class OutageMonitorTests:
    """Scenarios that must behave the same on every database engine."""

    def _set_up_monitor(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.state_path = os.path.join(temp_dir.name, ".recording_outage_state.json")
        self.monotonic = 5000.0
        self.wall = START_TIME
        self.row_count = 0
        self.dispatcher = FakeDispatcher()
        self.holder = ConfigHolder(_config())
        self.monitor = self._new_monitor()

    def _new_monitor(self) -> RecordingOutageMonitor:
        return RecordingOutageMonitor(
            self.holder,
            self.dispatcher,
            threading.Event(),
            state_path=self.state_path,
            monotonic=lambda: self.monotonic,
            wall_clock=lambda: self.wall,
        )

    def _restart(self, downtime: float = 0) -> None:
        self.wall += downtime
        self.monotonic = 17.0
        self.monitor = self._new_monitor()

    def _add_recording(self, camera: str, start_time: float | None = None) -> None:
        start_time = self.wall if start_time is None else start_time
        self.row_count += 1
        Recordings.insert(
            id=f"{self.row_count}",
            camera=camera,
            path=f"/media/frigate/recordings/{self.row_count}.mp4",
            start_time=start_time,
            end_time=start_time + 10,
            duration=10,
        ).execute()

    def _run(self, minutes: int, recording: tuple[str, ...] = ()) -> None:
        """Check once a minute while the given cameras store recordings."""
        for _ in range(minutes):
            self.monotonic += MINUTE
            self.wall += MINUTE

            for camera in recording:
                self._add_recording(camera)

            self.monitor.check()

    def _types(self) -> list[str]:
        return [message["type"] for message in self.dispatcher.messages]

    def _cameras(self, index: int = -1) -> list[str]:
        return [c["camera"] for c in self.dispatcher.messages[index]["cameras"]]

    def _state(self) -> dict[str, Any]:
        with open(self.state_path) as f:
            return json.load(f)["cameras"]

    # outages

    def test_no_message_while_recording(self):
        self._run(60, ("front", "back", "garage"))
        self.assertEqual(self.dispatcher.messages, [])
        self.assertFalse(os.path.exists(self.state_path))

    def test_total_outage_sends_a_single_message(self):
        self._run(5, ("front", "back", "garage"))
        last_recording = self.wall
        self._run(14)
        self.assertEqual(self.dispatcher.messages, [])

        self._run(60)
        self.assertEqual(self._types(), ["outage"])
        self.assertEqual(self._cameras(), ["front", "back", "garage"])

        for camera in self.dispatcher.messages[0]["cameras"]:
            self.assertEqual(camera["start_time"], last_recording)
            self.assertEqual(camera["duration"], 16 * MINUTE)

    def test_cameras_that_stop_a_check_apart_share_a_message(self):
        self._run(5, ("front", "back", "garage"))
        self._run(1, ("back",))
        self._run(30)
        self.assertEqual(self._types(), ["outage"])
        self.assertEqual(self._cameras(), ["front", "back", "garage"])
        starts = [c["start_time"] for c in self.dispatcher.messages[0]["cameras"]]
        self.assertEqual(starts[1] - starts[0], MINUTE)

    def test_single_camera_outage(self):
        self._run(5, ("front", "back", "garage"))
        self._run(30, ("front", "garage"))
        self.assertEqual(self._types(), ["outage"])
        self.assertEqual(self._cameras(), ["back"])

    def test_recording_right_before_the_message_cancels_it(self):
        self._run(5, ("front", "back", "garage"))
        self._run(15, ("front", "back"))
        self._run(1, ("front", "back", "garage"))
        self._run(5, ("front", "back", "garage"))
        self.assertEqual(self.dispatcher.messages, [])

    def test_camera_without_any_recording(self):
        self._run(30, ("front", "back"))
        self.assertEqual(self._types(), ["outage"])
        self.assertEqual(self._cameras(), ["garage"])

    def test_camera_thresholds(self):
        self.holder.set(
            _config(
                overrides={"front": {"record": {"outage_alert": {"threshold": 40}}}}
            )
        )
        self._run(5, ("front", "back", "garage"))
        self._run(35)
        self.assertEqual(self._cameras(), ["back", "garage"])
        self._run(10)
        self.assertEqual(self._types(), ["outage", "outage"])
        self.assertEqual(self._cameras(), ["front"])

    # recovery

    def test_recovery_is_reported_once_with_the_duration(self):
        self._run(5, ("front", "back", "garage"))
        self._run(20)
        self.assertEqual(self._types(), ["outage"])

        # recording again since the first of these checks, 21 minutes later
        self._run(4, ("front", "back", "garage"))
        self.assertEqual(self._types(), ["outage"])
        self._run(10, ("front", "back", "garage"))
        self.assertEqual(self._types(), ["outage", "recovery"])
        self.assertEqual(self._cameras(), ["front", "back", "garage"])

        for before, after in zip(
            self.dispatcher.messages[0]["cameras"],
            self.dispatcher.messages[1]["cameras"],
        ):
            self.assertEqual(after["start_time"], before["start_time"])
            self.assertEqual(after["duration"], 21 * MINUTE)

        self.assertFalse(os.path.exists(self.state_path))

    def test_recoveries_a_check_apart_share_a_message(self):
        self._run(20)
        self._run(1, ("front",))
        self._run(10, ("front", "back", "garage"))
        self.assertEqual(self._types(), ["outage", "recovery"])
        self.assertEqual(self._cameras(), ["front", "back", "garage"])

    def test_short_recovery_is_still_the_same_outage(self):
        self._run(5, ("front", "back", "garage"))
        self._run(20, ("front", "back"))

        for _ in range(5):
            self._run(2, ("front", "back", "garage"))
            self._run(20, ("front", "back"))

        self.assertEqual(self._types(), ["outage"])
        self._run(10, ("front", "back", "garage"))
        self.assertEqual(self._types(), ["outage", "recovery"])
        self.assertGreater(
            self.dispatcher.messages[-1]["cameras"][0]["duration"], 2 * HOUR
        )

    def test_recovery_with_segments_as_long_as_the_check_interval(self):
        self._run(20)

        for _ in range(4):
            self._run(1, ("front", "back", "garage"))
            self._run(1)

        self.assertEqual(self._types(), ["outage", "recovery"])

    # reminders

    def test_reminders_follow_the_interval(self):
        self._run(17)
        self.assertEqual(self._types(), ["outage"])
        self._run(6 * 60 - 2)
        self.assertEqual(self._types(), ["outage"])
        self._run(2)
        self.assertEqual(self._types(), ["outage", "reminder"])
        self.assertEqual(self._cameras(), ["front", "back", "garage"])
        self._run(6 * 60)
        self.assertEqual(self._types(), ["outage", "reminder", "reminder"])

    def test_nearly_due_cameras_join_a_reminder(self):
        self._run(1, ("front", "back", "garage"))
        self._run(5, ("back",))
        self._run(7 * 60)
        self.assertEqual(self._types(), ["outage", "outage", "reminder"])
        self.assertEqual(self._cameras(), ["front", "back", "garage"])

    def test_zero_interval_disables_reminders(self):
        self.holder.set(
            _config(
                record={
                    "enabled": True,
                    "continuous": {"days": 7},
                    "outage_alert": {"enabled": True, "reminder_interval": 0},
                }
            )
        )
        self._run(24 * 60)
        self.assertEqual(self._types(), ["outage"])

    # which cameras are watched

    def test_startup_grace_ignores_old_recordings(self):
        for camera in ("front", "back", "garage"):
            self._add_recording(camera, START_TIME - 24 * HOUR)

        self._run(15)
        self.assertEqual(self.dispatcher.messages, [])
        self._run(5)
        self.assertEqual(self._types(), ["outage"])
        start = self.dispatcher.messages[0]["cameras"][0]["start_time"]
        self.assertEqual(start, START_TIME + MINUTE)

    def test_turning_a_camera_or_recording_off_is_silent(self):
        self._run(20)
        self.assertEqual(set(self._state()), {"front", "back", "garage"})

        self.holder.config.cameras["front"].enabled = False
        self.holder.config.cameras["back"].record.enabled = False
        self._run(20)
        self.assertEqual(self._types(), ["outage"])
        self.assertEqual(set(self._state()), {"garage"})

        # the timer starts over once both are back on
        self.holder.config.cameras["front"].enabled = True
        self.holder.config.cameras["back"].record.enabled = True
        self._run(15)
        self.assertEqual(self._types(), ["outage"])
        self._run(5)
        self.assertEqual(self._types(), ["outage", "outage"])
        self.assertEqual(self._cameras(), ["front", "back"])

    def test_excluded_and_motion_only_and_replay_cameras(self):
        self.holder.set(
            _config(
                cameras=("front", "wifi", "motion", "_replay_front"),
                overrides={
                    "wifi": {"record": {"outage_alert": {"enabled": False}}},
                    "motion": {
                        "record": {"continuous": {"days": 0}, "motion": {"days": 3}}
                    },
                },
            )
        )
        self._run(30)
        self.assertEqual(self._types(), ["outage"])
        self.assertEqual(self._cameras(), ["front"])

    def test_config_swap_adds_and_removes_cameras(self):
        self._run(20)
        self.assertEqual(self._types(), ["outage"])
        old_config = self.holder.config

        self.holder.set(_config(cameras=("front", "porch")))
        old_config.cameras["front"].enabled = False
        self._run(20)
        self.assertEqual(self._types(), ["outage", "outage"])
        self.assertEqual(self._cameras(), ["porch"])
        self.assertEqual(set(self._state()), {"front", "porch"})

    def test_hot_reload_enables_and_disables_the_alert(self):
        app = MagicMock()
        app.config_holder = self.holder
        app.dispatcher.comms = []
        disabled = {"enabled": True, "continuous": {"days": 7}}

        swap_runtime_config(app, _config(record=disabled))
        self._run(60)
        self.assertEqual(self.dispatcher.messages, [])

        swap_runtime_config(app, _config())
        self._run(20)
        self.assertEqual(self._types(), ["outage"])

        swap_runtime_config(app, _config(record=disabled))
        self._run(10, ("front", "back", "garage"))
        self.assertEqual(self._types(), ["outage"])
        self.assertFalse(os.path.exists(self.state_path))

    def test_disabled_does_nothing(self):
        self.holder.set(_config(record={"enabled": True, "continuous": {"days": 7}}))

        with patch.object(Recordings, "select") as select:
            self._run(60)

        select.assert_not_called()
        self.assertEqual(self.dispatcher.attempts, 0)
        self.assertEqual(os.listdir(os.path.dirname(self.state_path)), [])

    # failures

    def test_query_failures_count_as_no_progress(self):
        self._run(5, ("front", "back", "garage"))

        with patch.object(Recordings, "select", side_effect=OperationalError("down")):
            self._run(20, ("front", "back", "garage"))

        self.assertEqual(self._types(), ["outage"])
        self.assertEqual(self._cameras(), ["front", "back", "garage"])
        self._run(10, ("front", "back", "garage"))
        self.assertEqual(self._types(), ["outage", "recovery"])

    def test_failed_message_is_sent_again(self):
        self.dispatcher.error = RuntimeError("socket closed")
        self._run(17)
        self.assertEqual(self.dispatcher.attempts, 1)
        self.assertFalse(os.path.exists(self.state_path))

        self.dispatcher.error = None
        self._run(3)
        self.assertEqual(self._types(), ["outage"])
        self.assertEqual(len(self._state()), 3)

    def test_failed_messages_back_off(self):
        self.dispatcher.error = RuntimeError("socket closed")
        self._run(17 + 2 * 60)
        self.assertLess(self.dispatcher.attempts, 15)
        self.dispatcher.error = None
        self._run(16)
        self.assertEqual(self._types(), ["outage"])

    def test_failed_recovery_is_sent_again(self):
        self._run(20)
        self.dispatcher.error = RuntimeError("socket closed")
        self._run(6, ("front", "back", "garage"))
        self.assertEqual(len(self._state()), 3)
        self.dispatcher.error = None
        self._run(10, ("front", "back", "garage"))
        self.assertEqual(self._types(), ["outage", "recovery"])

    # clock changes

    def test_wall_clock_jumps_do_not_raise_false_alerts(self):
        everything = ("front", "back", "garage")

        for jump in (12 * HOUR, -24 * HOUR, 30 * HOUR, -2 * HOUR):
            with self.subTest(jump=jump):
                self._run(60, everything)
                self.wall += jump
                self._run(60, everything)
                self.assertEqual(self.dispatcher.messages, [])

    def test_outage_is_found_after_the_clock_moved_back(self):
        self._run(60, ("front", "back", "garage"))
        self.wall -= 2 * HOUR
        self._run(10, ("front", "back", "garage"))
        self._run(20, ("front", "garage"))
        self.assertEqual(self._types(), ["outage"])
        self.assertEqual(self._cameras(), ["back"])

    def test_clock_jumps_during_an_outage(self):
        for jump in (10 * HOUR, -10 * HOUR):
            with self.subTest(jump=jump):
                self.dispatcher.messages.clear()
                self._run(5, ("front", "back", "garage"))
                self._run(10)
                self.wall += jump
                self._run(4)
                self.assertEqual(self.dispatcher.messages, [])
                self._run(6)
                self.assertEqual(self._types(), ["outage"])
                self._run(10, ("front", "back", "garage"))
                self.assertEqual(self._types(), ["outage", "recovery"])
                recovered = self.dispatcher.messages[-1]["cameras"][0]
                self.assertEqual(recovered["duration"], 21 * MINUTE)

    def test_deleted_recordings_are_not_progress(self):
        for i in range(10):
            self._add_recording("front", START_TIME - i * MINUTE)

        for i in range(20):
            Recordings.delete().where(
                Recordings.start_time > START_TIME - i * MINUTE
            ).execute()
            self._run(1, ("back", "garage"))

        self.assertEqual(self._cameras(), ["front"])
        # storing recordings again is recognized although all newer ones are gone
        self._run(10, ("front", "back", "garage"))
        self.assertEqual(self._types(), ["outage", "recovery"])

    # restarts

    def test_restart_does_not_repeat_the_outage(self):
        self._run(20)
        start_time = self.dispatcher.messages[0]["cameras"][0]["start_time"]
        self._restart(downtime=5 * MINUTE)
        self._run(60)
        self.assertEqual(self._types(), ["outage"])

        # the reminder still counts from the message before the restart
        self._run(5 * 60)
        self.assertEqual(self._types(), ["outage", "reminder"])
        reminder = self.dispatcher.messages[-1]["cameras"][0]
        self.assertEqual(reminder["start_time"], start_time)

    def test_overdue_reminder_waits_after_a_restart(self):
        self._run(20)
        self._restart(downtime=24 * HOUR)
        self._run(15)
        self.assertEqual(self._types(), ["outage"])
        self._run(5)
        self.assertEqual(self._types(), ["outage", "reminder"])

    def test_recovery_after_a_restart(self):
        self._run(20)
        self._restart(downtime=5 * MINUTE)
        self._run(10, ("front", "back", "garage"))
        self.assertEqual(self._types(), ["outage", "recovery"])
        self.assertFalse(os.path.exists(self.state_path))

        recovered = self.dispatcher.messages[-1]["cameras"][0]
        # out for 19 minutes before and 5 during the restart, and the second
        # check after it is the first one that can notice new recordings
        self.assertEqual(recovered["duration"], (19 + 5 + 2) * MINUTE)

    def test_camera_turned_off_before_a_restart_is_forgotten(self):
        self._run(20)
        self.holder.set(_config(cameras=("front",)))
        self._restart()
        self._run(1)
        self.assertEqual(set(self._state()), {"front"})

    def test_damaged_state_file(self):
        for content in (
            b"",
            b"{",
            b"\xff\xfe",
            b"[]",
            b'{"cameras": []}',
            b'{"cameras": {"front": 1, "back": {"start_time": "x"}}}',
            b'{"cameras": {"front": {"start_time": NaN, "last_notified": 1}}}',
        ):
            with self.subTest(content=content):
                self.dispatcher.messages.clear()

                with open(self.state_path, "wb") as f:
                    f.write(content)

                self._restart()
                self._run(20)
                self.assertEqual(self._types(), ["outage"])
                self.assertEqual(len(self._state()), 3)

    def test_state_file_that_cannot_be_written(self):
        # a missing directory also fails for root, unlike missing permissions
        self.state_path = os.path.join(self.state_path, "missing", "state.json")
        self.monitor = self._new_monitor()

        with self.assertLogs("frigate.record.outage_monitor", "ERROR") as logs:
            self._run(20)
            self._run(10, ("front", "back", "garage"))

        self.assertEqual(self._types(), ["outage", "recovery"])
        self.assertEqual(len(logs.output), 1)

    def test_state_is_written_once_the_directory_is_back(self):
        with patch(
            "frigate.record.outage_monitor.os.replace",
            side_effect=OSError("read-only"),
        ):
            self._run(20)

        self._run(1)
        self.assertEqual(set(self._state()), {"front", "back", "garage"})


class TestOutageMonitorSqlite(OutageMonitorTests, unittest.TestCase):
    def setUp(self):
        db = SqliteDatabase(":memory:")
        context = db.bind_ctx([Recordings])
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        db.create_tables([Recordings])
        self.addCleanup(db.close)
        self._set_up_monitor()


@unittest.skipUnless(TEST_DB_URL, "FRIGATE_TEST_DB_URL is not set")
class TestOutageMonitorPostgres(OutageMonitorTests, PostgresTestCase):
    def setUp(self):
        super().setUp()
        self._set_up_monitor()

    def test_connection_is_released_after_every_check(self):
        self.db.close()
        self.monitor.check()
        self.assertTrue(self.db.is_closed())


class TestOutageMonitorThread(unittest.TestCase):
    def _run_thread(self, monitor: RecordingOutageMonitor) -> None:
        monitor.start()
        monitor.join(timeout=10)
        self.assertFalse(monitor.is_alive())

    def _stop_event(self, checks: int, on_wait: Any = None) -> MagicMock:
        """An event that is set after a number of waits, without sleeping."""
        event = MagicMock()
        event.is_set.return_value = False
        waits = iter([False] * (checks - 1) + [True])

        def wait(timeout: float) -> bool:
            self.assertEqual(timeout, MINUTE)
            if on_wait is not None:
                on_wait()
            return next(waits)

        event.wait.side_effect = wait
        return event

    def test_errors_do_not_end_the_thread(self):
        monitor = RecordingOutageMonitor(
            ConfigHolder(_config()),
            FakeDispatcher(),
            self._stop_event(3),
            state_path="/nonexistent/state.json",
        )

        with (
            patch.object(monitor, "check", side_effect=RuntimeError("boom")) as check,
            self.assertLogs("frigate.record.outage_monitor", "ERROR"),
        ):
            self._run_thread(monitor)

        self.assertEqual(check.call_count, 3)

    def test_alerts_without_recording_process_and_ipc_reader(self):
        """Only the database and a dispatcher without the IPC reader exist."""
        received: list[tuple[str, Any]] = []
        communicator = MagicMock()
        communicator.publish.side_effect = lambda topic, payload, retain: (
            received.append((topic, json.loads(payload)))
        )
        clock = [0.0]

        def advance() -> None:
            clock[0] += MINUTE

        with tempfile.TemporaryDirectory() as temp_dir:
            db = SqliteDatabase(
                os.path.join(temp_dir, "frigate.db"), pragmas={"journal_mode": "wal"}
            )
            config = _config()

            with (
                patch.dict(os.environ, {"CONFIG_FILE": f"{temp_dir}/config.yml"}),
                patch(
                    "frigate.comms.inter_process.InterProcessRequestor.__init__",
                    side_effect=AssertionError("IPC must not be used"),
                ),
                # these open sockets that would block the garbage collector
                patch("frigate.comms.dispatcher.AudioActivityManager"),
                patch("frigate.comms.dispatcher.CameraActivityManager"),
                db.bind_ctx([Recordings]),
            ):
                db.create_tables([Recordings])
                dispatcher = Dispatcher(
                    config, MagicMock(), MagicMock(), {}, [communicator]
                )
                monitor = RecordingOutageMonitor(
                    ConfigHolder(config),
                    dispatcher,
                    self._stop_event(20, advance),
                    monotonic=lambda: clock[0],
                )
                self._run_thread(monitor)
                self.assertTrue(
                    os.path.isfile(f"{temp_dir}/.recording_outage_state.json")
                )

            db.close()

        self.assertEqual([topic for topic, _ in received], ["recording_outage"])
        self.assertEqual(len(received[0][1]["cameras"]), 3)

    def test_app_starts_the_monitor_with_the_live_config(self):
        app = FrigateApp.__new__(FrigateApp)
        app.config_holder = ConfigHolder(_config())
        app.dispatcher = MagicMock()
        app.stop_event = MagicMock()

        with patch.object(RecordingOutageMonitor, "start") as start:
            app.start_recording_outage_monitor()

        start.assert_called_once_with()
        monitor = app.recording_outage_monitor
        self.assertIs(monitor.config_holder, app.config_holder)
        self.assertIs(monitor.dispatcher, app.dispatcher)
        self.assertIs(monitor.stop_event, app.stop_event)

    def test_nothing_is_sent_while_shutting_down(self):
        dispatcher = FakeDispatcher()
        clock = [0.0]
        event = MagicMock()
        event.is_set.return_value = True
        monitor = RecordingOutageMonitor(
            ConfigHolder(_config()),
            dispatcher,
            event,
            state_path="/nonexistent/state.json",
            monotonic=lambda: clock[0],
        )

        for _ in range(30):
            clock[0] += MINUTE
            monitor.check()

        self.assertEqual(dispatcher.attempts, 0)


class TestOutageAlertConfig(unittest.TestCase):
    def test_defaults(self):
        config = _config(record={"enabled": True})
        alert = config.cameras["front"].record.outage_alert
        self.assertFalse(alert.enabled)
        self.assertEqual(alert.threshold, 15)
        self.assertEqual(alert.reminder_interval, 6)

    def test_camera_overrides_keep_the_other_global_values(self):
        config = _config(
            record={
                "enabled": True,
                "outage_alert": {"enabled": True, "threshold": 30},
            },
            overrides={"front": {"record": {"outage_alert": {"enabled": False}}}},
        )
        self.assertFalse(config.cameras["front"].record.outage_alert.enabled)
        self.assertEqual(config.cameras["front"].record.outage_alert.threshold, 30)
        self.assertTrue(config.cameras["back"].record.outage_alert.enabled)

    def test_limits(self):
        for values in ({"threshold": 4}, {"reminder_interval": -1}, {"other": 1}):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                _config(record={"outage_alert": values})


if __name__ == "__main__":
    unittest.main()
