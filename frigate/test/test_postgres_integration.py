"""End to end tests against a real PostgreSQL server with pgvector.

Set FRIGATE_TEST_DB_URL to a postgresql:// URL for a role that can create
databases, for example the superuser of a disposable pgvector/pgvector:pg16
container. Each run creates its own database, so the one in the URL is only
used to connect, and drops it afterwards. Without the variable every test is
skipped.
"""

import asyncio
import datetime
import gc
import json
import logging
import os
import sqlite3
import tempfile
import threading
import time
import unittest
import uuid
from array import array
from types import SimpleNamespace
from typing import Any
from unittest import mock
from urllib.parse import urlsplit, urlunsplit

import peewee
from peewee import DatabaseError, OperationalError, fn
from peewee_migrate import Router
from playhouse import sqlite_ext

from frigate.api.defs.query.recordings_query_parameters import (
    MediaRecordingsSummaryQueryParams,
)
from frigate.api.defs.query.review_query_parameters import ReviewSummaryQueryParams
from frigate.api.notification import register_notifications
from frigate.api.record import (
    _recording_days_query,
    all_recordings_summary,
    recordings_summary,
)
from frigate.api.review import review_summary
from frigate.config.database import DatabaseConfig, PostgresPoolConfig
from frigate.db.factory import DbRole, create_database, is_query_canceled
from frigate.db.fields import JSONField
from frigate.db.maintenance import run_migrations
from frigate.db.pg_schema.schema import (
    BASELINE_MIGRATIONS,
    IMPORT_SENTINEL,
    check_collation,
)
from frigate.db.postgres import FrigatePostgresDatabase
from frigate.db.sqlite import FrigateSqliteDatabase
from frigate.db.tools import migrate_pg_to_sqlite as export_tool
from frigate.db.tools.common import (
    TABLE_SPECS,
    MigrationError,
    try_load_sqlite_vec,
)
from frigate.db.tools.migrate_pg_to_sqlite import migrate_postgres_to_sqlite
from frigate.db.tools.migrate_sqlite_to_pg import migrate_sqlite_to_postgres
from frigate.models import (
    Event,
    Export,
    ExportCase,
    FvNotifyChannel,
    FvNotifyDelivery,
    FvNotifyRule,
    Previews,
    Recordings,
    RecordingsToDelete,
    Regions,
    ReviewSegment,
    Timeline,
    Trigger,
    User,
    UserReviewStatus,
)
from frigate.test.http_api.test_http_media import (
    DELETED_CAMERA,
    SUB_MILLISECOND_CAMERA,
    SUMMARY_ALLOWED_CAMERAS,
    SUMMARY_TIMEZONES,
    oracle_all_recordings_summary,
    oracle_recordings_summary,
    sub_millisecond_rows,
    summary_camera_lists,
    summary_fixture,
)

TEST_DB_URL = os.environ.get("FRIGATE_TEST_DB_URL")

PG_MIGRATIONS = (
    "001_relax_varchar_and_defaults",
    "002_recordings_summary_covering",
    "500_fv_create_notify_tables",
)

MODELS = [
    Event,
    Export,
    ExportCase,
    FvNotifyChannel,
    FvNotifyDelivery,
    FvNotifyRule,
    Previews,
    Recordings,
    RecordingsToDelete,
    Regions,
    ReviewSegment,
    Timeline,
    Trigger,
    User,
    UserReviewStatus,
]


def _restore_frigate_json_fields() -> None:
    """Undo the field swaps done by upstream SQLite migrations in this process.

    Those migrations call migrator.add_fields with the stock playhouse
    JSONField on the real model classes. Frigate never runs them when the
    engine is postgresql, but other test modules in the same run do.
    """
    for model in MODELS:
        for name, field in list(model._meta.fields.items()):
            if isinstance(field, sqlite_ext.JSONField) and not isinstance(
                field, JSONField
            ):
                replacement = JSONField(null=field.null, default=field.default)
                model._meta.add_field(name, replacement)


