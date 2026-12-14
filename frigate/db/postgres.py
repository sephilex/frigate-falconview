"""PostgreSQL database used by Frigate, with pgvector backed embeddings."""

import logging
import math
import os
import threading
import weakref
from array import array
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

import peewee
import psycopg2
import psycopg2.extensions
import psycopg2.extras
from peewee import (
    DatabaseError,
    DataError,
    Insert,
    IntegrityError,
    InterfaceError,
    InternalError,
    NotSupportedError,
    OperationalError,
    PeeweeException,
    ProgrammingError,
)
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
    "hnsw_index_name",
    "is_query_canceled",
    "parse_db_url",
    "role_statement_timeout_ms",
]

# psycopg2.errors.QueryCanceled inherits from psycopg2.extensions.QueryCanceledError,
# which is absent from peewee's EXCEPTIONS table. Registering it globally covers
# commit(), rollback(), begin(), and connect() alongside execute_sql().
peewee.__exception_wrapper__.exceptions.setdefault(  # type: ignore[attr-defined]
    "QueryCanceledError", OperationalError
)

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

# keyword arguments that configure the peewee pool rather than the libpq
# session, a URL query parameter must never override them
_RESERVED_URL_PARAMS = frozenset(
    {
        "autoconnect",
        "autorollback",
        "connection_factory",
        "field_types",
        "isolation_level",
        "max_connections",
        "operations",
        "register_hstore",
        "server_side_cursors",
        "stale_timeout",
        "thread_safe",
        "timeout",
    }
)


def hnsw_index_name(table: str, column: str) -> str:
    """Return the name of the HNSW index on an embeddings vector column.

    Shared with the SQLite import tool, so both create the same index and an
    imported database never ends up with two HNSW indexes on one column.
    """
    return f"{table}_{column}_hnsw"


def role_statement_timeout_ms(role: str, pool: PostgresPoolConfig) -> int:
    """Return the session statement timeout for a database role.

    Migrations can rewrite large tables, so they run without a timeout. Every
    other role uses the configured timeout, and maintenance work that needs
    longer uses FrigatePostgresDatabase.maintenance_timeout.
    """
    if role == "migrate":
        return 0

    return pool.statement_timeout_ms


def parse_db_url(url: str) -> dict[str, Any]:
    """Parse a postgres:// URL into psycopg2 connection parameters.

    Unlike playhouse.db_url.parse, percent-encoded user names, passwords, and
    database names are decoded, and query parameters stay strings, so a
    numeric password such as 0123 is not turned into the integer 123.

    Args:
        url: postgres:// or postgresql:// connection URL

    Returns:
        Keyword arguments for psycopg2.connect, with the database name under
        "database"

    Raises:
        ValueError: If the URL cannot be parsed
    """
    parts = urlsplit(url)
    params: dict[str, Any] = {}

    if parts.path and parts.path != "/":
        params["database"] = unquote(parts.path[1:])

    userinfo, has_userinfo, hostinfo = parts.netloc.rpartition("@")

    if not has_userinfo:
        hostinfo = parts.netloc

    if userinfo:
        user, has_password, password = userinfo.partition(":")

        if user:
            params["user"] = unquote(user)

        if has_password:
            params["password"] = unquote(password)

    # hostname lowercases the host, which would break unix socket paths
    if hostinfo.startswith("["):
        host = hostinfo[1 : hostinfo.find("]")]
    else:
        host = hostinfo.rpartition(":")[0] if ":" in hostinfo else hostinfo

    if host:
        params["host"] = unquote(host)

    if parts.port:
        params["port"] = parts.port

    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if key in _RESERVED_URL_PARAMS or key == "database":
            logger.warning(
                "Ignoring the %s parameter in database.url, it is not a "
                "PostgreSQL connection option",
                key,
            )
            continue

        params[key] = value

    return params


class FrigatePgConnection(psycopg2.extensions.connection):  # type: ignore[misc]
    """psycopg2 connection that remembers whether Frigate initialized it."""

    frigate_initialized: bool = False


class _ThreadSentinel:
    """Lives in a thread local, so it is collected when its thread exits."""

    __slots__ = ("__weakref__",)


