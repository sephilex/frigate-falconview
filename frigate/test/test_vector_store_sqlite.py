"""Tests for the embedding read API on FrigateSqliteDatabase.

The SQL tests use a fake execute_sql to check the statements built for each
embedding kind. The end to end tests need the sqlite-vec extension, which is
found either at the path Frigate uses in its container or through the
sqlite_vec Python package, and are skipped when neither is available.
"""

import os
import struct
import tempfile
import unittest
from typing import Any
from unittest.mock import MagicMock

from frigate.db.sqlite import FrigateSqliteDatabase
from frigate.db.vector import VectorStore, vector_table

CONTAINER_VEC_PATH = "/usr/local/lib/vec0"


def _find_vec_extension() -> str | None:
    if os.path.exists(f"{CONTAINER_VEC_PATH}.so"):
        return CONTAINER_VEC_PATH

    try:
        import sqlite_vec  # type: ignore[import-not-found]
    except ImportError:
        return None

    return str(sqlite_vec.loadable_path())


VEC_EXTENSION_PATH = _find_vec_extension()


def _vector(*values: float) -> bytes:
    padded = list(values) + [0.0] * (768 - len(values))
    return struct.pack("768f", *padded)


class TestVectorTable(unittest.TestCase):
    def test_known_kinds(self) -> None:
        self.assertEqual(
            vector_table("thumbnail"), ("vec_thumbnails", "thumbnail_embedding")
        )
        self.assertEqual(
            vector_table("description"), ("vec_descriptions", "description_embedding")
        )

    def test_unknown_kind_raises(self) -> None:
        with self.assertRaises(ValueError):
            vector_table("audio")  # type: ignore[arg-type]

    def test_database_satisfies_protocol(self) -> None:
        db: VectorStore = FrigateSqliteDatabase(":memory:", autostart=False)
        self.assertTrue(callable(db.search_embeddings))


