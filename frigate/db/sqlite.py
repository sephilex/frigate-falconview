"""SQLite database used by Frigate, with typed embedding read helpers."""

import logging
import math
from typing import Any

from peewee import DatabaseError, InterfaceError

from frigate.config.database import SqliteConfig
from frigate.db.sqlitevecq import SqliteVecQueueDatabase
from frigate.db.vector.base import VECTOR_TABLES, VectorKind, vector_table
from frigate.db.vector.sqlite_numpy import (
    DEFAULT_IDLE_UNLOAD_SECONDS,
    SqliteNumpyVectorIndex,
)

logger = logging.getLogger(__name__)

# Stay well below SQLite's historical 999 host-parameter ceiling when filtering
# vec0 virtual tables with IN (...).
_SQLITE_FILTER_CHUNK_SIZE = 500

__all__ = ["FrigateSqliteDatabase", "build_sqlite_pragmas"]


def build_sqlite_pragmas(cfg: SqliteConfig) -> dict[str, Any]:
    """Build the connection pragmas applied to every Frigate SQLite connection.

    Args:
        cfg: SQLite tuning configuration

    Returns:
        Pragma names mapped to the values peewee applies on connect
    """
    return {
        "auto_vacuum": "FULL",  # Does not defragment database
        # a negative cache_size is in KiB, matching the historical -512 * 1000
        "cache_size": -cfg.cache_size_mb * 1000,
        # Safe when using WAL https://www.sqlite.org/pragma.html#pragma_synchronous
        "synchronous": "NORMAL",
    }


