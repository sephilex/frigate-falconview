"""Tests for database vacuum and WAL checkpoint maintenance."""

import datetime
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from playhouse.sqlite_ext import SqliteExtDatabase

from frigate.config.database import DatabaseConfig, SqliteVacuumConfig
from frigate.db.maintenance import (
    VacuumDecision,
    checkpoint_wal_if_needed,
    run_migrations,
    vacuum_if_needed,
)

NOW = datetime.datetime(2026, 12, 7, 12, 0, 0)


class VacuumTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.config_dir = os.path.join(self.tmp_dir.name, "config")
        os.mkdir(self.config_dir)
        self.state_path = os.path.join(self.config_dir, ".vacuum")
        self.db_path = os.path.join(self.tmp_dir.name, "frigate.db")
        self.db = SqliteExtDatabase(self.db_path)
        self.addCleanup(self.db.close)

        # a database without auto_vacuum keeps freed pages on the freelist
        self.db.execute_sql("CREATE TABLE blobs (data BLOB)")
        for _ in range(200):
            self.db.execute_sql("INSERT INTO blobs VALUES (randomblob(4000))")

    def _free_half(self) -> None:
        self.db.execute_sql("DELETE FROM blobs WHERE rowid % 2 = 0")

    def _freelist_count(self) -> int:
        return int(self.db.execute_sql("PRAGMA freelist_count").fetchone()[0])

    def _write_state(self, when: datetime.datetime) -> None:
        with open(self.state_path, "w") as f:
            f.write(str(when.timestamp()))

    def _read_state(self) -> str | None:
        if not os.path.exists(self.state_path):
            return None

        with open(self.state_path) as f:
            return f.read()

    def _vacuum(self, **overrides: object) -> VacuumDecision:
        cfg = SqliteVacuumConfig(**overrides)  # type: ignore[arg-type]
        return vacuum_if_needed(self.db, cfg, now=NOW, config_dir=self.config_dir)


class TestVacuumFreelistGate(VacuumTestCase):
    def test_runs_when_freelist_above_threshold(self) -> None:
        self._free_half()
        self.assertGreater(self._freelist_count(), 0)

        decision = self._vacuum()

        self.assertTrue(decision.ran)
        self.assertEqual(decision.reason, "vacuumed")
        assert decision.freelist_ratio is not None
        self.assertGreaterEqual(decision.freelist_ratio, 0.15)
        self.assertEqual(self._freelist_count(), 0)
        self.assertEqual(self._read_state(), str(NOW.timestamp()))

    def test_skips_when_freelist_below_threshold(self) -> None:
        self.assertEqual(self._freelist_count(), 0)

        decision = self._vacuum()

        self.assertFalse(decision.ran)
        self.assertEqual(decision.reason, "freelist")
        self.assertEqual(decision.freelist_ratio, 0.0)
        # a skipped run must not reset the interval
        self.assertIsNone(self._read_state())

    def test_zero_ratio_always_runs(self) -> None:
        self.assertEqual(self._freelist_count(), 0)

        decision = self._vacuum(min_freelist_ratio=0.0)

        self.assertTrue(decision.ran)
        self.assertEqual(self._read_state(), str(NOW.timestamp()))


