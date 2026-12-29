"""Single place where Frigate opens its database connections."""

import logging
import sys
from contextlib import AbstractContextManager, nullcontext
from enum import Enum
from typing import TYPE_CHECKING, TypeAlias

from peewee import Database, Proxy
from playhouse.sqlite_ext import SqliteExtDatabase

from frigate.config.database import DatabaseConfig, DatabaseEngineEnum
from frigate.db.sqlite import FrigateSqliteDatabase, build_sqlite_pragmas

if TYPE_CHECKING:
    from frigate.db.postgres import FrigatePostgresDatabase

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_TIMEOUT_SECONDS",
    "DbRole",
    "FrigateDatabase",
    "is_postgres",
    "is_postgres_database",
    "is_query_canceled",
    "create_database",
    "create_migration_database",
    "maintenance_timeout",
]

# the lower bound every process has historically used for its busy timeout
DEFAULT_TIMEOUT_SECONDS = 60


class DbRole(Enum):
    """The process or purpose a database connection is opened for."""

    MAIN = "main"
    RECORD = "record"
    EMBEDDINGS = "embeddings"
    MIGRATE = "migrate"
    TOOL = "tool"


# the database a Frigate process binds its models to
FrigateDatabase: TypeAlias = "FrigateSqliteDatabase | FrigatePostgresDatabase"


def is_postgres(cfg: DatabaseConfig) -> bool:
    """Return whether the configuration selects the PostgreSQL engine."""
    return cfg.engine == DatabaseEngineEnum.postgresql


def _create_postgres_database(
    cfg: DatabaseConfig, role: DbRole, timeout: int | None
) -> "FrigatePostgresDatabase":
    # imported lazily so SQLite installs never load psycopg2
    from frigate.db.postgres import FrigatePostgresDatabase

    assert cfg.url is not None  # enforced by the DatabaseConfig validator
    db = FrigatePostgresDatabase(
        cfg.url, role=role.value, pool=cfg.pool, timeout=timeout
    )
    logger.debug(
        "Creating %s database at %s (max_connections=%s)",
        role.value,
        db.redacted_url,
        db._max_connections,
    )
    return db


def create_database(
    cfg: DatabaseConfig,
    role: DbRole,
    *,
    timeout: int | None = None,
    vectors: bool = False,
) -> FrigateDatabase:
    """Open the Frigate database for a process.

    Args:
        cfg: Database configuration
        role: What the connection is used for, on PostgreSQL it also picks the
            pool size and the session statement timeout
        timeout: Busy timeout in seconds on SQLite, or how long to wait for a
            free pooled connection on PostgreSQL, defaults to
            DEFAULT_TIMEOUT_SECONDS
        vectors: Whether to load the sqlite-vec extension on connect. Ignored
            on PostgreSQL, where embeddings use pgvector whenever the
            extension is installed in the database

    Returns:
        An unconnected SQLite queue database or PostgreSQL pool, ready to be
        bound to models
    """
    if timeout is None:
        timeout = DEFAULT_TIMEOUT_SECONDS

    if is_postgres(cfg):
        return _create_postgres_database(cfg, role, timeout)

    logger.debug(
        "Creating %s database at %s (timeout=%s, vectors=%s)",
        role.value,
        cfg.path,
        timeout,
        vectors,
    )

    return FrigateSqliteDatabase(
        cfg.path,
        pragmas=build_sqlite_pragmas(cfg.sqlite),
        timeout=timeout,
        load_vec_extension=vectors,
        vector_index_idle_unload=cfg.sqlite.vector_index_idle_unload,
    )


def create_migration_database(cfg: DatabaseConfig) -> Database:
    """Open a plain synchronous connection for migrations and maintenance.

    On PostgreSQL the session has no statement timeout, since migrations can
    rewrite large tables. On SQLite the connection waits up to
    DEFAULT_TIMEOUT_SECONDS for locks held by a running Frigate.

    Args:
        cfg: Database configuration

    Returns:
        A database that runs statements directly on the calling thread, a
        SqliteExtDatabase or a FrigatePostgresDatabase
    """
    if is_postgres(cfg):
        migrate_cfg = cfg.model_copy(
            update={"pool": cfg.pool.model_copy(update={"statement_timeout_ms": 0})}
        )
        return _create_postgres_database(
            migrate_cfg, DbRole.MIGRATE, DEFAULT_TIMEOUT_SECONDS
        )

    logger.debug("Creating %s database at %s", DbRole.MIGRATE.value, cfg.path)
    return SqliteExtDatabase(cfg.path, timeout=DEFAULT_TIMEOUT_SECONDS)


def maintenance_timeout(db: Database | None) -> AbstractContextManager[None]:
    """Give background maintenance queries the longer maintenance timeout.

    On PostgreSQL the enclosed queries run with
    database.pool.maintenance_statement_timeout_ms instead of the session
    timeout meant for API requests. They do not share a transaction. SQLite
    has no statement timeout, so nothing changes there.

    Args:
        db: The database the queries run on, usually Model._meta.database
    """
    timeout = getattr(db, "maintenance_timeout", None)

    if timeout is None:
        return nullcontext()

    return timeout()  # type: ignore[no-any-return]


def is_postgres_database(db: object) -> bool:
    """Return whether db is a FrigatePostgresDatabase without importing psycopg2."""
    postgres_mod = sys.modules.get("frigate.db.postgres")
    if postgres_mod is None:
        return False

    target = db.obj if isinstance(db, Proxy) else db
    return isinstance(target, postgres_mod.FrigatePostgresDatabase)


def is_query_canceled(exc: BaseException) -> bool:
    """Return whether exc wraps a PostgreSQL statement timeout or cancel."""
    postgres_mod = sys.modules.get("frigate.db.postgres")
    if postgres_mod is not None:
        return bool(postgres_mod.is_query_canceled(exc))

    try:
        from frigate.db import postgres
    except ImportError:
        return False

    return bool(postgres.is_query_canceled(exc))
