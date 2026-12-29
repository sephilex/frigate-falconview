"""Tests for the database factory and SQLite connection pragmas."""

import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import peewee
import psycopg2
import psycopg2.errors
from playhouse.pool import PooledPostgresqlExtDatabase
from playhouse.sqlite_ext import SqliteExtDatabase

from frigate.config.database import DatabaseConfig, SqliteConfig
from frigate.db.factory import (
    DEFAULT_TIMEOUT_SECONDS,
    DbRole,
    create_database,
    create_migration_database,
    is_postgres_database,
    is_query_canceled,
    maintenance_timeout,
)
from frigate.db.postgres import _wrap_psycopg2_error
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
            self.assertEqual(db._timeout, DEFAULT_TIMEOUT_SECONDS)
            db.close()

    def test_postgres_migration_session_has_no_statement_timeout(self) -> None:
        cfg = DatabaseConfig(
            engine="postgresql",
            url="postgresql://u:pw@db/frigate",
            pool={"statement_timeout_ms": 5000},
        )
        db = create_migration_database(cfg)

        self.assertIn("-c statement_timeout=0 ", db.connect_params["options"])
        # the caller's config is not changed
        self.assertEqual(cfg.pool.statement_timeout_ms, 5000)
        self.assertIn(
            "-c statement_timeout=5000 ",
            create_database(cfg, DbRole.MAIN).connect_params["options"],
        )


class TestMaintenanceTimeout(unittest.TestCase):
    def test_sqlite_is_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            db = SqliteExtDatabase(os.path.join(tmp_dir, "frigate.db"))

            with maintenance_timeout(db):
                self.assertEqual(db.execute_sql("SELECT 1").fetchone(), (1,))

            self.assertFalse(db.in_transaction())
            db.close()

    def test_postgres_uses_its_maintenance_timeout(self) -> None:
        cfg = DatabaseConfig(
            engine="postgresql",
            url="postgresql://u:pw@db/frigate",
            pool={"maintenance_statement_timeout_ms": 1234},
        )
        db = create_database(cfg, DbRole.RECORD)
        calls: list[tuple] = []
        db._state.set_connection(MagicMock())
        self.addCleanup(db._state.reset)
        db.execute_sql = lambda sql, params=None: calls.append((sql, params))  # type: ignore[method-assign]

        set_timeout = "SELECT set_config('statement_timeout', %s, %s)"

        # no transaction, a failed pass must keep the rows it already deleted
        with patch.object(db, "atomic") as atomic:
            with self.assertRaises(ValueError), maintenance_timeout(db):
                raise ValueError

        atomic.assert_not_called()
        self.assertEqual(
            calls,
            [(set_timeout, ("1234", False)), ("RESET statement_timeout", None)],
        )

        # an outer transaction ends the setting itself
        calls.clear()

        with patch.object(db, "in_transaction", return_value=True):
            with maintenance_timeout(db):
                pass

        self.assertEqual(calls, [(set_timeout, ("1234", True))])

    def test_a_connection_keeping_the_maintenance_timeout_is_not_reused(self) -> None:
        db = create_database(
            DatabaseConfig(engine="postgresql", url="postgresql://u:pw@db/frigate"),
            DbRole.RECORD,
        )
        db._state.set_connection(MagicMock())
        self.addCleanup(db._state.reset)

        with (
            patch.object(
                db, "execute_sql", side_effect=[None, peewee.OperationalError]
            ),
            patch.object(db, "_discard_state_connection") as discard,
        ):
            with maintenance_timeout(db):
                discard.assert_not_called()

        discard.assert_called_once_with()


class TestPostgresErrorWrapping(unittest.TestCase):
    def test_wrap_psycopg2_error_maps_sqlstate_subclasses(self) -> None:
        cases = [
            (psycopg2.errors.QueryCanceled("timeout"), peewee.OperationalError),
            (psycopg2.errors.DeadlockDetected("deadlock"), peewee.OperationalError),
            (psycopg2.errors.ForeignKeyViolation("fk"), peewee.IntegrityError),
            (psycopg2.errors.UndefinedTable("missing"), peewee.ProgrammingError),
            (psycopg2.errors.InvalidTextRepresentation("bad"), peewee.DataError),
            (psycopg2.InterfaceError("closed"), peewee.InterfaceError),
        ]

        for source, expected_type in cases:
            wrapped = _wrap_psycopg2_error(source)
            self.assertIsInstance(wrapped, expected_type)
            self.assertIsInstance(wrapped, peewee.PeeweeException)
            self.assertIs(wrapped.orig, source)
            self.assertEqual(wrapped.args, source.args)

    def test_peewee_exception_wrapper_wraps_query_canceled_and_preserves_orig(
        self,
    ) -> None:
        canceled = psycopg2.errors.QueryCanceled(
            "canceling statement due to statement timeout"
        )

        with self.assertRaises(peewee.OperationalError) as ctx:
            with peewee.__exception_wrapper__:  # type: ignore[attr-defined]
                raise canceled

        self.assertIsInstance(ctx.exception, peewee.DatabaseError)
        self.assertIs(ctx.exception.orig, canceled)
        self.assertTrue(is_query_canceled(ctx.exception))
        self.assertTrue(is_query_canceled(canceled))
        self.assertFalse(
            is_query_canceled(peewee.OperationalError("connection refused"))
        )

    def test_is_postgres_database_rejects_mocks_and_recognizes_postgres_pool(
        self,
    ) -> None:
        cfg = DatabaseConfig(engine="postgresql", url="postgresql://u:pw@db/frigate")
        pg_db = create_database(cfg, DbRole.MAIN)

        self.assertTrue(is_postgres_database(pg_db))
        self.assertFalse(is_postgres_database(MagicMock()))
        self.assertFalse(is_postgres_database(object()))

    def test_query_canceled_raises_operational_error_without_reconnect(self) -> None:
        cfg = DatabaseConfig(engine="postgresql", url="postgresql://u:pw@db/frigate")
        db = create_database(cfg, DbRole.MAIN)
        canceled = psycopg2.errors.QueryCanceled(
            "canceling statement due to statement timeout"
        )
        conn = MagicMock()
        db._state.conn = conn

        with (
            patch.object(
                PooledPostgresqlExtDatabase, "execute_sql", side_effect=canceled
            ) as super_exec,
            patch.object(db, "_connection_is_broken", return_value=False),
            patch.object(db, "_discard_state_connection") as discard,
        ):
            with self.assertRaises(peewee.OperationalError) as ctx:
                db.execute_sql("SELECT 1")

        self.assertIsInstance(ctx.exception, peewee.DatabaseError)
        self.assertIs(ctx.exception.__cause__, canceled)
        super_exec.assert_called_once()
        discard.assert_not_called()

    def test_broken_sqlstate_subclass_still_triggers_reconnect(self) -> None:
        cfg = DatabaseConfig(engine="postgresql", url="postgresql://u:pw@db/frigate")
        db = create_database(cfg, DbRole.MAIN)
        shutdown = psycopg2.errors.AdminShutdown("terminating connection")
        db._state.conn = MagicMock()

        with (
            patch.object(
                PooledPostgresqlExtDatabase,
                "execute_sql",
                side_effect=[shutdown, "ok"],
            ) as super_exec,
            patch.object(db, "_connection_is_broken", return_value=True),
            patch.object(db, "_discard_state_connection") as discard,
        ):
            result = db.execute_sql("SELECT 1")

        self.assertEqual(result, "ok")
        self.assertEqual(super_exec.call_count, 2)
        discard.assert_called_once_with()
