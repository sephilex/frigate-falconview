"""Single place where Frigate opens its database connections."""

import logging
from enum import Enum

from playhouse.sqlite_ext import SqliteExtDatabase

from frigate.config.database import DatabaseConfig
from frigate.db.sqlite import FrigateSqliteDatabase, build_sqlite_pragmas

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_TIMEOUT_SECONDS",
    "DbRole",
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


def create_database(
    cfg: DatabaseConfig,
    role: DbRole,
    *,
    timeout: int | None = None,
    vectors: bool = False,
) -> FrigateSqliteDatabase:
    """Open the queue backed Frigate database for a process.

    Args:
        cfg: Database configuration
        role: What the connection is used for
        timeout: Busy timeout in seconds, defaults to DEFAULT_TIMEOUT_SECONDS
        vectors: Whether to load the sqlite-vec extension on connect

    Returns:
        An unconnected database, ready to be bound to models
    """
    if timeout is None:
        timeout = DEFAULT_TIMEOUT_SECONDS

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


def create_migration_database(cfg: DatabaseConfig) -> SqliteExtDatabase:
    """Open a plain synchronous connection for migrations and maintenance.

    Args:
        cfg: Database configuration

    Returns:
        A database that runs statements directly on the calling thread
    """
    logger.debug("Creating %s database at %s", DbRole.MIGRATE.value, cfg.path)
    return SqliteExtDatabase(cfg.path)
