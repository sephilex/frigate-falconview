"""PostgreSQL database used by Frigate, with pgvector backed embeddings."""

import logging
import os
import threading
import weakref
from array import array
from typing import Any

import psycopg2
import psycopg2.extensions
import psycopg2.extras
from peewee import DatabaseError, Insert
from playhouse.db_url import parse as parse_db_url
from playhouse.pool import PooledPostgresqlExtDatabase

from frigate.config.database import PostgresPoolConfig
from frigate.db.fields import PG_CONTEXT_FLAG
from frigate.db.pg_compat import build_replace_conflict_update, install_pg_compat
from frigate.db.url import redact_database_url
from frigate.db.vector.base import VECTOR_TABLES, VectorKind, vector_table

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_POOL_SIZES",
    "EMBEDDING_DIMENSIONS",
    "FrigatePgConnection",
    "FrigatePostgresDatabase",
    "build_session_options",
]

EMBEDDING_DIMENSIONS = 768

# per process pool limits, keyed by DbRole value to avoid importing factory
DEFAULT_POOL_SIZES: dict[str, int] = {
    "main": 48,
    "record": 4,
    "embeddings": 8,
    "migrate": 2,
    "tool": 4,
}

_VECTOR_COLUMNS = frozenset(VECTOR_TABLES.values())


class FrigatePgConnection(psycopg2.extensions.connection):  # type: ignore[misc]
    """psycopg2 connection that remembers whether Frigate initialized it."""

    frigate_initialized: bool = False


class _ThreadSentinel:
    """Lives in a thread local, so it is collected when its thread exits."""

    __slots__ = ("__weakref__",)


def build_session_options(pool: PostgresPoolConfig, extra: str | None = None) -> str:
    """Build the libpq options string applied to every session.

    Args:
        pool: Pool and session configuration
        extra: Options already present in the connection URL

    Returns:
        A string such as -c statement_timeout=30000 -c hnsw.ef_search=128
    """
    options = (
        f"-c statement_timeout={pool.statement_timeout_ms} "
        f"-c hnsw.ef_search={pool.hnsw_ef_search}"
    )

    if extra:
        return f"{extra} {options}"

    return options


def _numeric_to_float(value: str | None, cursor: Any) -> float | None:
    """Return NUMERIC values as float, SQLite returns REAL for SUM and AVG."""
    if value is None:
        return None

    return float(value)


_NUMERIC_AS_FLOAT = psycopg2.extensions.new_type(
    psycopg2.extensions.DECIMAL.values, "FRIGATE_NUMERIC", _numeric_to_float
)


def _json_as_text(value: str) -> str:
    """Leave JSON values as text, JSONField parses them like on SQLite."""
    return value


def _release_thread_connection(
    db_ref: "weakref.ReferenceType[FrigatePostgresDatabase]",
    conn: FrigatePgConnection,
    token: object,
) -> None:
    """Return the connection of a thread that exited without closing it."""
    db = db_ref()

    if db is None or os.getpid() != db._owner_pid:
        return

    with db._pool_lock:
        # the connection may have been closed and checked out again since
        if db._in_use.get(db.conn_key(conn)) is not token:
            return

        db._close(conn)


def _after_fork_in_child(
    db_ref: "weakref.ReferenceType[FrigatePostgresDatabase]",
) -> None:
    db = db_ref()

    if db is not None:
        db._discard_inherited_connections()


