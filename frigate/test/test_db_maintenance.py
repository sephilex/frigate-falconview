"""Tests for database vacuum and WAL checkpoint maintenance."""

import datetime
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from peewee import OperationalError
from playhouse.sqlite_ext import SqliteExtDatabase

from frigate.config.database import DatabaseConfig, SqliteVacuumConfig
from frigate.db import maintenance
from frigate.db.maintenance import (
    VacuumDecision,
    checkpoint_wal_if_needed,
    run_migrations,
    sqlite_database_has_data,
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
            total=db_size * 10, used=0, free=db_size * 3
        )

        # the temporary directory shares the filesystem, so 2 x 1.1 is needed
        with (
            patch.object(
                maintenance, "_sqlite_temp_dir", return_value=self.tmp_dir.name
            ),
            patch(
                "frigate.db.maintenance.shutil.disk_usage", return_value=usage
            ) as disk_usage,
        ):
            decision = self._vacuum(require_free_disk_ratio=1.1)

        self.assertTrue(decision.ran)
        disk_usage.assert_called_once_with(self.tmp_dir.name)

    def test_shared_filesystem_needs_room_for_both_copies(self) -> None:
        self._free_half()
        db_size = os.path.getsize(self.db_path)
        usage = shutil._ntuple_diskusage(  # type: ignore[attr-defined]
            total=db_size * 10, used=0, free=int(db_size * 1.5)
        )

        with (
            patch.object(
                maintenance, "_sqlite_temp_dir", return_value=self.tmp_dir.name
            ),
            patch("frigate.db.maintenance.shutil.disk_usage", return_value=usage),
        ):
            decision = self._vacuum(require_free_disk_ratio=1.0)

        self.assertFalse(decision.ran)
        self.assertEqual(decision.reason, "disk_space")

    def test_separate_temp_filesystem_is_checked_too(self) -> None:
        self._free_half()
        db_size = os.path.getsize(self.db_path)
        temp_dir = os.path.join(self.tmp_dir.name, "sqlite-tmp")
        os.mkdir(temp_dir)
        plenty = shutil._ntuple_diskusage(  # type: ignore[attr-defined]
            total=db_size * 10, used=0, free=db_size * 5
        )
        little = shutil._ntuple_diskusage(  # type: ignore[attr-defined]
            total=db_size * 10, used=0, free=db_size // 2
        )
        real_stat = os.stat

        def fake_stat(path, *args, **kwargs):
            result = real_stat(path, *args, **kwargs)

            if path == temp_dir:
                return MagicMock(st_dev=result.st_dev + 1)

            return result

        with (
            patch.object(maintenance, "_sqlite_temp_dir", return_value=temp_dir),
            patch("frigate.db.maintenance.os.stat", side_effect=fake_stat),
            patch(
                "frigate.db.maintenance.shutil.disk_usage",
                side_effect=lambda d: little if d == temp_dir else plenty,
            ),
        ):
            decision = self._vacuum(require_free_disk_ratio=1.1)

        self.assertFalse(decision.ran)
        self.assertEqual(decision.reason, "disk_space")

    def test_wal_counts_toward_the_required_space(self) -> None:
        self._free_half()
        db_size = os.path.getsize(self.db_path)

        with open(f"{self.db_path}-wal", "wb") as f:
            f.write(b"\0" * db_size * 4)

        usage = shutil._ntuple_diskusage(  # type: ignore[attr-defined]
            total=db_size * 100, used=0, free=db_size * 3
        )

        with (
            patch.object(
                maintenance, "_sqlite_temp_dir", return_value=self.tmp_dir.name
            ),
            patch("frigate.db.maintenance.shutil.disk_usage", return_value=usage),
        ):
            decision = maintenance._vacuum_disk_shortfall(self.db_path, 1.0)

        self.assertIsNotNone(decision)
        os.remove(f"{self.db_path}-wal")

    def test_temp_dir_follows_sqlite_tmpdir(self) -> None:
        with patch.dict(os.environ, {"SQLITE_TMPDIR": self.tmp_dir.name}):
            self.assertEqual(maintenance._sqlite_temp_dir(), self.tmp_dir.name)

        with patch.dict(
            os.environ, {"SQLITE_TMPDIR": "/does/not/exist", "TMPDIR": self.config_dir}
        ):
            self.assertEqual(maintenance._sqlite_temp_dir(), self.config_dir)

    def test_default_free_disk_ratio(self) -> None:
        self.assertEqual(SqliteVacuumConfig().require_free_disk_ratio, 2.0)

    def test_vacuum_failure_does_not_raise(self) -> None:
        self._free_half()
        db = MagicMock(wraps=self.db)
        db.database = self.db.database

        def execute(sql, *args, **kwargs):
            if sql.startswith("VACUUM"):
                raise OperationalError("database or disk is full")

            return self.db.execute_sql(sql, *args, **kwargs)

        db.execute_sql.side_effect = execute
        cfg = SqliteVacuumConfig(require_free_disk_ratio=0.0)

        with self.assertLogs("frigate.db.maintenance", level="ERROR"):
            decision = vacuum_if_needed(db, cfg, now=NOW, config_dir=self.config_dir)

        self.assertFalse(decision.ran)
        self.assertEqual(decision.reason, "error")
        self.assertIsNone(self._read_state())

    def test_unwritable_state_file_is_tolerated(self) -> None:
        self._free_half()

        with (
            patch("builtins.open", side_effect=IsADirectoryError("state")),
            self.assertLogs("frigate.db.maintenance", level="ERROR"),
        ):
            decision = self._vacuum(require_free_disk_ratio=0.0)

        self.assertTrue(decision.ran)

    def test_disk_check_disabled_with_zero_ratio(self) -> None:
        self._free_half()

        with patch("frigate.db.maintenance.shutil.disk_usage") as disk_usage:
            decision = self._vacuum(require_free_disk_ratio=0.0)

        self.assertTrue(decision.ran)
        disk_usage.assert_not_called()