class FrigateSqliteDatabase(SqliteVecQueueDatabase):
    """Queue backed SQLite database that also implements the vector read API."""

    def __init__(
        self,
        *args: Any,
        vector_index_idle_unload: int = DEFAULT_IDLE_UNLOAD_SECONDS,
        enable_vector_index: bool = True,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._vector_index: SqliteNumpyVectorIndex | None = (
            SqliteNumpyVectorIndex(self, idle_timeout=vector_index_idle_unload)
            if enable_vector_index
            else None
        )

    def stop(self) -> Any:
        """Stop the idle vector index watcher before closing the queue."""
        if self._vector_index is not None:
            self._vector_index.stop()
        return super().stop()

    def create_embeddings_tables(self) -> None:
        """Create vec0 tables and initialize the quantized numpy cache tables."""
        super().create_embeddings_tables()
        if self._vector_index is not None and self.load_vec_extension:
            self._vector_index.on_tables_created()

    def drop_embeddings_tables(self) -> None:
        """Drop vec0 tables and invalidate the quantized numpy vector cache."""
        super().drop_embeddings_tables()
        if self._vector_index is not None:
            self._vector_index.on_tables_dropped()

    def _kind_for_table(self, table: str, column: str) -> VectorKind | None:
        for kind, target in VECTOR_TABLES.items():
            if target == (table, column):
                return kind
        return None

    def delete_embeddings_thumbnail(self, event_ids: list[str]) -> None:
        deleted = self._delete_embeddings("vec_thumbnails", event_ids)
        if deleted and self._vector_index is not None:
            self._vector_index.on_delete("thumbnail", event_ids)

    def delete_embeddings_description(self, event_ids: list[str]) -> None:
        deleted = self._delete_embeddings("vec_descriptions", event_ids)
        if deleted and self._vector_index is not None:
            self._vector_index.on_delete("description", event_ids)

    def _vec_extension_loaded(self) -> bool:
        """Read the flag again, connecting may have turned it off."""
        return self.load_vec_extension

    def _vector_source(self, kind: VectorKind) -> tuple[str, str] | None:
        """Return the table and column for a kind, or None if it can't be read.

        vec0 tables are only created once semantic search has run, and reading
        one without the extension loaded fails, so both are checked up front.
        """
        table, column = vector_table(kind)

        # connecting only ever turns load_vec_extension off, so once it is off
        # there is no need to look the table up
        if not self.load_vec_extension:
            logger.debug("Skipping %s read, sqlite-vec is not loaded", table)
            return None

        # checking the table first opens the connection, which is what decides
        # whether the vec extension actually loaded
        if not self._table_exists(table):
            logger.debug("Skipping %s read, table does not exist", table)
            return None

        if not self._vec_extension_loaded():
            logger.debug("Skipping %s read, sqlite-vec is not loaded", table)
            return None

        return table, column

    def get_embedding(self, kind: VectorKind, event_id: str) -> bytes | None:
        """Return the stored embedding for an id.

        Args:
            kind: Which embedding table to read
            event_id: The id the embedding was stored under

        Returns:
            The raw float32 embedding bytes, or None if there is none
        """
        source = self._vector_source(kind)

        if source is None:
            return None

        table, column = source
        cursor = self.execute_sql(
            f"SELECT {column} FROM {table} WHERE id = ?", [event_id]
        )
        row = cursor.fetchone() if cursor else None

        if not row or row[0] is None:
            return None

        return bytes(row[0])

    def upsert_embeddings(
        self, table: str, column: str, embeddings: dict[str, bytes]
    ) -> None:
        """Write embeddings for the given ids, replacing any that exist.

        Raises:
            ValueError: If table and column are not a known embeddings column,
                they are interpolated into the SQL
        """
        kind = self._kind_for_table(table, column)
        if kind is None:
            raise ValueError(f"Unknown embeddings table {table}.{column}")

        with self.upsert_lock:
            try:
                super().upsert_embeddings(table, column, embeddings)
            except (DatabaseError, InterfaceError):
                # the old rows may be gone without the new ones being written
                if self._vector_index is not None and self.load_vec_extension:
                    self._vector_index.on_write_failed(kind)
                raise
            if self._vector_index is not None and self.load_vec_extension:
                self._vector_index.on_upsert(kind, embeddings)

    def search_embeddings(
        self,
        kind: VectorKind,
        query: bytes,
        k: int = 100,
        event_ids: list[str] | None = None,
    ) -> list[tuple[str, float]]:
        """Run a nearest neighbor search against an embeddings table.

        Args:
            kind: Which embedding table to search
            query: The serialized float32 query vector
            k: Maximum number of neighbors to return
            event_ids: Optional ids to restrict the search to

        Returns:
            (id, distance) rows ordered by ascending distance

        Raises:
            ValueError: If k is not a positive integer
        """
        if isinstance(k, bool) or not isinstance(k, int) or k < 1:
            raise ValueError(f"k must be a positive integer, got {k!r}")

        source = self._vector_source(kind)

        if source is None:
            return []

        table, column = source

        if event_ids is not None and not event_ids:
            return []

        if self._vector_index is not None:
            indexed = self._vector_index.search(kind, query, k=k, event_ids=event_ids)
            if indexed is not None:
                return indexed

        return self._search_embeddings_vec0(table, column, query, k, event_ids)

    @staticmethod
    def _vec0_id_filter(table: str, count: int) -> str:
        """Build an IN filter limited to ids that exist in a vec0 table.

        sqlite-vec 0.1.9 returns no rows at all when the list holds an id that
        is not in the table, so unknown ids are dropped by a subquery.
        """
        placeholders = ",".join("?" * count)
        return (
            f" AND id IN (SELECT id FROM {table}_rowids WHERE id IN ({placeholders}))"
        )

    def _search_embeddings_vec0(
        self,
        table: str,
        column: str,
        query: bytes,
        k: int,
        event_ids: list[str] | None,
    ) -> list[tuple[str, float]]:
        # k is validated above, so it is safe to inline as vec0 expects. The
        # statement has to start with SELECT, SqliteQueueDatabase sends anything
        # else to its writer thread
        base_sql = (
            f"SELECT id, distance FROM {table} WHERE {column} MATCH ? AND k = {k}"
        )

        # the IN clause is the only filter sqlite-vec supports on vec0 tables
        if event_ids is not None:
            if not event_ids:
                return []

            if len(event_ids) > _SQLITE_FILTER_CHUNK_SIZE:
                chunk_k = min(k, 4096)
                chunk_base_sql = (
                    f"SELECT id, distance FROM {table} "
                    f"WHERE {column} MATCH ? AND k = {chunk_k}"
                )
                best_by_id: dict[str, float] = {}

                for start in range(0, len(event_ids), _SQLITE_FILTER_CHUNK_SIZE):
                    chunk = event_ids[start : start + _SQLITE_FILTER_CHUNK_SIZE]
                    chunk_sql = (
                        chunk_base_sql
                        + self._vec0_id_filter(table, len(chunk))
                        + " ORDER BY distance"
                    )
                    rows = self.execute_sql(chunk_sql, [query, *chunk]).fetchall()
                    for row in rows:
                        if row[1] is None:
                            continue
                        dist = float(row[1])
                        if not math.isfinite(dist):
                            continue
                        eid = str(row[0])
                        prev = best_by_id.get(eid)
                        if prev is None or dist < prev:
                            best_by_id[eid] = dist

                ordered = sorted(best_by_id.items(), key=lambda item: item[1])
                return ordered[:k]

            sql_query = (
                base_sql
                + self._vec0_id_filter(table, len(event_ids))
                + " ORDER BY distance"
            )
            parameters: list[Any] = [query, *event_ids]
        else:
            # order by distance DESC is not implemented in sqlite-vec, so cosine
            # distance is returned ascending
            sql_query = base_sql + " ORDER BY distance"
            parameters = [query]

        rows = self.execute_sql(sql_query, parameters).fetchall()

        return [
            (row[0], float(row[1]))
            for row in rows
            if row[1] is not None and math.isfinite(float(row[1]))
        ]

    def find_embedding_ids_like(
        self, kind: VectorKind, pattern: str
    ) -> list[tuple[str]]:
        """Return the ids in an embeddings table matching a LIKE pattern.

        Args:
            kind: Which embedding table to read
            pattern: A SQL LIKE pattern, such as "%name%"

        Returns:
            Matching ids as one-element rows
        """
        source = self._vector_source(kind)

        if source is None:
            return []

        table, _ = source
        rows = self.execute_sql(
            f"SELECT id FROM {table} WHERE id LIKE ?", (pattern,)
        ).fetchall()

        return [(row[0],) for row in rows]