class TestVectorReadSql(unittest.TestCase):
    """Checks the statements issued without needing the vec0 extension."""

    def setUp(self) -> None:
        self.db = FrigateSqliteDatabase(":memory:", autostart=False)
        self.db.load_vec_extension = True
        self.db._table_exists = MagicMock(return_value=True)  # type: ignore[method-assign]
        self.calls: list[tuple[str, Any]] = []
        self.rows: list[tuple[Any, ...]] = []

        def fake_execute(sql: str, params: Any = None) -> MagicMock:
            self.calls.append((" ".join(sql.split()), params))
            cursor = MagicMock()
            cursor.fetchone.return_value = self.rows[0] if self.rows else None
            cursor.fetchall.return_value = self.rows
            return cursor

        self.db.execute_sql = fake_execute  # type: ignore[method-assign]

    def test_get_embedding_thumbnail(self) -> None:
        self.rows = [(b"\x01\x02",)]

        self.assertEqual(self.db.get_embedding("thumbnail", "evt1"), b"\x01\x02")
        self.assertEqual(
            self.calls,
            [("SELECT thumbnail_embedding FROM vec_thumbnails WHERE id = ?", ["evt1"])],
        )

    def test_get_embedding_description_missing_row(self) -> None:
        self.assertIsNone(self.db.get_embedding("description", "evt1"))
        self.assertEqual(
            self.calls[0][0],
            "SELECT description_embedding FROM vec_descriptions WHERE id = ?",
        )

    def test_search_without_filter(self) -> None:
        self.rows = [("a", 0.1), ("b", 0.2)]

        result = self.db.search_embeddings("thumbnail", b"q")

        self.assertEqual(result, [("a", 0.1), ("b", 0.2)])
        self.assertEqual(
            self.calls,
            [
                (
                    "SELECT id, distance FROM vec_thumbnails "
                    "WHERE thumbnail_embedding MATCH ? AND k = 100 ORDER BY distance",
                    [b"q"],
                )
            ],
        )

    def test_search_with_filter_and_k(self) -> None:
        self.db.search_embeddings("description", b"q", k=5, event_ids=["a", "b"])

        self.assertEqual(
            self.calls,
            [
                (
                    "SELECT id, distance FROM vec_descriptions "
                    "WHERE description_embedding MATCH ? AND k = 5 "
                    "AND id IN (SELECT id FROM vec_descriptions_rowids "
                    "WHERE id IN (?,?)) ORDER BY distance",
                    [b"q", "a", "b"],
                )
            ],
        )

    def test_search_empty_filter_returns_empty(self) -> None:
        self.rows = [("a", 0.1)]

        result = self.db.search_embeddings("thumbnail", b"q", event_ids=[])

        self.assertEqual(result, [])
        self.assertEqual(self.calls, [])

    def test_search_filters_non_finite_and_null_distances(self) -> None:
        self.rows = [
            ("valid", 0.25),
            ("none_dist", None),
            ("nan_dist", float("nan")),
            ("inf_dist", float("inf")),
        ]

        result = self.db.search_embeddings("thumbnail", b"q")

        self.assertEqual(result, [("valid", 0.25)])

    def test_search_rejects_invalid_k(self) -> None:
        for k in (0, -1, True, "5"):
            with self.subTest(k=k), self.assertRaises(ValueError):
                self.db.search_embeddings("thumbnail", b"q", k=k)  # type: ignore[arg-type]

        self.assertEqual(self.calls, [])

    def test_find_ids_like(self) -> None:
        self.rows = [("face-1",), ("face-2",)]

        result = self.db.find_embedding_ids_like("description", "%face%")

        self.assertEqual(result, [("face-1",), ("face-2",)])
        self.assertEqual(
            self.calls,
            [("SELECT id FROM vec_descriptions WHERE id LIKE ?", ("%face%",))],
        )

    def test_reads_skipped_without_extension(self) -> None:
        self.db.load_vec_extension = False

        self.assertIsNone(self.db.get_embedding("thumbnail", "evt1"))
        self.assertEqual(self.db.search_embeddings("thumbnail", b"q"), [])
        self.assertEqual(self.db.find_embedding_ids_like("thumbnail", "%"), [])
        self.assertEqual(self.calls, [])
        # nothing is looked up once the extension is known to be missing
        self.db._table_exists.assert_not_called()  # type: ignore[attr-defined]

    def test_get_embedding_null_column(self) -> None:
        self.rows = [(None,)]

        self.assertIsNone(self.db.get_embedding("thumbnail", "evt1"))

    def test_upsert_rejects_unknown_tables(self) -> None:
        for table, column in (
            ("event", "data"),
            ("vec_thumbnails", "description_embedding"),
            ("vec_thumbnails; DROP TABLE event", "thumbnail_embedding"),
        ):
            with self.subTest(table=table, column=column):
                with self.assertRaises(ValueError):
                    self.db.upsert_embeddings(table, column, {"x": b"\0"})

        self.assertEqual(self.calls, [])


