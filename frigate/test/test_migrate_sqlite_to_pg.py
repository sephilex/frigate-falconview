"""Tests for the SQLite to PostgreSQL migration tool and GROUP BY parity."""

from __future__ import annotations

import datetime
import hashlib
import json
import math
import os
import random
import sqlite3
import struct
import tempfile
import unittest
from typing import Any
from unittest import mock

from peewee import Case, DatabaseError, fn

from frigate.config.database import (
    DatabaseConfig,
    DatabaseEngineEnum,
    PostgresPoolConfig,
    SqliteImportModeEnum,
)
from frigate.db.factory import DbRole, create_database
from frigate.db.maintenance import (
    SqliteImportRequiredError,
    initialize_database,
    run_migrations,
)
from frigate.db.postgres import EMBEDDING_DIMENSIONS, FrigatePostgresDatabase
from frigate.db.sqlite import FrigateSqliteDatabase
from frigate.db.tools import migrate_sqlite_to_pg as migrate_tool
from frigate.db.tools.common import REDACTED_COLUMNS
from frigate.db.tools.migrate_sqlite_to_pg import (
    TABLE_SPECS,
    ColumnSpec,
    MigrationError,
    MigrationReport,
    TableVerificationResult,
    _check_sqlite_migrations,
    _compare_values,
    _iter_copy_batches,
    _sample_rowids,
    build_arg_parser,
    check_sqlite_schema,
    format_csv_row,
    format_mismatch_value,
    format_vector_literal,
    migrate_sqlite_to_postgres,
    open_sqlite_readonly,
    redact_message,
    sanitize_bool,
    sanitize_bytea,
    sanitize_cell,
    sanitize_float,
    sanitize_int,
    sanitize_json,
    sanitize_text,
    sanitize_timestamp,
)
from frigate.models import (
    Event,
    Export,
    ExportCase,
    FvNotifyChannel,
    FvNotifyDelivery,
    FvNotifyRule,
    Previews,
    Recordings,
    Regions,
    ReviewSegment,
    Timeline,
    Trigger,
    User,
    UserReviewStatus,
)
from frigate.review.types import SeverityEnum

PG_TEST_URL = os.environ.get("FRIGATE_TEST_DB_URL", "").strip()
ALL_MODELS = [
    Event,
    Export,
    ExportCase,
    FvNotifyChannel,
    FvNotifyDelivery,
    FvNotifyRule,
    Previews,
    Recordings,
    Regions,
    ReviewSegment,
    Timeline,
    Trigger,
    User,
    UserReviewStatus,
]


def _make_vector_bytes(seed: float) -> bytes:
    values = [(seed + (i % 17) * 0.01) for i in range(EMBEDDING_DIMENSIONS)]
    return struct.pack(f"<{EMBEDDING_DIMENSIONS}f", *values)


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class TestMigrationSanitizers(unittest.TestCase):
    """Offline unit tests for dirty-data sanitization and CLI parsing."""

    def test_sanitize_json_cleans_nan_infinity_and_nul(self) -> None:
        raw = '{"score": NaN, "upper": Infinity, "lower": -Infinity, "note": "a\x00b"}'
        cleaned = sanitize_json(raw)
        assert cleaned is not None
        parsed = json.loads(cleaned)
        self.assertEqual(
            parsed, {"score": None, "upper": None, "lower": None, "note": "ab"}
        )

    def test_sanitize_bool_variants(self) -> None:
        self.assertEqual(sanitize_bool(1), "true")
        self.assertEqual(sanitize_bool(0), "false")
        self.assertEqual(sanitize_bool(True), "true")
        self.assertEqual(sanitize_bool(False), "false")
        self.assertEqual(sanitize_bool("1"), "true")
        self.assertEqual(sanitize_bool("0"), "false")
        self.assertIsNone(sanitize_bool(None, nullable=True))
        self.assertEqual(sanitize_bool(None, nullable=False), "false")

    def test_sanitize_timestamp_iso_and_epoch(self) -> None:
        self.assertEqual(
            sanitize_timestamp("2026-01-15 12:30:00"), "2026-01-15 12:30:00"
        )
        self.assertEqual(sanitize_timestamp(0), "1970-01-01 00:00:00")
        self.assertEqual(sanitize_timestamp("0"), "1970-01-01 00:00:00")
        self.assertIsNone(sanitize_timestamp(None))

    def test_sanitize_bytea_and_text_and_float(self) -> None:
        self.assertEqual(sanitize_bytea(b"\xde\xad\xbe\xef"), "\\xdeadbeef")
        self.assertIsNone(sanitize_bytea(None))
        self.assertEqual(sanitize_text("hi\x00there"), "hithere")
        self.assertIsNone(sanitize_float(float("nan"), nullable=True))
        self.assertEqual(sanitize_float(float("inf"), nullable=False), "0")

    def test_format_csv_row_distinguishes_null_and_empty_string(self) -> None:
        row = format_csv_row([None, "", 'say "hi", ok'])
        self.assertEqual(row, ',"","say ""hi"", ok"\n')

    def test_format_vector_literal_validates_dimension(self) -> None:
        vec = _make_vector_bytes(0.5)
        lit = format_vector_literal(vec)
        self.assertTrue(lit.startswith("["))
        self.assertTrue(lit.endswith("]"))
        self.assertEqual(len(lit[1:-1].split(",")), EMBEDDING_DIMENSIONS)

        with self.assertRaises(MigrationError):
            format_vector_literal(b"\x00\x01\x02")

    def test_sanitize_cell_dispatches_all_kinds(self) -> None:
        self.assertEqual(sanitize_cell(42, ColumnSpec("n", "int")), "42")
        self.assertEqual(sanitize_cell(1, ColumnSpec("b", "bool")), "true")
        self.assertEqual(sanitize_cell(b"\x01", ColumnSpec("e", "bytea")), "\\x01")

    def test_cli_parser_defaults(self) -> None:
        args = build_arg_parser().parse_args(
            ["--source", "/tmp/a.db", "--target", "postgresql://u:p@h/db"]
        )
        self.assertEqual(args.source, "/tmp/a.db")
        self.assertEqual(args.batch_size, 50_000)
        self.assertFalse(args.restart)
        self.assertFalse(args.rebuild_vectors)
        self.assertFalse(args.skip_verify)
        self.assertFalse(args.verify_only)
        self.assertFalse(args.immutable)

    def test_cli_target_is_optional(self) -> None:
        args = build_arg_parser().parse_args(["--source", "/tmp/a.db"])
        self.assertIsNone(args.target)

    def test_sanitize_timestamp_not_null_fallbacks_and_overflow(self) -> None:
        epoch = "1970-01-01 00:00:00"
        self.assertEqual(sanitize_timestamp(None, nullable=False), epoch)
        self.assertEqual(sanitize_timestamp("", nullable=False), epoch)
        self.assertEqual(sanitize_timestamp("  ", nullable=False), epoch)
        self.assertIsNone(sanitize_timestamp(""))
        self.assertEqual(sanitize_timestamp(float("nan"), nullable=False), epoch)
        self.assertIsNone(sanitize_timestamp(1e20))
        self.assertEqual(sanitize_timestamp(1e20, nullable=False), epoch)
        self.assertEqual(sanitize_timestamp("1e20", nullable=False), epoch)
        self.assertIsNone(sanitize_timestamp("-1e300"))

    def test_sanitize_timestamp_normalizes_iso_t_and_offsets(self) -> None:
        self.assertEqual(
            sanitize_timestamp("2025-01-01T08:30:00"), "2025-01-01 08:30:00"
        )
        self.assertEqual(
            sanitize_timestamp("2025-01-01T08:30:00+02:00"), "2025-01-01 06:30:00"
        )
        self.assertEqual(
            sanitize_timestamp(datetime.datetime(2025, 1, 1, 1, 2, 3)),
            "2025-01-01 01:02:03",
        )

    def test_sanitize_int_hardening(self) -> None:
        self.assertEqual(sanitize_int("12.5"), "12")
        self.assertEqual(sanitize_int(" 7 "), "7")
        self.assertEqual(sanitize_int(3.9), "3")
        self.assertEqual(sanitize_int(True), "1")
        self.assertIsNone(sanitize_int(""))
        self.assertEqual(sanitize_int("", nullable=False), "0")
        self.assertIsNone(sanitize_int("abc"))
        self.assertIsNone(sanitize_int(float("nan")))
        self.assertIsNone(sanitize_int("inf"))
        self.assertEqual(sanitize_int(float("-inf"), nullable=False), "0")
        self.assertEqual(sanitize_int(2**31 - 1), str(2**31 - 1))
        self.assertIsNone(sanitize_int(2**31))
        with self.assertRaises(MigrationError):
            sanitize_int(2**31, nullable=False)
        self.assertEqual(sanitize_int(2**40, bits=64), str(2**40))

    def test_sanitize_json_strips_lone_surrogates_and_uses_column_default(
        self,
    ) -> None:
        cleaned = sanitize_json('{"a": "x\\ud800y", "b": "\\ud83d\\ude00"}')
        assert cleaned is not None
        self.assertEqual(json.loads(cleaned), {"a": "xy", "b": "\U0001f600"})
        self.assertNotIn("\\ud800", cleaned)

        self.assertEqual(sanitize_json(None, nullable=False), "{}")
        self.assertEqual(sanitize_json(None, nullable=False, default="[]"), "[]")
        self.assertEqual(sanitize_json("  ", nullable=False, default="[]"), "[]")

        zones = next(
            c for c in TABLE_SPECS[0].columns if c.name == "zones"
        )  # event.zones
        self.assertEqual(sanitize_cell(None, zones), "[]")
        user_spec = next(s for s in TABLE_SPECS if s.name == "user")
        tokens = next(c for c in user_spec.columns if c.name == "notification_tokens")
        self.assertEqual(sanitize_cell("", tokens), "[]")

    def test_sanitize_text_strips_surrogates(self) -> None:
        self.assertEqual(sanitize_text("a\ud800b\x00c"), "abc")

    def test_format_vector_literal_round_trips_float32(self) -> None:
        rng = random.Random(1234)
        values = [rng.uniform(-1.0, 1.0) for _ in range(EMBEDDING_DIMENSIONS)]
        values[0] = 1.0000001
        values[1] = -3.4028234e38
        values[2] = 1.4e-45
        blob = struct.pack(f"<{EMBEDDING_DIMENSIONS}f", *values)

        literal = format_vector_literal(blob)
        parsed = [float(x) for x in literal[1:-1].split(",")]
        self.assertEqual(struct.pack(f"<{EMBEDDING_DIMENSIONS}f", *parsed), blob)

    def test_format_vector_literal_rejects_null_and_non_finite(self) -> None:
        with self.assertRaises(MigrationError) as ctx:
            format_vector_literal(None, event_id="evt-null", table="vec_thumbnails")
        self.assertIn("evt-null", str(ctx.exception))

        for bad in (float("nan"), float("inf"), float("-inf")):
            values = [0.1] * EMBEDDING_DIMENSIONS
            values[5] = bad
            blob = struct.pack(f"<{EMBEDDING_DIMENSIONS}f", *values)
            with self.assertRaises(MigrationError) as ctx:
                format_vector_literal(
                    blob, event_id="evt-bad", table="vec_descriptions"
                )
            self.assertIn("evt-bad", str(ctx.exception))
            self.assertIn("vec_descriptions", str(ctx.exception))
            self.assertIn("--rebuild-vectors", str(ctx.exception))