def build_session_options(
    pool: PostgresPoolConfig,
    extra: str | None = None,
    *,
    statement_timeout_ms: int | None = None,
) -> str:
    """Build the libpq options string applied to every session.

    Args:
        pool: Pool and session configuration
        extra: Options already present in the connection URL, appended last
            so that a setting given in the URL overrides the defaults
        statement_timeout_ms: Overrides pool.statement_timeout_ms, see
            role_statement_timeout_ms

    Returns:
        A string such as -c statement_timeout=30000 -c hnsw.ef_search=128
    """
    if statement_timeout_ms is None:
        statement_timeout_ms = pool.statement_timeout_ms

    options = (
        f"-c statement_timeout={statement_timeout_ms} "
        f"-c hnsw.ef_search={pool.hnsw_ef_search}"
    )

    if extra:
        return f"{options} {extra}"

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


def _before_fork(db_ref: "weakref.ReferenceType[FrigatePostgresDatabase]") -> None:
    db = db_ref()

    if db is not None:
        db._acquire_fork_locks()


def _after_fork_in_parent(
    db_ref: "weakref.ReferenceType[FrigatePostgresDatabase]",
) -> None:
    db = db_ref()

    if db is not None:
        db._release_fork_locks()


def _after_fork_in_child(
    db_ref: "weakref.ReferenceType[FrigatePostgresDatabase]",
) -> None:
    db = db_ref()

    if db is not None:
        db._discard_inherited_connections()


_MIN_HNSW_EF_SEARCH = 1
_MAX_HNSW_EF_SEARCH = 1000

# Defense-in-depth for any multi-hop psycopg2.Error subclass whose immediate
# base is not registered in peewee's single-hop ExceptionWrapper lookup.
_PSYCOPG2_ERROR_MAP: tuple[tuple[type[BaseException], type[PeeweeException]], ...] = (
    (psycopg2.DataError, DataError),
    (psycopg2.IntegrityError, IntegrityError),
    (psycopg2.InternalError, InternalError),
    (psycopg2.NotSupportedError, NotSupportedError),
    (psycopg2.OperationalError, OperationalError),
    (psycopg2.ProgrammingError, ProgrammingError),
    (psycopg2.InterfaceError, InterfaceError),
    (psycopg2.DatabaseError, DatabaseError),
)


def _wrap_psycopg2_error(exc: psycopg2.Error) -> PeeweeException:
    """Translate an unwrapped psycopg2 error to its matching peewee class."""
    for pg_type, peewee_type in _PSYCOPG2_ERROR_MAP:
        if isinstance(exc, pg_type):
            return peewee_type(exc, *exc.args)

    return DatabaseError(exc, *exc.args)


