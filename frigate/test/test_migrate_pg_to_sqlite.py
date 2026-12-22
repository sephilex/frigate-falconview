"""Tests for the PostgreSQL to SQLite migration tool.

PostgreSQL is replaced by an in-memory source here, so these also run where no
server is available. The round trip against a real one is covered by
test_postgres_integration.
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import io
import json
import os
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Iterator
from typing import Any
from unittest import mock

import numpy as np
import psycopg2
from peewee_migrate import Router
from playhouse.sqlite_ext import SqliteExtDatabase

from frigate.config.database import DatabaseConfig
from frigate.db.maintenance import run_migrations
from frigate.db.pg_schema.schema import BASELINE_MIGRATIONS, FALCONVIEW_MIGRATIONS
from frigate.db.sqlite import FrigateSqliteDatabase
from frigate.db.tools import migrate_pg_to_sqlite as export_tool
from frigate.db.tools.common import (
    TABLE_SPECS,
    ColumnSpec,
    MigrationError,
    try_load_sqlite_vec,
)
from frigate.db.tools.migrate_pg_to_sqlite import (
    convert_cell,
    migrate_postgres_to_sqlite,
    vector_from_pg,
)

SOURCE_PASSWORD = "s3cr3t/pw"
SOURCE_URL = "postgresql://frigate:s3cr3t%2Fpw@db:5432/frigate"
PASSWORD_HASH = "pbkdf2_sha256$600000$salt$hash"
CIPHERTEXT = "gAAAAABkciphertext"
CONTAINER_VEC_PATH = "/usr/local/lib/vec0"
DIM = 768


def _find_vec_extension() -> str | None:
    if os.path.exists(f"{CONTAINER_VEC_PATH}.so"):
        return CONTAINER_VEC_PATH

    try:
        import sqlite_vec  # type: ignore[import-not-found]
    except ImportError:
        return None

    return str(sqlite_vec.loadable_path())


VEC_EXTENSION_PATH = _find_vec_extension()


def _vector(seed: int) -> bytes:
    rng = np.random.default_rng(seed)
    return rng.standard_normal(DIM).astype("<f4").tobytes()


def _pg_vector(raw: bytes) -> bytes:
    """Encode float32 bytes the way pgvector's vector_send does."""
    values = np.frombuffer(raw, dtype="<f4")
    return struct.pack(">HH", len(values), 0) + values.astype(">f4").tobytes()