class TestMigrationVerificationHelpers(unittest.TestCase):
    """Offline tests for verification comparison, sampling, and diagnostics."""

    def test_compare_values_nullable_nan_float(self) -> None:
        nullable = ColumnSpec("end_time", "float")
        not_null = ColumnSpec("start_time", "float", nullable=False)
        self.assertTrue(_compare_values(float("nan"), None, nullable))
        self.assertFalse(_compare_values(float("nan"), 0.0, nullable))
        self.assertTrue(_compare_values(float("inf"), 0.0, not_null))
        self.assertTrue(_compare_values(1.5, 1.5, not_null))
        self.assertFalse(_compare_values(1.5, 2.5, not_null))
        self.assertTrue(_compare_values(None, None, nullable))

    def test_compare_values_iso_t_timestamp(self) -> None:
        spec = ColumnSpec("created_at", "timestamp", nullable=False)
        pg_val = datetime.datetime(2025, 1, 1, 8, 30, 0)
        self.assertTrue(_compare_values("2025-01-01T08:30:00", pg_val, spec))
        self.assertTrue(_compare_values("2025-01-01 08:30:00", pg_val, spec))
        self.assertTrue(_compare_values("2025-01-01T10:30:00+02:00", pg_val, spec))
        self.assertTrue(_compare_values(1735720200, pg_val, spec))
        self.assertFalse(_compare_values("2025-01-01T08:30:01", pg_val, spec))
        epoch = datetime.datetime(1970, 1, 1)
        self.assertTrue(_compare_values(None, epoch, spec))
        self.assertTrue(
            _compare_values(None, None, ColumnSpec("last_triggered", "timestamp"))
        )

    def test_compare_values_bytea_text_and_int(self) -> None:
        spec = ColumnSpec("embedding", "bytea")
        self.assertTrue(_compare_values("abc", b"abc", spec))
        self.assertTrue(_compare_values(b"\x00\x01", memoryview(b"\x00\x01"), spec))
        self.assertFalse(_compare_values(b"\x00", b"\x01", spec))
        self.assertTrue(_compare_values("a\x00b", "ab", ColumnSpec("t", "text")))
        self.assertTrue(_compare_values("12.5", 12, ColumnSpec("n", "int")))
        self.assertTrue(
            _compare_values(
                None, [], ColumnSpec("z", "json", nullable=False, json_default="[]")
            )
        )
        self.assertTrue(_compare_values(1, True, ColumnSpec("b", "bool")))
        self.assertFalse(_compare_values(1, 1, ColumnSpec("b", "bool")))

    def test_mismatch_values_are_redacted_and_truncated(self) -> None:
        self.assertEqual(
            format_mismatch_value("password_hash", "$pbkdf2$secret"), "<redacted>"
        )
        long_text = format_mismatch_value("thumbnail", "x" * 5000)
        self.assertLess(len(long_text), 200)
        self.assertIn("5002 chars", long_text)
        self.assertEqual(format_mismatch_value("camera", "front"), "'front'")

    def test_sample_rowids_cover_full_range(self) -> None:
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute('CREATE TABLE "event" ("id" TEXT)')
        conn.executemany(
            'INSERT INTO "event" (rowid, "id") VALUES (?, ?)',
            [(i, f"e{i}") for i in range(1, 50_001)],
        )
        spec = next(s for s in TABLE_SPECS if s.name == "event")

        chosen = _sample_rowids(conn, spec, 20, rng=random.Random(7))
        self.assertEqual(len(chosen), 20)
        self.assertIn(1, chosen)
        self.assertIn(50_000, chosen)
        self.assertGreater(sum(1 for r in chosen if r > 10_000), 10)
        self.assertEqual(_sample_rowids(conn, spec, 0), [])

    def test_sample_rowids_respects_source_filter(self) -> None:
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute('CREATE TABLE "reviewsegment" ("id" TEXT)')
        conn.execute(
            'CREATE TABLE "userreviewstatus" ("id" INTEGER, "review_segment_id" TEXT)'
        )
        conn.execute("INSERT INTO reviewsegment VALUES ('rev-1')")
        conn.executemany(
            "INSERT INTO userreviewstatus (rowid, id, review_segment_id) "
            "VALUES (?, ?, ?)",
            [(1, 1, "gone"), (2, 2, "rev-1"), (3, 3, "gone")],
        )
        spec = next(s for s in TABLE_SPECS if s.name == "userreviewstatus")
        self.assertEqual(_sample_rowids(conn, spec, 5), [2])

    def test_vector_table_without_sqlite_vec_is_not_verified(self) -> None:
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute('CREATE TABLE "vec_thumbnails" ("id" TEXT)')
        result = migrate_tool._verify_vector_table(
            conn,
            mock.MagicMock(),
            "vec_thumbnails",
            "thumbnail_embedding",
            5,
            vec_loaded=False,
        )
        self.assertFalse(result.verified)
        self.assertFalse(result.ok)
        self.assertIn("sqlite-vec", result.detail or "")

    def test_iter_copy_batches_respects_row_and_byte_budget(self) -> None:
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE t (v TEXT)")
        conn.executemany("INSERT INTO t VALUES (?)", [("x" * 99,)] * 10)

        def render(row: Any) -> tuple[int, str]:
            return 0, row[0] + "\n"

        sizes = [
            count
            for _, count, _ in _iter_copy_batches(
                conn.execute("SELECT v FROM t"), render, 100, 250
            )
        ]
        self.assertEqual(sizes, [3, 3, 3, 1])

        sizes = [
            count
            for _, count, _ in _iter_copy_batches(
                conn.execute("SELECT v FROM t"), render, 4, 1 << 20
            )
        ]
        self.assertEqual(sizes, [4, 4, 2])

    def test_redact_message_removes_password(self) -> None:
        url = "postgresql://frigate:s%40cret@db:5432/frigate"
        message = f"connection to {url} failed for s@cret and s%40cret"
        redacted = redact_message(message, url)
        self.assertNotIn("s@cret", redacted)
        self.assertNotIn("s%40cret", redacted)


