"""Tests for SQLite recordings summary covering index migration and seeks."""

from __future__ import annotations

import importlib.util
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from peewee import SqliteDatabase
from peewee_migrate import Router

from frigate.api.record import _get_recordings_time_range
from frigate.config.database import DatabaseConfig
from frigate.const import MAX_SEGMENT_DURATION
from frigate.db.maintenance import run_migrations


class TestSqliteRecordingsSummaryIndex(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "frigate.db")
        run_migrations(DatabaseConfig(path=self.db_path))

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_migration_501_replaces_legacy_index(self) -> None:
        conn = sqlite3.connect(self.db_path)
        try:
            applied = {
                row[0] for row in conn.execute("SELECT name FROM migratehistory")
            }
            self.assertIn("501_fv_recordings_summary_covering", applied)

            indexes = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'index' AND tbl_name = 'recordings'"
                )
            }
            self.assertIn("recordings_camera_start_time_covering", indexes)
            self.assertNotIn("recordings_api_recordings_summary", indexes)
        finally:
            conn.close()

    def test_query_plans_use_covering_indexes(self) -> None:
        conn = sqlite3.connect(self.db_path)
        try:
            plan_all_min = " ".join(
                str(r[3])
                for r in conn.execute(
                    "EXPLAIN QUERY PLAN "
                    "SELECT start_time FROM recordings "
                    "WHERE start_time IS NOT NULL "
                    "ORDER BY start_time ASC LIMIT 1"
                )
            )
            plan_all_max = " ".join(
                str(r[3])
                for r in conn.execute(
                    "EXPLAIN QUERY PLAN "
                    "SELECT start_time FROM recordings "
                    "WHERE start_time IS NOT NULL "
                    "ORDER BY start_time DESC LIMIT 1"
                )
            )
            plan_cam_min = " ".join(
                str(r[3])
                for r in conn.execute(
                    "EXPLAIN QUERY PLAN "
                    "SELECT start_time FROM recordings "
                    "WHERE camera = ? AND start_time IS NOT NULL "
                    "ORDER BY start_time ASC LIMIT 1",
                    ("front_door",),
                )
            )
            plan_summary = " ".join(
                str(r[3])
                for r in conn.execute(
                    "EXPLAIN QUERY PLAN "
                    "SELECT MIN(start_time), SUM(duration), SUM(motion), SUM(objects) "
                    "FROM recordings "
                    "WHERE camera = ? AND start_time >= ? AND end_time >= ? "
                    "AND start_time <= ? "
                    "GROUP BY CAST(start_time + ? AS INTEGER) / 3600 "
                    "ORDER BY MAX(start_time) DESC",
                    ("front_door", 100.0 - MAX_SEGMENT_DURATION, 100.0, 5000.0, 0.0),
                )
            )

            self.assertIn("COVERING INDEX", plan_all_min)
            self.assertIn("COVERING INDEX", plan_all_max)
            self.assertIn("COVERING INDEX", plan_cam_min)
            self.assertIn("COVERING INDEX", plan_summary)
            self.assertIn("recordings_camera_start_time_covering", plan_summary)
        finally:
            conn.close()

    def test_get_recordings_time_range_matches_min_max(self) -> None:
        db = SqliteDatabase(self.db_path)
        try:
            self.assertEqual(
                _get_recordings_time_range(db, [], all_cameras=True), (None, None)
            )
            self.assertEqual(
                _get_recordings_time_range(db, ["cam_a"], all_cameras=False),
                (None, None),
            )

            rows = [
                ("r1", "cam_a", "/a/1.mp4", 100.0, 110.0, 10.0, 0.0),
                ("r2", "cam_a", "/a/2.mp4", 500.0, 510.0, 10.0, 0.0),
                ("r3", "cam_b", "/b/1.mp4", 50.0, 60.0, 10.0, 0.0),
                ("r4", "cam_b", "/b/2.mp4", 300.0, 310.0, 10.0, 0.0),
            ]
            for row in rows:
                db.execute_sql(
                    "INSERT INTO recordings "
                    "(id, camera, path, start_time, end_time, duration, segment_size) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    row,
                )

            self.assertEqual(
                _get_recordings_time_range(db, ["cam_a"], all_cameras=False),
                (100.0, 500.0),
            )
            self.assertEqual(
                _get_recordings_time_range(db, ["cam_a", "missing"], all_cameras=False),
                (100.0, 500.0),
            )
            self.assertEqual(
                _get_recordings_time_range(db, ["cam_a", "cam_b"], all_cameras=False),
                (50.0, 500.0),
            )
            self.assertEqual(
                _get_recordings_time_range(db, ["cam_a", "cam_b"], all_cameras=True),
                (50.0, 500.0),
            )
            self.assertEqual(
                _get_recordings_time_range(db, [], all_cameras=False),
                (None, None),
            )
        finally:
            db.close()

    def _run_501_with_stdlib_build(self, tmp: str, schema: list[str]) -> SqliteDatabase:
        """Run migration 501 as if the driver could only sort in memory."""
        db_path = os.path.join(tmp, "fallback.db")
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            for statement in schema:
                conn.execute(statement)
            conn.commit()
        finally:
            conn.close()

        src_path = os.path.abspath(
            os.path.join(
                os.path.dirname(__file__),
                "..",
                "..",
                "migrations",
                "501_fv_recordings_summary_covering.py",
            )
        )
        spec = importlib.util.spec_from_file_location("mig_501_test", src_path)
        assert spec is not None and spec.loader is not None
        mig_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mig_mod)

        mig_dir = os.path.join(tmp, "migs")
        os.makedirs(mig_dir)
        db = SqliteDatabase(db_path, pragmas={"journal_mode": "wal"})
        db.connect()
        self.addCleanup(db.close)
        router = Router(db, migrate_dir=mig_dir)
        router.migrator  # creates the history table before connect is patched
        with (
            patch.object(
                mig_mod, "_driver_forces_memory_temp_store", return_value=True
            ),
            patch.object(
                mig_mod, "_stdlib_supports_file_temp_store", return_value=True
            ),
            patch.object(
                router, "read", return_value=(mig_mod.migrate, mig_mod.rollback)
            ),
            # opening the database here with a second SQLite library would
            # release the locks the migration connection holds
            patch.object(
                mig_mod.sqlite3,
                "connect",
                side_effect=AssertionError("opened the database in process"),
            ),
        ):
            try:
                router.run_one(
                    "501_fv_recordings_summary_covering", router.migrator, fake=False
                )
            except RuntimeError as err:
                self.build_error = str(err)
        return db

    def _applied(self, db: SqliteDatabase) -> set[str]:
        rows = db.execute_sql("SELECT name FROM migratehistory").fetchall()
        return {row[0] for row in rows}

    def test_migration_501_stdlib_build_runs_out_of_process(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = self._run_501_with_stdlib_build(
                tmp,
                [
                    'CREATE TABLE "recordings" ('
                    '"id" VARCHAR(30) PRIMARY KEY, '
                    '"camera" VARCHAR(20), '
                    '"start_time" REAL, '
                    '"end_time" REAL, '
                    '"duration" REAL, '
                    '"motion" INT, '
                    '"objects" INT)',
                    'CREATE INDEX "recordings_api_recordings_summary" ON "recordings" '
                    '("camera", "start_time" DESC, "duration", "motion", "objects")',
                ],
            )
            indexes = {
                row[0]
                for row in db.execute_sql(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'index' AND tbl_name = 'recordings'"
                ).fetchall()
            }
            self.assertIn("recordings_camera_start_time_covering", indexes)
            self.assertNotIn("recordings_api_recordings_summary", indexes)
            self.assertIn("501_fv_recordings_summary_covering", self._applied(db))
            db.close()

    def test_migration_501_failed_stdlib_build_is_not_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = self._run_501_with_stdlib_build(tmp, [])
            self.assertIn("no such table: main.recordings", self.build_error)
            self.assertNotIn("501_fv_recordings_summary_covering", self._applied(db))
            db.close()