def _with_database(url: str, name: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{name}", parts.query, ""))


def _event(event_id: str, **kwargs) -> dict:
    data = {
        "id": event_id,
        "label": "person",
        "camera": "front",
        "start_time": 1700000000.0,
        "end_time": 1700000010.0,
        "top_score": 0.8,
        "score": 0.8,
        "false_positive": False,
        "zones": [],
        "thumbnail": "",
        "has_clip": True,
        "has_snapshot": True,
        "region": [0, 0, 1, 1],
        "box": [0, 0, 1, 1],
        "area": 10,
        "retain_indefinitely": False,
        "ratio": 1.0,
        "plus_id": "",
        "model_hash": "",
        "detector_type": "cpu",
        "model_type": "ssd",
        "data": {},
    }
    data.update(kwargs)
    return data


def _vector(seed: int) -> bytes:
    values = [((seed * 7919 + i * 104729) % 1000) / 1000.0 + 0.001 for i in range(768)]
    return array("f", values).tobytes()


class PostgresTestCase(unittest.TestCase):
    """Creates a migrated database for the test class and drops it afterwards."""

    @classmethod
    def setUpClass(cls):
        assert TEST_DB_URL is not None
        cls.admin = create_database(
            DatabaseConfig(engine="postgresql", url=TEST_DB_URL), DbRole.TOOL
        )
        cls.db = None
        cls.db_name = cls._create_test_database()

        # tearDownClass does not run when setUpClass fails, so clean up here
        try:
            cls.cfg = cls._config(cls.db_name)
            run_migrations(cls.cfg)

            _restore_frigate_json_fields()
            cls.db = create_database(cls.cfg, DbRole.MAIN)
            cls.db.bind(MODELS)
        except BaseException:
            cls._drop_test_database(cls.db_name)
            cls.admin.stop()
            raise

    @classmethod
    def tearDownClass(cls):
        if cls.db is not None:
            cls.db.stop()

        cls._drop_test_database(cls.db_name)
        cls.admin.stop()

    @classmethod
    def _create_test_database(cls) -> str:
        name = f"frigate_it_{uuid.uuid4().hex[:12]}"
        cls.admin.execute_sql(
            f'CREATE DATABASE "{name}" TEMPLATE template0 '
            "LC_COLLATE 'C' LC_CTYPE 'C' ENCODING 'UTF8'"
        )
        return name

    @classmethod
    def _drop_test_database(cls, name: str) -> None:
        cls.admin.execute_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')

    @classmethod
    def _config(cls, name: str, **kwargs) -> DatabaseConfig:
        return DatabaseConfig(
            engine="postgresql",
            url=_with_database(TEST_DB_URL, name),
            sqlite_import=kwargs.pop("sqlite_import", "ignore"),
            path=kwargs.pop("path", "/nonexistent/frigate.db"),
            **kwargs,
        )

    def _scratch_database(self) -> DatabaseConfig:
        """A separate, empty database dropped when the test ends."""
        name = self._create_test_database()
        self.addCleanup(self._drop_test_database, name)
        return self._config(name)

    def setUp(self):
        _restore_frigate_json_fields()

        for model in (
            UserReviewStatus,
            Event,
            Timeline,
            Recordings,
            Previews,
            ReviewSegment,
            Export,
            ExportCase,
            User,
            Trigger,
            Regions,
            FvNotifyChannel,
            FvNotifyRule,
            FvNotifyDelivery,
        ):
            model.delete().execute()


@unittest.skipUnless(TEST_DB_URL, "FRIGATE_TEST_DB_URL is not set")
class TestPostgresIntegration(PostgresTestCase):
    # schema

    def test_baseline_schema_and_history(self):
        names = [
            row[0]
            for row in self.db.execute_sql(
                "SELECT name FROM migratehistory ORDER BY id"
            ).fetchall()
        ]
        self.assertEqual(tuple(names), BASELINE_MIGRATIONS + PG_MIGRATIONS)

        # running again changes nothing
        run_migrations(self.cfg)
        count = self.db.execute_sql("SELECT count(*) FROM migratehistory").fetchone()
        self.assertEqual(count[0], len(BASELINE_MIGRATIONS) + len(PG_MIGRATIONS))

    def test_baseline_storage_settings(self):
        identity = self.db.execute_sql(
            "SELECT is_identity, data_type FROM information_schema.columns "
            "WHERE table_name = 'timeline' AND column_name = 'id'"
        ).fetchone()
        self.assertEqual(identity, ("YES", "bigint"))

        lz4 = self.db.execute_sql(
            "SELECT 'lz4' = ANY(enumvals) FROM pg_settings "
            "WHERE name = 'default_toast_compression'"
        ).fetchone()[0]
        compression = dict(
            self.db.execute_sql(
                "SELECT attname, attcompression FROM pg_attribute "
                "WHERE attrelid = 'recordings'::regclass "
                "AND attname IN ('motion_heatmap', 'path')"
            ).fetchall()
        )
        self.assertEqual(compression["motion_heatmap"], "l" if lz4 else "")
        # the unique path index is never compressed
        self.assertEqual(compression["path"], "")

        for table in ("recordings", "timeline"):
            options = self.db.execute_sql(
                "SELECT reloptions FROM pg_class WHERE relname = %s", (table,)
            ).fetchone()[0]
            self.assertIn("autovacuum_vacuum_scale_factor=0.02", options)
            self.assertIn("autovacuum_analyze_scale_factor=0.01", options)

        brin = {
            row[0]
            for row in self.db.execute_sql(
                "SELECT indexname FROM pg_indexes WHERE indexdef LIKE %s",
                ("%USING brin%",),
            ).fetchall()
        }
        self.assertEqual(
            brin, {"recordings_start_time_brin", "timeline_timestamp_brin"}
        )

        types = dict(
            self.db.execute_sql(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_name = 'event'"
            ).fetchall()
        )
        self.assertEqual(types["start_time"], "double precision")
        self.assertEqual(types["data"], "jsonb")
        self.assertEqual(types["has_clip"], "boolean")

    def test_session_options_are_applied(self):
        settings = self.db.execute_sql(
            "SELECT current_setting('statement_timeout'), "
            "current_setting('hnsw.ef_search'), current_setting('application_name')"
        ).fetchone()
        self.assertEqual(settings, ("30s", "128", "frigate-main"))

    def test_b8_collation_is_byte_order(self):
        self.assertTrue(check_collation(self.db))

        ids = ["a-b", "a.b", "aB", "ab", "A_b", "a b"]
        for event_id in ids:
            Event.create(**_event(event_id))

        ordered = [e.id for e in Event.select(Event.id).order_by(Event.id)]
        self.assertEqual(ordered, sorted(ids))
        self.assertEqual(Event.select(fn.MAX(Event.id)).scalar(), max(ids))

    # CRUD across every model

    def test_model_crud(self):
        Event.create(**_event("1.0-abc", data={"score": 0.9}))
        event = Event.get(Event.id == "1.0-abc")
        self.assertEqual(event.data, {"score": 0.9})
        self.assertIs(event.has_clip, True)
        event.sub_label = "bob"
        event.save()
        self.assertEqual(Event.get_by_id("1.0-abc").sub_label, "bob")

        timeline_id = Timeline.insert(
            timestamp=1.5,
            camera="front",
            source="tracked_object",
            source_id="1.0-abc",
            class_type="visible",
            data={"label": "person"},
        ).execute()
        self.assertIsInstance(timeline_id, int)
        Timeline.insert(
            timestamp=2.5,
            camera="front",
            source="tracked_object",
            source_id="1.0-abc",
            class_type="gone",
            data={"label": "person"},
        ).execute()
        self.assertEqual(Timeline.select().count(), 2)

        Recordings.insert_many(
            [
                {
                    "id": f"{i}.0-rec",
                    "camera": "front",
                    "path": f"/media/{i}.mp4",
                    "start_time": float(i),
                    "end_time": float(i) + 10,
                    "duration": 10.0,
                    "motion": i,
                    "objects": 0,
                    "dBFS": -40,
                    "segment_size": 1.5,
                    "regions": 0,
                    "motion_heatmap": {"0": 255},
                }
                for i in range(5)
            ]
        ).execute()
        self.assertEqual(Recordings.select().count(), 5)
        self.assertEqual(Recordings.get_by_id("1.0-rec").motion_heatmap, {"0": 255})

        Previews.create(
            id="p1",
            camera="front",
            path="/p1",
            start_time=1.0,
            end_time=2.0,
            duration=1.0,
        )

        payload = {
            "id": "r1",
            "camera": "front",
            "start_time": 1.0,
            "end_time": None,
            "severity": "alert",
            "thumb_path": "/r1.webp",
            "data": {"detections": ["1.0-abc"], "objects": ["person"]},
        }
        for _ in range(2):
            ReviewSegment.insert(payload).on_conflict(
                conflict_target=[ReviewSegment.id], update=payload
            ).execute()
        self.assertEqual(ReviewSegment.select().count(), 1)

        UserReviewStatus.create(user_id="admin", review_segment="r1")
        self.assertTrue(UserReviewStatus.update(has_been_reviewed=True).execute() == 1)
        ReviewSegment.delete().where(ReviewSegment.id == "r1").execute()
        self.assertEqual(UserReviewStatus.select().count(), 0)

        now = datetime.datetime.now().replace(microsecond=0)
        ExportCase.create(id="c1", name="case", created_at=now, updated_at=now)
        Export.create(
            id="e1",
            camera="front",
            name="export",
            date=1700000000.0,
            video_path="/e1.mp4",
            thumb_path="/e1.webp",
            in_progress=False,
            export_case="c1",
        )
        self.assertEqual(ExportCase.get_by_id("c1").created_at, now)
        self.assertEqual(Export.get_by_id("e1").export_case.name, "case")

        Trigger.create(
            camera="front",
            name="t1",
            type="text",
            data="person",
            threshold=0.5,
            model="jinav1",
            embedding=b"\x00\x01\x02",
            triggering_event_id="",
            last_triggered=None,
        )
        Trigger.update(last_triggered=now).where(Trigger.name == "t1").execute()
        trigger = Trigger.get(Trigger.camera == "front", Trigger.name == "t1")
        self.assertEqual(bytes(trigger.embedding), b"\x00\x01\x02")
        self.assertEqual(trigger.last_triggered, now)

        region = {
            Regions.camera: "front",
            Regions.grid: [[1]],
            Regions.last_update: 1.0,
        }
        for _ in range(2):
            Regions.insert(region).on_conflict(
                conflict_target=[Regions.camera], update=region
            ).execute()
        self.assertEqual(Regions.get_by_id("front").grid, [[1]])

    def test_b6_user_replace(self):
        for password_hash in ("first", "second"):
            User.replace(
                username="admin",
                role="admin",
                password_hash=password_hash,
                notification_tokens=[],
            ).execute()

        self.assertEqual(User.select().count(), 1)
        user = User.get_by_id("admin")
        self.assertEqual(user.password_hash, "second")
        self.assertEqual(user.notification_tokens, [])

    def test_b6_notification_tokens_whole_list_dedupe(self):
        endpoint = "https://fcm.googleapis.com/fcm/send/dGhpcy1pcy1hLXRva2Vu"
        old = {"endpoint": endpoint, "keys": {"p256dh": "cHViLWtleQ", "auth": "b2xk"}}
        other = {
            "endpoint": "https://web.push.apple.com/dGhpcy1pcy1hLXRva2Vu",
            "keys": {"p256dh": "cHViLWtleQ", "auth": "b3RoZXI"},
        }
        new = {"endpoint": endpoint, "keys": {"p256dh": "cHViLWtleQ", "auth": "bmV3"}}
        User.insert(
            username="admin",
            role="admin",
            password_hash="x",
            notification_tokens=[old, other],
        ).execute()
        request = SimpleNamespace(
            app=SimpleNamespace(
                frigate_config=SimpleNamespace(auth=SimpleNamespace(enabled=False))
            ),
            headers={},
        )

        for _ in range(2):
            response = register_notifications(request, {"sub": new})
            self.assertEqual(response.status_code, 200)

        self.assertEqual(User.get_by_id("admin").notification_tokens, [other, new])

    def test_recordings_to_delete_temporary_table(self):
        Recordings.insert_many(
            [
                {
                    "id": f"{i}.0-rec",
                    "camera": "front",
                    "path": f"/media/{i}.mp4",
                    "start_time": float(i),
                    "end_time": float(i) + 10,
                    "duration": 10.0,
                    "segment_size": 0,
                }
                for i in range(4)
            ]
        ).execute()

        with self.db.atomic():
            RecordingsToDelete.create_table(temporary=True)
            RecordingsToDelete.insert_many(
                [{"id": "0.0-rec"}, {"id": "1.0-rec"}]
            ).execute()
            Recordings.delete().where(
                Recordings.id.in_(RecordingsToDelete.select(RecordingsToDelete.id))
            ).execute()
            RecordingsToDelete.drop_table()

        self.assertEqual(Recordings.select().count(), 2)

    # dialect behaviors

    def test_b1_glob(self):
        Event.create(**_event("1.0-a", label="person"))
        Event.create(**_event("2.0-b", label="per_on"))
        Event.create(**_event("3.0-c", label="Person"))

        def ids(clause):
            return sorted(e.id for e in Event.select(Event.id).where(clause))

        self.assertEqual(ids(Event.label % "*rso*"), ["1.0-a", "3.0-c"])
        self.assertEqual(ids(Event.label % "per?on"), ["1.0-a", "2.0-b"])
        # a LIKE wildcard in the pattern is literal, as with GLOB
        self.assertEqual(ids(Event.label % "per_on"), ["2.0-b"])
        self.assertEqual(ids(Event.label % "[pP]erson"), ["1.0-a", "3.0-c"])
        self.assertEqual(ids(Event.label % "[^p]erson"), ["3.0-c"])
        self.assertEqual(ids(Event.label % Event.label), ["1.0-a", "2.0-b", "3.0-c"])

    def test_b2_json_paths(self):
        Event.create(
            **_event(
                "1.0-a",
                data={
                    "score": 0.9,
                    "average_estimated_speed": 30,
                    "recognized_license_plate": "ABC123",
                    "max_severity": "alert",
                },
            )
        )
        Event.create(**_event("2.0-b", data={"score": 0.45, "max_severity": None}))
        Event.create(**_event("3.0-c", data={"score": 10, "max_severity": "detection"}))

        def ids(clause):
            return sorted(e.id for e in Event.select(Event.id).where(clause))

        self.assertEqual(ids(Event.data["score"] >= 0.5), ["1.0-a", "3.0-c"])
        self.assertEqual(ids(Event.data["score"].between(0.4, 1)), ["1.0-a", "2.0-b"])
        self.assertEqual(
            ids(Event.data["recognized_license_plate"].is_null()), ["2.0-b", "3.0-c"]
        )
        self.assertEqual(
            ids(Event.data["recognized_license_plate"].cast("text").in_(["ABC123"])),
            ["1.0-a"],
        )
        self.assertEqual(
            ids(Event.data["recognized_license_plate"].cast("text").regexp("^AB")),
            ["1.0-a"],
        )
        self.assertEqual(
            ids(
                (Event.data["max_severity"] != "detection")
                | (Event.data["max_severity"].is_null())
            ),
            ["1.0-a", "2.0-b"],
        )

        # numbers sort numerically, not as text
        ordered = [
            e.id for e in Event.select(Event.id).order_by(Event.data["score"].desc())
        ]
        self.assertEqual(ordered, ["3.0-c", "1.0-a", "2.0-b"])

    def test_b3_json_update(self):
        Timeline.insert(
            timestamp=1.0,
            camera="front",
            source="tracked_object",
            source_id="1.0-a",
            class_type="visible",
            data={"label": "person", "sub_label": None},
        ).execute()
        Timeline.update(data=Timeline.data.update({"sub_label": ["bob", 0.8]})).where(
            Timeline.source_id == "1.0-a"
        ).execute()

        self.assertEqual(
            Timeline.get().data, {"label": "person", "sub_label": ["bob", 0.8]}
        )

    def test_review_detection_lookup_from_object_processing(self):
        ReviewSegment.create(
            id="r1",
            camera="front",
            start_time=1.0,
            end_time=2.0,
            severity="alert",
            thumb_path="/r1.webp",
            data={"detections": ["1.0-abc", "2.0-def"]},
        )
        ReviewSegment.create(
            id="r2",
            camera="front",
            start_time=3.0,
            end_time=None,
            severity="alert",
            thumb_path="/r2.webp",
            data={"detections": ["1.0-abc"]},
        )

        segment = ReviewSegment.get(
            (ReviewSegment.data["detections"].cast("text") % '*"1.0-abc"*')
            & (ReviewSegment.end_time.is_null(False))
        )
        self.assertEqual(segment.id, "r1")

    def test_b4_int_cast_truncates_toward_zero(self):
        Event.create(**_event("1.0-a", start_time=2.7))
        Event.create(**_event("2.0-b", start_time=-1.5))

        values = sorted(
            row[0] for row in Event.select(Event.start_time.cast("int")).tuples()
        )
        self.assertEqual(values, [-1, 2])

    def test_b5_date_shims_match_sqlite(self):
        sqlite = sqlite3.connect(":memory:")
        cases = [
            ("%Y-%m-%d %H", 1700000000.5, "-5 hour", "-30 minute"),
            ("%H:%M", 1700000000.5, "5 hour", "30 minute"),
            ("%Y-%m-%d", 1704067199.0, "0 hour", "0 minute"),
            ("%Y-%m-%d", 1704067199.0, "1 hour", "0 minute"),
        ]

        for fmt, ts, hours, minutes in cases:
            with self.subTest(fmt=fmt, ts=ts, hours=hours):
                expected = sqlite.execute(
                    "SELECT strftime(?, datetime(?, 'unixepoch', ?, ?)), "
                    "datetime(?, 'unixepoch', ?, ?)",
                    (fmt, ts, hours, minutes, ts, hours, minutes),
                ).fetchone()
                actual = self.db.execute_sql(
                    "SELECT strftime(%s, datetime(%s::double precision, "
                    "'unixepoch', %s, %s)), datetime(%s::double precision, "
                    "'unixepoch', %s, %s)",
                    (fmt, ts, hours, minutes, ts, hours, minutes),
                ).fetchone()
                self.assertEqual(tuple(actual), expected)

        sqlite.close()

    def test_json_extract_shim(self):
        Event.create(**_event("1.0-a", data={"recognized_license_plate": "ABC123"}))
        Event.create(**_event("2.0-b", data={}))

        plates = [
            row[0]
            for row in self.db.execute_sql(
                "SELECT json_extract(data, '$.recognized_license_plate') FROM event "
                "WHERE json_extract(data, '$.recognized_license_plate') IS NOT NULL"
            ).fetchall()
        ]
        self.assertEqual(plates, ["ABC123"])

    def test_b7_aggregates_are_floats(self):
        Event.create(**_event("1.0-a", area=3))
        Event.create(**_event("2.0-b", area=4))

        total, average = Event.select(fn.SUM(Event.area), fn.AVG(Event.area)).scalar(
            as_tuple=True
        )
        self.assertEqual(total, 7)
        self.assertIsInstance(average, float)
        self.assertEqual(round(average * 3600, 2), 12600.0)

    # pgvector

    def test_vector_store(self):
        self.db.drop_embeddings_tables()
        self.assertIsNone(self.db.get_embedding("thumbnail", "missing"))
        self.assertEqual(self.db.search_embeddings("thumbnail", _vector(1)), [])

        self.db.create_embeddings_tables()
        self.db.create_embeddings_tables()

        vectors = {f"id-{i}": _vector(i) for i in range(5)}
        self.db.upsert_embeddings("vec_thumbnails", "thumbnail_embedding", vectors)
        self.db.upsert_embeddings(
            "vec_thumbnails", "thumbnail_embedding", {"id-0": _vector(9)}
        )
        self.db.upsert_embeddings(
            "vec_descriptions", "description_embedding", {"face-Bob-1": _vector(2)}
        )

        self.assertEqual(self.db.get_embedding("thumbnail", "id-1"), _vector(1))
        self.assertEqual(self.db.get_embedding("thumbnail", "id-0"), _vector(9))
        self.assertIsNone(self.db.get_embedding("thumbnail", "missing"))

        results = self.db.search_embeddings("thumbnail", _vector(3), k=3)
        self.assertEqual(len(results), 3)
        self.assertEqual(results[0][0], "id-3")
        self.assertAlmostEqual(results[0][1], 0.0, places=5)
        self.assertEqual([r[1] for r in results], sorted(r[1] for r in results))

        filtered = self.db.search_embeddings(
            "thumbnail", _vector(3), event_ids=["id-1", "id-2"]
        )
        self.assertEqual({r[0] for r in filtered}, {"id-1", "id-2"})

        self.assertEqual(
            self.db.find_embedding_ids_like("description", "%bob%"), [("face-Bob-1",)]
        )

        with self.assertRaises(ValueError):
            self.db.search_embeddings("thumbnail", _vector(3), k=0)

        with self.assertRaises(ValueError):
            self.db.upsert_embeddings("event", "data", {"x": _vector(1)})

        self.db.delete_embeddings_thumbnail(["id-1", "id-2"])
        self.db.delete_embeddings_description(["face-Bob-1"])
        self.assertEqual(
            sorted(r[0] for r in self.db.search_embeddings("thumbnail", _vector(3))),
            ["id-0", "id-3", "id-4"],
        )
        self.assertEqual(self.db.find_embedding_ids_like("description", "%"), [])

        self.db.drop_embeddings_tables()
        self.db.delete_embeddings_thumbnail(["id-0"])

    # connection pool

    def test_short_lived_threads_return_their_connections(self):
        Event.create(**_event("1.0-a"))
        baseline = self.db.pool_stats()["in_use"]
        errors: list[BaseException] = []

        def work() -> None:
            try:
                Event.select().where(Event.id == "1.0-a").get()
            except BaseException as err:  # noqa: BLE001
                errors.append(err)

        for _ in range(3):
            threads = [threading.Thread(target=work) for _ in range(60)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

        gc.collect()
        stats = self.db.pool_stats()

        self.assertEqual(errors, [])
        self.assertEqual(stats["in_use"], baseline)
        self.assertLessEqual(stats["idle"] + stats["in_use"], self.db._max_connections)

        server_side = self.db.execute_sql(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
            "AND application_name = 'frigate-main'"
        ).fetchone()[0]
        self.assertLessEqual(server_side, self.db._max_connections)

    @unittest.skipUnless(hasattr(os, "fork"), "requires fork")
    def test_fork_does_not_close_the_parent_connection(self):
        Event.create(**_event("1.0-a"))
        self.assertEqual(Event.select().count(), 1)
        parent_conn = self.db.connection()

        pid = os.fork()

        if pid == 0:  # pragma: no cover - runs in the child
            code = 1

            try:
                counted = Event.select().count() == 1
                self.db.stop()
                # closing the inherited connection object is what a child
                # does when it is collected, it must not reach the parent
                parent_conn.close()
                # only a child that got through every step reports success
                code = 0 if counted else 2
            finally:
                os._exit(code)

        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)

        # the parent's session survived the child using and closing its pool
        self.assertIs(self.db.connection(), parent_conn)
        self.assertEqual(Event.select().count(), 1)


@unittest.skipUnless(TEST_DB_URL, "FRIGATE_TEST_DB_URL is not set")
class TestPostgresReviewFixes(PostgresTestCase):
    """Regression tests for the post 0.18.4 review, sharing the class database."""

    # schema

    def test_text_columns_defaults_and_review_index(self):
        varchar = self.db.execute_sql(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() "
            "AND data_type = 'character varying' AND table_name <> 'migratehistory'"
        ).fetchall()
        self.assertEqual(varchar, [])

        self.db.execute_sql(
            'INSERT INTO "event" ("id", "label", "camera", "start_time", "zones") '
            "VALUES (%s, %s, %s, 1.0, '[]')",
            ("1.0-defaults", "person", "front"),
        )
        row = self.db.execute_sql(
            'SELECT "false_positive", "has_clip", "has_snapshot", '
            '"retain_indefinitely", "data"::text, "ratio" FROM "event" WHERE "id" = %s',
            ("1.0-defaults",),
        ).fetchone()
        self.assertEqual(row, (False, True, True, False, "{}", 1.0))

        self.db.execute_sql(
            'INSERT INTO "user" ("username", "password_hash") VALUES (%s, %s)',
            ("viewer", "hash"),
        )
        self.assertEqual(User.get_by_id("viewer").notification_tokens, [])

        index = self.db.execute_sql(
            "SELECT indexdef FROM pg_indexes "
            "WHERE indexname = 'userreviewstatus_review_segment_id'"
        ).fetchone()
        self.assertIsNotNone(index)

    def test_long_names_and_paths_are_stored(self):
        camera = "a_very_long_camera_name_that_sqlite_never_limited"
        label = "an_audio_label_from_the_labelmap_longer_than_twenty"
        Event.create(**_event("1.0-" + "x" * 60, camera=camera, label=label))
        Recordings.create(
            id="1.0-" + "r" * 60,
            camera=camera,
            path="/media/frigate/recordings/" + "p" * 300 + ".mp4",
            start_time=1.0,
            end_time=2.0,
            duration=1.0,
        )

        self.assertEqual(Event.get().camera, camera)
        self.assertEqual(Recordings.get().segment_size, 0)

    def test_migration_001_upgrades_a_legacy_schema(self):
        cfg = self._scratch_database()
        run_migrations(cfg)
        legacy = create_database(cfg, DbRole.TOOL)
        self.addCleanup(legacy.stop)

        legacy.execute_sql(
            'ALTER TABLE "event" ALTER COLUMN "camera" TYPE VARCHAR(20), '
            'ALTER COLUMN "false_positive" DROP DEFAULT'
        )
        legacy.execute_sql(
            'ALTER TABLE "user" ALTER COLUMN "notification_tokens" DROP DEFAULT'
        )
        legacy.execute_sql('DROP INDEX "userreviewstatus_review_segment_id"')
        legacy.execute_sql(
            "DELETE FROM migratehistory WHERE name = %s", (PG_MIGRATIONS[0],)
        )

        run_migrations(cfg)
        run_migrations(cfg)

        camera_type = legacy.execute_sql(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_name = 'event' AND column_name = 'camera'"
        ).fetchone()[0]
        self.assertEqual(camera_type, "text")
        defaults = dict(
            legacy.execute_sql(
                "SELECT column_name, column_default FROM information_schema.columns "
                "WHERE column_name IN ('false_positive', 'notification_tokens')"
            ).fetchall()
        )
        self.assertEqual(defaults["false_positive"], "false")
        self.assertEqual(defaults["notification_tokens"], "'[]'::jsonb")
        self.assertIsNotNone(
            legacy.execute_sql(
                "SELECT 1 FROM pg_indexes "
                "WHERE indexname = 'userreviewstatus_review_segment_id'"
            ).fetchone()
        )
        names = [
            row[0]
            for row in legacy.execute_sql("SELECT name FROM migratehistory").fetchall()
        ]
        self.assertEqual(len(names), len(set(names)))

    def test_concurrent_startups_create_the_schema_once(self):
        cfg = self._scratch_database()
        errors: list[BaseException] = []

        def start() -> None:
            try:
                run_migrations(cfg)
            except BaseException as err:  # noqa: BLE001
                errors.append(err)

        threads = [threading.Thread(target=start) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        check = create_database(cfg, DbRole.TOOL)
        self.addCleanup(check.stop)
        names = [
            row[0]
            for row in check.execute_sql("SELECT name FROM migratehistory").fetchall()
        ]
        self.assertEqual(sorted(names), sorted(BASELINE_MIGRATIONS + PG_MIGRATIONS))

    def test_interrupted_import_blocks_startup(self):
        from frigate.db.maintenance import SqliteImportRequiredError

        cfg = self._scratch_database()
        run_migrations(cfg)
        state = create_database(cfg, DbRole.TOOL)
        self.addCleanup(state.stop)
        state.execute_sql(
            'CREATE TABLE "frigate_migration_state" ("table_name" TEXT PRIMARY KEY, '
            '"last_rowid" BIGINT NOT NULL DEFAULT 0, "rows_copied" BIGINT NOT NULL '
            "DEFAULT 0, \"status\" TEXT NOT NULL DEFAULT 'running', "
            '"updated_at" TIMESTAMPTZ NOT NULL DEFAULT NOW())'
        )
        state.execute_sql(
            'INSERT INTO "frigate_migration_state" ("table_name", "status") '
            "VALUES (%s, 'running')",
            (IMPORT_SENTINEL,),
        )
        prompt = cfg.model_copy(update={"sqlite_import": "prompt"})

        with self.assertLogs("frigate.db.maintenance", level="ERROR"):
            with self.assertRaises(SqliteImportRequiredError):
                run_migrations(prompt)

        with self.assertLogs("frigate.db.maintenance", level="WARNING"):
            run_migrations(cfg)

        state.execute_sql(
            'UPDATE "frigate_migration_state" SET "status" = %s', ("done",)
        )
        run_migrations(prompt)

    def test_functions_work_with_an_empty_search_path(self):
        schema = self.db.execute_sql("SELECT current_schema()").fetchone()[0]

        with self.db.atomic():
            self.db.execute_sql("SET LOCAL search_path = ''")
            row = self.db.execute_sql(
                f'SELECT "{schema}".frigate_glob(%s, %s), '
                f'"{schema}".json_extract(%s::jsonb, %s), '
                f'"{schema}".strftime(%s, 0::double precision)',
                ("abc", "a*", '{"a": {"b": 5}}', "$.a.b", "%Y"),
            ).fetchone()

        self.assertEqual(row, (True, "5", "1970"))

    def test_glob_edge_cases_match_sqlite(self):
        cases = [
            ("a]", "[[:alpha:]]"),
            ("b", "[[:alpha:]]"),
            ("[", "[[.]"),
            ("=", "[[=a=]]"),
            ("b", "[z-a]"),
            ("a[", "a["),
            ("a", "[]a]"),
            ("]", "[]a]"),
            ("x", "[^]a]"),
            ("\\", "[\\]"),
            ("a.b", "a.b"),
            ("axb", "a.b"),
            ("ab", "a*"),
            ("a^b", "a[x^]b"),
        ]
        sqlite = sqlite3.connect(":memory:")
        self.addCleanup(sqlite.close)

        for value, pattern in cases:
            with self.subTest(value=value, pattern=pattern):
                expected = bool(
                    sqlite.execute("SELECT ? GLOB ?", (value, pattern)).fetchone()[0]
                )
                actual = self.db.execute_sql(
                    "SELECT frigate_glob(%s, %s)", (value, pattern)
                ).fetchone()[0]
                self.assertEqual(actual, expected)

    def test_invalid_plate_regex_matches_nothing(self):
        from frigate.api.event import _plate_regexp_clause

        Event.create(**_event("1.0-a", data={"recognized_license_plate": "ABC123"}))
        plate = Event.data["recognized_license_plate"].cast("text")

        self.assertEqual(list(Event.select().where(plate.regexp("("))), [])
        self.assertEqual(list(Event.select().where(plate.regexp("[[:bogus:]]"))), [])
        self.assertEqual(Event.select().where(plate.regexp("^AB")).count(), 1)
        self.assertEqual(Event.select().where(_plate_regexp_clause("(")).count(), 0)
        self.assertEqual(Event.select().where(_plate_regexp_clause("^A.C")).count(), 1)

    # JSON fields

    def test_notification_tokens_append(self):
        User.create(username="admin", password_hash="h", notification_tokens=[])

        for endpoint in ("https://push/1", "https://push/2"):
            User.update(
                notification_tokens=User.notification_tokens.append(
                    {"endpoint": endpoint}
                )
            ).where(User.username == "admin").execute()

        self.assertEqual(
            User.get_by_id("admin").notification_tokens,
            [{"endpoint": "https://push/1"}, {"endpoint": "https://push/2"}],
        )

    def test_zones_length_and_other_json_operations(self):
        Event.create(**_event("1.0-none", zones=[]))
        Event.create(**_event("2.0-yard", zones=["yard"], data={"list": [1]}))

        no_zone = [e.id for e in Event.select().where(Event.zones.length() == 0)]
        self.assertEqual(no_zone, ["1.0-none"])

        Event.update(data=Event.data["list"].append("x")).execute()
        Event.update(data=Event.data["flag"].set(True)).where(
            Event.id == "2.0-yard"
        ).execute()
        Event.update(data=Event.data["flag"].insert(False)).execute()
        Event.update(data=Event.data["list"].replace([9])).where(
            Event.id == "1.0-none"
        ).execute()

        yard = Event.get_by_id("2.0-yard").data
        none = Event.get_by_id("1.0-none").data
        self.assertEqual(yard, {"list": [1, "x"], "flag": True})
        # like json_set, append creates the missing array, then replace
        # overwrites it because it exists
        self.assertEqual(none, {"list": [9], "flag": False})

        types = (
            Event.select(Event.data["list"].json_type(), Event.data["flag"].json_type())
            .where(Event.id == "2.0-yard")
            .tuples()
        )
        self.assertEqual(list(types), [("array", "true")])

        Event.update(data=Event.data["flag"].remove()).execute()
        self.assertNotIn("flag", Event.get_by_id("2.0-yard").data)

    def test_attribute_filter_matches_jsonb_text(self):
        from frigate.api.event import _build_attribute_filter_clause

        Event.create(
            **_event("1.0-a", data={"attributes": [{"label": "face", "score": 0.9}]})
        )
        Event.create(**_event("2.0-b", data={"attributes": [{"label": "plate"}]}))

        matched = Event.select().where(_build_attribute_filter_clause("face"))
        self.assertEqual([e.id for e in matched], ["1.0-a"])

    def test_metrics_event_counts(self):
        Event.create(**_event("1.0-a"))
        Event.create(**_event("2.0-b"))
        Event.create(**_event("3.0-c", label="car"))

        rows = list(
            Event.select(Event.camera, Event.label, fn.COUNT(Event.id).alias("Count"))
            .group_by(Event.camera, Event.label)
            .order_by(Event.label)
            .dicts()
        )
        self.assertEqual(
            rows,
            [
                {"camera": "front", "label": "car", "Count": 1},
                {"camera": "front", "label": "person", "Count": 2},
            ],
        )

    def test_review_duration_ignores_stale_open_segments(self):
        from frigate.api import event as event_api

        event_api._review_duration_cache.clear()
        now = datetime.datetime.now().timestamp()

        def segment(segment_id, camera, start, end):
            ReviewSegment.create(
                id=segment_id,
                camera=camera,
                start_time=start,
                end_time=end,
                severity="alert",
                thumb_path="/t.webp",
                data={"detections": []},
            )

        segment("closed", "front", now - 100, now - 40)
        segment("stale", "front", now - 10 * 86400, None)
        segment("other", "back", now - 5000, now - 10)

        duration = event_api._max_review_duration(["front"])
        self.assertAlmostEqual(duration, 60.0, delta=1)
        # cached per camera set
        segment("longer", "front", now - 1000, now - 1)
        self.assertEqual(event_api._max_review_duration(["front"]), duration)
        self.assertAlmostEqual(
            event_api._max_review_duration(["back", "front"]), 4990.0, delta=1
        )
        event_api._review_duration_cache.clear()

    # recordings cleanup

    def test_recordings_sync_drops_its_temporary_table(self):
        import tempfile
        from unittest.mock import patch

        from frigate.util.media import sync_recordings

        with tempfile.TemporaryDirectory() as record_dir:
            for i in range(4):
                path = os.path.join(record_dir, f"{i}.mp4")

                if i:
                    with open(path, "w") as f:
                        f.write("x")

                Recordings.create(
                    id=f"{i}.0-rec",
                    camera="front",
                    path=path,
                    start_time=float(i),
                    end_time=float(i) + 1,
                    duration=1.0,
                )

            # stale ids left on this pooled connection by an earlier run
            RecordingsToDelete.create_table(temporary=True)
            RecordingsToDelete.insert_many([{"id": "1.0-rec"}]).execute()

            with patch("frigate.util.media.RECORD_DIR", record_dir):
                result = sync_recordings()

        self.assertFalse(result.aborted, result.error)
        self.assertEqual(
            sorted(r.id for r in Recordings.select()),
            ["1.0-rec", "2.0-rec", "3.0-rec"],
        )
        self.assertIsNone(
            self.db.execute_sql(
                "SELECT to_regclass('pg_temp.recordingstodelete')"
            ).fetchone()[0]
        )

    # pgvector

    def test_filtered_vector_search_is_exact(self):
        self.db.drop_embeddings_tables()
        self.addCleanup(self.db.drop_embeddings_tables)
        self.db.create_embeddings_tables()
        vectors = {f"id-{i}": _vector(i) for i in range(200)}
        self.db.upsert_embeddings("vec_thumbnails", "thumbnail_embedding", vectors)

        wanted = ["id-7", "id-150", "id-199"]
        results = self.db.search_embeddings(
            "thumbnail", _vector(3), k=10, event_ids=wanted
        )
        self.assertEqual(sorted(r[0] for r in results), sorted(wanted))
        self.assertEqual([r[1] for r in results], sorted(r[1] for r in results))
        self.assertEqual(
            self.db.search_embeddings("thumbnail", _vector(3), event_ids=[]), []
        )

        zero = array("f", [0.0] * 768).tobytes()
        self.assertEqual(self.db.search_embeddings("thumbnail", zero, k=5), [])

    def test_missing_pgvector_without_privileges_is_not_fatal(self):
        cfg = self._scratch_database()
        role = f"frigate_np_{uuid.uuid4().hex[:8]}"
        self.admin.execute_sql(f"CREATE ROLE \"{role}\" LOGIN PASSWORD 'np'")
        self.addCleanup(self.admin.execute_sql, f'DROP ROLE IF EXISTS "{role}"')
        parts = urlsplit(cfg.url)
        host = parts.netloc.rpartition("@")[2]
        url = urlunsplit((parts.scheme, f"{role}:np@{host}", parts.path, "", ""))
        db = FrigatePostgresDatabase(url, role="embeddings", pool=PostgresPoolConfig())
        # dropped before the role, cleanups run last in first out
        self.addCleanup(db.stop)

        with self.assertLogs("frigate.db.postgres", level="WARNING"):
            db.create_embeddings_tables()

        self.assertIsNone(db.get_embedding("thumbnail", "x"))

    # connections

    def test_dead_connection_is_replaced_outside_a_transaction(self):
        Event.create(**_event("1.0-a"))
        pid = self.db.connection().get_backend_pid()
        self.admin.execute_sql("SELECT pg_terminate_backend(%s)", (pid,))

        with self.assertLogs("frigate.db.postgres", level="WARNING"):
            self.assertEqual(Event.select().count(), 1)

        self.assertNotEqual(self.db.connection().get_backend_pid(), pid)

        pid = self.db.connection().get_backend_pid()

        with self.assertRaises(Exception):
            with self.db.atomic():
                self.db.execute_sql("SELECT 1")
                self.admin.execute_sql("SELECT pg_terminate_backend(%s)", (pid,))
                self.db.execute_sql("SELECT 1")

        self.db.close()
        self.assertEqual(Event.select().count(), 1)

    def test_statement_timeouts_by_role(self):
        def timeout(db) -> str:
            return db.execute_sql("SHOW statement_timeout").fetchone()[0]

        self.assertEqual(timeout(self.db), "30s")

        with self.db.maintenance_timeout():
            self.assertEqual(timeout(self.db), "10min")

        self.assertEqual(timeout(self.db), "30s")

        from frigate.db.factory import create_migration_database

        migrate = create_migration_database(self.cfg)
        self.addCleanup(migrate.close_all)
        self.assertEqual(timeout(migrate), "0")

    def test_a_failed_maintenance_pass_keeps_finished_queries(self):
        Event.create(**_event("1.0-a"))

        with self.assertRaises(ValueError), self.db.maintenance_timeout():
            Event.delete().execute()
            raise ValueError

        self.assertEqual(Event.select().count(), 0)
        self.assertEqual(
            self.db.execute_sql("SHOW statement_timeout").fetchone()[0], "30s"
        )

    def test_statement_timeout_raises_peewee_operational_error(self):
        with self.assertRaises(OperationalError) as ctx:
            with self.db.maintenance_timeout(timeout_ms=50):
                self.db.execute_sql("SELECT pg_sleep(1)")

        self.assertIsInstance(ctx.exception, DatabaseError)
        self.assertTrue(is_query_canceled(ctx.exception))
        self.assertEqual(self.db.execute_sql("SELECT 1").fetchone(), (1,))

    def test_autocommit_statement_timeout_raises_operational_error_without_reconnect(
        self,
    ):
        pid = self.db.execute_sql("SELECT pg_backend_pid()").fetchone()[0]
        self.addCleanup(lambda: self.db.execute_sql("RESET statement_timeout"))
        self.db.execute_sql("SET statement_timeout = 50")

        with self.assertNoLogs("frigate.db.postgres", level="WARNING"):
            with self.assertRaises(OperationalError) as ctx:
                self.db.execute_sql("SELECT pg_sleep(1)")

        self.assertIsInstance(ctx.exception, DatabaseError)
        self.assertTrue(is_query_canceled(ctx.exception))
        self.assertEqual(
            self.db.execute_sql("SELECT pg_backend_pid()").fetchone()[0], pid
        )
        self.assertEqual(self.db.execute_sql("SELECT 1").fetchone(), (1,))


if __name__ == "__main__":
    unittest.main()


# the shims with an EXCEPTION block, and the SQL wrappers that call them
PARALLEL_UNSAFE_FUNCTIONS = (
    "frigate_apply_modifiers(timestamp without time zone, text[])",
    "frigate_time_value(text, text[])",
    "frigate_glob(text, text)",
    "frigate_regexp(text, text)",
    "datetime(double precision, text[])",
    "datetime(text, text[])",
    "strftime(text, text, text[])",
    "strftime(text, double precision, text[])",
)
PARALLEL_SAFE_FUNCTIONS = (
    "frigate_json_path(text)",
    "json_extract(jsonb, text)",
    "json_extract(json, text)",
    "frigate_strftime(text, timestamp without time zone)",
    "frigate_glob_to_regex(text)",
)

COVERING_INDEX = "recordings_camera_start_time_covering"
LEGACY_SUMMARY_INDEX = "recordings_api_recordings_summary"


def _response_json(response: Any) -> Any:
    return json.loads(response.body)


def _summary_outputs() -> dict[str, Any]:
    """Run both recordings summary endpoints for every fixture combination."""
    outputs: dict[str, Any] = {}
    for timezone in SUMMARY_TIMEZONES:
        for cameras, _camera_list in summary_camera_lists():
            outputs[f"all:{timezone}:{cameras}"] = _response_json(
                all_recordings_summary(
                    None,
                    MediaRecordingsSummaryQueryParams(
                        timezone=timezone, cameras=cameras
                    ),
                    list(SUMMARY_ALLOWED_CAMERAS),
                )
            )
        # every present camera allowed, so the global seek runs
        outputs[f"all:{timezone}:global"] = _response_json(
            all_recordings_summary(
                None,
                MediaRecordingsSummaryQueryParams(timezone=timezone, cameras="all"),
                [*SUMMARY_ALLOWED_CAMERAS, DELETED_CAMERA],
            )
        )
        for camera in SUMMARY_ALLOWED_CAMERAS:
            outputs[f"camera:{timezone}:{camera}"] = _response_json(
                recordings_summary(camera, timezone)
            )
    return outputs


def _insert_summary_fixture() -> None:
    recordings, events = summary_fixture()
    Recordings.insert_many(recordings).execute()
    Event.insert_many(events).execute()


@unittest.skipUnless(TEST_DB_URL, "FRIGATE_TEST_DB_URL is not set")
class TestPostgresRecordingsSummary(PostgresTestCase):
    """Recordings summary queries, parallel safety, and migration 002."""

    def _scalar(self, db: Any, sql: str, params: tuple = ()) -> Any:
        row = db.execute_sql(sql, params).fetchone()
        return row[0] if row else None

    def _index_state(self, db: Any, name: str) -> tuple[int, bool] | None:
        row = db.execute_sql(
            "SELECT i.indexrelid::bigint, i.indisvalid FROM pg_index AS i "
            "JOIN pg_class AS c ON c.oid = i.indexrelid "
            "WHERE c.relname = %s AND c.relnamespace = current_schema()::regnamespace",
            (name,),
        ).fetchone()
        return (row[0], row[1]) if row else None

    def _reloptions(self, db: Any, table: str) -> list[str]:
        return list(
            self._scalar(
                db,
                "SELECT reloptions FROM pg_class WHERE oid = to_regclass(%s)",
                (table,),
            )
            or []
        )

    def _assert_current_schema(self, db: Any) -> None:
        state = self._index_state(db, COVERING_INDEX)
        self.assertIsNotNone(state)
        self.assertTrue(state[1])
        self.assertIsNone(self._index_state(db, LEGACY_SUMMARY_INDEX))
        definition = self._scalar(
            db, "SELECT pg_get_indexdef(to_regclass(%s))", (COVERING_INDEX,)
        )
        self.assertIn(
            "(camera, start_time) INCLUDE (end_time, duration, motion, objects)",
            definition,
        )
        for table in ("recordings", "timeline"):
            self.assertIn(
                "autovacuum_vacuum_insert_scale_factor=0.01",
                self._reloptions(db, table),
            )

    def _capture_sql(self) -> list[tuple[str, Any]]:
        """Collect the (sql, params) peewee logs at debug level."""
        captured: list[tuple[str, Any]] = []

        class Handler(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                if isinstance(record.msg, tuple):
                    captured.append(record.msg)

        peewee_logger = logging.getLogger("peewee")
        handler = Handler(level=logging.DEBUG)
        previous_level = peewee_logger.level
        peewee_logger.addHandler(handler)
        peewee_logger.setLevel(logging.DEBUG)

        def restore() -> None:
            peewee_logger.removeHandler(handler)
            peewee_logger.setLevel(previous_level)

        self.addCleanup(restore)
        return captured

    # function parallel safety

    def test_function_parallel_labels(self):
        for signature, expected in [
            *((sig, "u") for sig in PARALLEL_UNSAFE_FUNCTIONS),
            *((sig, "s") for sig in PARALLEL_SAFE_FUNCTIONS),
        ]:
            with self.subTest(function=signature):
                self.assertEqual(
                    self._scalar(
                        self.db,
                        "SELECT proparallel FROM pg_proc WHERE oid = to_regprocedure(%s)",
                        (signature,),
                    ),
                    expected,
                )

    def test_endpoints_run_under_forced_parallel_query(self):
        _insert_summary_fixture()
        now = datetime.datetime.now().timestamp()
        for i, start in enumerate((now - 3600, now - 86400 * 3)):
            ReviewSegment.insert(
                id=f"review-{i}",
                camera="front_door",
                start_time=start,
                end_time=start + 30,
                severity="alert",
                thumb_path="/media/thumb.webp",
                data={"objects": ["person"], "zones": ["yard"], "detections": []},
            ).execute()

        def run_everything() -> None:
            _summary_outputs()
            for params in (
                ReviewSummaryQueryParams(timezone="America/New_York"),
                ReviewSummaryQueryParams(
                    timezone="Asia/Kathmandu", labels="person", zones="yard"
                ),
            ):
                asyncio.run(
                    review_summary(
                        params=params,
                        current_user={"username": "admin", "role": "admin"},
                        allowed_cameras=list(SUMMARY_ALLOWED_CAMERAS),
                    )
                )
            self.db.execute_sql(
                "SELECT count(*) FROM recordings "
                "WHERE frigate_glob(camera, 'front*') "
                "OR frigate_regexp(path, '[') OR frigate_glob(path, '[z-a]')"
            ).fetchone()

        def force_parallel() -> None:
            for setting in (
                "SET LOCAL debug_parallel_query = regress",
                "SET LOCAL parallel_setup_cost = 0",
                "SET LOCAL parallel_tuple_cost = 0",
                "SET LOCAL min_parallel_table_scan_size = 0",
                "SET LOCAL min_parallel_index_scan_size = 0",
            ):
                self.db.execute_sql(setting)

        with self.db.atomic() as txn:
            force_parallel()
            run_everything()
            txn.rollback()

    # recordings summary parity

    def test_summary_endpoints_match_sqlite(self):
        _insert_summary_fixture()
        postgres = _summary_outputs()

        # the reference query, compiled for PostgreSQL by pg_compat
        for timezone in SUMMARY_TIMEZONES:
            for cameras, camera_list in summary_camera_lists():
                self.assertEqual(
                    postgres[f"all:{timezone}:{cameras}"],
                    oracle_all_recordings_summary(camera_list, timezone),
                )
            for camera in SUMMARY_ALLOWED_CAMERAS:
                self.assertEqual(
                    postgres[f"camera:{timezone}:{camera}"],
                    oracle_recordings_summary(camera, timezone),
                )

        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        sqlite_db = sqlite_ext.SqliteExtDatabase(os.path.join(tmpdir.name, "s.db"))
        self.addCleanup(sqlite_db.close)
        with sqlite_db.bind_ctx([Event, Recordings]):
            sqlite_db.create_tables([Event, Recordings])
            _insert_summary_fixture()
            sqlite = _summary_outputs()

        self.assertEqual(postgres.keys(), sqlite.keys())
        for key in postgres:
            with self.subTest(key=key):
                self.assertEqual(postgres[key], sqlite[key])
        self.assertTrue(any(postgres.values()))

    def _seed_plan_rows(self) -> None:
        rows = [
            {
                "id": f"plan-{camera}-{i}",
                "path": f"/media/{camera}/{i}.mp4",
                "camera": camera,
                "start_time": 1_700_000_000.0 + i * 10,
                "end_time": 1_700_000_010.0 + i * 10,
                "duration": 10,
                "motion": i % 5,
                "objects": i % 3,
                "segment_size": 1.0,
            }
            for camera in ("front_door", "back_door", "side", "garage")
            for i in range(5000)
        ]
        for start in range(0, len(rows), 2000):
            Recordings.insert_many(rows[start : start + 2000]).execute()
        self.db.execute_sql('VACUUM (ANALYZE) "recordings"')

    def _recordings_summary_sql(self) -> list[tuple[str, Any]]:
        """Run recordings_summary and return its hourly recordings queries."""
        captured = self._capture_sql()
        recordings_summary("front_door", "America/New_York")
        summary_sql = [
            (sql, params)
            for sql, params in captured
            if 'FROM "recordings"' in sql and "SUM" in sql
        ]
        self.assertTrue(summary_sql)
        return summary_sql

    def test_recordings_summary_uses_the_covering_index(self):
        self._seed_plan_rows()

        for sql, params in self._recordings_summary_sql():
            plan = "\n".join(
                row[0]
                for row in self.db.execute_sql(f"EXPLAIN {sql}", params).fetchall()
            )
            self.assertIn(f"Index Only Scan using {COVERING_INDEX}", plan, plan)
            self.assertNotIn("Seq Scan", plan, plan)

        # the per camera day jump seeks the same index
        sql, params = _recording_days_query(
            self.db, ["front_door", "back_door"], 1.7e9, 1.8e9, -18000
        )
        plan = "\n".join(
            row[0] for row in self.db.execute_sql(f"EXPLAIN {sql}", params).fetchall()
        )
        self.assertIn("Index Only Scan", plan, plan)
        self.assertNotIn("Seq Scan", plan, plan)

    def test_recordings_summary_can_use_a_parallel_plan(self):
        self._seed_plan_rows()
        summary_sql = self._recordings_summary_sql()

        for sql, _params in summary_sql:
            # no shim function is left in the query, the hour labels are
            # formatted in Python
            self.assertNotIn("strftime", sql)
            self.assertNotIn("datetime", sql)

        with self.db.atomic() as txn:
            for setting in (
                "SET LOCAL parallel_setup_cost = 0",
                "SET LOCAL parallel_tuple_cost = 0",
                "SET LOCAL min_parallel_table_scan_size = 0",
                "SET LOCAL min_parallel_index_scan_size = 0",
                "SET LOCAL max_parallel_workers_per_gather = 2",
            ):
                self.db.execute_sql(setting)

            for sql, params in summary_sql:
                plan = "\n".join(
                    row[0]
                    for row in self.db.execute_sql(f"EXPLAIN {sql}", params).fetchall()
                )
                self.assertRegex(plan, r"Gather( Merge)?", plan)
                self.assertIn(
                    f"Parallel Index Only Scan using {COVERING_INDEX}", plan, plan
                )
                # and it runs, with the leader and workers in parallel mode
                self.db.execute_sql(sql, params).fetchall()
            txn.rollback()

    def test_sub_millisecond_hour_labels_match_sqlite(self):
        Recordings.insert_many(sub_millisecond_rows()).execute()
        timezones = ("America/St_Johns", "utc", "Asia/Kathmandu")
        postgres = {
            tz: _response_json(recordings_summary(SUB_MILLISECOND_CAMERA, tz))
            for tz in timezones
        }

        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        sqlite_db = sqlite_ext.SqliteExtDatabase(os.path.join(tmpdir.name, "s.db"))
        self.addCleanup(sqlite_db.close)
        with sqlite_db.bind_ctx([Event, Recordings]):
            sqlite_db.create_tables([Event, Recordings])
            Recordings.insert_many(sub_millisecond_rows()).execute()
            for tz in timezones:
                with self.subTest(timezone=tz):
                    sqlite = _response_json(
                        recordings_summary(SUB_MILLISECOND_CAMERA, tz)
                    )
                    self.assertEqual(postgres[tz], sqlite)
                    # the SQLite reference query, strftime(datetime(...))
                    self.assertEqual(
                        sqlite, oracle_recordings_summary(SUB_MILLISECOND_CAMERA, tz)
                    )

    # migration 002

    def test_migration_002_is_a_no_op_on_the_current_baseline(self):
        self._assert_current_schema(self.db)
        cfg = self._scratch_database()
        run_migrations(cfg)
        fresh = create_database(cfg, DbRole.TOOL)
        self.addCleanup(fresh.stop)
        before = self._index_state(fresh, COVERING_INDEX)

        fresh.execute_sql(
            "DELETE FROM migratehistory WHERE name = %s", (PG_MIGRATIONS[1],)
        )
        run_migrations(cfg)

        self._assert_current_schema(fresh)
        self.assertEqual(self._index_state(fresh, COVERING_INDEX), before)

    def test_migration_002_upgrades_an_old_baseline(self):
        cfg = self._scratch_database()
        run_migrations(cfg)
        legacy = create_database(cfg, DbRole.TOOL)
        self.addCleanup(legacy.stop)

        legacy.execute_sql(f'DROP INDEX "{COVERING_INDEX}"')
        legacy.execute_sql(
            f'CREATE INDEX "{LEGACY_SUMMARY_INDEX}" ON "recordings" '
            '("camera", "start_time" DESC, "duration", "motion", "objects")'
        )
        for table in ("recordings", "timeline"):
            legacy.execute_sql(
                f'ALTER TABLE "{table}" RESET (autovacuum_vacuum_insert_scale_factor)'
            )
        legacy.execute_sql(
            "DELETE FROM migratehistory WHERE name = %s", (PG_MIGRATIONS[1],)
        )

        run_migrations(cfg)
        run_migrations(cfg)

        self._assert_current_schema(legacy)
        names = [
            row[0]
            for row in legacy.execute_sql("SELECT name FROM migratehistory").fetchall()
        ]
        self.assertEqual(names.count(PG_MIGRATIONS[1]), 1)

    def test_migration_002_rebuilds_an_invalid_index(self):
        cfg = self._scratch_database()
        run_migrations(cfg)
        legacy = create_database(cfg, DbRole.TOOL)
        self.addCleanup(legacy.stop)

        # what an interrupted CREATE INDEX CONCURRENTLY leaves behind
        legacy.execute_sql(
            "UPDATE pg_index SET indisvalid = false WHERE indexrelid = to_regclass(%s)",
            (COVERING_INDEX,),
        )
        invalid = self._index_state(legacy, COVERING_INDEX)
        self.assertFalse(invalid[1])
        legacy.execute_sql(
            "DELETE FROM migratehistory WHERE name = %s", (PG_MIGRATIONS[1],)
        )

        run_migrations(cfg)

        rebuilt = self._index_state(legacy, COVERING_INDEX)
        self.assertTrue(rebuilt[1])
        self.assertNotEqual(rebuilt[0], invalid[0])

    # SQLite import

    def test_import_leaves_recordings_all_visible(self):
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        sqlite_path = os.path.join(tmpdir.name, "frigate.db")
        run_migrations(DatabaseConfig(path=sqlite_path))
        # the upstream SQLite migrations swap in the stock JSONField and bind
        # the models they touch to the SQLite database
        _restore_frigate_json_fields()
        self.db.bind(MODELS)

        source = sqlite3.connect(sqlite_path)
        try:
            source.executemany(
                "INSERT INTO recordings (id, camera, path, start_time, end_time, "
                "duration, motion, objects, segment_size) "
                "VALUES (?, ?, ?, ?, ?, 10, 1, 0, 1.0)",
                [
                    (
                        f"vis-{i}",
                        f"cam{i % 3}",
                        f"/media/vis/{i}.mp4",
                        1_700_000_000.0 + i * 10,
                        1_700_000_010.0 + i * 10,
                    )
                    for i in range(20000)
                ],
            )
            source.commit()
        finally:
            source.close()

        cfg = self._scratch_database()
        t0 = time.monotonic()
        migrate_sqlite_to_postgres(sqlite_path, cfg.url, verify=True)
        self.assertLess(time.monotonic() - t0, 300)

        target = create_database(cfg, DbRole.TOOL)
        self.addCleanup(target.stop)
        relpages, relallvisible = target.execute_sql(
            "SELECT relpages, relallvisible FROM pg_class "
            "WHERE oid = 'recordings'::regclass"
        ).fetchone()
        self.assertGreater(relpages, 0)
        self.assertGreaterEqual(relallvisible / relpages, 0.99)
        self.assertEqual(
            self._scalar(
                target,
                "SELECT status FROM frigate_migration_state WHERE table_name = %s",
                (IMPORT_SENTINEL,),
            ),
            "done",
        )


def _sqlite_vec_available() -> bool:
    conn = peewee.sqlite3.connect(":memory:")
    try:
        return try_load_sqlite_vec(conn)
    finally:
        conn.close()


@unittest.skipUnless(TEST_DB_URL, "FRIGATE_TEST_DB_URL is not set")
class TestPostgresToSqlite(PostgresTestCase):
    """SQLite to PostgreSQL and back must give the database Frigate started with."""

    def setUp(self):
        super().setUp()
        if not _sqlite_vec_available():
            self.skipTest("sqlite-vec is not available")
        self.addCleanup(self._rebind_models)
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.dir = tmpdir.name
        self.original = os.path.join(self.dir, "original.db")
        self.exported = os.path.join(self.dir, "frigate.db")

    def _rebind_models(self) -> None:
        """Undo what the SQLite migrations do to the models of this process."""
        _restore_frigate_json_fields()
        self.db.bind(MODELS)

    def _open_sqlite(self, path: str) -> FrigateSqliteDatabase:
        db = create_database(DatabaseConfig(path=path), DbRole.TOOL, vectors=True)
        assert isinstance(db, FrigateSqliteDatabase)
        if not os.path.exists(f"{db.sqlite_vec_path}.so"):
            import sqlite_vec

            db.sqlite_vec_path = sqlite_vec.loadable_path()
        return db

    @staticmethod
    def _close(db: Any) -> None:
        """Close the connection of this thread as well as the writer.

        vec0 crashes when a connection is closed after another SQLite library
        loaded it, which migrate_sqlite_to_pg does in this process.
        """
        db.stop()
        db.close()

    def _query(self, path: str, sql: str) -> list[tuple]:
        conn = sqlite3.connect(path)
        try:
            return conn.execute(sql).fetchall()
        finally:
            conn.close()

    def _seed_original(self, vectors: dict[str, bytes]) -> None:
        """Fill every table through the models, the way Frigate writes them."""
        run_migrations(DatabaseConfig(path=self.original))
        self._rebind_models()

        t0 = 1_700_000_000.0
        when = datetime.datetime(2025, 7, 1, 8, 30, 0)
        db = self._open_sqlite(self.original)
        try:
            with db.bind_ctx(MODELS):
                Event.create(**_event(f"{t0}-abc", sub_label="\u95e8\u53e3 caf\u00e9"))
                Event.create(
                    **_event(
                        f"{t0 + 1.25}-def",
                        start_time=t0 + 1.25,
                        end_time=None,
                        thumbnail=None,
                        top_score=None,
                        score=None,
                        false_positive=None,
                        region=None,
                        box=None,
                        area=None,
                        plus_id=None,
                        zones=["yard", "\u9662\u5b50"],
                        has_clip=False,
                        retain_indefinitely=True,
                        data={"z": 1, "a": [0.1, 1e-07, None, True], "\u95e8": {}},
                    )
                )
                for i in range(6):
                    Timeline.insert(
                        timestamp=t0 + i * 0.5,
                        camera="front",
                        source="tracked_object",
                        source_id=None if i == 0 else f"{t0}-abc",
                        class_type="visible",
                        data={"box": [0.1, 0.25], "i": i},
                    ).execute()
                Regions.create(camera="front", last_update=t0, grid=[[{"x": 0.5}]])
                for i in range(30):
                    Recordings.create(
                        id=f"{t0 + i * 10}-{i:06d}",
                        camera=f"cam{i % 3}",
                        path=f"/media/recordings/{i}.mp4",
                        start_time=t0 + i * 10 + (0.123456 if i % 2 else 0),
                        end_time=t0 + i * 10 + 10,
                        duration=10.0 if i % 2 else 9.98,
                        motion=None if i % 5 == 0 else i,
                        objects=None if i % 7 == 0 else i,
                        dBFS=-30 if i % 2 else None,
                        segment_size=1.0 + i / 7,
                        regions=i % 4,
                        motion_heatmap=None if i % 3 else {"5": 255},
                    )
                Previews.create(
                    id="p1",
                    camera="front",
                    path="/media/p1.mp4",
                    start_time=t0,
                    end_time=t0 + 3600.5,
                    duration=3600.5,
                )
                for i in range(2):
                    ReviewSegment.create(
                        id=f"rev{i}",
                        camera="front",
                        start_time=t0 + i,
                        end_time=None if i else t0 + 60,
                        severity="alert",
                        thumb_path=f"/media/rev{i}.webp",
                        data={"detections": [f"{t0}-abc"], "objects": ["person"]},
                    )
                ExportCase.create(
                    id="case1",
                    name="Case",
                    description=None,
                    created_at=when,
                    updated_at=when.replace(microsecond=1500),
                )
                for i, case in enumerate(("case1", None)):
                    Export.create(
                        id=f"exp{i}",
                        camera="front",
                        name="Export",
                        date=t0 + i / 2,
                        video_path=f"/media/exp{i}.mp4",
                        thumb_path=f"/media/exp{i}.webp",
                        in_progress=bool(i),
                        export_case=case,
                    )
                for i in range(2):
                    User.create(
                        username=f"user{i}",
                        role="admin" if i else "viewer",
                        password_hash=f"hash-{i}",
                        password_changed_at=when if i else None,
                        notification_tokens=[{"endpoint": "https://example.com"}] * i,
                    )
                for i in range(3):
                    UserReviewStatus.create(
                        user_id=f"user{i}", review_segment="rev0", has_been_reviewed=i
                    )
                for i in range(2):
                    Trigger.create(
                        camera="front",
                        name=f"trigger{i}",
                        type="thumbnail" if i else "description",
                        model="jinav1",
                        data="text",
                        threshold=0.75,
                        embedding=_vector(i) if i else b"",
                        triggering_event_id=None if i else f"{t0}-abc",
                        last_triggered=when if i else None,
                    )
                FvNotifyChannel.create(
                    id="ch1",
                    name="\u503c\u73ed",
                    channel_type="telegram",
                    enabled=False,
                    config={"chat_id": "-100", "nested": {"list": [1, 2.5, None]}},
                    secrets_encrypted="gAAAAABciphertext==",
                    created_at=t0,
                    updated_at=t0 + 0.123456,
                )
                FvNotifyRule.create(
                    id="rule1",
                    name="Rule",
                    cameras=["front"],
                    zones=[],
                    labels=["person"],
                    days=[1, 2, 3],
                    profiles=[],
                    channel_ids=["ch1"],
                    created_at=t0,
                    updated_at=t0,
                )
                for i in range(2):
                    FvNotifyDelivery.create(
                        id=f"del{i}",
                        channel_id="ch1",
                        rule_id="rule1" if i else None,
                        status="failed" if i else "success",
                        http_status=401 if i else None,
                        error_message="Unauthorized" if i else None,
                        is_test=not i,
                        created_at=t0 + i,
                    )
                # gaps, so new rowids would not match the old ones by accident
                db.execute_write("DELETE FROM timeline WHERE rowid IN (1, 4)")
                db.execute_write("DELETE FROM userreviewstatus WHERE id = 2")
            db.create_embeddings_tables()
            db.upsert_embeddings("vec_thumbnails", "thumbnail_embedding", vectors)
        finally:
            self._close(db)

    def _dump(self, path: str) -> dict[str, list[tuple]]:
        """Every value with its storage class, JSON compared by content."""
        tables: dict[str, list[tuple]] = {}
        for spec in TABLE_SPECS:
            names = ", ".join(f'"{c.name}"' for c in spec.columns if not c.sqlite_expr)
            types = ", ".join(
                f'typeof("{c.name}")' for c in spec.columns if not c.sqlite_expr
            )
            json_columns = {
                i
                for i, c in enumerate(
                    ("rowid", *(c for c in spec.columns if not c.sqlite_expr))
                )
                if c != "rowid" and c.kind == "json"
            }
            # only the timeline rowid is visible to Frigate, as Timeline.id
            rowid = "rowid" if spec.name == "timeline" else "NULL"
            rows = self._query(
                path, f'SELECT {rowid}, {names}, {types} FROM "{spec.name}"'
            )
            tables[spec.name] = sorted(
                (
                    tuple(
                        json.dumps(json.loads(value), sort_keys=True)
                        if i in json_columns and value is not None
                        else value
                        for i, value in enumerate(row)
                    )
                    for row in rows
                ),
                key=repr,
            )
        return tables

    def test_round_trip(self):
        vectors = {f"e{i:03d}": _vector(i) for i in range(40)}
        # has no direction, so its cosine distance is undefined
        vectors["zero"] = bytes(768 * 4)
        self._seed_original(vectors)
        cfg = self._scratch_database()
        imported = migrate_sqlite_to_postgres(
            self.original, cfg.url, verify=True, sample_size=50
        )
        self.assertTrue(imported.verified_ok, imported.verifications)

        report = migrate_postgres_to_sqlite(cfg.url, self.exported, batch_size=7)

        self.assertTrue(report.verified_ok, report.verifications)
        self.assertEqual(len(report.tables), 14)
        self.assertTrue(all(t.rows_copied for t in report.tables), report.tables)
        self.assertEqual([v.rows_copied for v in report.vectors], [41, 0])

        # contents and storage classes
        before, after = self._dump(self.original), self._dump(self.exported)
        for table in before:
            with self.subTest(table=table):
                self.assertEqual(after[table], before[table])
        text = self._query(self.exported, "SELECT group_concat(data, '') FROM event")
        self.assertTrue(text[0][0].isascii())
        self.assertNotIn(": ", text[0][0])

        # tables, indexes, vec0 and the vector cache
        schema_sql = "SELECT type, name, tbl_name, sql FROM sqlite_master"

        def schema(path: str) -> set[tuple]:
            return {
                (kind, name, table, " ".join(sql.split()) if sql else None)
                for kind, name, table, sql in self._query(path, schema_sql)
            }

        self.assertEqual(schema(self.exported), schema(self.original))
        self.assertEqual(self._query(self.exported, "PRAGMA auto_vacuum"), [(1,)])

        # Frigate finds nothing to migrate, so it makes no backup copy
        db = sqlite_ext.SqliteExtDatabase(self.exported)
        try:
            self.assertEqual(Router(db).diff, [])
        finally:
            db.close()
        run_migrations(DatabaseConfig(path=self.exported))
        self.assertNotIn("backup.db", os.listdir(self.dir))

        # the first search reconciles the cache without touching a row
        cache_sql = "SELECT seq, kind, id, src FROM fv_vec_q8 ORDER BY seq"
        cache = self._query(self.exported, cache_sql)
        self.assertEqual(len(cache), 41)
        searches = []
        for path in (self.original, self.exported):
            db = self._open_sqlite(path)
            try:
                db.create_embeddings_tables()
                with self.assertNoLogs("frigate.db.vector.sqlite_numpy", "INFO"):
                    searches.append(
                        [
                            db.search_embeddings("thumbnail", _vector(3), k=50),
                            db.search_embeddings("description", _vector(3), k=5),
                        ]
                    )
                self.assertEqual(
                    {eid: db.get_embedding("thumbnail", eid) for eid in vectors},
                    vectors,
                )
            finally:
                self._close(db)
        self.assertEqual(searches[0], searches[1])
        self.assertEqual(searches[1][0][0][0], "e003")
        self.assertEqual(len(searches[1][0]), 40)
        self.assertEqual(self._query(self.exported, cache_sql), cache)
        self.assertEqual(
            self._query(self.exported, "SELECT COUNT(*) FROM fv_vec_deletes"), [(0,)]
        )
        self.assertEqual(
            self._query(self.exported, "SELECT DISTINCT backfilled FROM fv_vec_meta"),
            [(1,)],
        )

    def test_import_notices_a_vector_that_became_zero(self):
        self._seed_original({"e000": _vector(0), "zero": bytes(768 * 4)})
        cfg = self._scratch_database()
        migrate_sqlite_to_postgres(self.original, cfg.url, verify=True)
        db = create_database(cfg, DbRole.TOOL)
        try:
            db.upsert_embeddings(
                "vec_thumbnails", "thumbnail_embedding", {"e000": bytes(768 * 4)}
            )
        finally:
            self._close(db)

        with self.assertRaises(MigrationError) as ctx:
            migrate_sqlite_to_postgres(self.original, cfg.url, verify_only=True)
        failed = [v for v in ctx.exception.report.verifications if not v.ok]
        self.assertEqual([v.table for v in failed], ["vec_thumbnails"])
        self.assertEqual(len(failed[0].sample_mismatches), 1)
        self.assertIn("e000", failed[0].sample_mismatches[0])

    def test_empty_database(self):
        run_migrations(self.cfg)
        report = migrate_postgres_to_sqlite(self.cfg.url, self.exported)
        self.assertTrue(report.verified_ok, report.verifications)
        self.assertEqual(sum(t.rows_copied for t in report.tables), 0)
        self.assertEqual(
            self._query(self.exported, "SELECT kind, backfilled FROM fv_vec_meta"),
            [("thumbnail", 1), ("description", 1)],
        )

    def test_rows_written_during_the_export_are_left_out(self):
        Event.create(**_event("before"))
        copy_table = export_tool._copy_table

        def copy_and_write(pg_conn, conn, spec, batch_limit):
            if spec.name == "event":
                self._rebind_models()
                Event.create(**_event("during-1"))
            result = copy_table(pg_conn, conn, spec, batch_limit)
            if spec.name == "event":
                Event.create(**_event("during-2"))
            return result

        with mock.patch.object(export_tool, "_copy_table", copy_and_write):
            report = migrate_postgres_to_sqlite(self.cfg.url, self.exported)
        self.assertTrue(report.verified_ok, report.verifications)
        self.assertEqual(
            self._query(self.exported, "SELECT id FROM event"), [("before",)]
        )

        # verifying against the changed source reports the difference
        with self.assertRaises(MigrationError) as ctx:
            migrate_postgres_to_sqlite(self.cfg.url, self.exported, verify_only=True)
        self.assertEqual(
            [v.table for v in ctx.exception.report.verifications if not v.ok],
            ["event"],
        )

    def test_unsupported_sources_are_refused(self):
        cfg = self._scratch_database()
        with self.assertRaisesRegex(MigrationError, "no Frigate schema"):
            migrate_postgres_to_sqlite(cfg.url, self.exported)

        run_migrations(cfg)
        db = create_database(cfg, DbRole.TOOL)
        self.addCleanup(db.stop)
        db.execute_sql('ALTER TABLE "event" ADD COLUMN "extra" TEXT')
        with self.assertRaisesRegex(MigrationError, "event"):
            migrate_postgres_to_sqlite(cfg.url, self.exported)
        db.execute_sql('ALTER TABLE "event" DROP COLUMN "extra"')

        db.execute_sql(
            "INSERT INTO migratehistory (name, migrated_at) VALUES ('999_new', now())"
        )
        with self.assertRaisesRegex(MigrationError, "999_new"):
            migrate_postgres_to_sqlite(cfg.url, self.exported)
        db.execute_sql("DELETE FROM migratehistory WHERE name = '999_new'")

        db.execute_sql(
            'CREATE TABLE "frigate_migration_state" ("table_name" TEXT, "status" TEXT)'
        )
        db.execute_sql(
            'INSERT INTO "frigate_migration_state" VALUES (%s, %s)',
            (IMPORT_SENTINEL, "running"),
        )
        with self.assertRaisesRegex(MigrationError, "unfinished SQLite import"):
            migrate_postgres_to_sqlite(cfg.url, self.exported)
        self.assertEqual(os.listdir(self.dir), [])