class TestMigrationSqliteSource(unittest.TestCase):
    """Offline tests for SQLite source preflight and read-only access."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.sqlite_path = os.path.join(self.tmpdir.name, "frigate.db")

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _migrated_source(self) -> None:
        run_migrations(DatabaseConfig(path=self.sqlite_path))

    def test_preflight_accepts_current_schema(self) -> None:
        self._migrated_source()
        conn = open_sqlite_readonly(self.sqlite_path)
        try:
            self.assertEqual(_check_sqlite_migrations(conn), [])
            check_sqlite_schema(conn)
            self.assertTrue(conn.in_transaction)
        finally:
            conn.close()

    def test_preflight_rejects_unknown_column(self) -> None:
        self._migrated_source()
        raw = sqlite3.connect(self.sqlite_path)
        raw.execute('ALTER TABLE "event" ADD COLUMN "future_col" TEXT')
        raw.commit()
        raw.close()

        conn = open_sqlite_readonly(self.sqlite_path)
        try:
            with self.assertRaises(MigrationError) as ctx:
                check_sqlite_schema(conn)
        finally:
            conn.close()
        self.assertIn("future_col", str(ctx.exception))

    def test_preflight_rejects_newer_migration(self) -> None:
        self._migrated_source()
        raw = sqlite3.connect(self.sqlite_path)
        raw.execute(
            "INSERT INTO migratehistory (name, migrated_at) "
            "VALUES ('036_future_change', '2026-01-01')"
        )
        raw.commit()
        raw.close()

        conn = open_sqlite_readonly(self.sqlite_path)
        try:
            with self.assertRaises(MigrationError) as ctx:
                _check_sqlite_migrations(conn)
        finally:
            conn.close()
        self.assertIn("036_future_change", str(ctx.exception))

    def test_invalid_utf8_text_is_replaced(self) -> None:
        raw = sqlite3.connect(self.sqlite_path)
        raw.execute("CREATE TABLE t (v TEXT)")
        raw.execute("INSERT INTO t VALUES (CAST(? AS TEXT))", (b"\xff\xfeok",))
        raw.commit()
        raw.close()

        conn = open_sqlite_readonly(self.sqlite_path)
        try:
            value = conn.execute("SELECT v FROM t").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(value, "��ok")

    def test_missing_source_raises(self) -> None:
        with self.assertRaises(MigrationError):
            open_sqlite_readonly(os.path.join(self.tmpdir.name, "missing.db"))


class TestFalconViewNotifySpecs(unittest.TestCase):
    """The fv_notify_* table specs match the models and the SQLite migration."""

    KINDS = {
        "CharField": "text",
        "TextField": "text",
        "BooleanField": "bool",
        "IntegerField": "int",
        "FloatField": "float",
        "JSONField": "json",
    }

    def test_specs_match_models(self) -> None:
        for model in (FvNotifyChannel, FvNotifyRule, FvNotifyDelivery):
            spec = next(s for s in TABLE_SPECS if s.name == model._meta.table_name)
            fields = {f.column_name: f for f in model._meta.sorted_fields}

            self.assertEqual([c.name for c in spec.columns], list(fields), spec.name)
            self.assertEqual(spec.pk_column, "id")

            for column in spec.columns:
                field = fields[column.name]
                self.assertEqual(
                    column.kind,
                    self.KINDS[type(field).__name__],
                    (spec.name, column.name),
                )
                self.assertEqual(column.nullable, field.null, (spec.name, column.name))

    def test_migrated_sqlite_source_passes_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "frigate.db")
            run_migrations(DatabaseConfig(path=path))
            conn = open_sqlite_readonly(path)

            try:
                applied = {
                    row[0] for row in conn.execute("SELECT name FROM migratehistory")
                }
                self.assertIn("500_fv_create_notify_tables", applied)
                self.assertEqual(_check_sqlite_migrations(conn), [])
                check_sqlite_schema(conn)
            finally:
                conn.close()

    def test_ciphertext_column_is_redacted_in_reports(self) -> None:
        self.assertIn("secrets_encrypted", REDACTED_COLUMNS)
        self.assertNotIn(
            "gAAAA-token", format_mismatch_value("secrets_encrypted", "gAAAA-token")
        )


class TestMigrationCli(unittest.TestCase):
    """Offline tests for CLI target resolution, error handling, and reports."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_target_defaults_to_env(self) -> None:
        url = "postgresql://frigate:pw@db:5432/frigate"
        with (
            mock.patch.dict(os.environ, {"FRIGATE_DB_URL": url}),
            mock.patch.object(
                migrate_tool,
                "migrate_sqlite_to_postgres",
                return_value=MigrationReport("a.db", "redacted", 0.0),
            ) as migrate,
            mock.patch("builtins.print"),
        ):
            self.assertEqual(migrate_tool.main(["--source", "a.db"]), 0)
        self.assertEqual(migrate.call_args.kwargs["target_url"], url)

    def test_missing_target_exits(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "FRIGATE_DB_URL"}
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch("sys.stderr"),
        ):
            with self.assertRaises(SystemExit):
                migrate_tool.main(["--source", "a.db"])

    def test_report_written_on_verification_failure(self) -> None:
        report_path = os.path.join(self.tmpdir.name, "report.json")
        report = MigrationReport("a.db", "redacted", 1.0)
        report.verifications.append(
            TableVerificationResult(
                table="user",
                sqlite_count=1,
                postgres_count=1,
                count_match=True,
                fingerprint_match=True,
                sample_checked=1,
                sample_mismatches=["user['admin'].password_hash: <redacted>"],
            )
        )
        with mock.patch.object(
            migrate_tool,
            "migrate_sqlite_to_postgres",
            side_effect=MigrationError("verification failed", report=report),
        ):
            with self.assertLogs(migrate_tool.logger, level="ERROR"):
                code = migrate_tool.main(
                    [
                        "--source",
                        "a.db",
                        "--target",
                        "postgresql://u:pw@h/db",
                        "--report-path",
                        report_path,
                    ]
                )
        self.assertEqual(code, 1)
        with open(report_path) as f:
            written = json.load(f)
        self.assertEqual(written["verifications"][0]["table"], "user")

    def test_driver_errors_are_caught_and_redacted(self) -> None:
        import psycopg2

        url = "postgresql://frigate:topsecret@db:5432/frigate"
        with mock.patch.object(
            migrate_tool,
            "migrate_sqlite_to_postgres",
            side_effect=psycopg2.OperationalError(f"could not connect: {url}"),
        ):
            with self.assertLogs(migrate_tool.logger, level="ERROR") as logs:
                code = migrate_tool.main(["--source", "a.db", "--target", url])
        self.assertEqual(code, 1)
        self.assertNotIn("topsecret", "\n".join(logs.output))