class TestVectorReadsWithoutTables(unittest.TestCase):
    """Semantic search never ran, so the vec0 tables do not exist."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db = FrigateSqliteDatabase(
            os.path.join(self.tmp_dir.name, "test.db"), autostart=False
        )
        # stand in for a database where the extension loaded, so the reads
        # are skipped because the tables are missing rather than the extension
        self.db._load_vec_extension = lambda conn: None  # type: ignore[method-assign]
        self.db.load_vec_extension = True
        self.db.start()

    def tearDown(self) -> None:
        self.db.stop()
        self.db.close()
        self.tmp_dir.cleanup()

    def test_reads_return_empty(self) -> None:
        self.assertTrue(self.db.load_vec_extension)
        self.assertIsNone(self.db.get_embedding("thumbnail", "evt1"))
        self.assertIsNone(self.db.get_embedding("description", "evt1"))
        self.assertEqual(self.db.search_embeddings("thumbnail", b"q"), [])
        self.assertEqual(self.db.find_embedding_ids_like("description", "%"), [])


@unittest.skipUnless(VEC_EXTENSION_PATH, "sqlite-vec extension is not installed")
class TestVectorReadsEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db = FrigateSqliteDatabase(
            os.path.join(self.tmp_dir.name, "test.db"),
            load_vec_extension=True,
            autostart=False,
        )
        self.db.sqlite_vec_path = str(VEC_EXTENSION_PATH)
        self.db.start()
        self.db.create_embeddings_tables()
        self.db.upsert_embeddings(
            "vec_thumbnails",
            "thumbnail_embedding",
            {
                "near": _vector(1.0, 0.0),
                "mid": _vector(1.0, 1.0),
                "far": _vector(0.0, 1.0),
            },
        )
        self.db.upsert_embeddings(
            "vec_descriptions",
            "description_embedding",
            {"face-alice-1": _vector(1.0), "face-bob-1": _vector(0.5, 0.5)},
        )

    def tearDown(self) -> None:
        self.db.stop()
        self.db.close()
        self.tmp_dir.cleanup()

    def test_extension_loaded(self) -> None:
        self.db.connect(reuse_if_open=True)
        self.assertTrue(self.db.load_vec_extension)

    def test_get_embedding_round_trip(self) -> None:
        self.assertEqual(self.db.get_embedding("thumbnail", "mid"), _vector(1.0, 1.0))
        self.assertIsNone(self.db.get_embedding("thumbnail", "missing"))

    def test_search_orders_by_distance(self) -> None:
        result = self.db.search_embeddings("thumbnail", _vector(1.0, 0.0))

        self.assertEqual([row[0] for row in result], ["near", "mid", "far"])
        self.assertAlmostEqual(result[0][1], 0.0, places=5)
        self.assertLess(result[1][1], result[2][1])

    def test_search_respects_k(self) -> None:
        result = self.db.search_embeddings("thumbnail", _vector(1.0, 0.0), k=2)

        self.assertEqual([row[0] for row in result], ["near", "mid"])

    def test_search_filters_event_ids(self) -> None:
        result = self.db.search_embeddings(
            "thumbnail", _vector(1.0, 0.0), event_ids=["far", "mid"]
        )

        self.assertEqual([row[0] for row in result], ["mid", "far"])

    def test_search_empty_filter_returns_empty(self) -> None:
        result = self.db.search_embeddings("thumbnail", _vector(1.0, 0.0), event_ids=[])

        self.assertEqual(result, [])

    def test_vec0_search_ignores_missing_event_ids(self) -> None:
        source = self.db._vector_source("thumbnail")
        assert source is not None

        def search(event_ids: list[str]) -> list[str]:
            rows = self.db._search_embeddings_vec0(
                *source, _vector(1.0, 0.0), 10, event_ids
            )
            return [row[0] for row in rows]

        self.assertEqual(search(["missing", "far", "mid"]), ["mid", "far"])
        self.assertEqual(search(["missing"]), [])

        # more ids than fit in one statement, with hits in different chunks
        missing = [f"missing-{i}" for i in range(600)]
        self.assertEqual(search(["far", *missing, "near"]), ["near", "far"])

    def test_search_large_event_ids_filter_chunks_safely(self) -> None:
        vectors = {f"bulk-{i}": _vector(0.0, 1.0) for i in range(600)}
        vectors["bulk-best"] = _vector(1.0, 0.0)
        self.db.upsert_embeddings("vec_thumbnails", "thumbnail_embedding", vectors)

        filter_ids = ["near", *[f"bulk-{i}" for i in range(600)], "bulk-best"]
        result = self.db.search_embeddings(
            "thumbnail", _vector(1.0, 0.0), k=3, event_ids=filter_ids
        )

        self.assertEqual({row[0] for row in result[:2]}, {"near", "bulk-best"})
        self.assertEqual(len(result), 3)

    def test_find_ids_like(self) -> None:
        self.assertEqual(
            self.db.find_embedding_ids_like("description", "%alice%"),
            [("face-alice-1",)],
        )
        self.assertEqual(self.db.find_embedding_ids_like("thumbnail", "%zzz%"), [])