class FrigatePostgresDatabase(PooledPostgresqlExtDatabase):
    """Pooled PostgreSQL database that also implements the VectorStore protocol."""

    _state: Any

    def __init__(
        self,
        url: str,
        *,
        role: str,
        pool: PostgresPoolConfig,
        timeout: int | None = None,
        **kwargs: Any,
    ) -> None:
        """Create an unconnected database for a Frigate process.

        Args:
            url: postgres:// or postgresql:// connection URL
            role: The DbRole value the database is opened for
            pool: Pool and session configuration
            timeout: Seconds to wait for a free pooled connection
            **kwargs: Extra connection parameters passed to psycopg2
        """
        install_pg_compat()

        params: dict[str, Any] = parse_db_url(url)
        database = params.pop("database", None)
        params.update(kwargs)
        params["options"] = build_session_options(pool, params.get("options"))
        params.setdefault("application_name", f"frigate-{role}")
        params["connection_factory"] = FrigatePgConnection

        max_connections = pool.max_connections or DEFAULT_POOL_SIZES.get(role, 4)

        self.role = role
        self.redacted_url = redact_database_url(url)
        self._owner_pid = os.getpid()
        self._thread_sentinels = threading.local()
        self._vector_available: bool | None = None

        super().__init__(
            database,
            max_connections=max_connections,
            stale_timeout=pool.stale_timeout,
            timeout=timeout,
            register_hstore=False,
            **params,
        )

        db_ref = weakref.ref(self)
        os.register_at_fork(after_in_child=lambda: _after_fork_in_child(db_ref))

    # connection management

    def get_context_options(self) -> dict[str, Any]:
        """Flag compiled queries as PostgreSQL for the pg_compat hooks."""
        options: dict[str, Any] = super().get_context_options()
        options[PG_CONTEXT_FLAG] = True
        return options

    def _discard_inherited_connections(self) -> None:
        """Forget connections inherited through fork without closing them.

        The child shares the parent's sockets, so closing a connection here
        would end the parent's session. Each inherited socket is pointed at
        /dev/null first, so when the connection object is collected, libpq
        writes its goodbye to /dev/null instead of the parent's session.
        """
        inherited = [c for _, _, c in self._connections]
        inherited.extend(pool_conn.connection for pool_conn in self._in_use.values())

        state_conn = getattr(self._state, "conn", None)
        if state_conn is not None:
            inherited.append(state_conn)

        for conn in inherited:
            self._detach_socket(conn)

        self._connections = []
        self._in_use = {}
        self._pool_lock = threading.RLock()
        self._lock = threading.RLock()
        self._state = type(self._state)()
        self._thread_sentinels = threading.local()
        self._owner_pid = os.getpid()

    @staticmethod
    def _detach_socket(conn: Any) -> None:
        try:
            if conn.closed:
                return

            fd = conn.fileno()
        except (psycopg2.Error, AttributeError):
            return

        devnull = os.open(os.devnull, os.O_RDWR)

        try:
            os.dup2(devnull, fd)
        finally:
            os.close(devnull)

    def _ensure_owner(self) -> None:
        """Drop inherited connections if this process was forked."""
        if os.getpid() != self._owner_pid:
            self._discard_inherited_connections()

    def is_closed(self) -> bool:
        """Report a connection inherited through fork as closed."""
        self._ensure_owner()
        return bool(super().is_closed())

    def connect(self, reuse_if_open: bool = False) -> bool:
        """Check out a pooled connection for the calling thread."""
        self._ensure_owner()
        return bool(super().connect(reuse_if_open))

    def _connect(self) -> FrigatePgConnection:
        conn: FrigatePgConnection = super()._connect()

        # tie the checkout to the thread, so a thread that exits without
        # closing its connection still returns it to the pool
        token = self._in_use.get(self.conn_key(conn))
        sentinel = _ThreadSentinel()
        finalizer = weakref.finalize(
            sentinel, _release_thread_connection, weakref.ref(self), conn, token
        )
        finalizer.atexit = False
        self._thread_sentinels.sentinel = sentinel

        return conn

    def _initialize_connection(self, conn: FrigatePgConnection) -> None:
        """Register type casters once for each new physical connection."""
        super()._initialize_connection(conn)  # type: ignore[misc]

        if getattr(conn, "frigate_initialized", False):
            return

        psycopg2.extensions.register_type(_NUMERIC_AS_FLOAT, conn)
        psycopg2.extras.register_default_json(conn, loads=_json_as_text)
        psycopg2.extras.register_default_jsonb(conn, loads=_json_as_text)
        self._register_vector(conn)
        conn.frigate_initialized = True

    def _register_vector(self, conn: FrigatePgConnection) -> None:
        with conn.cursor() as cursor:
            cursor.execute("SELECT to_regtype('vector') IS NOT NULL")
            row = cursor.fetchone()

        if not row or not row[0]:
            logger.debug("Skipping pgvector registration, the extension is missing")
            return

        from pgvector.psycopg2 import register_vector

        register_vector(conn)

    def pool_stats(self) -> dict[str, int]:
        """Return the number of idle and checked out pooled connections."""
        with self._pool_lock:
            return {"idle": len(self._connections), "in_use": len(self._in_use)}

    def stop(self) -> None:
        """Close every pooled connection, matching SqliteQueueDatabase.stop."""
        self.close_all()

    def execute_write(self, sql: str, params: Any = None) -> None:
        """Run a write synchronously, so that failures are raised here."""
        self.execute_sql(sql, params)

    def conflict_update(self, oc: Any, query: Insert) -> Any:
        """Rewrite INSERT OR REPLACE as an upsert on the primary key."""
        action = oc._action.lower() if oc._action else ""

        if action == "replace":
            return build_replace_conflict_update(query)

        return super().conflict_update(oc, query)

    # vector store

    def _table_exists(self, table: str) -> bool:
        row = self.execute_sql(
            "SELECT to_regclass(%s) IS NOT NULL", (table,)
        ).fetchone()
        return bool(row and row[0])

    def _check_vector_target(self, table: str, column: str) -> None:
        # identifiers are interpolated, so only the known tables are allowed
        if (table, column) not in _VECTOR_COLUMNS:
            raise ValueError(f"Unknown embeddings table {table}.{column}")

    def create_embeddings_tables(self) -> None:
        """Create the embeddings tables and their HNSW cosine indexes."""
        self.execute_write("CREATE EXTENSION IF NOT EXISTS vector")

        for table, column in VECTOR_TABLES.values():
            self.execute_write(
                f'CREATE TABLE IF NOT EXISTS "{table}" ('
                f'"id" TEXT PRIMARY KEY, '
                f'"{column}" vector({EMBEDDING_DIMENSIONS}) NOT NULL)'
            )
            self.execute_write(
                f'CREATE INDEX IF NOT EXISTS "{table}_{column}_hnsw" ON "{table}" '
                f'USING hnsw ("{column}" vector_cosine_ops) '
                "WITH (m = 16, ef_construction = 64)"
            )

    def drop_embeddings_tables(self) -> None:
        """Drop the embeddings tables if they exist."""
        for table, _ in VECTOR_TABLES.values():
            self.execute_write(f'DROP TABLE IF EXISTS "{table}"')

    def upsert_embeddings(
        self, table: str, column: str, embeddings: dict[str, bytes]
    ) -> None:
        """Write embeddings for the given ids, replacing any that exist.

        Args:
            table: The embeddings table
            column: The vector column of the table
            embeddings: Serialized float32 vectors keyed by id
        """
        self._check_vector_target(table, column)

        if not embeddings:
            return

        values: list[str] = []
        params: list[Any] = []

        for event_id, embedding in embeddings.items():
            values.append("(%s, CAST(%s AS real[])::vector)")
            params.extend((event_id, _to_float_list(embedding)))

        self.execute_write(
            f'INSERT INTO "{table}" ("id", "{column}") VALUES {", ".join(values)} '
            f'ON CONFLICT ("id") DO UPDATE SET "{column}" = EXCLUDED."{column}"',
            params,
        )

    def _delete_embeddings(self, table: str, event_ids: list[str]) -> None:
        if not event_ids:
            return

        if not self._table_exists(table):
            logger.debug("Skipping %s cleanup, table does not exist", table)
            return

        # callers treat cleanup as best effort, so log rather than propagate
        try:
            self.execute_write(
                f'DELETE FROM "{table}" WHERE "id" = ANY(%s)', (list(event_ids),)
            )
        except DatabaseError:
            logger.exception("Failed to delete embeddings from %s", table)

    def delete_embeddings_thumbnail(self, event_ids: list[str]) -> None:
        """Delete thumbnail embeddings for the given event ids."""
        self._delete_embeddings(vector_table("thumbnail")[0], event_ids)

    def delete_embeddings_description(self, event_ids: list[str]) -> None:
        """Delete description embeddings for the given event ids."""
        self._delete_embeddings(vector_table("description")[0], event_ids)

    def _vector_source(self, kind: VectorKind) -> tuple[str, str] | None:
        table, column = vector_table(kind)

        if not self._table_exists(table):
            logger.debug("Skipping %s read, table does not exist", table)
            return None

        return table, column

    def get_embedding(self, kind: VectorKind, event_id: str) -> bytes | None:
        """Return the stored embedding for an id as raw float32 bytes."""
        source = self._vector_source(kind)

        if source is None:
            return None

        table, column = source
        # real[] keeps reads independent of the pgvector type caster
        row = self.execute_sql(
            f'SELECT "{column}"::real[] FROM "{table}" WHERE "id" = %s', (event_id,)
        ).fetchone()

        if not row or row[0] is None:
            return None

        return array("f", row[0]).tobytes()

    def search_embeddings(
        self,
        kind: VectorKind,
        query: bytes,
        k: int = 100,
        event_ids: list[str] | None = None,
    ) -> list[tuple[str, float]]:
        """Run a cosine nearest neighbor search against an embeddings table.

        Args:
            kind: Which embedding table to search
            query: The serialized float32 query vector
            k: Maximum number of neighbors to return
            event_ids: Optional ids to restrict the search to

        Returns:
            (id, distance) rows ordered by ascending cosine distance

        Raises:
            ValueError: If k is not a positive integer
        """
        if isinstance(k, bool) or not isinstance(k, int) or k < 1:
            raise ValueError(f"k must be a positive integer, got {k!r}")

        source = self._vector_source(kind)

        if source is None:
            return []

        table, column = source
        params: list[Any] = [_to_float_list(query)]
        sql = (
            f'SELECT "id", "{column}" <=> CAST(%s AS real[])::vector AS distance '
            f'FROM "{table}"'
        )

        # unlike sqlite-vec, the id filter is applied exactly through the
        # primary key, so filtered searches never miss matching rows
        if event_ids:
            sql += ' WHERE "id" = ANY(%s)'
            params.append(list(event_ids))

        sql += " ORDER BY distance LIMIT %s"
        params.append(k)

        rows = self.execute_sql(sql, params).fetchall()
        return [(row[0], float(row[1])) for row in rows]

    def find_embedding_ids_like(
        self, kind: VectorKind, pattern: str
    ) -> list[tuple[str]]:
        """Return the ids matching a LIKE pattern, case insensitive like SQLite."""
        source = self._vector_source(kind)

        if source is None:
            return []

        table, _ = source
        rows = self.execute_sql(
            f'SELECT "id" FROM "{table}" WHERE "id" ILIKE %s', (pattern,)
        ).fetchall()

        return [(row[0],) for row in rows]


def _to_float_list(embedding: bytes) -> list[float]:
    """Decode a serialized float32 vector into floats psycopg2 can adapt."""
    return array("f", embedding).tolist()