class TestMigrationVacuumAnalyze(unittest.TestCase):
    """VACUUM (ANALYZE) after the import, with a mocked PostgreSQL connection."""

    def _connection(
        self, *, autocommit: bool = False, status: int | None = None
    ) -> tuple[mock.MagicMock, mock.MagicMock, list[tuple[str, bool]]]:
        import psycopg2

        pg_db = mock.MagicMock()
        pg_db.in_transaction.return_value = False
        pg_conn = mock.MagicMock()
        pg_conn.autocommit = autocommit
        pg_conn.get_transaction_status.return_value = (
            psycopg2.extensions.TRANSACTION_STATUS_IDLE if status is None else status
        )
        executed: list[tuple[str, bool]] = []
        cur = pg_conn.cursor.return_value.__enter__.return_value
        cur.execute.side_effect = lambda sql, *args: executed.append(
            (sql, pg_conn.autocommit)
        )
        cur.fetchone.return_value = (10, 10)
        return pg_db, pg_conn, executed

    def test_vacuums_every_existing_table_in_autocommit_mode(self) -> None:
        pg_db, pg_conn, executed = self._connection()
        missing = {"vec_descriptions", "trigger"}

        with mock.patch.object(
            migrate_tool,
            "_pg_table_exists",
            side_effect=lambda _conn, table: table not in missing,
        ):
            with self.assertLogs(migrate_tool.logger, level="INFO") as logs:
                migrate_tool._vacuum_analyze_tables(pg_db, pg_conn)

        expected_tables = [
            table
            for table in [spec.name for spec in TABLE_SPECS]
            + [t for t, _ in migrate_tool.VECTOR_TABLES]
            if table not in missing
        ]
        vacuums = [sql for sql, _ in executed if sql.startswith("VACUUM")]
        self.assertEqual(
            vacuums, [f'VACUUM (ANALYZE) "{table}"' for table in expected_tables]
        )
        # every statement ran in autocommit mode, VACUUM fails in a transaction
        self.assertTrue(all(autocommit for _, autocommit in executed))
        self.assertIs(pg_conn.autocommit, False)
        self.assertIn("relallvisible=10", "\n".join(logs.output))
        self.assertFalse(any(line.endswith(".") for line in logs.output))

    def test_keeps_an_autocommit_connection_in_autocommit_mode(self) -> None:
        pg_db, pg_conn, executed = self._connection(autocommit=True)

        with mock.patch.object(migrate_tool, "_pg_table_exists", return_value=True):
            migrate_tool._vacuum_analyze_tables(pg_db, pg_conn)

        self.assertTrue(executed)
        self.assertIs(pg_conn.autocommit, True)

    def test_refuses_to_run_inside_a_transaction(self) -> None:
        import psycopg2

        pg_db, pg_conn, executed = self._connection()
        pg_db.in_transaction.return_value = True
        with self.assertRaises(MigrationError):
            migrate_tool._vacuum_analyze_tables(pg_db, pg_conn)

        pg_db, pg_conn, executed = self._connection(
            status=psycopg2.extensions.TRANSACTION_STATUS_INTRANS
        )
        with self.assertRaises(MigrationError):
            migrate_tool._vacuum_analyze_tables(pg_db, pg_conn)

        self.assertEqual(executed, [])
        self.assertIs(pg_conn.autocommit, False)

    def test_restores_autocommit_when_vacuum_fails(self) -> None:
        import psycopg2

        pg_db, pg_conn, _ = self._connection()
        cur = pg_conn.cursor.return_value.__enter__.return_value
        cur.execute.side_effect = psycopg2.OperationalError("boom")

        with (
            mock.patch.object(migrate_tool, "_pg_table_exists", return_value=True),
            self.assertRaises(psycopg2.OperationalError),
        ):
            migrate_tool._vacuum_analyze_tables(pg_db, pg_conn)

        self.assertIs(pg_conn.autocommit, False)

    def test_runs_after_sequence_sync_and_before_done(self) -> None:
        order = mock.MagicMock()
        copy_result = mock.MagicMock(filtered_rows=0)
        verification = mock.MagicMock(ok=True)

        patches = {
            "open_sqlite_readonly": mock.MagicMock(),
            "_check_sqlite_migrations": mock.MagicMock(return_value=[]),
            "check_sqlite_schema": mock.MagicMock(),
            "try_load_sqlite_vec": mock.MagicMock(return_value=False),
            "FrigatePostgresDatabase": mock.MagicMock(),
            "_acquire_advisory_lock": mock.MagicMock(),
            "_release_advisory_lock": mock.MagicMock(),
            "ensure_vector_extension": mock.MagicMock(return_value=True),
            "check_collation": mock.MagicMock(return_value=True),
            "frigate_tables_exist": mock.MagicMock(return_value=True),
            "apply_functions": mock.MagicMock(),
            "run_pg_migrations": mock.MagicMock(),
            "_ensure_state_table": mock.MagicMock(),
            "_has_migration_state": mock.MagicMock(return_value=True),
            "_copy_relational_table": mock.MagicMock(return_value=copy_result),
            "sqlite_table_exists": mock.MagicMock(return_value=False),
        }
        for name in (
            "_set_import_status",
            "_sync_sequences",
            "_vacuum_analyze_tables",
            "_verify_relational_table",
        ):
            patches[name] = getattr(order, name)
        order._verify_relational_table.return_value = verification

        with mock.patch.multiple(migrate_tool, **patches):
            migrate_sqlite_to_postgres("frigate.db", "postgresql://u@h/db", verify=True)

        calls = [c[0] for c in order.mock_calls]
        statuses = [c for c in order.mock_calls if c[0] == "_set_import_status"]
        self.assertEqual([c.args[1] for c in statuses], ["running", "done"])
        sync = calls.index("_sync_sequences")
        vacuum = calls.index("_vacuum_analyze_tables")
        verify = calls.index("_verify_relational_table")
        done = len(calls) - 1 - calls[::-1].index("_set_import_status")
        self.assertLess(sync, vacuum)
        self.assertLess(vacuum, verify)
        self.assertLess(verify, done)
        pg_db = patches["FrigatePostgresDatabase"].return_value
        order._vacuum_analyze_tables.assert_called_once_with(
            pg_db, pg_db.connection.return_value
        )