def _sha256(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _source_rows() -> dict[str, list[tuple[Any, ...]]]:
    """Rows as psycopg2 returns them, jsonb columns as text."""
    created = datetime.datetime(2025, 1, 1, 8, 30, 0)
    rows: dict[str, list[tuple[Any, ...]]] = {spec.name: [] for spec in TABLE_SPECS}
    rows["event"] = [
        (
            f"170000000{i}.5-abc",
            "person",
            "front",
            1700000000.0 + i,
            None if i == 2 else 1700000010.25 + i,
            0.5,
            False,
            '["yard"]',
            None,
            True,
            False,
            None,
            "[0, 0, 1, 1]",
            10,
            False,
            "caf\u00e9",
            1.0,
            None,
            0.75,
            None,
            None,
            None,
            '{"label": "\u95e8", "score": 0.5}',
        )
        for i in range(3)
    ]
    rows["timeline"] = [
        (7, 1700000000.0, "front", "tracked_object", "e", "visible", '{"a": 1}'),
        (9, 1700000001.5, "front", "tracked_object", None, "gone", None),
    ]
    rows["recordings"] = [
        (
            f"r{i}",
            "front",
            f"/media/r{i}.mp4",
            1700000000.0 + i * 10,
            1700000010.0 + i * 10,
            10.0,
            None if i == 1 else i,
            i,
            1.5,
            -30,
            0,
            None if i == 1 else "[1, 2, 3]",
        )
        for i in range(5)
    ]
    rows["exportcase"] = [
        ("c1", "Case", None, created, created.replace(microsecond=1500))
    ]
    rows["user"] = [("admin", PASSWORD_HASH, "[]", "admin", created)]
    rows["trigger"] = [
        ("front", "t", "text", "m", "d", 0.5, memoryview(b"\x00\x01"), None, None)
    ]
    rows["fv_notify_channel"] = [
        ("ch", "n", "telegram", True, "{}", CIPHERTEXT, 1700000000.0, 1700000000.5)
    ]
    return rows


class FakeSource:
    """Stands in for the functions that talk to PostgreSQL."""

    def __init__(self) -> None:
        self.rows = _source_rows()
        self.vectors: dict[str, dict[str, bytes]] = {
            "vec_thumbnails": {},
            "vec_descriptions": {},
        }
        # overrides what the verification believes the source holds
        self.facts: dict[str, Any] = {}
        self.fail_on: str | None = None

    def iter_batches(
        self, _conn: Any, sql: str, batch_size: int
    ) -> Iterator[list[tuple[Any, ...]]]:
        table = sql.split(' FROM "')[1].split('"')[0]
        rows: list[tuple[Any, ...]]
        if table in self.vectors:
            rows = [(k, _pg_vector(v)) for k, v in sorted(self.vectors[table].items())]
        else:
            rows = self.rows[table]
        for start in range(0, len(rows), batch_size):
            yield rows[start : start + batch_size]
        if table == self.fail_on:
            raise psycopg2.OperationalError(f"connection to {SOURCE_URL} was lost")

    def table_facts(self, _conn: Any, spec: Any, sample_size: int) -> Any:
        if spec.name in self.facts:
            return self.facts[spec.name]
        rows = self.rows[spec.name]
        time_range = None
        if spec.time_column is not None:
            index = [c.name for c in spec.columns].index(spec.time_column)
            times = [row[index] for row in rows]
            time_range = (min(times), max(times)) if times else (None, None)
        return export_tool._SourceFacts(len(rows), time_range, rows[:sample_size])

    def vector_facts(
        self, _conn: Any, table: str, _column: str, sample_size: int
    ) -> Any:
        rows = sorted(self.vectors[table].items())
        return export_tool._SourceFacts(len(rows), None, rows[:sample_size])

    def patch(self) -> Any:
        return mock.patch.multiple(
            export_tool,
            _connect_source=mock.MagicMock(),
            _check_source=mock.MagicMock(),
            _pg_table_exists=mock.MagicMock(return_value=True),
            _iter_batches=self.iter_batches,
            _read_table_facts=self.table_facts,
            _read_vector_facts=self.vector_facts,
        )


class TestValueConversion(unittest.TestCase):
    def test_scalars(self) -> None:
        self.assertEqual(convert_cell(True, ColumnSpec("b", "bool")), 1)
        self.assertIs(type(convert_cell(False, ColumnSpec("b", "bool"))), int)
        value = convert_cell(1700000000.0, ColumnSpec("t", "float"))
        self.assertIs(type(value), float)
        self.assertEqual(
            convert_cell(memoryview(b"ab"), ColumnSpec("e", "bytea")), b"ab"
        )
        for kind in ("bool", "float", "json", "timestamp", "bytea", "text", "int"):
            self.assertIsNone(convert_cell(None, ColumnSpec("c", kind)))

    def test_json_is_compact_ascii(self) -> None:
        spec = ColumnSpec("data", "json")
        self.assertEqual(
            convert_cell('{"a": [1, 2.5, null], "b": "\u95e8"}', spec),
            '{"a":[1,2.5,null],"b":"\\u95e8"}',
        )
        # a JSON null is a value and must not turn into SQL NULL
        self.assertEqual(convert_cell("null", spec), "null")

    def test_timestamps_keep_their_text(self) -> None:
        spec = ColumnSpec("created_at", "timestamp")
        value = datetime.datetime(2025, 7, 1, 23, 59, 59)
        self.assertEqual(convert_cell(value, spec), "2025-07-01 23:59:59")
        self.assertEqual(
            convert_cell(value.replace(microsecond=1500), spec),
            "2025-07-01 23:59:59.001500",
        )

    def test_non_finite_floats(self) -> None:
        for value in (float("nan"), float("inf")):
            self.assertIsNone(convert_cell(value, ColumnSpec("score", "float")))
            with self.assertRaises(MigrationError):
                convert_cell(value, ColumnSpec("start", "float", nullable=False))

    def test_vector_bytes_are_exact(self) -> None:
        raw = _vector(1)
        self.assertEqual(vector_from_pg(memoryview(_pg_vector(raw))), raw)
        for bad in (b"", _pg_vector(raw)[:-4], _pg_vector(raw[: 4 * 512])):
            with self.assertRaises(MigrationError):
                vector_from_pg(bad)


class TestLightImports(unittest.TestCase):
    def test_tool_does_not_import_the_frigate_config(self) -> None:
        """frigate.config loads OpenCV and more, over 100 MiB of memory."""
        code = (
            "import sys, frigate.db.tools.migrate_pg_to_sqlite; "
            "sys.exit('frigate.config' in sys.modules or 'cv2' in sys.modules)"
        )
        self.assertEqual(subprocess.run([sys.executable, "-c", code]).returncode, 0)


class ExportTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.dir = os.path.realpath(tmpdir.name)
        self.target = os.path.join(self.dir, "frigate.db")
        self.source = FakeSource()

    def _export(self, **kwargs: Any) -> Any:
        kwargs.setdefault("skip_vectors", True)
        with self.source.patch():
            return migrate_postgres_to_sqlite(SOURCE_URL, self.target, **kwargs)

    def _query(self, sql: str, path: str | None = None) -> list[tuple[Any, ...]]:
        conn = sqlite3.connect(path or self.target)
        try:
            return conn.execute(sql).fetchall()
        finally:
            conn.close()

    def _old_database(self, rows: int = 3) -> None:
        """Create a target whose last rows are only in its WAL."""
        live = os.path.join(self.dir, "live.db")
        conn = sqlite3.connect(live)
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA wal_autocheckpoint = 0")
        conn.execute("CREATE TABLE old (id INTEGER PRIMARY KEY, note TEXT)")
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.executemany("INSERT INTO old (note) VALUES (?)", [("x" * 500,)] * rows)
        conn.commit()
        # copied while open, like the files a killed process leaves behind
        for suffix in ("", "-wal", "-shm"):
            shutil.copy(live + suffix, self.target + suffix)
        conn.close()
        for name in os.listdir(self.dir):
            if name.startswith("live"):
                os.remove(os.path.join(self.dir, name))
        self.assertGreater(os.path.getsize(self.target + "-wal"), 0)


class TestExport(ExportTestCase):
    def test_schema_matches_a_migrated_database(self) -> None:
        self._export()

        reference = os.path.join(self.dir, "reference.db")
        run_migrations(DatabaseConfig(path=reference))
        schema_sql = "SELECT type, name, tbl_name, sql FROM sqlite_master"
        self.assertEqual(
            set(self._query(schema_sql)), set(self._query(schema_sql, reference))
        )
        self.assertEqual(self._query("PRAGMA auto_vacuum"), [(1,)])
        self.assertEqual(self._query("PRAGMA journal_mode"), [("wal",)])
        self.assertEqual(
            [r[0] for r in self._query("SELECT name FROM migratehistory ORDER BY id")],
            [*BASELINE_MIGRATIONS, *FALCONVIEW_MIGRATIONS],
        )

        db = SqliteExtDatabase(self.target)
        try:
            self.assertEqual(Router(db).diff, [])
        finally:
            db.close()

        os.remove(reference)
        run_migrations(DatabaseConfig(path=self.target))
        self.assertNotIn("backup.db", os.listdir(self.dir))

    def test_values_and_storage_classes(self) -> None:
        report = self._export(batch_size=2)

        self.assertTrue(report.verified_ok, report.verifications)
        self.assertEqual(
            {t.table: t.rows_copied for t in report.tables},
            {name: len(rows) for name, rows in self.source.rows.items()},
        )
        self.assertEqual(
            self._query(
                "SELECT start_time, typeof(start_time), typeof(end_time), "
                "typeof(false_positive), has_clip, zones, sub_label, data "
                "FROM event ORDER BY id"
            )[1:],
            [
                (
                    1700000000 + i,
                    # whole seconds in a DATETIME column are stored as integers
                    "integer",
                    "real" if i == 1 else "null",
                    "integer",
                    1,
                    '["yard"]',
                    "caf\u00e9",
                    '{"label":"\\u95e8","score":0.5}',
                )
                for i in (1, 2)
            ],
        )
        self.assertEqual(
            self._query("SELECT rowid, timestamp, data FROM timeline ORDER BY rowid"),
            [(7, 1700000000, '{"a":1}'), (9, 1700000001.5, None)],
        )
        self.assertEqual(
            self._query("SELECT created_at, updated_at FROM exportcase"),
            [("2025-01-01 08:30:00", "2025-01-01 08:30:00.001500")],
        )
        self.assertEqual(
            self._query("SELECT embedding, typeof(embedding) FROM trigger"),
            [(b"\x00\x01", "blob")],
        )
        self.assertEqual(
            self._query("SELECT secrets_encrypted FROM fv_notify_channel"),
            [(CIPHERTEXT,)],
        )

    def test_leaves_only_the_target(self) -> None:
        report = self._export()
        self.assertEqual(os.listdir(self.dir), ["frigate.db"])
        self.assertEqual(report.target_size_bytes, os.path.getsize(self.target))
        self.assertGreater(report.peak_rss_bytes, 0)
        self.assertIn(
            "recordings_camera_start_time_covering", report.index_build_seconds
        )

    def test_index_build_environment(self) -> None:
        tmp = os.path.join(self.dir, "sort")
        os.mkdir(tmp)
        with (
            mock.patch.dict(os.environ, {"FRIGATE_DB_URL": SOURCE_URL}),
            mock.patch.object(
                export_tool.subprocess, "Popen", wraps=subprocess.Popen
            ) as popen,
        ):
            self._export(sqlite_tmpdir=tmp)

        builds = [c for c in popen.call_args_list if "-I" in c.args[0]]
        env = builds[-1].kwargs["env"]
        self.assertEqual(env["SQLITE_TMPDIR"], tmp)
        self.assertNotIn("FRIGATE_DB_URL", env)

    def test_migrations_do_not_see_the_source_url(self) -> None:
        seen: list[bool] = []
        real_run = export_tool.Router.run

        def run(router: Any, *args: Any, **kwargs: Any) -> Any:
            seen.append("FRIGATE_DB_URL" in os.environ)
            return real_run(router, *args, **kwargs)

        with (
            mock.patch.dict(os.environ, {"FRIGATE_DB_URL": SOURCE_URL}),
            mock.patch.object(export_tool.Router, "run", run),
        ):
            self._export()
            self.assertEqual(os.environ["FRIGATE_DB_URL"], SOURCE_URL)
        self.assertEqual(seen, [False])

    def test_tmpdir_defaults(self) -> None:
        with mock.patch.dict(os.environ, {"SQLITE_TMPDIR": ""}):
            self.assertEqual(export_tool._resolve_tmpdir(None, self.target), self.dir)
        other = os.path.join(self.dir, "other")
        os.mkdir(other)
        with mock.patch.dict(os.environ, {"SQLITE_TMPDIR": other}):
            self.assertEqual(export_tool._resolve_tmpdir(None, self.target), other)
        with self.assertRaises(MigrationError):
            export_tool._resolve_tmpdir("/nonexistent/tmp", self.target)

    def test_verify_only(self) -> None:
        self._export()
        before = _sha256(self.target)
        self.assertTrue(self._export(verify_only=True).verified_ok)
        self.assertEqual(_sha256(self.target), before)

        self.source.rows["recordings"].pop()
        with self.assertRaises(MigrationError) as ctx:
            self._export(verify_only=True)
        self.assertIn("recordings", str(ctx.exception))
        self.assertEqual(_sha256(self.target), before)


class TestExportFailures(ExportTestCase):
    def _assert_fails(self, expected: Any = MigrationError, **kwargs: Any) -> Any:
        """Run a failing export and check that it left nothing behind."""
        before = {name: _sha256(os.path.join(self.dir, name)) for name in self._files()}
        with self.assertRaises(expected) as ctx:
            self._export(**kwargs)
        after = {name: _sha256(os.path.join(self.dir, name)) for name in self._files()}
        self.assertEqual(before, after)
        return ctx.exception

    def _files(self) -> list[str]:
        return sorted(os.listdir(self.dir))

    def test_source_error_during_the_copy(self) -> None:
        self.source.fail_on = "recordings"
        self._assert_fails(psycopg2.OperationalError)
        self._old_database()
        self._assert_fails(psycopg2.OperationalError, force=True)

    def test_index_build_error(self) -> None:
        row = self.source.rows["recordings"][0]
        self.source.rows["recordings"].append(("r9", *row[1:]))
        self._old_database()
        error = self._assert_fails(force=True)
        self.assertIn("UNIQUE constraint failed: recordings.path", str(error))

    def test_verification_error_keeps_secrets_out_of_the_report(self) -> None:
        for name, index in (("user", 1), ("fv_notify_channel", 5)):
            row = list(self.source.rows[name][0])
            row[index] = "different-secret"
            self.source.facts[name] = export_tool._SourceFacts(1, None, [tuple(row)])
        error = self._assert_fails()

        text = json.dumps(error.report.to_dict())
        self.assertIn("password_hash", text)
        self.assertIn("secrets_encrypted", text)
        for secret in (
            PASSWORD_HASH,
            CIPHERTEXT,
            "different-secret",
            SOURCE_PASSWORD,
            "s3cr3t",
        ):
            self.assertNotIn(secret, text)

    def test_missing_rows_are_noticed(self) -> None:
        self.source.facts["regions"] = export_tool._SourceFacts(1, (1.0, 1.0), [])
        self.assertIn("regions", str(self._assert_fails()))

    def test_existing_target_needs_force(self) -> None:
        self._old_database()
        self.assertIn("--force", str(self._assert_fails()))
        for suffix in ("", "-shm"):
            os.remove(self.target + suffix)
        # a WAL without its database would be applied to the new one
        self.assertIn("frigate.db-wal", str(self._assert_fails()))
        self._export(force=True)
        self.assertEqual(self._files(), ["frigate.db"])

    def test_force_replaces_a_database_with_a_leftover_wal(self) -> None:
        # same page layout as the new database, so its WAL would be applied
        # on top of it without quick_check noticing
        self._export()
        conn = sqlite3.connect(self.target)
        conn.execute("PRAGMA wal_autocheckpoint = 0")
        conn.execute("UPDATE recordings SET camera = 'old'")
        conn.commit()
        for suffix in ("", "-wal", "-shm"):
            shutil.copy(self.target + suffix, f"{self.dir}/killed{suffix}")
        conn.close()
        for suffix in ("", "-wal", "-shm"):
            os.replace(f"{self.dir}/killed{suffix}", self.target + suffix)

        self._export(force=True)

        self.assertEqual(self._files(), ["frigate.db"])
        self.assertEqual(
            self._query("SELECT DISTINCT camera FROM recordings"), [("front",)]
        )
        self.assertEqual(self._query("PRAGMA integrity_check"), [("ok",)])

    def test_failed_switch_keeps_the_old_rows(self) -> None:
        self._old_database()
        real_replace = os.replace

        def replace(src: str, dst: str) -> None:
            if dst == self.target:
                raise OSError("simulated")
            real_replace(src, dst)

        with (
            mock.patch.object(export_tool.os, "replace", replace),
            self.assertRaises(OSError),
        ):
            self._export(force=True)
        # the rows that were only in the WAL are now in the main file
        self.assertEqual(self._files(), ["frigate.db"])
        self.assertEqual(self._query("SELECT COUNT(*) FROM old"), [(3,)])

    def test_target_that_is_not_a_database(self) -> None:
        with open(self.target, "wb") as f:
            f.write(b"not a database" * 100)
        self._assert_fails(force=True)

    def test_leftover_temporary_file_is_replaced(self) -> None:
        for suffix in (".tmp", ".tmp-wal", ".tmp-journal"):
            with open(self.target + suffix, "wb") as f:
                f.write(b"partial")
        self._export()
        self.assertEqual(self._files(), ["frigate.db"])

    def test_concurrent_exports_are_refused(self) -> None:
        with export_tool._export_lock(f"{self.target}.tmp"):
            with self.assertRaises(MigrationError):
                self._export()

    @contextlib.contextmanager
    def _held_open(self, journal_mode: str, sql: str = "") -> Iterator[None]:
        """Keep the target open in another process, as a running Frigate does."""
        code = (
            "import sqlite3, sys\n"
            "conn = sqlite3.connect(sys.argv[1])\n"
            "conn.execute(f'PRAGMA journal_mode = {sys.argv[2]}').fetchall()\n"
            "conn.executescript(sys.argv[3])\n"
            "conn.execute('SELECT * FROM sqlite_master').fetchall()\n"
            "print('ready', flush=True)\n"
            "sys.stdin.read()\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", code, self.target, journal_mode, sql],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        assert proc.stdout is not None
        try:
            self.assertEqual(proc.stdout.readline().strip(), "ready")
            yield
        finally:
            proc.communicate("")

    def test_target_in_use_is_not_replaced(self) -> None:
        self._export()
        with self._held_open("WAL"):
            self.assertIn("in use", str(self._assert_fails(force=True)))

        # Frigate starting while the export runs is noticed as well
        inode = os.stat(self.target).st_ino
        real_build = export_tool._build_database

        with contextlib.ExitStack() as stack:

            def build(*args: Any, **kwargs: Any) -> None:
                real_build(*args, **kwargs)
                stack.enter_context(self._held_open("WAL"))

            with (
                mock.patch.object(export_tool, "_build_database", build),
                self.assertRaisesRegex(MigrationError, "stop Frigate"),
            ):
                self._export(force=True)
        self.assertEqual(os.stat(self.target).st_ino, inode)
        self.assertFalse(os.path.exists(f"{self.target}.tmp"))

    def _export_with_late_target(self, **kwargs: Any) -> Any:
        """Let a killed process leave a target right before the switch."""
        real_link = os.link

        def link(src: str, dst: str) -> None:
            if not os.path.exists(dst):
                self._old_database()
            real_link(src, dst)

        with mock.patch.object(export_tool.os, "link", link):
            return self._export(**kwargs)

    def test_target_created_during_the_switch_is_kept(self) -> None:
        with self.assertRaisesRegex(MigrationError, "created by another process"):
            self._export_with_late_target()
        self.assertEqual(
            self._files(), ["frigate.db", "frigate.db-shm", "frigate.db-wal"]
        )
        self.assertEqual(self._query("SELECT COUNT(*) FROM old"), [(3,)])

    def test_force_replaces_a_target_created_during_the_switch(self) -> None:
        self._export_with_late_target(force=True)
        self.assertEqual(self._files(), ["frigate.db"])
        self.assertTrue(self._query("SELECT id FROM event"))
        self.assertEqual(
            self._query("SELECT name FROM sqlite_master WHERE name = 'old'"), []
        )

    def test_force_keeps_the_wal_of_a_target_opened_during_the_switch(self) -> None:
        real_exists = os.path.exists
        real_build = export_tool._build_database
        built = False

        def build(*args: Any, **kwargs: Any) -> None:
            nonlocal built
            real_build(*args, **kwargs)
            built = True

        with contextlib.ExitStack() as stack:

            def exists(path: str) -> bool:
                nonlocal built
                found = real_exists(path)
                if path == self.target and built:
                    # Frigate starts right after the target was seen missing
                    built = False
                    stack.enter_context(
                        self._held_open(
                            "WAL",
                            "CREATE TABLE live (id INTEGER);"
                            "INSERT INTO live VALUES (1), (2);",
                        )
                    )
                return found

            with (
                mock.patch.object(export_tool, "_build_database", build),
                mock.patch.object(export_tool.os.path, "exists", exists),
                self.assertRaisesRegex(MigrationError, "in use"),
            ):
                self._export(force=True)

            self.assertGreater(os.path.getsize(self.target + "-wal"), 0)
            self.assertEqual(self._query("SELECT COUNT(*) FROM live"), [(2,)])

    def test_force_refuses_sidecars_that_appeared_during_the_export(self) -> None:
        real_build = export_tool._build_database
        wal = self.target + "-wal"

        for orphan in (False, True):
            with self.subTest(orphan=orphan):
                if orphan:
                    with open(wal, "wb") as f:
                        f.write(b"orphan")

                def build(*args: Any, **kwargs: Any) -> None:
                    real_build(*args, **kwargs)
                    if os.path.exists(wal):
                        os.remove(wal)
                    with open(wal, "wb") as f:
                        f.write(b"written during the export")

                with (
                    mock.patch.object(export_tool, "_build_database", build),
                    self.assertRaisesRegex(MigrationError, "during the export"),
                ):
                    self._export(force=True)
                self.assertEqual(self._files(), ["frigate.db-wal"])
                os.remove(wal)

    def test_sidecar_that_vanishes_during_the_check(self) -> None:
        wal = self.target + "-wal"
        with (
            mock.patch.object(export_tool, "_sidecars", return_value=[wal]),
            mock.patch.object(export_tool.os, "remove") as remove,
        ):
            # never seen before, another process is working on the target
            with self.assertRaisesRegex(MigrationError, "during the export"):
                export_tool._remove_orphans(self.target, {})
            # a known orphan that somebody else deleted
            export_tool._remove_orphans(self.target, {wal: (1, 2, 3, 4)})
        remove.assert_not_called()

    def test_force_removes_orphaned_sidecars(self) -> None:
        for suffix in ("-wal", "-shm", "-journal"):
            with open(self.target + suffix, "wb") as f:
                f.write(b"orphan")
        self._export(force=True)
        self.assertEqual(self._files(), ["frigate.db"])

    def test_failure_to_place_a_new_target_leaves_nothing(self) -> None:
        with mock.patch.object(
            export_tool.os, "link", side_effect=PermissionError("simulated")
        ):
            self._assert_fails(PermissionError)

    def test_descriptor_closed_during_the_scan_hides_nothing(self) -> None:
        def listdir(path: str) -> list[str]:
            return ["99999999"] if path == "/proc" else ["3", "4"]

        def readlink(path: str) -> str:
            if path.endswith("/3"):
                raise FileNotFoundError(path)
            return self.target

        with (
            mock.patch.object(export_tool.os, "listdir", listdir),
            mock.patch.object(export_tool.os, "readlink", readlink),
        ):
            pids = export_tool._processes_using(self.target)
        self.assertEqual(pids, [99999999])

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "needs /proc")
    def test_idle_rollback_journal_connection_is_found(self) -> None:
        self._export()
        with self._held_open("DELETE"):
            self.assertIn("in use", str(self._assert_fails(force=True)))


