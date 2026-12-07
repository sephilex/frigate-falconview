"""End to end tests against a real PostgreSQL server with pgvector.

Set FRIGATE_TEST_DB_URL to a postgresql:// URL for a role that can create
databases, for example the superuser of a disposable pgvector/pgvector:pg16
container. Each run creates its own database, so the one in the URL is only
used to connect, and drops it afterwards. Without the variable every test is
skipped.
"""

import datetime
import gc
import os
import sqlite3
import threading
import unittest
import uuid
from array import array
from urllib.parse import urlsplit, urlunsplit

from peewee import fn
from playhouse import sqlite_ext

from frigate.config.database import DatabaseConfig
from frigate.db.factory import DbRole, create_database
from frigate.db.fields import JSONField
from frigate.db.maintenance import run_migrations
from frigate.db.pg_schema.schema import BASELINE_MIGRATIONS, check_collation
from frigate.models import (
    Event,
    Export,
    ExportCase,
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

TEST_DB_URL = os.environ.get("FRIGATE_TEST_DB_URL")

MODELS = [
    Event,
    Export,
    ExportCase,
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


@unittest.skipUnless(TEST_DB_URL, "FRIGATE_TEST_DB_URL is not set")
class TestPostgresIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert TEST_DB_URL is not None
        cls.admin = create_database(
            DatabaseConfig(engine="postgresql", url=TEST_DB_URL), DbRole.TOOL
        )
        cls.db_name = f"frigate_it_{uuid.uuid4().hex[:12]}"
        cls.admin.execute_sql(
            f'CREATE DATABASE "{cls.db_name}" TEMPLATE template0 '
            "LC_COLLATE 'C' LC_CTYPE 'C' ENCODING 'UTF8'"
        )

        cls.cfg = DatabaseConfig(
            engine="postgresql",
            url=_with_database(TEST_DB_URL, cls.db_name),
            sqlite_import="ignore",
            path="/nonexistent/frigate.db",
        )
        run_migrations(cls.cfg)

        _restore_frigate_json_fields()
        cls.db = create_database(cls.cfg, DbRole.MAIN)
        cls.db.bind(MODELS)

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()
        cls.admin.execute_sql(f'DROP DATABASE IF EXISTS "{cls.db_name}" WITH (FORCE)')
        cls.admin.stop()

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
        ):
            model.delete().execute()

    # schema

    def test_baseline_schema_and_history(self):
        names = [
            row[0]
            for row in self.db.execute_sql(
                "SELECT name FROM migratehistory ORDER BY id"
            ).fetchall()
        ]
        self.assertEqual(tuple(names), BASELINE_MIGRATIONS)

        # running again changes nothing
        run_migrations(self.cfg)
        count = self.db.execute_sql("SELECT count(*) FROM migratehistory").fetchone()
        self.assertEqual(count[0], len(BASELINE_MIGRATIONS))

    def test_baseline_storage_settings(self):
        identity = self.db.execute_sql(
            "SELECT is_identity, data_type FROM information_schema.columns "
            "WHERE table_name = 'timeline' AND column_name = 'id'"
        ).fetchone()
        self.assertEqual(identity, ("YES", "bigint"))

        compression = dict(
            self.db.execute_sql(
                "SELECT attname, attcompression FROM pg_attribute "
                "WHERE attrelid = 'recordings'::regclass AND attname = 'motion_heatmap'"
            ).fetchall()
        )
        self.assertEqual(compression["motion_heatmap"], "l")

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
                code = 0 if Event.select().count() == 1 else 2
                self.db.stop()
                # closing the inherited connection object is what a child
                # does when it is collected, it must not reach the parent
                parent_conn.close()
            finally:
                os._exit(code)

        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)

        # the parent's session survived the child using and closing its pool
        self.assertIs(self.db.connection(), parent_conn)
        self.assertEqual(Event.select().count(), 1)


if __name__ == "__main__":
    unittest.main()
