"""Tests for the SQLite to PostgreSQL migration tool and GROUP BY parity."""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import sqlite3
import struct
import tempfile
import unittest
from typing import Any

from peewee import Case, fn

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
from frigate.db.tools.migrate_sqlite_to_pg import (
    ColumnSpec,
    MigrationError,
    build_arg_parser,
    format_csv_row,
    format_vector_literal,
    migrate_sqlite_to_postgres,
    sanitize_bool,
    sanitize_bytea,
    sanitize_cell,
    sanitize_float,
    sanitize_json,
    sanitize_text,
    sanitize_timestamp,
)
from frigate.models import (
    Event,
    Export,
    ExportCase,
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


if __name__ == "__main__":
    unittest.main()