class TestVacuumWithAutoVacuumFull(unittest.TestCase):
    """Frigate opens SQLite with auto_vacuum FULL, which keeps the freelist empty."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.config_dir = self.tmp_dir.name
        self.db = SqliteExtDatabase(
            os.path.join(self.tmp_dir.name, "frigate.db"),
            pragmas={"auto_vacuum": "FULL"},
        )
        self.addCleanup(self.db.close)
        self.db.execute_sql("CREATE TABLE blobs (data BLOB)")
        self.db.execute_sql("INSERT INTO blobs VALUES (randomblob(40000))")
        self.db.execute_sql("DELETE FROM blobs")

    def test_freelist_gate_is_bypassed(self) -> None:
        self.assertEqual(self.db.execute_sql("PRAGMA auto_vacuum").fetchone()[0], 1)

        decision = vacuum_if_needed(
            self.db,
            SqliteVacuumConfig(require_free_disk_ratio=0.0),
            now=NOW,
            config_dir=self.config_dir,
        )

        self.assertTrue(decision.ran)
        self.assertEqual(decision.freelist_ratio, 0.0)

    def test_interval_still_applies(self) -> None:
        with open(os.path.join(self.config_dir, ".vacuum"), "w") as f:
            f.write(str((NOW - datetime.timedelta(days=1)).timestamp()))

        decision = vacuum_if_needed(
            self.db, SqliteVacuumConfig(), now=NOW, config_dir=self.config_dir
        )

        self.assertFalse(decision.ran)
        self.assertEqual(decision.reason, "interval")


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

    def test_busy_checkpoint_returns_false(self) -> None:
        self._grow_wal()
        db = MagicMock()
        db.execute_sql.return_value.fetchone.return_value = (1, 10, 5)

        with (
            patch.object(maintenance, "create_migration_database", return_value=db),
            self.assertLogs("frigate.db.maintenance", level="WARNING"),
        ):
            self.assertFalse(checkpoint_wal_if_needed(self.cfg, 1))

        db.close.assert_called_once_with()

    def test_checkpoint_error_returns_false(self) -> None:
        self._grow_wal()
        db = MagicMock()
        db.execute_sql.side_effect = sqlite3.OperationalError("database is locked")

        with (
            patch.object(maintenance, "create_migration_database", return_value=db),
            self.assertLogs("frigate.db.maintenance", level="WARNING"),
        ):
            self.assertFalse(checkpoint_wal_if_needed(self.cfg, 1))

        db.close.assert_called_once_with()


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

    def test_custom_file_name_gets_its_own_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            cfg = DatabaseConfig(path=os.path.join(tmp_dir, "nvr.sqlite"))
            # rows still in the WAL must be part of the backup
            seed = SqliteExtDatabase(
                cfg.path, pragmas={"journal_mode": "wal", "wal_autocheckpoint": 0}
            )
            seed.execute_sql("CREATE TABLE marker (value TEXT)")
            seed.execute_sql("INSERT INTO marker VALUES ('kept')")

            try:
                run_migrations(cfg)
            finally:
                seed.close()

            backup = os.path.join(tmp_dir, "nvr.backup.sqlite")
            self.assertTrue(os.path.exists(backup))
            self.assertFalse(os.path.exists(f"{backup}.tmp"))

            conn = sqlite3.connect(backup)
            rows = conn.execute("SELECT value FROM marker").fetchall()
            conn.close()
            self.assertEqual(rows, [("kept",)])

    def test_backup_paths(self) -> None:
        self.assertEqual(
            maintenance._sqlite_backup_path("/config/frigate.db"), "/config/backup.db"
        )
        self.assertEqual(
            maintenance._sqlite_backup_path("/data/frigate.db.sqlite"),
            "/data/frigate.db.backup.sqlite",
        )
        self.assertEqual(
            maintenance._sqlite_backup_path("/data/nvr"), "/data/nvr.backup.db"
        )

    def test_backup_uses_source_connection_driver_module(self) -> None:
        import sys
        import types

        module_name = "_fake_pysqlite3_driver"
        fake_mod = types.ModuleType(module_name)

        class FakeConnection:
            def __init__(self, path: str | None = None) -> None:
                self.path = path
                self.closed = False
                self.backed_up_to: list[FakeConnection] = []

            def backup(self, dest: "FakeConnection") -> None:
                if not isinstance(dest, FakeConnection):
                    raise TypeError("dest must be FakeConnection")
                self.backed_up_to.append(dest)
                if dest.path is not None:
                    with open(dest.path, "wb") as handle:
                        handle.write(b"fake-sqlite-backup")

            def close(self) -> None:
                self.closed = True

        FakeConnection.__module__ = module_name
        created: list[FakeConnection] = []

        def fake_connect(path: str) -> FakeConnection:
            conn = FakeConnection(path)
            created.append(conn)
            return conn

        fake_mod.connect = fake_connect  # type: ignore[attr-defined]
        source = FakeConnection()
        fake_db = MagicMock()
        fake_db.connection.return_value = source

        with tempfile.TemporaryDirectory() as tmp_dir:
            backup_path = os.path.join(tmp_dir, "backup.db")
            with patch.dict(sys.modules, {module_name: fake_mod}):
                maintenance._backup_sqlite_database(fake_db, backup_path)

            self.assertEqual(len(created), 1)
            self.assertTrue(created[0].closed)
            self.assertEqual(source.backed_up_to, [created[0]])
            with open(backup_path, "rb") as handle:
                self.assertEqual(handle.read(), b"fake-sqlite-backup")


class TestSqliteDataDetection(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)

    def _write(self, name: str, table: str) -> str:
        path = os.path.join(self.tmp_dir.name, name)
        conn = sqlite3.connect(path)
        conn.execute(f'CREATE TABLE "{table}" ("id" TEXT)')
        conn.execute(f"INSERT INTO \"{table}\" VALUES ('x')")
        conn.commit()
        conn.close()
        return path

    def test_every_data_table_counts(self) -> None:
        for table in (
            "export",
            "exportcase",
            "trigger",
            "regions",
            "previews",
            "userreviewstatus",
        ):
            with self.subTest(table=table):
                self.assertTrue(
                    sqlite_database_has_data(self._write(f"{table}.db", table))
                )

    def test_path_with_uri_characters(self) -> None:
        path = self._write("frigate ?#%.db", "event")
        self.assertTrue(sqlite_database_has_data(path))

        empty = os.path.join(self.tmp_dir.name, "empty ?#.db")
        conn = sqlite3.connect(empty)
        conn.execute('CREATE TABLE "event" ("id" TEXT)')
        conn.commit()
        conn.close()
        self.assertFalse(sqlite_database_has_data(empty))
        # read only, nothing was created next to it
        self.assertFalse(os.path.exists(os.path.join(self.tmp_dir.name, "frigate ")))

    def test_import_command_is_shell_quoted(self) -> None:
        cfg = DatabaseConfig(
            engine="postgresql",
            url="postgresql://u:pw@db/frigate?sslmode=require&application_name=a b",
            path="/config/my frigate's.db",
        )
        command = maintenance._sqlite_import_command(cfg)

        self.assertIn("--source '/config/my frigate'\"'\"'s.db'", command)
        self.assertIn("--target 'postgresql://u:*****@db/frigate", command)
        self.assertNotIn(":pw@", command)


class TestPostgresMigrationOrder(unittest.TestCase):
    """migrate_db is closed before an import, the schema is locked around changes."""

    def test_import_runs_without_the_lock_or_connection(self):
        events: list[str] = []
        migrate_db = MagicMock()
        migrate_db.close_all.side_effect = lambda: events.append("close_all")
        tables = iter([False, True])

        class FakeLock:
            def __init__(self, db):
                pass

            def __enter__(self):
                events.append("lock")

            def __exit__(self, *exc):
                events.append("unlock")

        cfg = DatabaseConfig(
            engine="postgresql",
            url="postgresql://u:pw@db/frigate",
            sqlite_import="auto",
        )

        with (
            patch.object(
                maintenance, "create_migration_database", return_value=migrate_db
            ),
            patch("frigate.db.pg_schema.schema.schema_lock", FakeLock),
            patch(
                "frigate.db.pg_schema.schema.frigate_tables_exist",
                side_effect=lambda db: next(tables),
            ),
            patch("frigate.db.pg_schema.schema.import_incomplete", return_value=False),
            patch.object(
                maintenance,
                "guard_sqlite_import",
                side_effect=lambda c: events.append("guard"),
            ),
            patch(
                "frigate.db.pg_schema.schema.prepare_postgres_schema",
                side_effect=lambda db, create: events.append(f"prepare:{create}"),
            ),
        ):
            run_migrations(cfg)

        self.assertEqual(
            events,
            [
                "lock",
                "unlock",
                "close_all",
                "guard",
                "lock",
                "prepare:False",
                "unlock",
                "close_all",
            ],
        )


class TestRecordingsSyncTemporaryTable(unittest.TestCase):
    """The temporary id table must not carry ids between runs on one connection."""

    def setUp(self) -> None:
        from peewee import SqliteDatabase

        from frigate.models import Recordings, RecordingsToDelete

        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.record_dir = os.path.join(self.tmp_dir.name, "recordings")
        os.mkdir(self.record_dir)
        self.db = SqliteDatabase(os.path.join(self.tmp_dir.name, "frigate.db"))
        self.models = [Recordings, RecordingsToDelete]
        self.db.bind(self.models)
        self.db.create_tables([Recordings])
        self.addCleanup(self.db.close)
        self.Recordings = Recordings
        self.RecordingsToDelete = RecordingsToDelete

    def _recording(self, name: str, exists: bool) -> None:
        path = os.path.join(self.record_dir, f"{name}.mp4")

        if exists:
            with open(path, "w") as f:
                f.write("x")

        self.Recordings.create(
            id=name,
            camera="front",
            path=path,
            start_time=1.0,
            end_time=2.0,
            duration=1.0,
            segment_size=0,
        )

    def test_stale_ids_are_ignored_and_the_table_is_dropped(self) -> None:
        from frigate.util.media import sync_recordings

        for name in ("keep-1", "keep-2", "keep-3"):
            self._recording(name, exists=True)

        self._recording("missing", exists=False)

        # left behind on this connection by an earlier run that failed
        self.RecordingsToDelete.create_table(temporary=True)
        self.RecordingsToDelete.insert_many([{"id": "keep-1"}]).execute()

        with patch("frigate.util.media.RECORD_DIR", self.record_dir):
            result = sync_recordings()

        self.assertFalse(result.aborted, result.error)
        self.assertEqual(result.orphans_deleted, 1)
        self.assertEqual(
            sorted(r.id for r in self.Recordings.select()),
            ["keep-1", "keep-2", "keep-3"],
        )
        temp_tables = self.db.execute_sql(
            "SELECT name FROM sqlite_temp_master WHERE type = 'table'"
        ).fetchall()
        self.assertEqual(temp_tables, [])
