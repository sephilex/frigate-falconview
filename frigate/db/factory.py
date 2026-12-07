"""Single place where Frigate opens its database connections."""

import logging
from enum import Enum
from typing import TYPE_CHECKING, TypeAlias

from peewee import Database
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
    "create_database",
    "create_migration_database",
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
        role: What the connection is used for
        timeout: Busy timeout in seconds on SQLite, or how long to wait for a
            free pooled connection on PostgreSQL, defaults to
            DEFAULT_TIMEOUT_SECONDS
        vectors: Whether to load the sqlite-vec extension on connect, pgvector
            is always available on PostgreSQL

    Returns:
        An unconnected database, ready to be bound to models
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
    )


def create_migration_database(cfg: DatabaseConfig) -> Database:
    """Open a plain synchronous connection for migrations and maintenance.

    Args:
        cfg: Database configuration

    Returns:
        A database that runs statements directly on the calling thread, a
        SqliteExtDatabase or a FrigatePostgresDatabase
    """
    if is_postgres(cfg):
        return _create_postgres_database(cfg, DbRole.MIGRATE, DEFAULT_TIMEOUT_SECONDS)

    logger.debug("Creating %s database at %s", DbRole.MIGRATE.value, cfg.path)
    return SqliteExtDatabase(cfg.path)