class TestVacuumConfigGates(VacuumTestCase):
    def test_disabled(self) -> None:
        self._free_half()

        decision = self._vacuum(enabled=False)

        self.assertEqual(decision, VacuumDecision(ran=False, reason="disabled"))
        self.assertGreater(self._freelist_count(), 0)
        self.assertIsNone(self._read_state())

    def test_skips_within_interval(self) -> None:
        self._free_half()
        last = NOW - datetime.timedelta(days=13)
        self._write_state(last)

        decision = self._vacuum(interval_days=14)

        self.assertFalse(decision.ran)
        self.assertEqual(decision.reason, "interval")
        self.assertEqual(self._read_state(), str(last.timestamp()))

    def test_runs_after_interval(self) -> None:
        self._free_half()
        self._write_state(NOW - datetime.timedelta(days=15))

        decision = self._vacuum(interval_days=14)

        self.assertTrue(decision.ran)
        self.assertEqual(self._read_state(), str(NOW.timestamp()))

    def test_custom_interval(self) -> None:
        self._free_half()
        self._write_state(NOW - datetime.timedelta(days=2))

        self.assertTrue(self._vacuum(interval_days=1).ran)

    def test_unreadable_state_is_treated_as_due(self) -> None:
        self._free_half()
        with open(self.state_path, "w") as f:
            f.write("not a timestamp")

        self.assertTrue(self._vacuum().ran)

    def test_insufficient_disk_space(self) -> None:
        self._free_half()
        db_size = os.path.getsize(self.db_path)
        usage = shutil._ntuple_diskusage(  # type: ignore[attr-defined]
            total=db_size * 10, used=db_size * 10, free=db_size
        )

        with patch("frigate.db.maintenance.shutil.disk_usage", return_value=usage):
            decision = self._vacuum(require_free_disk_ratio=1.1)

        self.assertFalse(decision.ran)
        self.assertEqual(decision.reason, "disk_space")
        self.assertGreater(self._freelist_count(), 0)
        self.assertIsNone(self._read_state())

    def test_sufficient_disk_space(self) -> None:
        self._free_half()
        db_size = os.path.getsize(self.db_path)
        usage = shutil._ntuple_diskusage(  # type: ignore[attr-defined]
            total=db_size * 10, used=0, free=db_size * 2
        )

        with patch(
            "frigate.db.maintenance.shutil.disk_usage", return_value=usage
        ) as disk_usage:
            decision = self._vacuum(require_free_disk_ratio=1.1)

        self.assertTrue(decision.ran)
        disk_usage.assert_called_once_with(self.tmp_dir.name)

    def test_disk_check_disabled_with_zero_ratio(self) -> None:
        self._free_half()

        with patch("frigate.db.maintenance.shutil.disk_usage") as disk_usage:
            decision = self._vacuum(require_free_disk_ratio=0.0)

        self.assertTrue(decision.ran)
        disk_usage.assert_not_called()


class TestCheckpointWal(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.cfg = DatabaseConfig(path=os.path.join(self.tmp_dir.name, "frigate.db"))

    def test_missing_wal_does_not_raise(self) -> None:
        self.assertFalse(checkpoint_wal_if_needed(self.cfg, 10))

    def _grow_wal(self) -> SqliteExtDatabase:
        # keep a connection open so the WAL is not checkpointed on close
        writer = SqliteExtDatabase(
            self.cfg.path, pragmas={"journal_mode": "wal", "wal_autocheckpoint": 0}
        )
        self.addCleanup(writer.close)
        writer.execute_sql("CREATE TABLE blobs (data BLOB)")
        for _ in range(100):
            writer.execute_sql("INSERT INTO blobs VALUES (randomblob(20000))")

        return writer

    def test_small_wal_is_left_alone(self) -> None:
        self._grow_wal()
        wal_size = os.path.getsize(f"{self.cfg.path}-wal")

        self.assertFalse(checkpoint_wal_if_needed(self.cfg, 10))
        self.assertEqual(os.path.getsize(f"{self.cfg.path}-wal"), wal_size)

    def test_large_wal_is_truncated(self) -> None:
        self._grow_wal()
        self.assertGreater(os.path.getsize(f"{self.cfg.path}-wal"), 1024 * 1024)

        self.assertTrue(checkpoint_wal_if_needed(self.cfg, 1))
        self.assertEqual(os.path.getsize(f"{self.cfg.path}-wal"), 0)


class TestRunMigrations(unittest.TestCase):
    def test_applies_migrations_and_backs_up_first(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            cfg = DatabaseConfig(path=os.path.join(tmp_dir, "frigate.db"))
            seed = SqliteExtDatabase(cfg.path)
            seed.execute_sql("PRAGMA user_version = 0")
            seed.close()

            run_migrations(cfg)

            self.assertTrue(os.path.exists(os.path.join(tmp_dir, "backup.db")))
            db = SqliteExtDatabase(cfg.path)
            tables = db.get_tables()
            db.close()
            self.assertIn("event", tables)
            self.assertIn("migratehistory", tables)

            # nothing is pending on the second run, so no new backup is made
            os.remove(os.path.join(tmp_dir, "backup.db"))
            run_migrations(cfg)
            self.assertFalse(os.path.exists(os.path.join(tmp_dir, "backup.db")))