class TestCli(ExportTestCase):
    def _main(self, *args: str) -> tuple[int, str]:
        output = io.StringIO()
        with (
            self.source.patch(),
            self.assertLogs(level="INFO") as logs,
            contextlib.redirect_stdout(output),
        ):
            code = export_tool.main(["--target", self.target, *args])
        return code, output.getvalue() + "\n".join(logs.output)

    def test_source_comes_from_the_environment(self) -> None:
        report_path = os.path.join(self.dir, "report.json")
        with mock.patch.dict(os.environ, {"FRIGATE_DB_URL": SOURCE_URL}):
            code, output = self._main("--skip-vectors", "--report-path", report_path)

        self.assertEqual(code, 0)
        self.assertIn("engine: sqlite", output)
        with open(report_path) as f:
            text = f.read()
        self.assertTrue(json.loads(text)["verified_ok"])
        for secret in (PASSWORD_HASH, CIPHERTEXT, "s3cr3t"):
            self.assertNotIn(secret, text)
            self.assertNotIn(secret, output)

    def test_driver_errors_are_redacted(self) -> None:
        self.source.fail_on = "event"
        code, output = self._main("--skip-vectors", "--source", SOURCE_URL)
        self.assertEqual(code, 1)
        self.assertIn("OperationalError", output)
        self.assertNotIn("s3cr3t", output)
        self.assertEqual(os.listdir(self.dir), [])

    def test_source_is_required(self) -> None:
        with (
            mock.patch.dict(os.environ, {"FRIGATE_DB_URL": ""}),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            export_tool.main(["--target", self.target])


@unittest.skipUnless(VEC_EXTENSION_PATH, "sqlite-vec is not installed")
class TestVectorExport(ExportTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.source.vectors["vec_thumbnails"] = {
            **{f"e{i:03d}": _vector(i) for i in range(20)},
            "zero": bytes(DIM * 4),
        }

    def _open(self) -> FrigateSqliteDatabase:
        db = FrigateSqliteDatabase(self.target, load_vec_extension=True)
        assert VEC_EXTENSION_PATH is not None
        db.sqlite_vec_path = VEC_EXTENSION_PATH
        self.addCleanup(db.close)
        self.addCleanup(db.stop)
        return db

    def test_cache_is_filled(self) -> None:
        report = self._export(skip_vectors=False, batch_size=8)

        self.assertTrue(report.verified_ok, report.verifications)
        self.assertEqual([v.rows_copied for v in report.vectors], [21, 0])
        self.assertEqual(
            self._query("SELECT * FROM fv_vec_meta ORDER BY kind"),
            [("description", 1, 1, DIM), ("thumbnail", 1, 1, DIM)],
        )
        self.assertEqual(
            self._query(
                "SELECT COUNT(*) FROM vec_thumbnails_rowids AS r JOIN fv_vec_q8 AS q "
                "ON q.kind = 'thumbnail' AND q.id = r.id AND q.src = r.rowid"
            ),
            [(21,)],
        )
        scale, vec, src = self._query(
            "SELECT scale, vec, src FROM fv_vec_q8 WHERE id = 'zero'"
        )[0]
        self.assertEqual((scale, vec), (0.0, b""))
        self.assertIsNotNone(src)

    def test_vectors_without_a_usable_norm(self) -> None:
        # their squares leave the float32 range in either direction
        for name, value in (("tiny", 1e-30), ("huge", 1e30)):
            vector = np.zeros(DIM, dtype="<f4")
            vector[0] = value
            self.source.vectors["vec_thumbnails"][name] = vector.tobytes()
        report = self._export(skip_vectors=False, sample_size=30)
        self.assertTrue(report.verified_ok, report.verifications)
        self.assertEqual(
            self._query("SELECT id FROM fv_vec_q8 WHERE scale = 0 ORDER BY id"),
            [("huge",), ("tiny",), ("zero",)],
        )

    def test_first_search_does_not_quantize_again(self) -> None:
        self._export(skip_vectors=False)
        seq_sql = "SELECT seq, id, src FROM fv_vec_q8 ORDER BY seq"
        before = self._query(seq_sql)

        db = self._open()
        db.create_embeddings_tables()
        with mock.patch(
            "frigate.db.vector.sqlite_numpy.quantize_float32_batch"
        ) as quantize:
            results = db.search_embeddings("thumbnail", _vector(3), k=3)
        self.assertTrue(all(not call.args[0] for call in quantize.call_args_list))
        self.assertEqual(results[0][0], "e003")
        self.assertEqual(db.get_embedding("thumbnail", "e003"), _vector(3))
        self.assertEqual(self._query(seq_sql), before)
        self.assertEqual(self._query("SELECT * FROM fv_vec_deletes"), [])

    def test_without_cache(self) -> None:
        self._export(skip_vectors=False, prebuild_vector_cache=False)
        self.assertEqual(
            self._query("SELECT name FROM sqlite_master WHERE name LIKE 'fv_vec%'"),
            [],
        )
        db = self._open()
        db.create_embeddings_tables()
        results = db.search_embeddings("thumbnail", _vector(3), k=3)
        self.assertEqual(results[0][0], "e003")

    def test_non_finite_vectors_are_skipped_and_reported(self) -> None:
        bad = np.full(DIM, np.nan, dtype="<f4").tobytes()
        self.source.vectors["vec_thumbnails"]["bad"] = bad
        report = self._export(skip_vectors=False)
        self.assertEqual(report.vectors[0].filtered_rows, 1)
        self.assertEqual(report.vectors[0].rows_copied, 21)
        self.assertTrue(any("NaN" in warning for warning in report.warnings))

    def test_verification_notices_wrong_cache_rows(self) -> None:
        self._export(skip_vectors=False)
        conn = export_tool._driver.connect(self.target)
        self.assertTrue(try_load_sqlite_vec(conn))
        conn.execute("UPDATE fv_vec_q8 SET src = src + 100 WHERE id = 'e001'")
        conn.execute("UPDATE fv_vec_q8 SET scale = scale / 2 WHERE id = 'e002'")
        conn.commit()
        conn.close()

        with self.assertRaises(MigrationError) as ctx:
            self._export(skip_vectors=False, verify_only=True, sample_size=30)
        result = ctx.exception.report.verifications[-2]
        self.assertFalse(result.fingerprint_match)
        self.assertEqual(len(result.sample_mismatches), 1)
        self.assertIn("e002", result.sample_mismatches[0])

    def test_missing_extension_is_an_error(self) -> None:
        with (
            mock.patch.object(export_tool, "try_load_sqlite_vec", return_value=False),
            self.assertRaises(MigrationError) as ctx,
        ):
            self._export(skip_vectors=False)
        self.assertIn("--skip-vectors", str(ctx.exception))
        self.assertEqual(os.listdir(self.dir), [])


if __name__ == "__main__":
    unittest.main()
