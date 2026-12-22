"""Tests for the zero-dependency numpy int8 SQLite vector search index."""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from typing import Any
from unittest.mock import patch

import numpy as np
import peewee
from peewee import OperationalError

from frigate.db.sqlite import FrigateSqliteDatabase
from frigate.db.sqlitevecq import SqliteVecQueueDatabase
from frigate.db.vector.sqlite_numpy import (
    _DB_ERRORS,
    DEFAULT_VECTOR_DIM,
    SqliteNumpyVectorIndex,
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
        # Wait for the writer to switch the file to WAL, a second connection
        # opened during the switch can fail with "database is locked"
        db.execute_write("PRAGMA user_version = 0")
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
        legacy = SqliteVecQueueDatabase(
            self.db_path, load_vec_extension=True, autostart=False
        )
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


@unittest.skipUnless(VEC_EXTENSION_PATH, "sqlite-vec extension is not installed")
class TestVectorCacheConsistency(unittest.TestCase):
    """The cache must never disagree with vec0, whatever interleaves or fails."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test.db")
        self.dbs: list[SqliteVecQueueDatabase] = []
        self.rng = np.random.default_rng(11)
        self.query = self._vec()

    def tearDown(self) -> None:
        for db in reversed(self.dbs):
            db.stop()
            db.close()
        self.tmp_dir.cleanup()

    def _vec(self) -> bytes:
        return self.rng.standard_normal(DEFAULT_VECTOR_DIM).astype(np.float32).tobytes()

    def _open(self, cls: type = FrigateSqliteDatabase) -> SqliteVecQueueDatabase:
        db = cls(self.db_path, load_vec_extension=True, autostart=False)
        assert VEC_EXTENSION_PATH is not None
        db.sqlite_vec_path = VEC_EXTENSION_PATH
        db.start()
        db.execute_write("PRAGMA user_version = 0")
        self.dbs.append(db)
        return db

    def _close(self, *dbs: SqliteVecQueueDatabase) -> None:
        for db in dbs:
            db.stop()
            db.close()
            self.dbs.remove(db)

    def _upsert(self, db: SqliteVecQueueDatabase, rows: dict[str, bytes]) -> None:
        db.upsert_embeddings("vec_thumbnails", "thumbnail_embedding", rows)

    def _open_pair(self) -> tuple[FrigateSqliteDatabase, FrigateSqliteDatabase]:
        """Open connections standing in for the embeddings and main processes."""
        writer, reader = self._open(), self._open()
        writer.create_embeddings_tables()
        return writer, reader

    def _legacy(self, rows: dict[str, bytes], deletes: list[str]) -> None:
        """Change vec0 the way a version without the cache does."""
        legacy = self._open(SqliteVecQueueDatabase)
        legacy.create_embeddings_tables()
        if rows:
            self._upsert(legacy, rows)
        if deletes:
            legacy.delete_embeddings_thumbnail(deletes)
        self._close(legacy)

    def _assert_matches_vec0(
        self, db: FrigateSqliteDatabase, expected: set[str]
    ) -> None:
        source = db._vector_source("thumbnail")
        assert source is not None and db._vector_index is not None
        exact = db._search_embeddings_vec0(*source, self.query, 100, None)
        self.assertEqual({eid for eid, _ in exact}, expected)

        # call the index directly so a fallback to vec0 can't hide a problem
        for ids in (None, sorted(expected | {"X", "o1"})):
            got = db._vector_index.search("thumbnail", self.query, 100, ids)
            assert got is not None
            self.assertEqual({eid for eid, _ in got}, expected)
            exact_by_id = dict(exact)
            for eid, dist in got:
                self.assertAlmostEqual(dist, exact_by_id[eid], delta=0.005)

    def test_delete_between_vec0_write_and_mirror(self) -> None:
        writer, reader = self._open_pair()
        self._upsert(writer, {"a": self._vec()})
        self._assert_matches_vec0(reader, {"a"})
        mirror = SqliteNumpyVectorIndex._mirror_rows

        def delete_first(index, *args, **kwargs):
            reader.delete_embeddings_thumbnail(["X"])
            return mirror(index, *args, **kwargs)

        with patch.object(SqliteNumpyVectorIndex, "_mirror_rows", delete_first):
            self._upsert(writer, {"X": self._vec()})

        self._assert_matches_vec0(reader, {"a"})

    def test_upsert_between_vec0_delete_and_mirror(self) -> None:
        writer, reader = self._open_pair()
        self._upsert(writer, {"a": self._vec(), "X": self._vec()})
        self._assert_matches_vec0(reader, {"a", "X"})
        record = SqliteNumpyVectorIndex._record_deletes

        def upsert_first(index, *args):
            self._upsert(writer, {"X": self._vec()})
            return record(index, *args)

        with patch.object(SqliteNumpyVectorIndex, "_record_deletes", upsert_first):
            reader.delete_embeddings_thumbnail(["X"])

        self._assert_matches_vec0(reader, {"a", "X"})

    def _change_during_reconcile(self, change) -> FrigateSqliteDatabase:
        self._legacy({f"o{i}": self._vec() for i in range(4)}, [])
        writer, reader = self._open_pair()
        mirror = SqliteNumpyVectorIndex._mirror_rows
        fired: list[bool] = []

        def change_first(index, *args, **kwargs):
            if not fired:
                fired.append(True)
                change(writer, reader)
            return mirror(index, *args, **kwargs)

        with patch.object(SqliteNumpyVectorIndex, "_mirror_rows", change_first):
            reader.search_embeddings("thumbnail", self.query)
        self.assertTrue(fired)
        return reader

    def test_delete_during_backfill_does_not_resurrect(self) -> None:
        reader = self._change_during_reconcile(
            lambda _, reader: reader.delete_embeddings_thumbnail(["o1"])
        )
        self._assert_matches_vec0(reader, {"o0", "o2", "o3"})

    def test_reembed_during_backfill_keeps_new_vector(self) -> None:
        reader = self._change_during_reconcile(
            lambda writer, _: self._upsert(writer, {"o1": self._vec()})
        )
        self._assert_matches_vec0(reader, {"o0", "o1", "o2", "o3"})

    def test_reindex_during_backfill_drops_old_vectors(self) -> None:
        def reindex(writer, _):
            writer.drop_embeddings_tables()
            writer.create_embeddings_tables()
            # the same ids in the same order get the same rowids again
            self._upsert(writer, {f"o{i}": self._vec() for i in range(4)})

        reader = self._change_during_reconcile(reindex)
        self._assert_matches_vec0(reader, {"o0", "o1", "o2", "o3"})

    def _fail_writes(self, db: FrigateSqliteDatabase, *prefixes: str):
        execute_write = db.execute_write

        def fail(sql, params=None):
            if any(prefix in sql for prefix in prefixes):
                raise OperationalError("database is locked")
            return execute_write(sql, params)

        return patch.object(db, "execute_write", side_effect=fail)

    def test_failed_mirror_is_repaired(self) -> None:
        writer, reader = self._open_pair()
        self._upsert(writer, {"a": self._vec(), "X": self._vec()})
        self._assert_matches_vec0(reader, {"a", "X"})

        with (
            self._fail_writes(writer, "INTO fv_vec_q8"),
            self.assertLogs(level="ERROR"),
        ):
            self._upsert(writer, {"X": self._vec(), "new": self._vec()})
        self._assert_matches_vec0(reader, {"a", "X", "new"})

        with (
            self._fail_writes(reader, "DELETE FROM fv_vec_q8"),
            self.assertLogs(level="ERROR"),
        ):
            reader.delete_embeddings_thumbnail(["X"])
        self._assert_matches_vec0(reader, {"a", "new"})

    def test_failed_vec0_insert_is_repaired(self) -> None:
        writer, reader = self._open_pair()
        self._upsert(writer, {"a": self._vec(), "X": self._vec()})
        self._assert_matches_vec0(reader, {"a", "X"})

        with (
            self._fail_writes(writer, "INSERT INTO vec_thumbnails"),
            self.assertRaises(OperationalError),
        ):
            self._upsert(writer, {"X": self._vec()})
        self._assert_matches_vec0(reader, {"a"})

    def test_unwritable_cache_falls_back_and_recovers(self) -> None:
        writer, reader = self._open_pair()
        self._upsert(writer, {"a": self._vec(), "X": self._vec()})
        self._assert_matches_vec0(reader, {"a", "X"})

        # neither the mirror nor the flag can be written, as on a full disk
        with self._fail_writes(reader, "fv_vec_"), self.assertLogs(level="ERROR"):
            reader.delete_embeddings_thumbnail(["X"])
            got = reader.search_embeddings("thumbnail", self.query, 10)
            self.assertEqual([eid for eid, _ in got], ["a"])
            assert reader._vector_index is not None
            for ids in (None, ["a", "X"]):
                self.assertIsNone(
                    reader._vector_index.search("thumbnail", self.query, 10, ids)
                )

        self._assert_matches_vec0(reader, {"a"})

    def test_restart_repairs_an_unflagged_failure(self) -> None:
        writer, reader = self._open_pair()
        self._upsert(writer, {"a": self._vec(), "X": self._vec()})
        with self._fail_writes(writer, "fv_vec_"), self.assertLogs(level="ERROR"):
            self._upsert(writer, {"X": self._vec(), "new": self._vec()})
        self._close(writer, reader)

        _, reader = self._open_pair()
        self._assert_matches_vec0(reader, {"a", "X", "new"})

    def test_downgrade_then_upgrade_repairs_only_changes(self) -> None:
        writer, reader = self._open_pair()
        self._upsert(writer, {eid: self._vec() for eid in ("a", "b", "c")})
        self._close(writer, reader)

        self._legacy({"new": self._vec(), "c": self._vec()}, ["b"])

        _, reader = self._open_pair()
        seq_sql = "SELECT seq FROM fv_vec_q8 WHERE id = 'a'"
        seq = reader.execute_sql(seq_sql).fetchone()
        self._assert_matches_vec0(reader, {"a", "c", "new"})
        self.assertEqual(reader.execute_sql(seq_sql).fetchone(), seq)

    def test_downgrade_reindex_then_upgrade_replaces_reused_rowids(self) -> None:
        ids = [f"o{i}" for i in range(40)]
        writer, reader = self._open_pair()
        self._upsert(writer, {eid: self._vec() for eid in ids})
        self._close(writer, reader)

        legacy = self._open(SqliteVecQueueDatabase)
        legacy.drop_embeddings_tables()
        legacy.create_embeddings_tables()
        self._upsert(legacy, {eid: self._vec() for eid in ids})
        self._close(legacy)

        _, reader = self._open_pair()
        self._assert_matches_vec0(reader, set(ids))

    def test_cache_created_without_src_column_is_upgraded(self) -> None:
        self._legacy({"a": self._vec(), "b": self._vec()}, [])
        db = self._open()
        db.execute_write(
            "CREATE TABLE fv_vec_q8 (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
            "kind TEXT NOT NULL, id TEXT NOT NULL, scale REAL NOT NULL, "
            "vec BLOB NOT NULL, UNIQUE(kind, id))"
        )
        db.execute_write(
            "INSERT INTO fv_vec_q8 (kind, id, scale, vec) "
            "VALUES ('thumbnail', 'ghost', 1.0, zeroblob(768))"
        )
        db.create_embeddings_tables()
        self._assert_matches_vec0(db, {"a", "b"})

    def test_zero_vector_replaces_a_loaded_vector(self) -> None:
        writer, reader = self._open_pair()
        self._upsert(writer, {"a": self._vec(), "X": self._vec()})
        self._assert_matches_vec0(reader, {"a", "X"})
        self._upsert(writer, {"X": bytes(DEFAULT_VECTOR_DIM * 4)})

        got = reader.search_embeddings("thumbnail", self.query)
        self.assertEqual([eid for eid, _ in got], ["a"])

    def test_reconcile_and_sample_avoid_vec0_in_clause(self) -> None:
        ids = [f"o{i:02d}" for i in range(40)]
        self._legacy({eid: self._vec() for eid in ids}, [])
        _, reader = self._open_pair()
        seen_sql: list[str] = []
        orig_execute_sql = reader.execute_sql

        def spy_execute_sql(sql: str, params=None, commit=None):
            seen_sql.append(" ".join(sql.split()))
            if commit is None:
                return orig_execute_sql(sql, params)
            return orig_execute_sql(sql, params, commit)

        with patch.object(reader, "execute_sql", side_effect=spy_execute_sql):
            # Bulk reconcile (> _POINT_LOOKUP_RECONCILE_LIMIT)
            reader.search_embeddings("thumbnail", self.query, k=10)
            # Re-flag to force _sample_matches with zero outdated rows
            assert reader._vector_index is not None
            reader._vector_index._flag_reconcile("thumbnail")
            reader.search_embeddings("thumbnail", self.query, k=10)

        self.assertTrue(
            all("FROM vec_thumbnails WHERE id IN" not in sql for sql in seen_sql),
            f"Unexpected vec0 IN clause during reconcile/sample: {seen_sql}",
        )
        self._assert_matches_vec0(reader, set(ids))

    def test_large_reconcile_handles_concurrent_delete(self) -> None:
        ids = [f"o{i:02d}" for i in range(40)]
        self._legacy({eid: self._vec() for eid in ids}, [])
        _, reader = self._open_pair()
        mirror = SqliteNumpyVectorIndex._mirror_rows
        fired: list[bool] = []

        def delete_mid_stream(index, *args, **kwargs):
            if not fired:
                fired.append(True)
                reader.delete_embeddings_thumbnail(["o10"])
            return mirror(index, *args, **kwargs)

        with patch.object(SqliteNumpyVectorIndex, "_mirror_rows", delete_mid_stream):
            reader.search_embeddings("thumbnail", self.query, k=20)
        self.assertTrue(fired)
        self._assert_matches_vec0(reader, set(ids) - {"o10"})

    def test_memory_error_falls_back_to_vec0(self) -> None:
        writer, reader = self._open_pair()
        self._upsert(writer, {"a": self._vec(), "b": self._vec()})
        assert reader._vector_index is not None

        with (
            patch(
                "frigate.db.vector.sqlite_numpy.np.empty",
                side_effect=MemoryError("simulated oom"),
            ),
            self.assertLogs("frigate.db.vector.sqlite_numpy", level="ERROR"),
        ):
            got = reader.search_embeddings("thumbnail", self.query, k=5)

        self.assertEqual({eid for eid, _ in got}, {"a", "b"})
        self.assertFalse(reader._vector_index.is_loaded("thumbnail"))

    def test_reconcile_aborts_cleanly_on_stop(self) -> None:
        ids = [f"o{i:02d}" for i in range(40)]
        self._legacy({eid: self._vec() for eid in ids}, [])
        _, reader = self._open_pair()
        assert reader._vector_index is not None
        mirror = SqliteNumpyVectorIndex._mirror_rows

        def stop_during_reconcile(index, *args, **kwargs):
            index._stop_event.set()
            return mirror(index, *args, **kwargs)

        with patch.object(
            SqliteNumpyVectorIndex, "_mirror_rows", stop_during_reconcile
        ):
            res = reader._vector_index.search("thumbnail", self.query, k=5)

        self.assertIsNone(res)
        row = reader.execute_sql(
            "SELECT backfilled FROM fv_vec_meta WHERE kind = 'thumbnail'"
        ).fetchone()
        self.assertEqual(row, (0,))

    def _fail_fetches(self, db: FrigateSqliteDatabase, fragment: str) -> Any:
        """Raise the driver's own error while rows of matching reads are fetched."""
        orig_execute_sql = db.execute_sql

        class FailingCursor:
            def _fail(self, *_: Any) -> Any:
                raise peewee.sqlite3.OperationalError("simulated read error")

            fetchone = fetchmany = fetchall = _fail

        def execute_sql(sql: str, *args: Any, **kwargs: Any) -> Any:
            if fragment in " ".join(sql.split()):
                return FailingCursor()
            return orig_execute_sql(sql, *args, **kwargs)

        return patch.object(db, "execute_sql", side_effect=execute_sql)

    def test_driver_errors_cover_the_peewee_driver(self) -> None:
        # pysqlite3 errors do not derive from the standard library ones
        self.assertIn(peewee.sqlite3.Error, _DB_ERRORS)

    def test_read_error_during_load_falls_back_to_vec0(self) -> None:
        writer, reader = self._open_pair()
        self._upsert(writer, {"a": self._vec(), "b": self._vec()})

        with (
            self._fail_fetches(reader, "SELECT seq, id, scale, vec FROM fv_vec_q8"),
            self.assertLogs("frigate.db.vector.sqlite_numpy", level="ERROR"),
        ):
            got = reader.search_embeddings("thumbnail", self.query, k=5)

        self.assertEqual({eid for eid, _ in got}, {"a", "b"})
        self._assert_matches_vec0(reader, {"a", "b"})

    def test_read_error_during_upsert_is_repaired(self) -> None:
        writer, reader = self._open_pair()
        self._upsert(writer, {"a": self._vec()})
        self._assert_matches_vec0(reader, {"a"})

        with (
            self._fail_fetches(writer, "SELECT id, rowid FROM vec_thumbnails_rowids"),
            self.assertLogs("frigate.db.vector.sqlite_numpy", level="ERROR"),
        ):
            self._upsert(writer, {"b": self._vec()})
        self._assert_matches_vec0(reader, {"a", "b"})

    def test_search_after_stop_does_not_wait_for_the_writer(self) -> None:
        writer, reader = self._open_pair()
        self._upsert(writer, {"a": self._vec()})
        assert reader._vector_index is not None
        reader._vector_index._flag_reconcile("thumbnail")
        reader.stop()

        results: list[Any] = []
        thread = threading.Thread(
            target=lambda: results.append(
                reader.search_embeddings("thumbnail", self.query, k=5)
            ),
            daemon=True,
        )
        thread.start()
        thread.join(timeout=10)

        self.assertFalse(thread.is_alive())
        self.assertEqual([eid for eid, _ in results[0]], ["a"])

    def test_memory_error_in_small_filter_falls_back_to_vec0(self) -> None:
        writer, reader = self._open_pair()
        self._upsert(writer, {"a": self._vec(), "b": self._vec()})
        assert reader._vector_index is not None
        self.assertFalse(reader._vector_index.is_loaded("thumbnail"))

        with (
            patch(
                "frigate.db.vector.sqlite_numpy.np.empty",
                side_effect=MemoryError("simulated oom"),
            ),
            self.assertLogs("frigate.db.vector.sqlite_numpy", level="WARNING"),
        ):
            got = reader.search_embeddings(
                "thumbnail", self.query, k=5, event_ids=["a", "missing"]
            )

        self.assertEqual([eid for eid, _ in got], ["a"])

    def test_reconcile_closes_the_vec0_cursor_on_every_exit(self) -> None:
        ids = [f"o{i:02d}" for i in range(40)]
        self._legacy({eid: self._vec() for eid in ids}, [])
        _, reader = self._open_pair()
        index = reader._vector_index
        assert index is not None
        orig_execute_sql = reader.execute_sql
        mirror = SqliteNumpyVectorIndex._mirror_rows
        cursors: list[Any] = []
        open_at_finish: list[bool] = []

        class TrackedCursor:
            def __init__(self, cursor: Any) -> None:
                self._cursor = cursor
                self.closed = False
                cursors.append(self)

            def fetchmany(self, size: int) -> Any:
                return self._cursor.fetchmany(size)

            def close(self) -> None:
                self.closed = True
                self._cursor.close()

        def execute_sql(sql: str, *args: Any, **kwargs: Any) -> Any:
            if sql.startswith("UPDATE fv_vec_meta SET backfilled = 1"):
                open_at_finish.append(any(not c.closed for c in cursors))
            cursor = orig_execute_sql(sql, *args, **kwargs)
            if sql == "SELECT id, thumbnail_embedding FROM vec_thumbnails":
                return TrackedCursor(cursor)
            return cursor

        def fail(*_: Any, **__: Any) -> None:
            raise OperationalError("simulated write error")

        def stop(target: SqliteNumpyVectorIndex, *args: Any, **kwargs: Any) -> None:
            target._stop_event.set()
            mirror(target, *args, **kwargs)

        with patch.object(reader, "execute_sql", side_effect=execute_sql):
            with (
                patch.object(SqliteNumpyVectorIndex, "_mirror_rows", fail),
                self.assertLogs("frigate.db.vector.sqlite_numpy", level="ERROR"),
            ):
                self.assertIsNone(index.search("thumbnail", self.query, k=5))

            # small batches make the stop land before the stream is exhausted
            with (
                patch("frigate.db.vector.sqlite_numpy._BACKFILL_BATCH_ROWS", 4),
                patch.object(SqliteNumpyVectorIndex, "_mirror_rows", stop),
            ):
                self.assertIsNone(index.search("thumbnail", self.query, k=5))

            index._stop_event.clear()
            self.assertIsNotNone(index.search("thumbnail", self.query, k=5))

        self.assertEqual([c.closed for c in cursors], [True, True, True])
        self.assertEqual(open_at_finish, [False])
        self._assert_matches_vec0(reader, set(ids))
