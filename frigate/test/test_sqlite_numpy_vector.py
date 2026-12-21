"""Tests for the zero-dependency numpy int8 SQLite vector search index."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from unittest.mock import patch

import numpy as np

from frigate.db.sqlite import FrigateSqliteDatabase
from frigate.db.sqlitevecq import SqliteVecQueueDatabase
from frigate.db.vector.sqlite_numpy import (
    DEFAULT_VECTOR_DIM,
    quantize_float32_batch,
    quantize_float32_vector,
)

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


def _exact_reference(
    vectors: dict[str, np.ndarray],
    query: np.ndarray,
    k: int,
    event_ids: list[str] | None = None,
) -> list[tuple[str, float]]:
    q_norm = float(np.linalg.norm(query))
    if q_norm <= 0.0:
        return []
    q_unit = query / q_norm
    keys = list(dict.fromkeys(event_ids)) if event_ids is not None else list(vectors)
    rows: list[tuple[str, float]] = []
    for eid in keys:
        vec = vectors.get(eid)
        if vec is None:
            continue
        norm = float(np.linalg.norm(vec))
        if norm <= 0.0 or not np.all(np.isfinite(vec)):
            continue
        dist = 1.0 - float(np.dot(vec / norm, q_unit))
        if -1e-6 <= dist < 0.0:
            dist = 0.0
        rows.append((eid, dist))
    rows.sort(key=lambda item: (item[1], item[0]))
    return rows[:k]


class TestQuantizationHelpers(unittest.TestCase):
    def test_single_vector_round_trip(self) -> None:
        rng = np.random.default_rng(42)
        vec = rng.standard_normal(DEFAULT_VECTOR_DIM).astype(np.float32)
        result = quantize_float32_vector(vec.tobytes())
        self.assertIsNotNone(result)
        assert result is not None
        scale, q8_bytes = result
        self.assertGreater(scale, 0.0)
        self.assertEqual(len(q8_bytes), DEFAULT_VECTOR_DIM)
        restored = np.frombuffer(q8_bytes, dtype=np.int8).astype(np.float32) * scale
        self.assertAlmostEqual(float(np.linalg.norm(restored)), 1.0, places=5)
        cos = float(
            np.dot(restored, vec) / (np.linalg.norm(restored) * np.linalg.norm(vec))
        )
        self.assertGreater(cos, 0.999)

    def test_single_vector_rejects_invalid_inputs(self) -> None:
        zeros = np.zeros(DEFAULT_VECTOR_DIM, dtype=np.float32).tobytes()
        nans = np.full(DEFAULT_VECTOR_DIM, np.nan, dtype=np.float32).tobytes()
        infs = np.full(DEFAULT_VECTOR_DIM, np.inf, dtype=np.float32).tobytes()

        self.assertIsNone(quantize_float32_vector(b"short"))
        self.assertIsNone(quantize_float32_vector(zeros))
        self.assertIsNone(quantize_float32_vector(nans))
        self.assertIsNone(quantize_float32_vector(infs))

    def test_batch_quantization_masks_invalid_rows(self) -> None:
        rng = np.random.default_rng(7)
        v1 = rng.standard_normal(DEFAULT_VECTOR_DIM).astype(np.float32).tobytes()
        zero = np.zeros(DEFAULT_VECTOR_DIM, dtype=np.float32).tobytes()
        bad_len = b"\x00\x01"
        v2 = rng.standard_normal(DEFAULT_VECTOR_DIM).astype(np.float32).tobytes()
        nan_v = np.full(DEFAULT_VECTOR_DIM, np.nan, dtype=np.float32).tobytes()

        valid, scales, q8 = quantize_float32_batch([v1, zero, bad_len, v2, nan_v])
        self.assertEqual(valid.tolist(), [True, False, False, True, False])
        self.assertEqual(q8.shape, (5, DEFAULT_VECTOR_DIM))
        self.assertGreater(float(scales[0]), 0.0)
        self.assertGreater(float(scales[3]), 0.0)
        self.assertEqual(float(scales[1]), 0.0)


@unittest.skipUnless(VEC_EXTENSION_PATH, "sqlite-vec extension is not installed")
class TestSqliteNumpyVectorIndex(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test.db")
        self.dbs: list[FrigateSqliteDatabase | SqliteVecQueueDatabase] = []

    def tearDown(self) -> None:
        for db in reversed(self.dbs):
            db.stop()
            db.close()
        self.tmp_dir.cleanup()

    def _open_db(self, *, idle_unload: int = 600) -> FrigateSqliteDatabase:
        db = FrigateSqliteDatabase(
            self.db_path,
            load_vec_extension=True,
            vector_index_idle_unload=idle_unload,
            autostart=False,
        )
        assert VEC_EXTENSION_PATH is not None
        db.sqlite_vec_path = VEC_EXTENSION_PATH
        db.start()
        self.dbs.append(db)
        return db

    def test_exact_recall_and_distance_parity(self) -> None:
        db = self._open_db()
        db.create_embeddings_tables()
        rng = np.random.default_rng(123)
        vectors: dict[str, np.ndarray] = {}
        blobs: dict[str, bytes] = {}
        for i in range(2000):
            eid = f"evt-{i:04d}"
            vec = rng.standard_normal(DEFAULT_VECTOR_DIM).astype(np.float32)
            vectors[eid] = vec
            blobs[eid] = vec.tobytes()
            if len(blobs) == 250:
                db.upsert_embeddings("vec_thumbnails", "thumbnail_embedding", blobs)
                blobs.clear()

        query = rng.standard_normal(DEFAULT_VECTOR_DIM).astype(np.float32)
        q_bytes = query.tobytes()

        # Global k=20 and k=100
        for k in (20, 100):
            got = db.search_embeddings("thumbnail", q_bytes, k=k)
            ref = _exact_reference(vectors, query, k=k)
            self.assertEqual(len(got), k)
            dists = [d for _, d in got]
            self.assertEqual(dists, sorted(dists))
            self.assertTrue(all(0.0 <= d <= 2.0 for d in dists))
            overlap = {r[0] for r in got[:20]} & {r[0] for r in ref[:20]}
            self.assertGreaterEqual(len(overlap), 18)
            self.assertAlmostEqual(got[0][1], ref[0][1], delta=0.005)
            ref_map = dict(_exact_reference(vectors, query, k=len(vectors)))
            for eid, g_dist in got[:20]:
                self.assertAlmostEqual(g_dist, ref_map[eid], delta=0.005)

        # Filtered subsets: 50, 500, and 1200
        all_ids = list(vectors.keys())
        for size in (50, 500, 1200):
            subset = all_ids[100 : 100 + size]
            got = db.search_embeddings("thumbnail", q_bytes, k=20, event_ids=subset)
            ref = _exact_reference(vectors, query, k=20, event_ids=subset)
            self.assertEqual(len(got), 20)
            dists = [d for _, d in got]
            self.assertEqual(dists, sorted(dists))
            self.assertTrue(all(0.0 <= d <= 2.0 for d in dists))
            overlap = {r[0] for r in got} & {r[0] for r in ref}
            self.assertGreaterEqual(len(overlap), 18)
            self.assertAlmostEqual(got[0][1], ref[0][1], delta=0.005)
            ref_map = dict(_exact_reference(vectors, query, k=size, event_ids=subset))
            for eid, g_dist in got:
                self.assertAlmostEqual(g_dist, ref_map[eid], delta=0.005)

    def test_small_filter_skips_full_matrix_load(self) -> None:
        db = self._open_db()
        db.create_embeddings_tables()
        rng = np.random.default_rng(9)
        vectors = {
            f"evt-{i:03d}": rng.standard_normal(DEFAULT_VECTOR_DIM).astype(np.float32)
            for i in range(100)
        }
        db.upsert_embeddings(
            "vec_thumbnails",
            "thumbnail_embedding",
            {k: v.tobytes() for k, v in vectors.items()},
        )
        assert db._vector_index is not None
        self.assertFalse(db._vector_index.is_loaded("thumbnail"))

        query = vectors["evt-005"]
        subset = [f"evt-{i:03d}" for i in range(50)]
        seen_sql: list[str] = []
        orig_execute_sql = db.execute_sql

        def spy_execute_sql(sql: str, params=None, commit=None):
            seen_sql.append(sql)
            if commit is None:
                return orig_execute_sql(sql, params)
            return orig_execute_sql(sql, params, commit)

        with patch.object(db, "execute_sql", side_effect=spy_execute_sql):
            got = db.search_embeddings(
                "thumbnail", query.tobytes(), k=5, event_ids=subset
            )
        ref = _exact_reference(vectors, query, k=5, event_ids=subset)
        self.assertEqual(got[0][0], "evt-005")
        self.assertLess(got[0][1], 0.002)
        self.assertGreaterEqual(len({r[0] for r in got} & {r[0] for r in ref}), 4)
        self.assertFalse(db._vector_index.is_loaded("thumbnail"))
        self.assertTrue(
            all("vec_thumbnails" not in sql for sql in seen_sql),
            f"Unexpected vec_thumbnails query in small-filter path: {seen_sql}",
        )

    def test_cross_connection_sync_upsert_delete_and_reindex(self) -> None:
        writer = self._open_db()
        reader = self._open_db()
        writer.create_embeddings_tables()

        rng = np.random.default_rng(55)
        base_vec = rng.standard_normal(DEFAULT_VECTOR_DIM).astype(np.float32)
        other_vec = -base_vec
        writer.upsert_embeddings(
            "vec_thumbnails",
            "thumbnail_embedding",
            {"e1": base_vec.tobytes(), "e2": other_vec.tobytes()},
        )

        # Load into reader RAM
        res1 = reader.search_embeddings("thumbnail", base_vec.tobytes(), k=5)
        self.assertEqual([r[0] for r in res1], ["e1", "e2"])

        # Writer adds e3 and flips e2 to match base_vec
        writer.upsert_embeddings(
            "vec_thumbnails",
            "thumbnail_embedding",
            {"e2": base_vec.tobytes(), "e3": (base_vec * 0.99).tobytes()},
        )
        res2 = reader.search_embeddings("thumbnail", base_vec.tobytes(), k=5)
        self.assertEqual({r[0] for r in res2}, {"e1", "e2", "e3"})
        for _, dist in res2:
            self.assertAlmostEqual(dist, 0.0, delta=0.002)

        # Writer deletes e1 and e3
        writer.delete_embeddings_thumbnail(["e1", "e3"])
        res3 = reader.search_embeddings("thumbnail", base_vec.tobytes(), k=5)
        self.assertEqual([r[0] for r in res3], ["e2"])

        # Writer drops and recreates tables (reindex)
        writer.drop_embeddings_tables()
        writer.create_embeddings_tables()
        writer.upsert_embeddings(
            "vec_thumbnails",
            "thumbnail_embedding",
            {"fresh": base_vec.tobytes()},
        )
        res4 = reader.search_embeddings("thumbnail", base_vec.tobytes(), k=5)
        self.assertEqual([r[0] for r in res4], ["fresh"])

    def test_auto_backfill_from_existing_vec0_table(self) -> None:
        # Simulate a legacy database that only has vec0 tables
        legacy = SqliteVecQueueDatabase(self.db_path, load_vec_extension=True)
        assert VEC_EXTENSION_PATH is not None
        legacy.sqlite_vec_path = VEC_EXTENSION_PATH
        legacy.start()
        legacy.create_embeddings_tables()
        rng = np.random.default_rng(77)
        vecs = {
            f"old-{i}": rng.standard_normal(DEFAULT_VECTOR_DIM).astype(np.float32)
            for i in range(60)
        }
        legacy.upsert_embeddings(
            "vec_thumbnails",
            "thumbnail_embedding",
            {k: v.tobytes() for k, v in vecs.items()},
        )
        legacy.stop()
        legacy.close()

        db = self._open_db()
        target = vecs["old-17"]
        res = db.search_embeddings("thumbnail", target.tobytes(), k=5)
        self.assertEqual(res[0][0], "old-17")
        self.assertAlmostEqual(res[0][1], 0.0, delta=0.002)
        meta = db.execute_sql(
            "SELECT backfilled FROM fv_vec_meta WHERE kind = 'thumbnail'"
        ).fetchone()
        self.assertEqual(meta, (1,))

    def test_idle_unload_and_transparent_reload(self) -> None:
        db = self._open_db(idle_unload=1)
        assert db._vector_index is not None
        db._vector_index._idle_timeout = 0.15
        db._vector_index._check_interval = 0.05
        db.create_embeddings_tables()

        rng = np.random.default_rng(3)
        vec = rng.standard_normal(DEFAULT_VECTOR_DIM).astype(np.float32)
        db.upsert_embeddings(
            "vec_thumbnails", "thumbnail_embedding", {"a": vec.tobytes()}
        )

        res = db.search_embeddings("thumbnail", vec.tobytes(), k=1)
        self.assertEqual(res[0][0], "a")
        self.assertTrue(db._vector_index.is_loaded("thumbnail"))

        time.sleep(0.45)
        self.assertFalse(db._vector_index.is_loaded("thumbnail"))

        res2 = db.search_embeddings("thumbnail", vec.tobytes(), k=1)
        self.assertEqual(res2[0][0], "a")
        self.assertTrue(db._vector_index.is_loaded("thumbnail"))

        watcher = db._vector_index._watcher_thread
        db.stop()
        if watcher is not None:
            self.assertFalse(watcher.is_alive())

    def test_zero_vectors_nan_queries_and_delete_compaction(self) -> None:
        db = self._open_db()
        db.create_embeddings_tables()
        rng = np.random.default_rng(21)
        good = rng.standard_normal(DEFAULT_VECTOR_DIM).astype(np.float32)
        zero = np.zeros(DEFAULT_VECTOR_DIM, dtype=np.float32)
        nan_q = np.full(DEFAULT_VECTOR_DIM, np.nan, dtype=np.float32)

        db.upsert_embeddings(
            "vec_thumbnails",
            "thumbnail_embedding",
            {"good": good.tobytes(), "zero": zero.tobytes()},
        )
        self.assertEqual(db.search_embeddings("thumbnail", zero.tobytes(), k=5), [])
        self.assertEqual(db.search_embeddings("thumbnail", nan_q.tobytes(), k=5), [])
        res = db.search_embeddings("thumbnail", good.tobytes(), k=5)
        self.assertEqual([r[0] for r in res], ["good"])

        # Overwriting a valid vector with zero removes it from search results
        db.upsert_embeddings(
            "vec_thumbnails", "thumbnail_embedding", {"good": zero.tobytes()}
        )
        self.assertEqual(db.search_embeddings("thumbnail", good.tobytes(), k=5), [])

        # Compaction threshold clears fv_vec_deletes and bumps generation
        db.upsert_embeddings(
            "vec_thumbnails",
            "thumbnail_embedding",
            {"keep": good.tobytes(), "drop1": good.tobytes(), "drop2": good.tobytes()},
        )
        gen_before = db.execute_sql(
            "SELECT generation FROM fv_vec_meta WHERE kind = 'thumbnail'"
        ).fetchone()[0]
        with patch("frigate.db.vector.sqlite_numpy._DELETE_LOG_COMPACT_THRESHOLD", 1):
            db.delete_embeddings_thumbnail(["drop1", "drop2"])
        del_count = db.execute_sql(
            "SELECT COUNT(*) FROM fv_vec_deletes WHERE kind = 'thumbnail'"
        ).fetchone()[0]
        gen_after = db.execute_sql(
            "SELECT generation FROM fv_vec_meta WHERE kind = 'thumbnail'"
        ).fetchone()[0]
        self.assertEqual(del_count, 0)
        self.assertGreater(gen_after, gen_before)
        res_after = db.search_embeddings("thumbnail", good.tobytes(), k=5)
        self.assertEqual([r[0] for r in res_after], ["keep"])