@unittest.skipUnless(PG_TEST_URL, "FRIGATE_TEST_DB_URL is not set")
class TestMigrationEndToEnd(unittest.TestCase):
    """Real PostgreSQL 16 + pgvector end-to-end migration and GROUP BY tests."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.sqlite_path = os.path.join(self.tmpdir.name, "frigate.db")
        self._drop_pg_public_schema()

    def tearDown(self) -> None:
        self._drop_pg_public_schema()
        self.tmpdir.cleanup()

    def _drop_pg_public_schema(self) -> None:
        import psycopg2

        conn = psycopg2.connect(PG_TEST_URL)
        conn.autocommit = True
        try:
            with conn.cursor() as cur:
                cur.execute("DROP SCHEMA IF EXISTS public CASCADE;")
                cur.execute("CREATE SCHEMA public;")
                cur.execute("CREATE EXTENSION IF NOT EXISTS vector;")
        finally:
            conn.close()

    def _seed_sqlite_source(self) -> None:
        cfg = DatabaseConfig(path=self.sqlite_path)
        run_migrations(cfg)

        db: FrigateSqliteDatabase = create_database(cfg, DbRole.TOOL, vectors=True)  # type: ignore[assignment]
        # Allow loading sqlite-vec from Python package if /usr/local/lib/vec0 is absent.
        try:
            import sqlite_vec  # type: ignore[import-not-found]

            if not os.path.exists(db.sqlite_vec_path):
                db.sqlite_vec_path = sqlite_vec.loadable_path()
        except ImportError:
            pass

        db.bind(ALL_MODELS)
        try:
            base_ts = 1_735_689_600.0  # 2025-01-01 00:00:00 UTC

            # Seed events (including NaN in JSON and NUL in text via raw SQL after insert)
            for i in range(6):
                Event.create(
                    id=f"evt-{i}",
                    label="person" if i % 2 == 0 else "car",
                    camera="front",
                    start_time=base_ts + i * 1800,
                    end_time=base_ts + i * 1800 + 30,
                    top_score=0.9,
                    false_positive=False,
                    zones=["yard"],
                    thumbnail="thumb",
                    has_clip=True,
                    has_snapshot=True,
                    region=[0, 0, 100, 100],
                    box=[10, 10, 50, 50],
                    area=1600,
                    retain_indefinitely=i == 0,
                    sub_label=f"sub-{i}",
                    ratio=1.0,
                    score=0.88,
                    data={"score": 0.9, "note": f"ok-{i}"},
                )

            # Seed recordings across multiple hours
            for i in range(6):
                Recordings.create(
                    id=f"rec-{i}",
                    camera="front",
                    path=f"/media/frigate/recordings/rec-{i}.mp4",
                    start_time=base_ts + i * 1800,
                    end_time=base_ts + i * 1800 + 10,
                    duration=10.0,
                    objects=i,
                    motion=100 + i,
                    segment_size=1.5,
                    dBFS=-30,
                    regions=1,
                    motion_heatmap={"grid": [1, 2, 3]},
                )

            # Seed timeline (physical table has no id column in SQLite)
            for i in range(4):
                Timeline.insert(
                    timestamp=base_ts + i * 60,
                    camera="front",
                    source="tracked_object",
                    source_id=f"evt-{i}",
                    class_type="entered_zone",
                    data={"zone": "yard"},
                ).execute()

            Regions.create(camera="front", last_update=base_ts, grid=[[1, 2]])
            Previews.create(
                id="prev-1",
                camera="front",
                path="/media/previews/prev-1.mp4",
                start_time=base_ts,
                end_time=base_ts + 60,
                duration=60.0,
            )

            ReviewSegment.create(
                id="rev-1",
                camera="front",
                start_time=base_ts,
                end_time=base_ts + 60,
                severity=SeverityEnum.alert,
                thumb_path="/media/rev-1.webp",
                data={"detections": ["evt-0", "evt-1"]},
            )
            ReviewSegment.create(
                id="rev-2",
                camera="front",
                start_time=base_ts + 86400,
                end_time=base_ts + 86460,
                severity=SeverityEnum.detection,
                thumb_path="/media/rev-2.webp",
                data={"detections": ["evt-2"]},
            )

            ExportCase.create(
                id="case-1",
                name="Front Gate",
                description="Test case",
                created_at=datetime.datetime(2025, 1, 1, 0, 0, 0),
                updated_at=datetime.datetime(2025, 1, 1, 1, 0, 0),
            )
            Export.create(
                id="exp-1",
                camera="front",
                name="Clip 1",
                date=base_ts,
                video_path="/media/exp-1.mp4",
                thumb_path="/media/exp-1.webp",
                in_progress=False,
                export_case_id="case-1",
            )
            User.create(
                username="admin",
                password_hash="hashed",
                notification_tokens=["tok1"],
                role="admin",
                password_changed_at=datetime.datetime(2025, 1, 1, 2, 0, 0),
            )
            UserReviewStatus.create(
                user_id="admin",
                review_segment="rev-1",
                has_been_reviewed=True,
            )
            Trigger.create(
                camera="front",
                name="delivery",
                type="text",
                model="jinav1",
                data="delivery truck",
                threshold=0.75,
                embedding=_make_vector_bytes(0.25),
                triggering_event_id="evt-0",
                last_triggered=datetime.datetime(2025, 1, 1, 3, 0, 0),
            )

            # Seed sqlite-vec embeddings (including an orphan vector)
            if db.load_vec_extension:
                db.create_embeddings_tables()
                db.upsert_embeddings(
                    "vec_thumbnails",
                    "thumbnail_embedding",
                    {
                        "evt-0": _make_vector_bytes(0.1),
                        "orphan-evt": _make_vector_bytes(0.2),
                    },
                )
                db.upsert_embeddings(
                    "vec_descriptions",
                    "description_embedding",
                    {"evt-0": _make_vector_bytes(0.3)},
                )
        finally:
            db.stop()

        # Inject dirty NaN JSON and NUL byte directly into SQLite to test sanitization.
        raw = sqlite3.connect(self.sqlite_path)
        try:
            raw.execute(
                "UPDATE event SET data = ?, sub_label = ? WHERE id = 'evt-1'",
                ('{"score": NaN, "bad": "x\x00y"}', "clean\x00me"),
            )
            raw.commit()
        finally:
            raw.close()

    def test_full_migration_and_source_readonly_and_idempotency(self) -> None:
        self._seed_sqlite_source()
        sha_before = _sha256_file(self.sqlite_path)

        report = migrate_sqlite_to_postgres(
            self.sqlite_path,
            PG_TEST_URL,
            batch_size=2,
            verify=True,
        )

        self.assertTrue(report.verified_ok, report.verifications)
        self.assertEqual(_sha256_file(self.sqlite_path), sha_before)

        # Re-running without --restart is idempotent (every table skipped)
        report2 = migrate_sqlite_to_postgres(
            self.sqlite_path,
            PG_TEST_URL,
            batch_size=2,
            verify=True,
        )
        self.assertTrue(report2.verified_ok)
        self.assertTrue(all(t.skipped for t in report2.tables))

        # --restart truncates and re-copies cleanly
        report3 = migrate_sqlite_to_postgres(
            self.sqlite_path,
            PG_TEST_URL,
            batch_size=2,
            restart=True,
            verify=True,
        )
        self.assertTrue(report3.verified_ok)
        self.assertFalse(any(t.skipped for t in report3.tables))

    def test_crash_resume_has_zero_duplicates(self) -> None:
        self._seed_sqlite_source()
        calls = {"event": 0}

        def fail_midway(table: str, copied: int, last_rowid: int) -> None:
            if table == "event":
                calls["event"] += 1
                if calls["event"] == 1:
                    raise RuntimeError("simulated crash after first batch")

        with self.assertRaises(RuntimeError):
            migrate_sqlite_to_postgres(
                self.sqlite_path,
                PG_TEST_URL,
                batch_size=2,
                on_batch=fail_midway,
            )

        # Resume from checkpoint
        report = migrate_sqlite_to_postgres(
            self.sqlite_path,
            PG_TEST_URL,
            batch_size=2,
            verify=True,
        )
        self.assertTrue(report.verified_ok)
        evt_res = next(t for t in report.tables if t.table == "event")
        self.assertGreater(evt_res.resumed_from_rowid, 0)
        self.assertEqual(evt_res.rows_copied, 6)

    def test_interrupted_import_is_resumed_at_startup(self) -> None:
        self._seed_sqlite_source()

        def crash(table: str, copied: int, last_rowid: int) -> None:
            if table == "event":
                raise RuntimeError("simulated crash")

        with self.assertRaises(RuntimeError):
            migrate_sqlite_to_postgres(
                self.sqlite_path, PG_TEST_URL, batch_size=2, on_batch=crash
            )

        def cfg(mode: SqliteImportModeEnum) -> DatabaseConfig:
            return DatabaseConfig(
                path=self.sqlite_path,
                engine=DatabaseEngineEnum.postgresql,
                url=PG_TEST_URL,
                sqlite_import=mode,
            )

        # the tables exist now, but the import did not finish
        with self.assertLogs("frigate.db.maintenance", level="ERROR"):
            with self.assertRaises(SqliteImportRequiredError):
                initialize_database(cfg(SqliteImportModeEnum.prompt))

        initialize_database(cfg(SqliteImportModeEnum.auto))
        # done now, so prompt starts normally
        initialize_database(cfg(SqliteImportModeEnum.prompt))

        pg_db = FrigatePostgresDatabase(
            PG_TEST_URL, role="tool", pool=PostgresPoolConfig(max_connections=2)
        )
        try:
            cnt = pg_db.execute_sql('SELECT COUNT(*) FROM "event"').fetchone()[0]
            status = pg_db.execute_sql(
                'SELECT "status" FROM "frigate_migration_state" '
                "WHERE \"table_name\" = '__migration__'"
            ).fetchone()[0]
            hnsw = [
                row[0]
                for row in pg_db.execute_sql(
                    "SELECT indexname FROM pg_indexes WHERE indexdef LIKE %s",
                    ("%USING hnsw%",),
                ).fetchall()
            ]
        finally:
            pg_db.close_all()

        self.assertEqual(cnt, 6)
        self.assertEqual(status, "done")
        self.assertTrue(all(name.endswith("_hnsw") for name in hnsw), hnsw)

    def test_auto_import_on_startup_and_second_boot_idempotent(self) -> None:
        self._seed_sqlite_source()
        cfg = DatabaseConfig(
            path=self.sqlite_path,
            engine=DatabaseEngineEnum.postgresql,
            url=PG_TEST_URL,
            sqlite_import=SqliteImportModeEnum.auto,
        )
        # First startup imports automatically
        initialize_database(cfg)
        # Second startup sees existing tables and succeeds without re-importing
        initialize_database(cfg)

        pg_db = FrigatePostgresDatabase(
            PG_TEST_URL, role="tool", pool=PostgresPoolConfig(max_connections=2)
        )
        try:
            cnt = pg_db.execute_sql('SELECT COUNT(*) FROM "event"').fetchone()[0]
            self.assertEqual(cnt, 6)
        finally:
            pg_db.close_all()

    def test_summary_group_by_parity_between_sqlite_and_postgres(self) -> None:
        self._seed_sqlite_source()
        migrate_sqlite_to_postgres(self.sqlite_path, PG_TEST_URL, verify=True)

        base_ts = 1_735_689_600.0
        period_start = base_ts - 60
        period_end = base_ts + 86400 * 2

        def run_summary_queries(db: Any) -> dict[str, Any]:
            db.bind(ALL_MODELS)
            rec_groups = list(
                Recordings.select(
                    fn.strftime(
                        "%Y-%m-%d %H",
                        fn.datetime(
                            fn.MIN(Recordings.start_time),
                            "unixepoch",
                            "0 hour",
                            "0 minute",
                        ),
                    ).alias("hour"),
                    fn.SUM(Recordings.duration).alias("duration"),
                    fn.SUM(Recordings.motion).alias("motion"),
                    fn.SUM(Recordings.objects).alias("objects"),
                )
                .where(
                    (Recordings.camera == "front")
                    & (Recordings.end_time >= period_start)
                    & (Recordings.start_time <= period_end)
                )
                .group_by((Recordings.start_time + 0).cast("int") / 3600)
                .order_by(fn.MAX(Recordings.start_time).desc())
                .dicts()
            )
            evt_groups = list(
                Event.select(
                    Event.camera,
                    Event.label,
                    fn.strftime(
                        "%Y-%m-%d",
                        fn.datetime(
                            fn.MIN(Event.start_time),
                            "unixepoch",
                            "0 hour",
                            "0 minute",
                        ),
                    ).alias("day"),
                    fn.COUNT(Event.id).alias("count"),
                )
                .where(
                    (Event.start_time >= period_start)
                    & (Event.start_time <= period_end)
                )
                .group_by(
                    Event.camera,
                    Event.label,
                    (Event.start_time + 0).cast("int") / 86400,
                )
                .order_by(Event.camera, Event.label)
                .dicts()
            )
            rev_groups = list(
                ReviewSegment.select(
                    fn.strftime(
                        "%Y-%m-%d",
                        fn.datetime(
                            fn.MIN(ReviewSegment.start_time),
                            "unixepoch",
                            "0 hour",
                            "0 minute",
                        ),
                    ).alias("day"),
                    fn.SUM(
                        Case(
                            None,
                            [
                                (
                                    (ReviewSegment.severity == SeverityEnum.alert)
                                    & (UserReviewStatus.has_been_reviewed == True),
                                    1,
                                )
                            ],
                            0,
                        )
                    ).alias("reviewed_alert"),
                    fn.SUM(
                        Case(
                            None,
                            [(ReviewSegment.severity == SeverityEnum.alert, 1)],
                            0,
                        )
                    ).alias("total_alert"),
                )
                .left_outer_join(
                    UserReviewStatus,
                    on=(
                        (ReviewSegment.id == UserReviewStatus.review_segment)
                        & (UserReviewStatus.user_id == "admin")
                    ),
                )
                .where(
                    (ReviewSegment.start_time >= period_start)
                    & (ReviewSegment.start_time <= period_end)
                )
                .group_by((ReviewSegment.start_time + 0).cast("int") / 86400)
                .order_by(fn.MAX(ReviewSegment.start_time).desc())
                .dicts()
            )
            return {
                "recordings": rec_groups,
                "events": evt_groups,
                "reviews": rev_groups,
            }

        sqlite_db = create_database(
            DatabaseConfig(path=self.sqlite_path), DbRole.TOOL, vectors=False
        )
        pg_db = FrigatePostgresDatabase(
            PG_TEST_URL, role="tool", pool=PostgresPoolConfig(max_connections=4)
        )
        try:
            sqlite_res = run_summary_queries(sqlite_db)
            pg_res = run_summary_queries(pg_db)
        finally:
            sqlite_db.stop()
            pg_db.close_all()

        self.assertEqual(sqlite_res, pg_res)

    def _pg(self) -> FrigatePostgresDatabase:
        pg_db = FrigatePostgresDatabase(
            PG_TEST_URL, role="tool", pool=PostgresPoolConfig(max_connections=2)
        )
        self.addCleanup(pg_db.close_all)
        return pg_db

    def _pg_scalar(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        pg_db = FrigatePostgresDatabase(
            PG_TEST_URL, role="tool", pool=PostgresPoolConfig(max_connections=1)
        )
        try:
            return pg_db.execute_sql(sql, params).fetchone()[0]
        finally:
            pg_db.close_all()

    def _sqlite_exec(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        raw = sqlite3.connect(self.sqlite_path)
        try:
            raw.execute(sql, params)
            raw.commit()
        finally:
            raw.close()

    def _hnsw_indexes(self, table: str) -> list[str]:
        pg_db = self._pg()
        return [
            row[0]
            for row in pg_db.execute_sql(
                "SELECT indexname FROM pg_indexes "
                "WHERE tablename = %s AND indexdef LIKE %s",
                (table, "%USING hnsw%"),
            ).fetchall()
        ]

    def _upsert_sqlite_vector(self, vec_id: str, blob: bytes) -> None:
        db: FrigateSqliteDatabase = create_database(
            DatabaseConfig(path=self.sqlite_path), DbRole.TOOL, vectors=True
        )  # type: ignore[assignment]
        try:
            import sqlite_vec  # type: ignore[import-not-found]

            if not os.path.exists(db.sqlite_vec_path):
                db.sqlite_vec_path = sqlite_vec.loadable_path()
        except ImportError:
            pass
        try:
            if not db.load_vec_extension:
                self.skipTest("sqlite-vec is not available")
            db.create_embeddings_tables()
            db.upsert_embeddings(
                "vec_thumbnails", "thumbnail_embedding", {vec_id: blob}
            )
        finally:
            db.stop()

    def test_atomic_batch_crash_leaves_no_partial_batch(self) -> None:
        self._seed_sqlite_source()
        original = migrate_tool._upsert_table_state
        calls = {"event": 0}

        def flaky(
            cur: Any,
            table: str,
            last_rowid: int | None,
            rows_copied: int,
            status: str,
        ) -> None:
            if table == "event" and status == "running":
                calls["event"] += 1
                if calls["event"] == 2:
                    # the second batch was already COPYed in this transaction
                    raise RuntimeError("simulated crash mid-batch")
            original(cur, table, last_rowid, rows_copied, status)

        with mock.patch.object(migrate_tool, "_upsert_table_state", flaky):
            with self.assertRaises(RuntimeError):
                migrate_sqlite_to_postgres(self.sqlite_path, PG_TEST_URL, batch_size=2)

        # the failed batch rolled back together with its checkpoint
        self.assertEqual(self._pg_scalar('SELECT COUNT(*) FROM "event"'), 2)
        self.assertEqual(
            self._pg_scalar(
                'SELECT "rows_copied" FROM "frigate_migration_state" '
                "WHERE \"table_name\" = 'event'"
            ),
            2,
        )
        self.assertEqual(
            self._pg_scalar(
                'SELECT "status" FROM "frigate_migration_state" '
                "WHERE \"table_name\" = '__migration__'"
            ),
            "running",
        )

        report = migrate_sqlite_to_postgres(
            self.sqlite_path, PG_TEST_URL, batch_size=2, verify=True
        )
        self.assertTrue(report.verified_ok, report.verifications)
        evt_res = next(t for t in report.tables if t.table == "event")
        self.assertEqual(evt_res.resumed_from_rowid, 2)
        self.assertEqual(evt_res.rows_copied, 6)
        self.assertEqual(
            self._pg_scalar('SELECT COUNT(DISTINCT "id") FROM "event"'),
            self._pg_scalar('SELECT COUNT(*) FROM "event"'),
        )
        self.assertEqual(
            self._pg_scalar(
                'SELECT "status" FROM "frigate_migration_state" '
                "WHERE \"table_name\" = '__migration__'"
            ),
            "done",
        )

    def test_refuses_non_empty_target_without_restart(self) -> None:
        self._seed_sqlite_source()
        migrate_sqlite_to_postgres(self.sqlite_path, PG_TEST_URL, verify=False)

        # rows that no migration run created, such as a Frigate that already
        # started on this database
        pg_db = self._pg()
        pg_db.execute_sql('TRUNCATE TABLE "frigate_migration_state"')

        with self.assertRaises(MigrationError) as ctx:
            migrate_sqlite_to_postgres(self.sqlite_path, PG_TEST_URL)
        self.assertIn("--restart", str(ctx.exception))
        self.assertIn("event", str(ctx.exception))

        report = migrate_sqlite_to_postgres(
            self.sqlite_path, PG_TEST_URL, restart=True, verify=True
        )
        self.assertTrue(report.verified_ok, report.verifications)

    def test_orphans_and_long_names(self) -> None:
        self._seed_sqlite_source()
        long_camera = "driveway_camera_number_one_long"
        long_label = "speech_and_laughter_audio_label"
        self._sqlite_exec(
            "UPDATE event SET camera = ?, label = ? WHERE id = 'evt-2'",
            (long_camera, long_label),
        )
        self._sqlite_exec("UPDATE timeline SET camera = ?", (long_camera,))
        self._sqlite_exec(
            "INSERT INTO userreviewstatus "
            "(user_id, review_segment_id, has_been_reviewed) VALUES (?, ?, ?)",
            ("admin", "deleted-review", 1),
        )

        report = migrate_sqlite_to_postgres(
            self.sqlite_path, PG_TEST_URL, batch_size=2, verify=True
        )
        self.assertTrue(report.verified_ok, report.verifications)
        self.assertTrue(
            any("orphaned userreviewstatus" in w for w in report.warnings),
            report.warnings,
        )
        urs = next(t for t in report.tables if t.table == "userreviewstatus")
        self.assertEqual(urs.filtered_rows, 1)
        self.assertEqual(self._pg_scalar('SELECT COUNT(*) FROM "userreviewstatus"'), 1)
        self.assertEqual(
            self._pg_scalar(
                'SELECT "label" FROM "event" WHERE "camera" = %s', (long_camera,)
            ),
            long_label,
        )
        self.assertEqual(
            self._pg_scalar(
                'SELECT COUNT(*) FROM "timeline" WHERE "camera" = %s', (long_camera,)
            ),
            4,
        )

    def test_non_finite_vector_names_event(self) -> None:
        self._seed_sqlite_source()
        values = [0.1] * EMBEDDING_DIMENSIONS
        values[3] = float("nan")
        try:
            self._upsert_sqlite_vector(
                "nan-evt", struct.pack(f"<{EMBEDDING_DIMENSIONS}f", *values)
            )
        except (sqlite3.Error, DatabaseError) as err:
            self.skipTest(f"sqlite-vec refused a NaN vector: {err}")

        with self.assertRaises(MigrationError) as ctx:
            migrate_sqlite_to_postgres(self.sqlite_path, PG_TEST_URL)
        self.assertIn("nan-evt", str(ctx.exception))

        # --rebuild-vectors skips the embeddings and completes the import
        report = migrate_sqlite_to_postgres(
            self.sqlite_path, PG_TEST_URL, rebuild_vectors=True, verify=True
        )
        self.assertTrue(report.verified_ok, report.verifications)

    def test_vector_float32_round_trip_and_single_hnsw_index(self) -> None:
        self._seed_sqlite_source()
        rng = random.Random(99)
        values = [rng.uniform(-1.0, 1.0) for _ in range(EMBEDDING_DIMENSIONS)]
        blob = struct.pack(f"<{EMBEDDING_DIMENSIONS}f", *values)
        self._upsert_sqlite_vector("precise-evt", blob)

        report = migrate_sqlite_to_postgres(
            self.sqlite_path, PG_TEST_URL, batch_size=2, verify=True
        )
        self.assertTrue(report.verified_ok, report.verifications)

        text = self._pg_scalar(
            'SELECT "thumbnail_embedding"::text FROM "vec_thumbnails" '
            "WHERE \"id\" = 'precise-evt'"
        )
        floats = [float(x) for x in text.strip("[]").split(",")]
        self.assertTrue(all(math.isfinite(x) for x in floats))
        self.assertEqual(struct.pack(f"<{EMBEDDING_DIMENSIONS}f", *floats), blob)

        self.assertEqual(len(self._hnsw_indexes("vec_thumbnails")), 1)
        self._pg().create_embeddings_tables()
        self.assertEqual(len(self._hnsw_indexes("vec_thumbnails")), 1)
        self.assertEqual(len(self._hnsw_indexes("vec_descriptions")), 1)

        # a done resume keeps exactly one index
        migrate_sqlite_to_postgres(self.sqlite_path, PG_TEST_URL, verify=True)
        self.assertEqual(len(self._hnsw_indexes("vec_thumbnails")), 1)

        # --restart drops the index before the COPY and rebuilds it once
        migrate_sqlite_to_postgres(
            self.sqlite_path, PG_TEST_URL, restart=True, verify=True
        )
        self.assertEqual(len(self._hnsw_indexes("vec_thumbnails")), 1)

    def test_sequences_synced_for_new_inserts(self) -> None:
        self._seed_sqlite_source()
        migrate_sqlite_to_postgres(self.sqlite_path, PG_TEST_URL, verify=True)

        pg_db = self._pg()
        pg_db.bind([Timeline, ReviewSegment, UserReviewStatus])
        max_timeline = self._pg_scalar('SELECT MAX("id") FROM "timeline"')
        new_id = Timeline.insert(
            timestamp=1_735_700_000.0,
            camera="front",
            source="tracked_object",
            source_id="evt-new",
            class_type="visible",
            data={},
        ).execute()
        self.assertGreater(new_id, max_timeline)

        status = UserReviewStatus.create(
            user_id="admin", review_segment="rev-2", has_been_reviewed=False
        )
        self.assertGreater(status.id, 1)

    def test_verify_only_against_empty_postgres(self) -> None:
        # empty SQLite and empty PostgreSQL verify cleanly
        run_migrations(DatabaseConfig(path=self.sqlite_path))
        report = migrate_sqlite_to_postgres(
            self.sqlite_path, PG_TEST_URL, verify_only=True
        )
        self.assertTrue(report.verified_ok, report.verifications)
        self.assertEqual(report.tables, [])

    def test_verify_only_reports_missing_tables(self) -> None:
        self._seed_sqlite_source()
        with self.assertRaises(MigrationError) as ctx:
            migrate_sqlite_to_postgres(self.sqlite_path, PG_TEST_URL, verify_only=True)

        failed = ctx.exception.report
        assert failed is not None
        event = next(v for v in failed.verifications if v.table == "event")
        self.assertFalse(event.ok)
        self.assertEqual(event.sqlite_count, 6)
        self.assertIn("does not exist", event.detail or "")

        # and passes once migrated
        migrate_sqlite_to_postgres(self.sqlite_path, PG_TEST_URL, verify=False)
        report = migrate_sqlite_to_postgres(
            self.sqlite_path, PG_TEST_URL, verify_only=True
        )
        self.assertTrue(report.verified_ok, report.verifications)

    def test_fv_notify_tables_round_trip_with_json_and_ciphertext(self) -> None:
        from cryptography.fernet import Fernet

        from frigate.util.secrets import decrypt_secrets, encrypt_secrets

        cfg = DatabaseConfig(path=self.sqlite_path)
        run_migrations(cfg)
        key = Fernet.generate_key().decode()
        secrets = {"bot_token": "123456:ABC-\u5bc6\u94a5", "password": 'p@ss "q"'}
        config = {
            "chat_id": "-1001234567890",
            "headers": {"X-Name": "\u95e8\u53e3", "A": "1"},
            "nested": {"list": [1, 2.5, None, True]},
        }

        with mock.patch.dict(os.environ, {"FALCONVIEW_SECRET_KEY": key}):
            token = encrypt_secrets(secrets)

        db = create_database(cfg, DbRole.TOOL)
        db.bind([FvNotifyChannel, FvNotifyRule, FvNotifyDelivery])
        try:
            FvNotifyChannel.create(
                id="ch-1",
                name="Telegram \u503c\u73ed\u7fa4",
                channel_type="telegram",
                enabled=False,
                config=config,
                secrets_encrypted=token,
                created_at=1_735_689_600.123456,
                updated_at=1_735_689_601.5,
            )
            FvNotifyChannel.create(
                id="ch-2",
                name="Push",
                channel_type="webpush",
                enabled=True,
                config={"target_users": []},
                secrets_encrypted="",
                created_at=1_735_689_602.0,
                updated_at=1_735_689_602.0,
            )
            FvNotifyRule.create(
                id="rule-1",
                name="\u95e8\u53e3\u6709\u4eba",
                enabled=True,
                cameras=["front_door", "driveway"],
                zones=["\u95e8\u5eca"],
                labels=["person"],
                severity="alert",
                days=[1, 2, 3, 4, 5, 6, 0],
                time_from="00:00",
                time_to="24:00",
                quiet_enabled=True,
                quiet_from="23:00",
                quiet_to="06:30",
                profiles=["away"],
                channel_ids=["ch-1", "ch-2"],
                cooldown_seconds=60,
                media_mode="snapshot",
                created_at=1_735_689_603.25,
                updated_at=1_735_689_603.25,
            )
            FvNotifyDelivery.create(
                id="d-1",
                channel_id="ch-1",
                channel_name="Telegram",
                rule_id="rule-1",
                rule_name="Door",
                event_id="1735689600.0-abc",
                camera="front_door",
                summary="front_door, person",
                status="failed",
                http_status=401,
                duration_ms=412,
                error_message="Unauthorized",
                is_test=False,
                created_at=1_735_689_604.75,
            )
            FvNotifyDelivery.create(
                id="d-2",
                channel_id="ch-2",
                status="success",
                is_test=True,
                created_at=1_735_689_605.0,
            )
        finally:
            db.stop()

        report = migrate_sqlite_to_postgres(
            self.sqlite_path, PG_TEST_URL, batch_size=1, verify=True
        )
        self.assertTrue(report.verified_ok, report.verifications)
        copied = {t.table: t.rows_copied for t in report.tables}
        self.assertEqual(copied["fv_notify_channel"], 2)
        self.assertEqual(copied["fv_notify_rule"], 1)
        self.assertEqual(copied["fv_notify_delivery"], 2)

        pg_db = self._pg()
        channel = pg_db.execute_sql(
            'SELECT "name", "enabled", "config", "secrets_encrypted", '
            '"created_at", "updated_at" FROM "fv_notify_channel" WHERE "id" = %s',
            ("ch-1",),
        ).fetchone()
        self.assertEqual(channel[0], "Telegram \u503c\u73ed\u7fa4")
        self.assertIs(channel[1], False)
        # the Frigate connection returns jsonb as text, parse it to compare
        self.assertEqual(json.loads(channel[2]), config)
        # the ciphertext is copied byte for byte and still decrypts
        self.assertEqual(channel[3], token)
        self.assertEqual(channel[4], 1_735_689_600.123456)
        self.assertEqual(channel[5], 1_735_689_601.5)

        with mock.patch.dict(os.environ, {"FALCONVIEW_SECRET_KEY": key}):
            self.assertEqual(decrypt_secrets(channel[3]), secrets)

        empty = pg_db.execute_sql(
            'SELECT "secrets_encrypted" FROM "fv_notify_channel" WHERE "id" = %s',
            ("ch-2",),
        ).fetchone()[0]
        self.assertEqual(empty, "")

        rule = pg_db.execute_sql(
            'SELECT "cameras", "zones", "days", "channel_ids", "quiet_enabled", '
            '"cooldown_seconds" FROM "fv_notify_rule" WHERE "id" = %s',
            ("rule-1",),
        ).fetchone()
        self.assertEqual(
            (*[json.loads(value) for value in rule[:4]], *rule[4:]),
            (
                ["front_door", "driveway"],
                ["\u95e8\u5eca"],
                [1, 2, 3, 4, 5, 6, 0],
                ["ch-1", "ch-2"],
                True,
                60,
            ),
        )

        deliveries = pg_db.execute_sql(
            'SELECT "id", "rule_id", "event_id", "camera", "summary", "status", '
            '"http_status", "duration_ms", "error_message", "is_test", '
            '"rule_name", "channel_name" FROM "fv_notify_delivery" ORDER BY "id"'
        ).fetchall()
        self.assertEqual(
            deliveries,
            [
                (
                    "d-1",
                    "rule-1",
                    "1735689600.0-abc",
                    "front_door",
                    "front_door, person",
                    "failed",
                    401,
                    412,
                    "Unauthorized",
                    False,
                    "Door",
                    "Telegram",
                ),
                (
                    "d-2",
                    None,
                    None,
                    None,
                    "",
                    "success",
                    None,
                    None,
                    None,
                    True,
                    "",
                    "",
                ),
            ],
        )

        # the ciphertext never appears in the report
        self.assertNotIn(token, json.dumps(report.to_dict()))


if __name__ == "__main__":
    unittest.main()
