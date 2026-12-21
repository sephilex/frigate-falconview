"""Zero-dependency numpy int8 vector index for SQLite embeddings.

Maintains compact per-vector symmetric int8 quantized copies of sqlite-vec
embeddings inside companion SQLite tables so multiple Frigate processes
stay consistent using sequence watermarks and generation counters. Queries
score directly against unit-normalized int8 vectors (in RAM when loaded,
or directly from the fv_vec_q8 B-tree index for small filtered lookups
when unloaded) without reading vec0 chunk BLOBs during search.
"""

from __future__ import annotations

import gc
import logging
import math
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from peewee import DatabaseError, InterfaceError

from frigate.db.vector.base import VECTOR_TABLES, VectorKind, vector_table
from frigate.util.memory import trim_heap

logger = logging.getLogger(__name__)

DEFAULT_VECTOR_DIM = 768
DEFAULT_IDLE_UNLOAD_SECONDS = 600

_CHUNK_ROWS = 8192
_BACKFILL_BATCH_ROWS = 2048
_LOAD_BATCH_ROWS = 4096
_SMALL_FILTER_DIRECT_LIMIT = 500
_SQL_IN_CHUNK_SIZE = 500
_SQL_INSERT_BATCH_ROWS = 200
_DELETE_LOG_COMPACT_THRESHOLD = 20_000
_INITIAL_EXTRA_CAPACITY = 1024
_GROW_MIN_CAPACITY = 4096

