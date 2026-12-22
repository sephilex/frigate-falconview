"""Unit tests for detector CPU affinity and query performance helpers."""

from __future__ import annotations

import datetime
import errno
import logging
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from peewee import SqliteDatabase
from peewee_migrate import Router
from playhouse.sqlite_ext import SqliteExtDatabase

from frigate import storage
from frigate.api import event as event_api
from frigate.config.camera.record import RecordConfig
from frigate.events.cleanup import EventCleanup
from frigate.models import (
    Event,
    Previews,
    Recordings,
    ReviewSegment,
    Timeline,
    UserReviewStatus,
)
from frigate.object_detection import base as detector_base
from frigate.object_detection.base import (
    MAX_CPU_ID,
    _apply_detector_cpu_affinity,
    _parse_cpu_list,
)
from frigate.record.cleanup import RecordingCleanup
from frigate.storage import StorageMaintainer, bandwidth_equation

_MODELS = [Event, Recordings, ReviewSegment, UserReviewStatus, Previews]
_MIGRATIONS_DIR = str(Path(__file__).resolve().parents[2] / "migrations")


class _DatabaseTestCase(unittest.TestCase):
    """Bind the Frigate models to a fresh in-memory SQLite database."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, True)
        db_path = os.path.join(self.tmp_dir, "frigate.db")

        # the migrations, not the models, define which columns are nullable
        migrate_db = SqliteExtDatabase(db_path)
        logging.disable(logging.INFO)

        try:
            Router(migrate_db, migrate_dir=_MIGRATIONS_DIR).run()
        finally:
            logging.disable(logging.NOTSET)
            migrate_db.close()

        self.db = SqliteDatabase(db_path)
        self.db.bind(_MODELS, bind_refs=False, bind_backrefs=False)
        self.db.connect()
        self.addCleanup(self.db.close)

    def add_recording(
        self,
        rec_id: str,
        start: float,
        end: float,
        camera: str = "front",
        size: float = 10.0,
        motion: int = 0,
        objects: int = 0,
        create_file: bool = False,
    ) -> Path:
        path = Path(self.tmp_dir) / f"{rec_id}.mp4"

        if create_file:
            path.write_bytes(b"x")

        Recordings.insert(
            id=rec_id,
            camera=camera,
            path=str(path),
            start_time=start,
            end_time=end,
            duration=end - start,
            motion=motion,
            objects=objects,
            dBFS=0,
            segment_size=size,
        ).execute()
        return path

    def add_review(
        self,
        review_id: str,
        start: float,
        end: float | None,
        camera: str = "front",
        severity: str = "alert",
        detections: list[str] | None = None,
    ) -> None:
        ReviewSegment.insert(
            id=review_id,
            camera=camera,
            start_time=start,
            end_time=end,
            severity=severity,
            thumb_path=os.path.join(self.tmp_dir, f"{review_id}.webp"),
            data={"detections": detections or []},
        ).execute()

    def add_event(
        self, event_id: str, start: float, end: float | None, camera: str = "front"
    ) -> None:
        Event.insert(
            id=event_id,
            label="person",
            camera=camera,
            start_time=start,
            end_time=end,
            top_score=0.9,
            score=0.9,
            false_positive=False,
            zones=[],
            thumbnail="",
            region=[],
            box=[],
            area=0,
            plus_id="",
            model_hash="",
            detector_type="",
            model_type="",
            data={},
        ).execute()


class TestDetectorCpuAffinity(unittest.TestCase):
    """Verify Linux CPU list parsing and safe affinity application."""

    def test_parse_single_and_ranges(self) -> None:
        self.assertEqual(_parse_cpu_list("4-7"), {4, 5, 6, 7})
        self.assertEqual(_parse_cpu_list("0,2,4-6"), {0, 2, 4, 5, 6})
        self.assertEqual(_parse_cpu_list(" 3 "), {3})

    def test_parse_rejects_invalid_specs(self) -> None:
        for bad in ("", "4-2", "-1", "1-2-3", "abc", "4,"):
            with self.subTest(spec=bad):
                with self.assertRaises(ValueError):
                    _parse_cpu_list(bad)

    def test_parse_bounds_huge_ranges_before_materializing(self) -> None:
        self.assertEqual(len(_parse_cpu_list(f"0-{MAX_CPU_ID}")), MAX_CPU_ID + 1)

        for bad in (
            f"{MAX_CPU_ID + 1}",
            f"0-{MAX_CPU_ID + 1}",
            "0-99999999999999",
            "99999999999999-99999999999999",
        ):
            with self.subTest(spec=bad):
                with patch.object(
                    detector_base, "range", side_effect=AssertionError, create=True
                ):
                    with self.assertRaises(ValueError):
                        _parse_cpu_list(bad)

    def test_apply_warns_on_invalid_spec(self) -> None:
        set_affinity = MagicMock()

        with (
            patch.dict(os.environ, {"FRIGATE_DETECTOR_CPU_AFFINITY": "0-99999999"}),
            patch.object(os, "sched_getaffinity", lambda pid: {0, 1}, create=True),
            patch.object(os, "sched_setaffinity", set_affinity, create=True),
            self.assertLogs(detector_base.logger, "WARNING") as logs,
        ):
            _apply_detector_cpu_affinity("cpu1")

        set_affinity.assert_not_called()
        self.assertIn("keeping default", logs.output[0])

    def test_apply_keeps_default_on_os_error(self) -> None:
        def fail(pid: int, cpus: set[int]) -> None:
            raise OSError("not permitted")

        with (
            patch.dict(os.environ, {"FRIGATE_DETECTOR_CPU_AFFINITY": "0"}),
            patch.object(os, "sched_getaffinity", lambda pid: {0, 1}, create=True),
            patch.object(os, "sched_setaffinity", fail, create=True),
            self.assertLogs(detector_base.logger, "WARNING") as logs,
        ):
            _apply_detector_cpu_affinity("cpu1")

        self.assertIn("not permitted", logs.output[0])

    def test_apply_noop_without_sched_setaffinity(self) -> None:
        # platforms such as macOS have no sched_setaffinity at all
        fake_os = SimpleNamespace(
            environ={"FRIGATE_DETECTOR_CPU_AFFINITY": "0-1"},
            sched_getaffinity=MagicMock(),
        )

        with patch.object(detector_base, "os", fake_os):
            _apply_detector_cpu_affinity("cpu1")

        fake_os.sched_getaffinity.assert_not_called()

    def test_apply_noop_when_unset(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FRIGATE_DETECTOR_CPU_AFFINITY", None)
            _apply_detector_cpu_affinity("cpu1")

    def test_apply_intersects_with_allowed_cpus(self) -> None:
        applied: list[tuple[int, set[int]]] = []

        def fake_get(pid: int) -> set[int]:
            return {0, 1, 4, 5}

        def fake_set(pid: int, cpus: set[int]) -> None:
            applied.append((pid, set(cpus)))

        with (
            patch.dict(os.environ, {"FRIGATE_DETECTOR_CPU_AFFINITY": "4-7"}),
            patch.object(os, "sched_getaffinity", fake_get, create=True),
            patch.object(os, "sched_setaffinity", fake_set, create=True),
        ):
            _apply_detector_cpu_affinity("rknn_0")

        self.assertEqual(applied, [(0, {4, 5})])

    def test_apply_skips_on_empty_intersection(self) -> None:
        applied: list[tuple[int, set[int]]] = []

        with (
            patch.dict(os.environ, {"FRIGATE_DETECTOR_CPU_AFFINITY": "6-7"}),
            patch.object(
                os, "sched_getaffinity", lambda pid: {0, 1, 2, 3}, create=True
            ),
            patch.object(
                os,
                "sched_setaffinity",
                lambda pid, cpus: applied.append((pid, cpus)),
                create=True,
            ),
        ):
            _apply_detector_cpu_affinity("rknn_0")

        self.assertEqual(applied, [])


class TestStorageBandwidth(_DatabaseTestCase):
    """Bandwidth estimation and storage cleanup paging in storage.py."""

    def _maintainer(self) -> StorageMaintainer:
        config = SimpleNamespace(cameras={"front": SimpleNamespace()})
        return StorageMaintainer(config, MagicMock())  # type: ignore[arg-type]

    def test_bandwidth_equation_guards_zero_length_segments(self) -> None:
        sql, _ = Recordings.select(bandwidth_equation).sql()
        self.assertIn("NULLIF", sql.upper())

    def test_zero_length_segments_are_ignored(self) -> None:
        for i in range(3):
            self.add_recording(f"zero{i}", 100.0 + i, 100.0 + i)

        self.add_recording("real", 200.0, 210.0, size=1.0)
        bandwidth = self._maintainer()._average_bandwidth("front")

        self.assertAlmostEqual(bandwidth, 360.0)

    def test_only_zero_length_segments_give_zero_bandwidth(self) -> None:
        self.add_recording("zero", 100.0, 100.0)

        self.assertEqual(self._maintainer()._average_bandwidth("front"), 0.0)

    def test_skips_average_without_segments(self) -> None:
        maintainer = self._maintainer()

        with patch.object(StorageMaintainer, "_average_bandwidth") as average:
            maintainer.calculate_camera_bandwidth()

        average.assert_not_called()
        self.assertEqual(
            maintainer.camera_storage_stats["front"],
            {"needs_refresh": True, "bandwidth": 0},
        )

    def test_keyset_pages_cover_every_recording_once(self) -> None:
        # duplicate start times must not be skipped or repeated across pages
        starts = [10.0, 10.0, 10.0, 20.0, 20.0, 30.0, 40.0]

        for i, start in enumerate(starts):
            self.add_recording(f"r{i}", start, start + 10)

        rows = list(self._maintainer()._iter_recordings_by_start_time(page_size=2))

        self.assertEqual([r.id for r in rows], [f"r{i}" for i in range(7)])

    def test_reduce_storage_consumption_spans_pages(self) -> None:
        for i in range(7):
            self.add_recording(f"r{i}", 10.0 * i, 10.0 * i + 10, create_file=True)

        maintainer = self._maintainer()
        maintainer.camera_storage_stats = {
            "front": {"needs_refresh": False, "bandwidth": 25}
        }

        with patch.object(storage, "RECORDINGS_PAGE_SIZE", 2):
            maintainer.reduce_storage_consumption()

        remaining = [r.id for r in Recordings.select().order_by(Recordings.id)]
        self.assertEqual(remaining, ["r3", "r4", "r5", "r6"])

    def test_maintenance_pass_logs_and_survives_errors(self) -> None:
        maintainer = self._maintainer()

        with (
            patch.object(
                StorageMaintainer,
                "calculate_camera_bandwidth",
                side_effect=RuntimeError("db down"),
            ),
            self.assertLogs(storage.logger, "ERROR"),
        ):
            maintainer._run_maintenance_pass(initial=True)


class TestRecordingCleanupRetention(_DatabaseTestCase):
    """Review bounds and deleted camera lookup in record/cleanup.py."""

    def _cleanup(self) -> RecordingCleanup:
        record = RecordConfig(
            enabled=True,
            continuous={"days": 1},
            motion={"days": 1},
            alerts={"pre_capture": 5, "retain": {"days": 10}},
            detections={"pre_capture": 5, "retain": {"days": 10}},
        )
        config = SimpleNamespace(
            record=record,
            cameras={"front": SimpleNamespace(name="front", record=record)},
        )
        return RecordingCleanup(config, MagicMock())  # type: ignore[arg-type]

    def test_keeps_segment_covered_by_pre_capture_past_expiry(self) -> None:
        expire = (datetime.datetime.now() - datetime.timedelta(days=1)).timestamp()
        # the segment ends before the expiry date, the alert starts after it
        # but its 5 second pre capture still reaches back into the segment
        self.add_recording("kept", expire - 4, expire - 1.5, motion=10, objects=1)
        self.add_recording("old", expire - 600, expire - 590, motion=10, objects=1)
        self.add_review("alert", expire + 2, expire + 20)

        self._cleanup().expire_recordings()

        remaining = [r.id for r in Recordings.select()]
        self.assertEqual(remaining, ["kept"])

    def test_recordings_expire_while_clips_cannot_be_deleted(self) -> None:
        old = (datetime.datetime.now() - datetime.timedelta(days=30)).timestamp()
        self.add_recording("old", old, old + 10)
        # would be kept by an alert that is not expired
        self.add_recording("active", old + 10, old + 20, motion=50, objects=2)
        self.add_review("alert", old, old + 20)
        Previews.insert(
            id="preview",
            camera="front",
            path="/media/frigate/clips/previews/front/preview.mp4",
            start_time=old,
            end_time=old + 10,
            duration=10,
        ).execute()
        real_unlink = Path.unlink
        broken = True

        def unlink(path: Path, missing_ok: bool = False) -> None:
            if broken and (path.suffix == ".webp" or "previews" in path.parts):
                raise OSError(errno.EIO, os.strerror(errno.EIO))
            real_unlink(path, missing_ok=missing_ok)

        cleanup = self._cleanup()
        error = OSError(errno.EIO, os.strerror(errno.EIO))
        with (
            patch.object(Path, "unlink", unlink),
            patch.object(cleanup, "clean_tmp_previews"),
            patch.object(cleanup, "clean_tmp_clips", side_effect=error),
            patch.object(cleanup, "truncate_wal") as truncate_wal,
            patch("frigate.record.cleanup.remove_empty_directories"),
        ):
            cleanup.run_cleanup_pass(True)
            truncate_wal.assert_called_once()
            self.assertEqual(Recordings.select().count(), 0)
            # kept, so that their files are deleted once the disk is back
            self.assertEqual(ReviewSegment.select().count(), 1)
            self.assertEqual(Previews.select().count(), 1)

            broken = False
            cleanup.run_cleanup_pass(True)
        self.assertEqual(ReviewSegment.select().count(), 0)
        self.assertEqual(Previews.select().count(), 0)

    def test_snapshots_stay_registered_until_they_are_deleted(self) -> None:
        snapshots = SimpleNamespace(retain=SimpleNamespace(objects={}, default=1))
        config = SimpleNamespace(
            snapshots=snapshots,
            cameras={"front": SimpleNamespace(snapshots=snapshots)},
        )
        self.add_event("listed", 1000.0, 1010.0)
        self.add_event("removed", 1000.0, 1010.0, camera="gone")
        Event.update(has_snapshot=True, retain_indefinitely=False).execute()
        cleanup = EventCleanup(config, MagicMock(), MagicMock())  # type: ignore[arg-type]
        registered = Event.select().where(Event.has_snapshot == True)  # noqa: E712
        error = OSError(errno.EIO, os.strerror(errno.EIO))

        with patch.object(Path, "unlink", side_effect=error):
            cleanup.expire_snapshots()
        self.assertEqual(registered.count(), 2)

        cleanup.expire_snapshots()
        self.assertEqual(registered.count(), 0)

    def test_events_are_kept_until_their_thumbnail_is_deleted(self) -> None:
        self.db.bind([Timeline], bind_refs=False, bind_backrefs=False)
        self.add_event("expired", 1000.0, 1010.0)
        Event.update(has_clip=False, has_snapshot=False).execute()
        cleanup = EventCleanup(
            SimpleNamespace(cameras={}),  # type: ignore[arg-type]
            MagicMock(),
            MagicMock(),
        )
        error = OSError(errno.EIO, os.strerror(errno.EIO))

        with (
            patch.object(cleanup, "expire_clips", return_value=[]),
            patch.object(cleanup, "expire_snapshots"),
        ):
            with patch.object(Path, "unlink", side_effect=error):
                cleanup.run_cleanup_pass()
            self.assertEqual(Event.select().count(), 1)

            cleanup.run_cleanup_pass()
            self.assertEqual(Event.select().count(), 0)

    def test_deleted_camera_lookup_uses_recursive_cte(self) -> None:
        old = (datetime.datetime.now() - datetime.timedelta(days=30)).timestamp()
        self.add_recording("gone1", old, old + 10, camera="removed_a")
        self.add_recording("gone2", old + 10, old + 20, camera="removed_b")
        self.add_recording("live", time.time() - 60, time.time() - 50)

        executed: list[str] = []
        original = self.db.execute_sql

        def record_sql(sql: str, *args: Any, **kwargs: Any) -> Any:
            executed.append(sql)
            return original(sql, *args, **kwargs)

        with patch.object(self.db, "execute_sql", side_effect=record_sql):
            self._cleanup().expire_recordings()

        self.assertTrue(any("WITH RECURSIVE cams" in sql for sql in executed))
        self.assertEqual([r.id for r in Recordings.select()], ["live"])

    def test_run_logs_and_survives_errors(self) -> None:
        cleanup = self._cleanup()
        cleanup.config.safe_mode = False
        # two passes, then stop
        cleanup.stop_event.wait.side_effect = [False, False, True]

        with (
            patch.object(cleanup, "clean_tmp_previews") as clean_previews,
            patch.object(cleanup, "clean_tmp_clips"),
            patch.object(
                cleanup, "expire_recordings", side_effect=RuntimeError("db down")
            ) as expire,
            self.assertLogs("frigate.record.cleanup", "ERROR") as logs,
        ):
            cleanup.run()

        # the first pass failed, the thread kept running for the second one
        expire.assert_called_once()
        self.assertEqual(clean_previews.call_count, 2)
        self.assertIn("Recording cleanup pass failed", logs.output[0])


class TestEventsSearchReviewJoin(_DatabaseTestCase):
    """Edge cases of the events_search review segment join."""

    def setUp(self) -> None:
        super().setUp()
        event_api._review_duration_cache.clear()
        self.addCleanup(event_api._review_duration_cache.clear)

    def _joined(self, max_review_duration: float) -> dict[str, str | None]:
        query = (
            Event.select(Event.id, ReviewSegment.id.alias("review_id"))
            .join(
                ReviewSegment,
                event_api.JOIN.LEFT_OUTER,
                on=event_api._review_segment_join(max_review_duration),
            )
            .dicts()
        )
        return {row["id"]: row["review_id"] for row in query}

    def test_max_review_duration_uses_longest_closed_segment(self) -> None:
        self.add_review("short", 100.0, 130.0)
        self.add_review("long", 200.0, 300.0)
        self.add_review("other_cam", 0.0, 5000.0, camera="back")

        self.assertEqual(event_api._max_review_duration(["front"]), 100.0)

    def test_max_review_duration_clamps_stale_open_segments(self) -> None:
        now = datetime.datetime.now().timestamp()
        self.add_review("closed", 100.0, 110.0)
        # left open by a crash two days ago, ignored
        self.add_review("stale", now - 2 * 86400, None)

        self.assertEqual(event_api._max_review_duration(["front"]), 10.0)

        event_api._review_duration_cache.clear()
        self.add_review("open", now - 120, None)

        self.assertGreaterEqual(event_api._max_review_duration(["front"]), 120.0)
        self.assertLess(event_api._max_review_duration(["front"]), 86400.0)

    def test_join_requires_same_camera(self) -> None:
        self.add_event("ev", 100.0, 110.0)
        self.add_review("rv", 100.0, 120.0, camera="back", detections=["ev"])

        self.assertEqual(self._joined(60.0), {"ev": None})

    def test_join_allows_recovered_event_slack(self) -> None:
        # a crash recovered event can end before the segment listing it starts
        self.add_event("ev", 100.0, 101.0)
        self.add_review("rv", 130.0, 160.0, detections=["ev"])

        self.assertEqual(self._joined(30.0), {"ev": "rv"})
        self.assertEqual(self._joined(10.0), {"ev": None})

    def test_join_bounds_far_segments(self) -> None:
        self.add_event("open", 100.0, None)
        self.add_review("near", 150.0, 200.0, detections=["open"])
        self.add_review("far", 5000.0, 5060.0, detections=["open"])

        joined = (
            Event.select(ReviewSegment.id.alias("review_id"))
            .join(
                ReviewSegment,
                event_api.JOIN.INNER,
                on=event_api._review_segment_join(60.0),
            )
            .where(Event.id == "open")
            .dicts()
        )

        # an in progress event joins every later segment listing it
        self.assertEqual({row["review_id"] for row in joined}, {"near", "far"})
        self.add_event("closed", 100.0, 110.0)
        ReviewSegment.update(data={"detections": ["closed"]}).where(
            ReviewSegment.id == "far"
        ).execute()
        self.assertIsNone(self._joined(60.0)["closed"])


if __name__ == "__main__":
    unittest.main()
