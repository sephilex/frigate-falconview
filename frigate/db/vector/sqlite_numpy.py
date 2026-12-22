"""Zero-dependency numpy int8 vector index for SQLite embeddings.

Maintains compact per-vector symmetric int8 quantized copies of sqlite-vec
embeddings inside companion SQLite tables so multiple Frigate processes
stay consistent using sequence watermarks and generation counters. Queries
score directly against unit-normalized int8 vectors (in RAM when loaded,
or directly from the fv_vec_q8 B-tree index for small filtered lookups
when unloaded) without reading vec0 chunk BLOBs during search.

vec0 is always the source of truth. Every cached row records the rowid its
vector has in the vec0 rowids shadow table (src). That rowid is AUTOINCREMENT,
so it changes whenever an id is embedded again, which lets each mirror
statement check atomically that it still matches vec0, and lets a reconcile
find exactly the rows that drifted.
"""

from __future__ import annotations

import gc
import logging
import math
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import peewee
from peewee import DatabaseError, InterfaceError

from frigate.db.vector.base import VECTOR_TABLES, VectorKind, vector_table
from frigate.util.memory import trim_heap

logger = logging.getLogger(__name__)

# peewee only wraps errors raised by execute, so errors raised while fetching
# rows are the driver's own. peewee may use pysqlite3 instead of the standard
# library, and the two do not share exception classes
_DB_ERRORS: tuple[type[Exception], ...] = (
    DatabaseError,
    InterfaceError,
    sqlite3.Error,
    getattr(peewee, "sqlite3", sqlite3).Error,
)
# any of these makes a search fall back to vec0
_SEARCH_ERRORS: tuple[type[Exception], ...] = (
    *_DB_ERRORS,
    RuntimeError,
    MemoryError,
)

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
_RECONCILE_SAMPLE_ROWS = 16
_POINT_LOOKUP_RECONCILE_LIMIT = 16
_RECONCILE_MIN_SCORE = 0.99

