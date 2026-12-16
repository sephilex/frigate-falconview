"""Helpers for managing per-thread database connections."""

import logging
from typing import Any

from peewee import DatabaseError, InterfaceError
from playhouse.pool import PooledDatabase

logger = logging.getLogger(__name__)


def release_pooled_connection(db: Any) -> None:
    """Return the calling thread's pooled connection to the pool if one is held.

    Background threads that touch a pooled PostgreSQL database keep their
    connection checked out until it is explicitly closed. Non-pooled databases
    (such as SqliteQueueDatabase) share a single connection and must never be
    closed here, so they are ignored.

    Args:
        db: The database instance bound to a model, or any other object
    """
    if not isinstance(db, PooledDatabase):
        return

    pooled_db: Any = db

    try:
        if not pooled_db.is_closed() and not pooled_db.in_transaction():
            pooled_db.close()
    except (DatabaseError, InterfaceError):
        logger.debug("Ignoring error while releasing pooled DB connection")
