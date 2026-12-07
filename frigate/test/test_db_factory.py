"""Tests for the database factory and SQLite connection pragmas."""

import os
import tempfile
import unittest

from playhouse.sqlite_ext import SqliteExtDatabase

from frigate.config.database import DatabaseConfig, SqliteConfig
from frigate.db.factory import (
    DEFAULT_TIMEOUT_SECONDS,
    DbRole,
    create_database,
    create_migration_database,
)
from frigate.db.sqlite import FrigateSqliteDatabase, build_sqlite_pragmas

# the pragmas every process hardcoded before the factory existed
LEGACY_PRAGMAS = {
    "auto_vacuum": "FULL",
    "cache_size": -512 * 1000,
    "synchronous": "NORMAL",
}


class TestBuildPragmas(unittest.TestCase):
    def test_defaults_match_legacy_pragmas(self) -> None:
        self.assertEqual(build_sqlite_pragmas(SqliteConfig()), LEGACY_PRAGMAS)

    def test_custom_cache_size(self) -> None:
        pragmas = build_sqlite_pragmas(SqliteConfig(cache_size_mb=64))

        self.assertEqual(pragmas["cache_size"], -64 * 1000)
        self.assertEqual(pragmas["auto_vacuum"], "FULL")
        self.assertEqual(pragmas["synchronous"], "NORMAL")

    def test_cache_size_must_be_positive(self) -> None:
        with self.assertRaises(ValueError):
            SqliteConfig(cache_size_mb=0)


class TestCreateDatabase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        # registered first so it runs after the databases are closed
        self.addCleanup(self.tmp_dir.cleanup)
        self.cfg = DatabaseConfig(path=os.path.join(self.tmp_dir.name, "frigate.db"))

    def _create(self, **kwargs: object) -> FrigateSqliteDatabase:
        db = create_database(self.cfg, DbRole.MAIN, **kwargs)  # type: ignore[arg-type]
        self.addCleanup(db.close)
        self.addCleanup(db.stop)
        return db

    def test_returns_frigate_database_with_default_pragmas(self) -> None:
        db = self._create()

        self.assertIsInstance(db, FrigateSqliteDatabase)
        self.assertEqual(db.database, self.cfg.path)
        # SqliteQueueDatabase adds journal_mode=wal on top of the given pragmas
        self.assertEqual(dict(db._pragmas), {**LEGACY_PRAGMAS, "journal_mode": "wal"})
        self.assertEqual(db._timeout, DEFAULT_TIMEOUT_SECONDS)

    def test_pragmas_applied_on_connect(self) -> None:
        self.cfg = DatabaseConfig(
            path=self.cfg.path, sqlite=SqliteConfig(cache_size_mb=32)
        )
        db = self._create()

        self.assertEqual(db.execute_sql("PRAGMA cache_size").fetchone()[0], -32000)
        # FULL
        self.assertEqual(db.execute_sql("PRAGMA auto_vacuum").fetchone()[0], 1)
        # NORMAL
        self.assertEqual(db.execute_sql("PRAGMA synchronous").fetchone()[0], 1)

    def test_timeout_passed_through(self) -> None:
        self.assertEqual(self._create(timeout=120)._timeout, 120)

    def test_vectors_flag(self) -> None:
        self.assertFalse(self._create().load_vec_extension)
        self.assertFalse(self._create(vectors=False).load_vec_extension)
        self.assertTrue(self._create(vectors=True).load_vec_extension)

    def test_every_role_is_accepted(self) -> None:
        for role in DbRole:
            with self.subTest(role=role):
                db = create_database(self.cfg, role)
                self.assertIsInstance(db, FrigateSqliteDatabase)
                db.stop()

    def test_regexp_registered(self) -> None:
        db = self._create()
        db.execute_sql("CREATE TABLE plates (plate TEXT)").fetchall()
        db.execute_sql(
            "INSERT INTO plates (plate) VALUES ('ABC123'), ('XYZ789')"
        ).fetchall()

        rows = db.execute_sql(
            "SELECT plate FROM plates WHERE plate REGEXP ?", ("^ABC",)
        ).fetchall()

        self.assertEqual(rows, [("ABC123",)])


class TestCreateMigrationDatabase(unittest.TestCase):
    def test_returns_plain_connection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            cfg = DatabaseConfig(path=os.path.join(tmp_dir, "frigate.db"))
            db = create_migration_database(cfg)

            self.assertIsInstance(db, SqliteExtDatabase)
            self.assertNotIsInstance(db, FrigateSqliteDatabase)
            self.assertEqual(db.database, cfg.path)
            db.close()