_CACHE_SCHEMA_SQL = (
    # backfilled = 0 means the cache has to be reconciled with vec0 before use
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
        src INTEGER,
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
        # kinds known to have drifted whose persistent flag is not written yet
        self._unflagged: set[VectorKind] = set()
        self._schema_ready = False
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
                unloaded_info: tuple[VectorKind, int, float] | None = None
                try:
                    if (
                        state.loaded
                        and time.monotonic() - state.last_used >= self._idle_timeout
                    ):
                        count = state.count
                        idle_s = time.monotonic() - state.last_used
                        state.clear()
                        unloaded_info = (kind, count, idle_s)
                finally:
                    state.lock.release()
                if unloaded_info is not None:
                    gc.collect()
                    trimmed = trim_heap()
                    logger.info(
                        "Unloaded SQLite numpy vector index for %s "
                        "(%d vectors) after %.0fs idle, heap trimmed: %s",
                        unloaded_info[0],
                        unloaded_info[1],
                        unloaded_info[2],
                        trimmed,
                    )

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

        # caches created before src existed keep NULL there, so the next
        # reconcile refreshes every row
        if not self._has_src_column():
            try:
                self._db.execute_write("ALTER TABLE fv_vec_q8 ADD COLUMN src INTEGER")
            except DatabaseError:
                # another process may have added it first
                if not self._has_src_column():
                    raise
        self._schema_ready = True

    def _has_src_column(self) -> bool:
        row = self._db.execute_sql(
            "SELECT 1 FROM pragma_table_info('fv_vec_q8') WHERE name = 'src'"
        ).fetchone()
        return row is not None

    def _cache_tables_exist(self) -> bool:
        return bool(self._db._table_exists("fv_vec_meta")) and bool(
            self._db._table_exists("fv_vec_q8")
        )

    def _flag_reconcile(self, kind: VectorKind) -> bool:
        """Persist that kind must be reconciled with vec0 before its next use.

        Bumping the generation also stops a reconcile already running in
        another process from marking the cache clean.

        Returns:
            True once the flag is stored. Otherwise the kind is remembered and
            retried by the next operation on it.
        """
        self._unflagged.add(kind)
        try:
            self._ensure_cache_tables()
            self._db.execute_write(
                "INSERT INTO fv_vec_meta (kind, generation, backfilled, dim) "
                "VALUES (?, 1, 0, ?) "
                "ON CONFLICT(kind) DO UPDATE SET "
                "generation = generation + 1, backfilled = 0",
                (kind, self._dim),
            )
        except _DB_ERRORS:
            logger.exception("Failed to flag SQLite numpy vector cache for %s", kind)
            return False
        self._unflagged.discard(kind)
        return True

    def _retry_flag(self, kind: VectorKind) -> bool:
        return kind not in self._unflagged or self._flag_reconcile(kind)

    def _init_kind(self, kind: VectorKind) -> None:
        table, _ = vector_table(kind)
        has_rows = self._db.execute_sql(
            f"SELECT EXISTS (SELECT 1 FROM {table}_rowids) "
            "OR EXISTS (SELECT 1 FROM fv_vec_q8 WHERE kind = ?)",
            (kind,),
        ).fetchone()[0]
        if has_rows:
            # A crash, or a version without this cache, may have changed vec0
            # since the last run
            self._flag_reconcile(kind)
            return
        self._db.execute_write(
            "INSERT OR IGNORE INTO fv_vec_meta (kind, generation, backfilled, dim) "
            "VALUES (?, 1, 1, ?)",
            (kind, self._dim),
        )

    def on_tables_created(self) -> None:
        """Create the cache tables and schedule a check of existing rows."""
        for kind in VECTOR_TABLES:
            try:
                self._ensure_cache_tables()
                self._init_kind(kind)
            except _DB_ERRORS:
                logger.exception(
                    "Failed to initialize SQLite numpy vector cache for %s", kind
                )
                self._unflagged.add(kind)

    def on_tables_dropped(self) -> None:
        """Clear in-memory state and cached rows after vec0 tables are dropped."""
        for state in self._states.values():
            with state.lock:
                state.clear()

        try:
            if not self._cache_tables_exist():
                return
            # Bump before and after: the first stops a running reconcile from
            # mirroring dropped vectors, the second makes readers that loaded
            # during the purge reload
            self._db.execute_write(
                "UPDATE fv_vec_meta SET generation = generation + 1, backfilled = 0"
            )
            self._db.execute_write("DELETE FROM fv_vec_q8")
            self._db.execute_write("DELETE FROM fv_vec_deletes")
            self._db.execute_write(
                "UPDATE fv_vec_meta SET generation = generation + 1, backfilled = 1"
            )
        except _DB_ERRORS:
            logger.exception("Failed to clear SQLite numpy vector cache tables")
            self._schema_ready = False
            for kind in VECTOR_TABLES:
                self._flag_reconcile(kind)

    def on_write_failed(self, kind: VectorKind) -> None:
        """Schedule a reconcile after a vec0 write that may be half applied."""
        self._flag_reconcile(kind)

    def on_upsert(self, kind: VectorKind, embeddings: dict[str, bytes]) -> None:
        """Mirror upserted embeddings into the quantized cache table.

        The caller must hold the lock that serializes vec0 upserts, so that the
        rowids read here belong to these embeddings.
        """
        if not embeddings:
            return

        self._retry_flag(kind)
        table, _ = vector_table(kind)
        event_ids = list(embeddings)
        try:
            if not self._schema_ready:
                if not self._cache_tables_exist() or not self._has_src_column():
                    self._flag_reconcile(kind)
                    return
                self._schema_ready = True
            for start in range(0, len(event_ids), _SQL_IN_CHUNK_SIZE):
                chunk = event_ids[start : start + _SQL_IN_CHUNK_SIZE]
                ph = ",".join("?" * len(chunk))
                rowids = self._db.execute_sql(
                    f"SELECT id, rowid FROM {table}_rowids WHERE id IN ({ph})", chunk
                ).fetchall()
                self._mirror_rows(
                    kind, [(eid, embeddings[eid], src) for eid, src in rowids]
                )
        except _DB_ERRORS:
            logger.exception("Failed to mirror upserts into SQLite numpy vector cache")
            self._schema_ready = False
            self._flag_reconcile(kind)

    def _mirror_rows(
        self,
        kind: VectorKind,
        rows: list[tuple[str, bytes, int]],
        generation: int | None = None,
    ) -> None:
        """Cache (id, float32 bytes, vec0 rowid) rows that are still current.

        Replacing in a single statement gives each row a new, higher seq and
        never leaves a gap. Rows vec0 has since deleted or replaced are skipped.

        Args:
            kind: Which embedding table the rows come from
            rows: The vectors to quantize and store
            generation: Skip everything if the generation is no longer this,
                needed when the tables may have been recreated since the rows
                were read, because rowids then start over
        """
        table, _ = vector_table(kind)
        valid, scales, q8 = quantize_float32_batch(
            [raw for _, raw, _ in rows], dim=self._dim
        )
        for start in range(0, len(rows), _SQL_INSERT_BATCH_ROWS):
            chunk = rows[start : start + _SQL_INSERT_BATCH_ROWS]
            values = ", ".join(["(?, ?, ?, ?)"] * len(chunk))
            params: list[Any] = []
            for i, (event_id, _, src) in enumerate(chunk, start):
                # an empty vec marks an unsearchable vector, such as all zeros
                vec = q8[i].tobytes() if valid[i] else b""
                params.extend((event_id, float(scales[i]), vec, src))
            sql = (
                f"WITH v(id, scale, vec, src) AS (VALUES {values}) "
                "INSERT OR REPLACE INTO fv_vec_q8 (kind, id, scale, vec, src) "
                "SELECT ?, v.id, v.scale, v.vec, v.src FROM v "
                f"WHERE EXISTS (SELECT 1 FROM {table}_rowids AS r "
                "WHERE r.id = v.id AND r.rowid = v.src)"
            )
            params.append(kind)
            if generation is not None:
                sql += (
                    " AND EXISTS (SELECT 1 FROM fv_vec_meta "
                    "WHERE kind = ? AND generation = ?)"
                )
                params.extend((kind, generation))
            self._db.execute_write(sql, params)

    def on_delete(self, kind: VectorKind, event_ids: list[str]) -> None:
        """Mirror deleted event ids into the quantized cache and delete log."""
        if not event_ids:
            return

        self._retry_flag(kind)
        try:
            if not self._cache_tables_exist():
                return
            self._record_deletes(kind, event_ids)
            self._compact_delete_log(kind)
        except _DB_ERRORS:
            logger.exception("Failed to mirror deletes into SQLite numpy vector cache")
            self._flag_reconcile(kind)

    def _record_deletes(self, kind: VectorKind, event_ids: list[str]) -> None:
        """Remove and log ids, except any that were embedded again meanwhile."""
        table, _ = vector_table(kind)
        for start in range(0, len(event_ids), _SQL_IN_CHUNK_SIZE):
            chunk = event_ids[start : start + _SQL_IN_CHUNK_SIZE]
            ph = ",".join("?" * len(chunk))
            self._db.execute_write(
                f"DELETE FROM fv_vec_q8 WHERE kind = ? AND id IN ({ph}) "
                f"AND NOT EXISTS (SELECT 1 FROM {table}_rowids AS r "
                "WHERE r.id = fv_vec_q8.id)",
                [kind, *chunk],
            )
            values = ", ".join(["(?)"] * len(chunk))
            self._db.execute_write(
                f"WITH v(id) AS (VALUES {values}) "
                "INSERT INTO fv_vec_deletes (kind, id) SELECT ?, v.id FROM v "
                "WHERE NOT EXISTS (SELECT 1 FROM fv_vec_q8 AS q "
                "WHERE q.kind = ? AND q.id = v.id)",
                [*chunk, kind, kind],
            )

    def _compact_delete_log(self, kind: VectorKind) -> None:
        count_row = self._db.execute_sql(
            "SELECT COUNT(*) FROM fv_vec_deletes WHERE kind = ?", (kind,)
        ).fetchone()
        if count_row and int(count_row[0]) > _DELETE_LOG_COMPACT_THRESHOLD:
            # Bump first so no reader can miss the purged deletes
            self._db.execute_write(
                "UPDATE fv_vec_meta SET generation = generation + 1 WHERE kind = ?",
                (kind,),
            )
            self._db.execute_write("DELETE FROM fv_vec_deletes WHERE kind = ?", (kind,))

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

    def _read_vectors_point(
        self, table: str, column: str, event_ids: list[str]
    ) -> dict[str, bytes]:
        """Fetch a small set of vectors by primary key without a vec0 full scan.

        sqlite-vec executes WHERE id IN (...) as a full virtual table scan,
        whereas single-id equality uses the primary key lookup index.
        """
        result: dict[str, bytes] = {}
        for eid in event_ids:
            row = self._db.execute_sql(
                f"SELECT {column} FROM {table} WHERE id = ?", (eid,)
            ).fetchone()
            if row and row[0] is not None:
                result[eid] = bytes(row[0])
        return result

    def _sample_matches(
        self, kind: VectorKind, table: str, column: str, event_ids: list[str]
    ) -> bool:
        """Spot check that cached vectors still equal the vec0 vectors.

        Rowids start over when the tables are recreated, so after a reindex
        this cache did not see they can match even though every vector changed.
        """
        if not event_ids:
            return True
        step = max(1, len(event_ids) // _RECONCILE_SAMPLE_ROWS)
        sample = event_ids[::step][:_RECONCILE_SAMPLE_ROWS]
        raw_by_id = self._read_vectors_point(table, column, sample)
        ph = ",".join("?" * len(sample))
        rows = self._db.execute_sql(
            f"SELECT id, scale, vec FROM fv_vec_q8 WHERE kind = ? AND id IN ({ph})",
            [kind, *sample],
        ).fetchall()
        for event_id, scale, vec in rows:
            raw = raw_by_id.get(str(event_id))
            if raw is None:
                continue
            quantized = quantize_float32_vector(raw, dim=self._dim)
            if quantized is None or len(vec) != self._dim:
                if quantized is None and len(vec) == 0:
                    continue
                return False
            expected = np.frombuffer(quantized[1], dtype=np.int8).astype(np.float32)
            cached = np.frombuffer(vec, dtype=np.int8).astype(np.float32)
            score = float(expected @ cached) * quantized[0] * float(scale)
            if not score >= _RECONCILE_MIN_SCORE:
                return False
        return True

    def _reconcile_locked(self, kind: VectorKind, table: str, column: str) -> None:
        """Bring the cache in line with vec0, rewriting only rows that differ."""
        self._ensure_cache_tables()
        self._db.execute_write(
            "INSERT OR IGNORE INTO fv_vec_meta (kind, generation, backfilled, dim) "
            "VALUES (?, 1, 0, ?)",
            (kind, self._dim),
        )
        generation = self._read_watermarks(kind)[0]
        if generation is None:
            return

        current = dict(
            self._db.execute_sql(f"SELECT id, rowid FROM {table}_rowids").fetchall()
        )
        cached = dict(
            self._db.execute_sql(
                "SELECT id, src FROM fv_vec_q8 WHERE kind = ?", (kind,)
            ).fetchall()
        )

        matching = [eid for eid, src in current.items() if cached.get(eid) == src]
        if self._sample_matches(kind, table, column, matching):
            outdated = [eid for eid, src in current.items() if cached.get(eid) != src]
        else:
            outdated = list(current)

        stale = [eid for eid in cached if eid not in current]
        if stale or outdated:
            logger.info(
                "Reconciling SQLite numpy vector cache for %s "
                "(%d vectors to add, %d to remove)",
                kind,
                len(outdated),
                len(stale),
            )

        self._record_deletes(kind, stale)
        if len(outdated) <= _POINT_LOOKUP_RECONCILE_LIMIT:
            if outdated:
                if self._stop_event.is_set():
                    return
                vectors = self._read_vectors_point(table, column, outdated)
                self._mirror_rows(
                    kind,
                    [
                        (eid, vectors[eid], current[eid])
                        for eid in outdated
                        if eid in vectors
                    ],
                    generation,
                )
        else:
            # Stream vec0 once instead of running repeated WHERE id IN full scans.
            outdated_map = {eid: current[eid] for eid in outdated}
            seen: set[str] = set()
            # Closing the cursor releases its read snapshot when leaving early
            with closing(
                self._db.execute_sql(f"SELECT id, {column} FROM {table}")
            ) as cursor:
                while True:
                    if self._stop_event.is_set():
                        return
                    batch = cursor.fetchmany(_BACKFILL_BATCH_ROWS)
                    if not batch:
                        break
                    batch_rows: list[tuple[str, bytes, int]] = []
                    for row in batch:
                        eid = str(row[0])
                        src = outdated_map.get(eid)
                        if src is None or row[1] is None:
                            continue
                        seen.add(eid)
                        batch_rows.append((eid, bytes(row[1]), src))
                    if batch_rows:
                        self._mirror_rows(kind, batch_rows, generation)
                    if len(seen) == len(outdated_map):
                        break

        if self._stop_event.is_set():
            return

        # Stays flagged if anything asked for another reconcile meanwhile
        self._db.execute_write(
            "UPDATE fv_vec_meta SET backfilled = 1, dim = ? "
            "WHERE kind = ? AND generation = ?",
            (self._dim, kind, generation),
        )
        self._compact_delete_log(kind)

    def _full_load_locked(
        self,
        kind: VectorKind,
        state: _KindState,
        gen: int,
        max_q8_seq: int,
        max_del_seq: int,
    ) -> None:
        # Release the previous matrix before allocating the replacement to avoid 2x RAM.
        state.clear()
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

    def _remove_locked(self, state: _KindState, event_id: str) -> None:
        assert state.mat is not None and state.scales is not None
        pos = state.id_to_pos.pop(event_id, None)
        if pos is None:
            return
        last_pos = state.count - 1
        if pos != last_pos:
            moved_id = state.ids[last_pos]
            state.mat[pos] = state.mat[last_pos]
            state.scales[pos] = state.scales[last_pos]
            state.ids[pos] = moved_id
            state.id_to_pos[moved_id] = pos
        state.ids.pop()
        state.count -= 1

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
            del_cursor = self._db.execute_sql(
                "SELECT seq, id FROM fv_vec_deletes "
                "WHERE kind = ? AND seq > ? AND seq <= ? ORDER BY seq ASC",
                (kind, state.last_del_seq, max_del_seq),
            )
            while True:
                del_rows = del_cursor.fetchmany(_LOAD_BATCH_ROWS)
                if not del_rows:
                    break
                for _, event_id in del_rows:
                    self._remove_locked(state, str(event_id))
            state.last_del_seq = max_del_seq

        if max_q8_seq > state.last_q8_seq:
            upsert_cursor = self._db.execute_sql(
                "SELECT seq, id, scale, vec FROM fv_vec_q8 "
                "WHERE kind = ? AND seq > ? AND seq <= ? ORDER BY seq ASC",
                (kind, state.last_q8_seq, max_q8_seq),
            )
            while True:
                upsert_rows = upsert_cursor.fetchmany(_LOAD_BATCH_ROWS)
                if not upsert_rows:
                    break
                for _, event_id, scale, blob in upsert_rows:
                    eid = str(event_id)
                    if blob is None or len(blob) != self._dim:
                        self._remove_locked(state, eid)
                        continue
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
    ) -> bool:
        """Sync the loaded matrix, or return False if the cache is not usable."""
        # the write queue may be stopped already, and waiting on it would hang
        if self._stop_event.is_set():
            return False

        if not self._retry_flag(kind):
            return False

        try:
            gen, backfilled, max_q8_seq, max_del_seq = self._read_watermarks(kind)
        except _DB_ERRORS:
            gen, backfilled, max_q8_seq, max_del_seq = None, 0, 0, 0

        if gen is None or backfilled == 0:
            self._reconcile_locked(kind, table, column)
            gen, backfilled, max_q8_seq, max_del_seq = self._read_watermarks(kind)
            if gen is None or backfilled == 0:
                logger.debug("Vector cache for %s changed while reconciling", kind)
                return False

        if not state.loaded or state.generation != gen:
            self._full_load_locked(kind, state, gen, max_q8_seq, max_del_seq)
        elif max_del_seq > state.last_del_seq or max_q8_seq > state.last_q8_seq:
            self._apply_deltas_locked(kind, state, max_q8_seq, max_del_seq)
        return True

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
        except _DB_ERRORS:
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
                and kind not in self._unflagged
                and len(unique_ids) <= _SMALL_FILTER_DIRECT_LIMIT
            ):
                try:
                    direct = self._direct_search_q8(kind, unique_ids, q_unit, k)
                except MemoryError:
                    logger.warning(
                        "Not enough memory for a filtered SQLite numpy vector "
                        "search for %s",
                        kind,
                    )
                    direct = None
                if direct is not None:
                    return direct

        state = self._states[kind]
        try:
            with state.lock:
                if not self._ensure_synced_locked(kind, table, column, state):
                    return None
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
        except _SEARCH_ERRORS:
            with state.lock:
                state.clear()
            logger.exception(
                "SQLite numpy vector search failed for %s, falling back to vec0",
                kind,
            )
            return None