_CACHE_SCHEMA_SQL = (
    """
    CREATE TABLE IF NOT EXISTS fv_vec_meta (
        kind TEXT PRIMARY KEY,
        generation INTEGER NOT NULL DEFAULT 1,
        backfilled INTEGER NOT NULL DEFAULT 0,
        dim INTEGER NOT NULL DEFAULT 768
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS fv_vec_q8 (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL,
        id TEXT NOT NULL,
        scale REAL NOT NULL,
        vec BLOB NOT NULL,
        UNIQUE(kind, id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS fv_vec_q8_kind_seq ON fv_vec_q8 (kind, seq)",
    """
    CREATE TABLE IF NOT EXISTS fv_vec_deletes (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL,
        id TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS fv_vec_deletes_kind_seq ON fv_vec_deletes (kind, seq)",
)


def quantize_float32_vector(
    raw: bytes, dim: int = DEFAULT_VECTOR_DIM
) -> tuple[float, bytes] | None:
    """L2-normalize and symmetrically quantize one float32 vector to int8.

    Args:
        raw: Serialized float32 vector bytes
        dim: Expected number of float32 elements

    Returns:
        Tuple of (per-vector scale, int8 bytes), or None if invalid or zero-norm
    """
    if len(raw) != dim * 4:
        return None

    arr = np.frombuffer(raw, dtype=np.float32)
    if not bool(np.all(np.isfinite(arr))):
        return None

    norm = float(np.linalg.norm(arr))
    if norm <= 0.0 or not math.isfinite(norm):
        return None

    unit = arr / norm
    max_abs = float(np.max(np.abs(unit)))
    if max_abs <= 0.0 or not math.isfinite(max_abs):
        return None

    raw_scale = max_abs / 127.0
    q8 = np.clip(np.rint(unit / raw_scale), -127, 127).astype(np.int8)
    q8_norm = float(np.linalg.norm(q8.astype(np.float32)))
    if q8_norm <= 0.0 or not math.isfinite(q8_norm):
        return None
    # Store 1 / ||q8|| so q8 * scale has exact unit L2 norm.
    return float(1.0 / q8_norm), q8.tobytes()


def quantize_float32_batch(
    blobs: list[bytes], dim: int = DEFAULT_VECTOR_DIM
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """L2-normalize and symmetrically quantize a batch of float32 vectors.

    Args:
        blobs: Sequence of raw float32 vector byte strings
        dim: Expected number of float32 elements per vector

    Returns:
        Tuple of (valid_mask bool array, scales float32 array, int8 matrix)
    """
    count = len(blobs)
    valid = np.zeros(count, dtype=bool)
    scales = np.zeros(count, dtype=np.float32)
    q8 = np.zeros((count, dim), dtype=np.int8)
    if count == 0:
        return valid, scales, q8

    expected_bytes = dim * 4
    good_indices = [i for i, blob in enumerate(blobs) if len(blob) == expected_bytes]
    if not good_indices:
        return valid, scales, q8

    block = np.empty((len(good_indices), dim), dtype=np.float32)
    for pos, idx in enumerate(good_indices):
        block[pos] = np.frombuffer(blobs[idx], dtype=np.float32)

    finite_mask = np.all(np.isfinite(block), axis=1)
    safe_block = np.where(finite_mask[:, None], block, 0.0)
    norms = np.linalg.norm(safe_block, axis=1)
    row_ok = finite_mask & np.isfinite(norms) & (norms > 0.0)

    if not bool(np.any(row_ok)):
        return valid, scales, q8

    unit = safe_block[row_ok] / norms[row_ok, None]
    max_abs = np.max(np.abs(unit), axis=1)
    unit_ok = np.isfinite(max_abs) & (max_abs > 0.0)

    ok_positions = np.flatnonzero(row_ok)[unit_ok]
    if len(ok_positions) == 0:
        return valid, scales, q8

    ok_unit = unit[unit_ok]
    raw_scales = (max_abs[unit_ok] / 127.0).astype(np.float32)
    ok_q8 = np.clip(np.rint(ok_unit / raw_scales[:, None]), -127, 127).astype(np.int8)
    q8_norms = np.linalg.norm(ok_q8.astype(np.float32), axis=1)
    q8_ok = np.isfinite(q8_norms) & (q8_norms > 0.0)
    if not bool(np.any(q8_ok)):
        return valid, scales, q8

    ok_positions = ok_positions[q8_ok]
    ok_q8 = ok_q8[q8_ok]
    ok_scales = (1.0 / q8_norms[q8_ok]).astype(np.float32)

    orig_indices = np.asarray(good_indices, dtype=np.int64)[ok_positions]
    valid[orig_indices] = True
    scales[orig_indices] = ok_scales
    q8[orig_indices] = ok_q8
    return valid, scales, q8


@dataclass
class _KindState:
    """In-memory index state for a single vector kind."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    loaded: bool = False
    mat: np.ndarray | None = None
    scales: np.ndarray | None = None
    ids: list[str] = field(default_factory=list)
    id_to_pos: dict[str, int] = field(default_factory=dict)
    count: int = 0
    generation: int = 0
    last_q8_seq: int = 0
    last_del_seq: int = 0
    last_used: float = 0.0

    def clear(self) -> None:
        self.loaded = False
        self.mat = None
        self.scales = None
        self.ids = []
        self.id_to_pos = {}
        self.count = 0
        self.generation = 0
        self.last_q8_seq = 0
        self.last_del_seq = 0
        self.last_used = 0.0


class SqliteNumpyVectorIndex:
    """On-demand, idle-unloading numpy int8 vector index backed by SQLite."""

    def __init__(
        self,
        db: Any,
        *,
        idle_timeout: float = DEFAULT_IDLE_UNLOAD_SECONDS,
        dim: int = DEFAULT_VECTOR_DIM,
        check_interval: float = 30.0,
    ) -> None:
        """Initialize the index without allocating arrays or spawning threads.

        Args:
            db: FrigateSqliteDatabase instance used for SQLite reads and writes
            idle_timeout: Seconds of inactivity before unloading loaded matrices
                from RAM; 0 disables idle unloading
            dim: Vector dimension (default 768)
            check_interval: Watcher poll interval in seconds
        """
        if idle_timeout < 0:
            raise ValueError("idle_timeout must be non-negative")
        if check_interval <= 0:
            raise ValueError("check_interval must be positive")
        if dim <= 0:
            raise ValueError("dim must be positive")

        self._db = db
        self._idle_timeout = float(idle_timeout)
        self._dim = int(dim)
        self._base_check_interval = float(check_interval)
        self._check_interval = (
            min(self._base_check_interval, self._idle_timeout)
            if self._idle_timeout > 0
            else self._base_check_interval
        )
        self._states: dict[VectorKind, _KindState] = {
            kind: _KindState() for kind in VECTOR_TABLES
        }
        self._watcher_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._watcher_thread: threading.Thread | None = None

    def is_loaded(self, kind: VectorKind) -> bool:
        """Return whether the quantized matrix for kind is currently in RAM."""
        return self._states[kind].loaded

    def _ensure_watcher_started(self) -> None:
        if self._idle_timeout <= 0 or self._stop_event.is_set():
            return
        with self._watcher_lock:
            if self._stop_event.is_set():
                return
            if self._watcher_thread is None or not self._watcher_thread.is_alive():
                self._watcher_thread = threading.Thread(
                    target=self._watch_idle,
                    name="sqlite_vec_idle_unload",
                    daemon=True,
                )
                self._watcher_thread.start()
        self._wake_event.set()

    def _any_loaded(self) -> bool:
        return any(state.loaded for state in self._states.values())

    def _watch_idle(self) -> None:
        while not self._stop_event.is_set():
            if not self._any_loaded():
                self._wake_event.wait()
                self._wake_event.clear()
                continue

            if self._wake_event.wait(self._check_interval):
                self._wake_event.clear()
                if self._stop_event.is_set():
                    break

            for kind, state in self._states.items():
                if not state.loaded:
                    continue
                if time.monotonic() - state.last_used < self._idle_timeout:
                    continue
                if not state.lock.acquire(blocking=False):
                    continue
                try:
                    if (
                        state.loaded
                        and time.monotonic() - state.last_used >= self._idle_timeout
                    ):
                        count = state.count
                        idle_s = time.monotonic() - state.last_used
                        state.clear()
                        gc.collect()
                        trimmed = trim_heap()
                        logger.info(
                            "Unloaded SQLite numpy vector index for %s "
                            "(%d vectors) after %.0fs idle, heap trimmed: %s",
                            kind,
                            count,
                            idle_s,
                            trimmed,
                        )
                finally:
                    state.lock.release()

    def unload_now(self, kind: VectorKind | None = None) -> bool:
        """Immediately release loaded vector matrices back to the OS."""
        targets = (kind,) if kind is not None else tuple(self._states.keys())
        unloaded = False
        for target in targets:
            state = self._states[target]
            with state.lock:
                if state.loaded:
                    state.clear()
                    unloaded = True
        if unloaded:
            gc.collect()
            trim_heap()
        return unloaded

    def stop(self, timeout: float | None = 5.0) -> None:
        """Stop the idle watcher thread and release all loaded matrices."""
        self._stop_event.set()
        self._wake_event.set()
        with self._watcher_lock:
            thread = self._watcher_thread
        if (
            thread is not None
            and thread.is_alive()
            and thread is not threading.current_thread()
        ):
            thread.join(timeout=timeout)
        for state in self._states.values():
            with state.lock:
                state.clear()

    def _ensure_cache_tables(self) -> None:
        for stmt in _CACHE_SCHEMA_SQL:
            self._db.execute_write(stmt)

    def _cache_tables_exist(self) -> bool:
        return bool(self._db._table_exists("fv_vec_meta")) and bool(
            self._db._table_exists("fv_vec_q8")
        )

    def _seed_meta_row(self, kind: VectorKind) -> None:
        table, _ = vector_table(kind)
        has_rows = False
        if self._db._table_exists(table):
            row = self._db.execute_sql(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
            has_rows = row is not None
        self._db.execute_write(
            "INSERT OR IGNORE INTO fv_vec_meta (kind, generation, backfilled, dim) "
            "VALUES (?, 1, ?, ?)",
            (kind, 0 if has_rows else 1, self._dim),
        )

    def on_tables_created(self) -> None:
        """Ensure companion cache tables exist after vec0 tables are created."""
        try:
            self._ensure_cache_tables()
            for kind in VECTOR_TABLES:
                self._seed_meta_row(kind)
        except (DatabaseError, InterfaceError, sqlite3.Error):
            logger.exception("Failed to initialize SQLite numpy vector cache tables")

    def on_tables_dropped(self) -> None:
        """Clear in-memory state and bump generation after vec0 tables are dropped."""
        for state in self._states.values():
            with state.lock:
                state.clear()

        try:
            if not self._cache_tables_exist():
                return
            self._db.execute_write("DELETE FROM fv_vec_q8")
            self._db.execute_write("DELETE FROM fv_vec_deletes")
            self._db.execute_write(
                "UPDATE fv_vec_meta SET generation = generation + 1, backfilled = 1"
            )
        except (DatabaseError, InterfaceError, sqlite3.Error):
            logger.exception("Failed to clear SQLite numpy vector cache tables")

    def on_upsert(self, kind: VectorKind, embeddings: dict[str, bytes]) -> None:
        """Mirror upserted embeddings into the quantized cache table."""
        if not embeddings:
            return

        try:
            if not self._cache_tables_exist():
                self._ensure_cache_tables()
                self._seed_meta_row(kind)

            valid_rows: list[tuple[str, float, bytes]] = []
            invalid_ids: list[str] = []
            for event_id, blob in embeddings.items():
                quantized = quantize_float32_vector(blob, dim=self._dim)
                if quantized is None:
                    invalid_ids.append(event_id)
                else:
                    scale, q8_bytes = quantized
                    valid_rows.append((event_id, scale, q8_bytes))

            if valid_rows:
                valid_ids = [row[0] for row in valid_rows]
                for start in range(0, len(valid_ids), _SQL_IN_CHUNK_SIZE):
                    chunk_ids = valid_ids[start : start + _SQL_IN_CHUNK_SIZE]
                    ph = ",".join("?" * len(chunk_ids))
                    # Delete first so re-inserted ids receive a strictly higher seq.
                    self._db.execute_write(
                        f"DELETE FROM fv_vec_q8 WHERE kind = ? AND id IN ({ph})",
                        [kind, *chunk_ids],
                    )
                for start in range(0, len(valid_rows), _SQL_INSERT_BATCH_ROWS):
                    chunk_rows = valid_rows[start : start + _SQL_INSERT_BATCH_ROWS]
                    values = ", ".join(["(?, ?, ?, ?)"] * len(chunk_rows))
                    params: list[Any] = []
                    for event_id, scale, q8_bytes in chunk_rows:
                        params.extend((kind, event_id, scale, q8_bytes))
                    self._db.execute_write(
                        f"INSERT INTO fv_vec_q8 (kind, id, scale, vec) VALUES {values}",
                        params,
                    )

            if invalid_ids:
                self._record_deletes(kind, invalid_ids)
        except (DatabaseError, InterfaceError, sqlite3.Error):
            logger.exception("Failed to mirror upserts into SQLite numpy vector cache")

    def on_delete(self, kind: VectorKind, event_ids: list[str]) -> None:
        """Mirror deleted event ids into the quantized cache and delete log."""
        if not event_ids:
            return

        try:
            if not self._cache_tables_exist():
                return
            self._record_deletes(kind, event_ids)
        except (DatabaseError, InterfaceError, sqlite3.Error):
            logger.exception("Failed to mirror deletes into SQLite numpy vector cache")

    def _record_deletes(self, kind: VectorKind, event_ids: list[str]) -> None:
        for start in range(0, len(event_ids), _SQL_IN_CHUNK_SIZE):
            chunk = event_ids[start : start + _SQL_IN_CHUNK_SIZE]
            ph = ",".join("?" * len(chunk))
            self._db.execute_write(
                f"DELETE FROM fv_vec_q8 WHERE kind = ? AND id IN ({ph})",
                [kind, *chunk],
            )
            values = ", ".join(["(?, ?)"] * len(chunk))
            params: list[Any] = []
            for event_id in chunk:
                params.extend((kind, event_id))
            self._db.execute_write(
                f"INSERT INTO fv_vec_deletes (kind, id) VALUES {values}",
                params,
            )

        count_row = self._db.execute_sql(
            "SELECT COUNT(*) FROM fv_vec_deletes WHERE kind = ?", (kind,)
        ).fetchone()
        if count_row and int(count_row[0]) > _DELETE_LOG_COMPACT_THRESHOLD:
            self._db.execute_write("DELETE FROM fv_vec_deletes WHERE kind = ?", (kind,))
            self._db.execute_write(
                "UPDATE fv_vec_meta SET generation = generation + 1 WHERE kind = ?",
                (kind,),
            )

    def _read_watermarks(self, kind: VectorKind) -> tuple[int | None, int, int, int]:
        row = self._db.execute_sql(
            "SELECT "
            "(SELECT generation FROM fv_vec_meta WHERE kind = ?), "
            "(SELECT backfilled FROM fv_vec_meta WHERE kind = ?), "
            "(SELECT MAX(seq) FROM fv_vec_q8 WHERE kind = ?), "
            "(SELECT MAX(seq) FROM fv_vec_deletes WHERE kind = ?)",
            (kind, kind, kind, kind),
        ).fetchone()
        if not row:
            return None, 0, 0, 0
        gen = int(row[0]) if row[0] is not None else None
        backfilled = int(row[1]) if row[1] is not None else 0
        max_q8_seq = int(row[2]) if row[2] is not None else 0
        max_del_seq = int(row[3]) if row[3] is not None else 0
        return gen, backfilled, max_q8_seq, max_del_seq

    def _backfill_from_vec0_locked(
        self, kind: VectorKind, table: str, column: str
    ) -> None:
        self._ensure_cache_tables()
        logger.info("Backfilling SQLite numpy vector cache for %s from %s", kind, table)
        self._db.execute_write("DELETE FROM fv_vec_q8 WHERE kind = ?", (kind,))
        self._db.execute_write("DELETE FROM fv_vec_deletes WHERE kind = ?", (kind,))

        cursor = self._db.execute_sql(f"SELECT id, {column} FROM {table}")
        total = 0
        while True:
            batch = cursor.fetchmany(_BACKFILL_BATCH_ROWS)
            if not batch:
                break
            batch_ids: list[str] = []
            batch_blobs: list[bytes] = []
            for row in batch:
                if row[1] is None:
                    continue
                batch_ids.append(str(row[0]))
                batch_blobs.append(bytes(row[1]))
            valid, scales, q8 = quantize_float32_batch(batch_blobs, dim=self._dim)
            valid_indices = np.flatnonzero(valid)
            for start in range(0, len(valid_indices), _SQL_INSERT_BATCH_ROWS):
                sub = valid_indices[start : start + _SQL_INSERT_BATCH_ROWS]
                values = ", ".join(["(?, ?, ?, ?)"] * len(sub))
                params: list[Any] = []
                for idx in sub:
                    i = int(idx)
                    params.extend(
                        (kind, batch_ids[i], float(scales[i]), q8[i].tobytes())
                    )
                self._db.execute_write(
                    f"INSERT INTO fv_vec_q8 (kind, id, scale, vec) VALUES {values}",
                    params,
                )
                total += len(sub)

        self._db.execute_write(
            "INSERT INTO fv_vec_meta (kind, generation, backfilled, dim) "
            "VALUES (?, 1, 1, ?) "
            "ON CONFLICT(kind) DO UPDATE SET "
            "generation = generation + 1, backfilled = 1, dim = excluded.dim",
            (kind, self._dim),
        )
        logger.info(
            "Finished backfilling SQLite numpy vector cache for %s (%d vectors)",
            kind,
            total,
        )

    def _full_load_locked(
        self,
        kind: VectorKind,
        state: _KindState,
        gen: int,
        max_q8_seq: int,
        max_del_seq: int,
    ) -> None:
        count_row = self._db.execute_sql(
            "SELECT COUNT(*) FROM fv_vec_q8 WHERE kind = ?", (kind,)
        ).fetchone()
        expected = int(count_row[0]) if count_row and count_row[0] is not None else 0
        capacity = max(expected, 1) + _INITIAL_EXTRA_CAPACITY
        mat = np.empty((capacity, self._dim), dtype=np.int8)
        scales = np.empty(capacity, dtype=np.float32)
        ids: list[str] = []
        id_to_pos: dict[str, int] = {}

        pos = 0
        cursor = self._db.execute_sql(
            "SELECT seq, id, scale, vec FROM fv_vec_q8 "
            "WHERE kind = ? AND seq <= ? ORDER BY seq ASC",
            (kind, max_q8_seq),
        )
        while True:
            batch = cursor.fetchmany(_LOAD_BATCH_ROWS)
            if not batch:
                break
            for _, event_id, scale, blob in batch:
                if blob is None or len(blob) != self._dim:
                    continue
                if pos >= capacity:
                    new_cap = capacity + max(_GROW_MIN_CAPACITY, capacity // 4)
                    new_mat = np.empty((new_cap, self._dim), dtype=np.int8)
                    new_mat[:pos] = mat[:pos]
                    new_scales = np.empty(new_cap, dtype=np.float32)
                    new_scales[:pos] = scales[:pos]
                    mat = new_mat
                    scales = new_scales
                    capacity = new_cap
                eid = str(event_id)
                mat[pos] = np.frombuffer(blob, dtype=np.int8)
                scales[pos] = float(scale)
                ids.append(eid)
                id_to_pos[eid] = pos
                pos += 1

        state.mat = mat
        state.scales = scales
        state.ids = ids
        state.id_to_pos = id_to_pos
        state.count = pos
        state.generation = gen
        state.last_q8_seq = max_q8_seq
        state.last_del_seq = max_del_seq
        state.loaded = True
        state.last_used = time.monotonic()
        self._ensure_watcher_started()

    def _grow_capacity_locked(self, state: _KindState, needed: int) -> None:
        assert state.mat is not None and state.scales is not None
        cap = state.mat.shape[0]
        if needed <= cap:
            return
        new_cap = max(needed, cap + max(_GROW_MIN_CAPACITY, cap // 4))
        new_mat = np.empty((new_cap, self._dim), dtype=np.int8)
        new_mat[: state.count] = state.mat[: state.count]
        new_scales = np.empty(new_cap, dtype=np.float32)
        new_scales[: state.count] = state.scales[: state.count]
        state.mat = new_mat
        state.scales = new_scales

    def _apply_deltas_locked(
        self,
        kind: VectorKind,
        state: _KindState,
        max_q8_seq: int,
        max_del_seq: int,
    ) -> None:
        assert state.mat is not None and state.scales is not None

        # Apply deletes before upserts so delete followed by re-insert keeps the new vector.
        if max_del_seq > state.last_del_seq:
            del_rows = self._db.execute_sql(
                "SELECT seq, id FROM fv_vec_deletes "
                "WHERE kind = ? AND seq > ? AND seq <= ? ORDER BY seq ASC",
                (kind, state.last_del_seq, max_del_seq),
            ).fetchall()
            for _, event_id in del_rows:
                eid = str(event_id)
                pos = state.id_to_pos.pop(eid, None)
                if pos is None:
                    continue
                last_pos = state.count - 1
                if pos != last_pos:
                    moved_id = state.ids[last_pos]
                    state.mat[pos] = state.mat[last_pos]
                    state.scales[pos] = state.scales[last_pos]
                    state.ids[pos] = moved_id
                    state.id_to_pos[moved_id] = pos
                state.ids.pop()
                state.count -= 1
            state.last_del_seq = max_del_seq

        if max_q8_seq > state.last_q8_seq:
            upsert_rows = self._db.execute_sql(
                "SELECT seq, id, scale, vec FROM fv_vec_q8 "
                "WHERE kind = ? AND seq > ? AND seq <= ? ORDER BY seq ASC",
                (kind, state.last_q8_seq, max_q8_seq),
            ).fetchall()
            for _, event_id, scale, blob in upsert_rows:
                if blob is None or len(blob) != self._dim:
                    continue
                eid = str(event_id)
                vec = np.frombuffer(blob, dtype=np.int8)
                existing_pos = state.id_to_pos.get(eid)
                if existing_pos is not None:
                    state.mat[existing_pos] = vec
                    state.scales[existing_pos] = float(scale)
                else:
                    self._grow_capacity_locked(state, state.count + 1)
                    pos = state.count
                    state.mat[pos] = vec
                    state.scales[pos] = float(scale)
                    state.ids.append(eid)
                    state.id_to_pos[eid] = pos
                    state.count += 1
            state.last_q8_seq = max_q8_seq

    def _ensure_synced_locked(
        self, kind: VectorKind, table: str, column: str, state: _KindState
    ) -> None:
        try:
            gen, backfilled, max_q8_seq, max_del_seq = self._read_watermarks(kind)
        except (DatabaseError, InterfaceError, sqlite3.Error):
            gen, backfilled, max_q8_seq, max_del_seq = None, 0, 0, 0

        if gen is None or backfilled == 0:
            self._backfill_from_vec0_locked(kind, table, column)
            gen, backfilled, max_q8_seq, max_del_seq = self._read_watermarks(kind)
            if gen is None:
                raise RuntimeError(f"Missing fv_vec_meta row for {kind}")

        if not state.loaded or state.generation != gen:
            self._full_load_locked(kind, state, gen, max_q8_seq, max_del_seq)
        elif max_del_seq > state.last_del_seq or max_q8_seq > state.last_q8_seq:
            self._apply_deltas_locked(kind, state, max_q8_seq, max_del_seq)

    def _top_k_from_scores(
        self, ids: list[str], scores: np.ndarray, k: int
    ) -> list[tuple[str, float]]:
        if len(scores) == 0:
            return []
        safe_scores = np.where(np.isfinite(scores), scores, -np.inf)
        if len(safe_scores) > k:
            top_idx = np.argpartition(-safe_scores, k - 1)[:k]
        else:
            top_idx = np.arange(len(safe_scores))

        results: list[tuple[str, float]] = []
        for idx in top_idx:
            i = int(idx)
            score = float(scores[i])
            if not math.isfinite(score):
                continue
            dist = min(2.0, max(0.0, 1.0 - score))
            results.append((ids[i], dist))
        results.sort(key=lambda item: (item[1], item[0]))
        return results[:k]

    def _direct_search_q8(
        self,
        kind: VectorKind,
        candidate_ids: list[str],
        q_unit: np.ndarray,
        k: int,
    ) -> list[tuple[str, float]] | None:
        if not candidate_ids:
            return []

        try:
            gen, backfilled, _, _ = self._read_watermarks(kind)
            if gen is None or backfilled == 0:
                return None

            matched_ids: list[str] = []
            matched_scales: list[float] = []
            matched_vecs: list[bytes] = []
            for start in range(0, len(candidate_ids), _SQL_IN_CHUNK_SIZE):
                chunk = candidate_ids[start : start + _SQL_IN_CHUNK_SIZE]
                ph = ",".join("?" * len(chunk))
                rows = self._db.execute_sql(
                    f"SELECT id, scale, vec FROM fv_vec_q8 "
                    f"WHERE kind = ? AND id IN ({ph})",
                    [kind, *chunk],
                ).fetchall()
                for row in rows:
                    scale_val = row[1]
                    blob = row[2]
                    if scale_val is None or blob is None:
                        continue
                    raw_blob = bytes(blob)
                    if len(raw_blob) != self._dim:
                        continue
                    scale = float(scale_val)
                    if not math.isfinite(scale):
                        continue
                    matched_ids.append(str(row[0]))
                    matched_scales.append(scale)
                    matched_vecs.append(raw_blob)
        except (DatabaseError, InterfaceError, sqlite3.Error):
            return None

        if not matched_ids:
            return []

        mat = np.empty((len(matched_ids), self._dim), dtype=np.int8)
        for pos, raw_blob in enumerate(matched_vecs):
            mat[pos] = np.frombuffer(raw_blob, dtype=np.int8)
        scales = np.asarray(matched_scales, dtype=np.float32)
        scores = (mat.astype(np.float32) @ q_unit) * scales
        return self._top_k_from_scores(matched_ids, scores, k)

    def search(
        self,
        kind: VectorKind,
        query: bytes,
        k: int = 100,
        event_ids: list[str] | None = None,
    ) -> list[tuple[str, float]] | None:
        """Search embeddings using unit-normalized int8 vectors.

        Returns None only when the caller should fall back to sqlite-vec
        (for example, incompatible vector dimension or a cache error).
        """
        if len(query) != self._dim * 4:
            return None

        q_raw = np.frombuffer(query, dtype=np.float32)
        if not bool(np.all(np.isfinite(q_raw))):
            return []
        q_norm = float(np.linalg.norm(q_raw))
        if q_norm <= 0.0 or not math.isfinite(q_norm):
            return []
        q_unit = (q_raw / q_norm).astype(np.float32)

        table, column = vector_table(kind)
        unique_ids: list[str] | None = None
        if event_ids is not None:
            unique_ids = list(dict.fromkeys(event_ids))
            if not unique_ids:
                return []
            # Avoid cold-loading the full matrix for small filtered lookups.
            if (
                not self.is_loaded(kind)
                and len(unique_ids) <= _SMALL_FILTER_DIRECT_LIMIT
            ):
                direct = self._direct_search_q8(kind, unique_ids, q_unit, k)
                if direct is not None:
                    return direct

        state = self._states[kind]
        try:
            with state.lock:
                self._ensure_synced_locked(kind, table, column, state)
                state.last_used = time.monotonic()
                if state.count == 0 or state.mat is None or state.scales is None:
                    return []

                if unique_ids is None:
                    count = state.count
                    scores = np.empty(count, dtype=np.float32)
                    for start in range(0, count, _CHUNK_ROWS):
                        end = min(start + _CHUNK_ROWS, count)
                        scores[start:end] = (
                            state.mat[start:end].astype(np.float32) @ q_unit
                        ) * state.scales[start:end]
                    return self._top_k_from_scores(state.ids, scores, k)

                matched_pos = [
                    state.id_to_pos[eid] for eid in unique_ids if eid in state.id_to_pos
                ]
                if not matched_pos:
                    return []
                pos_arr = np.asarray(matched_pos, dtype=np.int32)
                sub_count = len(pos_arr)
                scores = np.empty(sub_count, dtype=np.float32)
                for start in range(0, sub_count, _CHUNK_ROWS):
                    end = min(start + _CHUNK_ROWS, sub_count)
                    sub_idx = pos_arr[start:end]
                    scores[start:end] = (
                        state.mat[sub_idx].astype(np.float32) @ q_unit
                    ) * state.scales[sub_idx]
                matched_ids = [state.ids[int(p)] for p in pos_arr]
                return self._top_k_from_scores(matched_ids, scores, k)
        except (DatabaseError, InterfaceError, sqlite3.Error, RuntimeError):
            logger.exception(
                "SQLite numpy vector search failed for %s, falling back to vec0",
                kind,
            )
            return None