def is_query_canceled(exc: BaseException) -> bool:
    """Return whether an exception wraps a PostgreSQL statement cancel or timeout."""
    for candidate in (exc, getattr(exc, "orig", None), exc.__cause__):
        if isinstance(candidate, psycopg2.extensions.QueryCanceledError):
            return True

    return False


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
        params.update(
            {k: v for k, v in kwargs.items() if k not in _RESERVED_URL_PARAMS}
        )
        params["options"] = build_session_options(
            pool,
            params.get("options"),
            statement_timeout_ms=role_statement_timeout_ms(role, pool),
        )
        params.setdefault("application_name", f"frigate-{role}")
        params["connection_factory"] = FrigatePgConnection

        max_connections = pool.max_connections or DEFAULT_POOL_SIZES.get(role, 4)

        self.role = role
        self.redacted_url = redact_database_url(url)
        self.maintenance_statement_timeout_ms = pool.maintenance_statement_timeout_ms
        self._hnsw_ef_search_lock = threading.Lock()
        self._hnsw_ef_search = self._validate_hnsw_ef_search(pool.hnsw_ef_search)
        self._owner_pid = os.getpid()
        self._thread_sentinels = threading.local()
        self._existing_tables: set[str] = set()
        self._fork_locks_held = False

        super().__init__(
            database,
            max_connections=max_connections,
            stale_timeout=pool.stale_timeout,
            timeout=timeout,
            register_hstore=False,
            **params,
        )

        if hasattr(os, "register_at_fork"):
            db_ref = weakref.ref(self)
            os.register_at_fork(
                before=lambda: _before_fork(db_ref),
                after_in_parent=lambda: _after_fork_in_parent(db_ref),
                after_in_child=lambda: _after_fork_in_child(db_ref),
            )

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
        self._hnsw_ef_search_lock = threading.Lock()
        self._fork_locks_held = False

        # newer peewee pools wait on a condition tied to the pool lock, the
        # inherited one may be held by a thread that does not exist here
        if hasattr(self, "_pool_available"):
            self._pool_available = threading.Condition(self._pool_lock)

        self._state = type(self._state)()
        self._thread_sentinels = threading.local()
        self._owner_pid = os.getpid()

    def _acquire_fork_locks(self) -> None:
        """Hold the pool locks across fork, so the child never inherits a
        pool that another thread was halfway through changing."""
        if os.getpid() != self._owner_pid:
            return

        self._lock.acquire()
        self._pool_lock.acquire()
        self._fork_locks_held = True

    def _release_fork_locks(self) -> None:
        if not self._fork_locks_held:
            return

        self._fork_locks_held = False
        self._pool_lock.release()
        self._lock.release()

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

    @staticmethod
    def _connection_is_broken(conn: Any) -> bool:
        """Return whether a psycopg2 connection can no longer be used."""
        try:
            if conn.closed != 0:
                return True

            return bool(
                conn.get_transaction_status()
                == psycopg2.extensions.TRANSACTION_STATUS_UNKNOWN
            )
        except psycopg2.Error:
            return True

    def _discard_state_connection(self) -> None:
        """Drop the calling thread's connection without returning it to the pool."""
        conn = self._state.conn

        if conn is not None:
            with self._pool_lock:
                self._in_use.pop(self.conn_key(conn), None)

            try:
                conn.close()
            except psycopg2.Error:
                logger.debug("Ignoring an error while closing a broken connection")

        self._state.reset()

    def is_closed(self) -> bool:
        """Report a connection inherited through fork, or a broken one, as closed.

        A broken connection is discarded, so the next query reconnects instead
        of failing on a socket the server already closed.
        """
        self._ensure_owner()

        if super().is_closed():
            return True

        # inside a transaction the failure has to surface to the caller, the
        # transaction stack is tied to this connection
        if not self.in_transaction() and self._connection_is_broken(self._state.conn):
            logger.debug("Discarding a broken PostgreSQL connection")
            self._discard_state_connection()
            return True

        return False

    def _is_closed(self, conn: Any) -> bool:
        """Check a pooled connection before it is handed out again."""
        if self._connection_is_broken(conn):
            return True

        try:
            return bool(super()._is_closed(conn))
        except psycopg2.Error:
            return True

    def _can_reuse(self, conn: Any) -> bool:
        """Check a connection that is being returned to the pool."""
        if self._connection_is_broken(conn):
            return False

        try:
            return bool(super()._can_reuse(conn))
        except psycopg2.Error:
            return False

    def _execute_sql_wrapped(
        self, sql: str, params: Any = None, *args: Any, **kwargs: Any
    ) -> Any:
        try:
            return super().execute_sql(sql, params, *args, **kwargs)
        except psycopg2.Error as exc:
            raise _wrap_psycopg2_error(exc) from exc

    def execute_sql(
        self, sql: str, params: Any = None, *args: Any, **kwargs: Any
    ) -> Any:
        """Run a statement, reconnecting once if the connection was lost.

        A connection the server closed, for example after a restart or an
        idle timeout on a proxy, only reports the failure on its next query.
        Outside a transaction that query is retried once on a new connection.
        Inside a transaction the error is raised, since the work done earlier
        in the transaction is gone.
        """
        try:
            return self._execute_sql_wrapped(sql, params, *args, **kwargs)
        except (OperationalError, InterfaceError):
            conn = self._state.conn

            if (
                self.in_transaction()
                or conn is None
                or not self._connection_is_broken(conn)
            ):
                raise

            logger.warning("Lost the PostgreSQL connection, reconnecting")
            self._discard_state_connection()

        return self._execute_sql_wrapped(sql, params, *args, **kwargs)

    @contextmanager
    def maintenance_timeout(self, timeout_ms: int | None = None) -> Iterator[None]:
        """Run the enclosed queries in a transaction with a longer timeout.

        Maintenance threads delete and scan far more rows than API requests,
        so they would hit the session statement timeout. SET LOCAL only lasts
        until the transaction ends, so the pooled connection keeps its
        session timeout afterwards.

        Args:
            timeout_ms: Statement timeout in milliseconds, defaults to
                database.pool.maintenance_statement_timeout_ms, 0 disables it
        """
        if timeout_ms is None:
            timeout_ms = self.maintenance_statement_timeout_ms

        with self.atomic():
            self.execute_sql(
                "SELECT set_config('statement_timeout', %s, true)",
                (str(int(timeout_ms)),),
            )
            yield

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
        # embeddings tables are only dropped through drop_embeddings_tables,
        # so once a table is found it is not looked up on every read again
        if table in self._existing_tables:
            return True

        row = self.execute_sql(
            "SELECT to_regclass(%s) IS NOT NULL", (table,)
        ).fetchone()
        exists = bool(row and row[0])

        if exists:
            self._existing_tables.add(table)

        return exists

    def _check_vector_target(self, table: str, column: str) -> None:
        # identifiers are interpolated, so only the known tables are allowed
        if (table, column) not in _VECTOR_COLUMNS:
            raise ValueError(f"Unknown embeddings table {table}.{column}")

    def _vector_type_available(self) -> bool:
        row = self.execute_sql("SELECT to_regtype('vector') IS NOT NULL").fetchone()
        return bool(row and row[0])

    def create_embeddings_tables(self) -> None:
        """Create the embeddings tables and their HNSW cosine indexes.

        When pgvector is missing and the role may not create it, a warning is
        logged and nothing is created, so the embeddings process keeps
        running with semantic search unavailable instead of restarting.
        """
        if not self._vector_type_available():
            try:
                self.execute_write("CREATE EXTENSION IF NOT EXISTS vector")
            except DatabaseError:
                logger.warning(
                    "The pgvector extension is not installed and could not be "
                    "created, semantic search is unavailable until a superuser "
                    "runs CREATE EXTENSION vector in this database"
                )
                return

        for table, column in VECTOR_TABLES.values():
            self.execute_write(
                f'CREATE TABLE IF NOT EXISTS "{table}" ('
                f'"id" TEXT PRIMARY KEY, '
                f'"{column}" vector({EMBEDDING_DIMENSIONS}) NOT NULL)'
            )
            self.execute_write(
                f'CREATE INDEX IF NOT EXISTS "{hnsw_index_name(table, column)}" '
                f'ON "{table}" USING hnsw ("{column}" vector_cosine_ops) '
                "WITH (m = 16, ef_construction = 64)"
            )

    def drop_embeddings_tables(self) -> None:
        """Drop the embeddings tables if they exist."""
        self._existing_tables.clear()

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

    @staticmethod
    def _validate_hnsw_ef_search(value: int) -> int:
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not (_MIN_HNSW_EF_SEARCH <= value <= _MAX_HNSW_EF_SEARCH)
        ):
            raise ValueError(
                f"hnsw_ef_search must be an integer between "
                f"{_MIN_HNSW_EF_SEARCH} and {_MAX_HNSW_EF_SEARCH}, got {value!r}"
            )
        return int(value)

    @property
    def hnsw_ef_search(self) -> int:
        """Return the HNSW ef_search parameter applied to vector index scans."""
        with self._hnsw_ef_search_lock:
            return self._hnsw_ef_search

    def set_hnsw_ef_search(self, value: int) -> None:
        """Update the HNSW ef_search parameter for subsequent vector searches."""
        validated = self._validate_hnsw_ef_search(value)
        with self._hnsw_ef_search_lock:
            self._hnsw_ef_search = validated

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
        distance = f'"{column}" <=> CAST(%s AS real[])::vector'
        params: list[Any] = [_to_float_list(query)]

        if event_ids is None:
            sql = (
                f'SELECT "id", {distance} AS distance FROM "{table}" '
                "ORDER BY distance LIMIT %s"
            )
            params.append(k)
            ef_search = self._validate_hnsw_ef_search(self.hnsw_ef_search)
            with self.atomic():
                # Apply the current GUC value locally to this transaction so
                # pooled connections pick up config changes immediately.
                self.execute_sql(f"SET LOCAL hnsw.ef_search = {ef_search}")
                rows = self.execute_sql(sql, params).fetchall()
        else:
            # an empty filter matches nothing, rather than every row
            if not event_ids:
                return []

            # the materialized CTE keeps the planner from answering through
            # the approximate HNSW index and filtering afterwards, which can
            # drop matching rows, so filtered searches are exact
            sql = (
                f'WITH candidates AS MATERIALIZED (SELECT "id", {distance} AS dist '
                f'FROM "{table}" WHERE "id" = ANY(%s)) '
                'SELECT "id", dist FROM candidates ORDER BY dist ASC LIMIT %s'
            )
            params.append(list(event_ids))
            params.append(k)
            rows = self.execute_sql(sql, params).fetchall()

        # a zero vector has no cosine distance, pgvector returns NaN for it
        return [
            (row[0], float(row[1]))
            for row in rows
            if row[1] is not None and math.isfinite(float(row[1]))
        ]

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
