"""Database migrations, vacuum, and WAL checkpoint maintenance."""

import datetime
import logging
import os
import shutil
from dataclasses import dataclass

from peewee_migrate import Router
from playhouse.sqlite_ext import SqliteExtDatabase

from frigate.config.database import DatabaseConfig, SqliteVacuumConfig
from frigate.const import CONFIG_DIR
from frigate.db.factory import create_migration_database

logger = logging.getLogger(__name__)

__all__ = [
    "VacuumDecision",
    "checkpoint_wal_if_needed",
    "run_migrations",
    "vacuum_if_needed",
]

VACUUM_STATE_FILE = ".vacuum"


def run_migrations(cfg: DatabaseConfig) -> None:
    """Apply pending schema migrations, backing up the database first.

    Args:
        cfg: Database configuration
    """
    migrate_db = create_migration_database(cfg)

    try:
        del logging.getLogger("peewee_migrate").handlers[:]
        router = Router(migrate_db)

        if len(router.diff) > 0:
            logger.info("Making backup of DB before migrations...")
            shutil.copyfile(cfg.path, cfg.path.replace("frigate.db", "backup.db"))

        router.run()
    finally:
        migrate_db.close()


@dataclass
class VacuumDecision:
    """Outcome of a vacuum check, and why it went that way."""

    ran: bool
    reason: str
    freelist_ratio: float | None = None


def _read_last_vacuum(state_path: str) -> float | None:
    """Return the last vacuum timestamp, 0 if unreadable, None if never run."""
    if not os.path.exists(state_path):
        return None

    try:
        with open(state_path) as f:
            return round(float(f.readline()))
    except (OSError, ValueError):
        return 0


def _freelist_ratio(db: SqliteExtDatabase) -> float:
    """Return the fraction of database pages that are on the freelist."""
    freelist_count = db.execute_sql("PRAGMA freelist_count").fetchone()[0]
    page_count = db.execute_sql("PRAGMA page_count").fetchone()[0]

    if not page_count:
        return 0.0

    return float(freelist_count) / float(page_count)


def vacuum_if_needed(
    db: SqliteExtDatabase,
    cfg: SqliteVacuumConfig,
    now: datetime.datetime | None = None,
    config_dir: str = CONFIG_DIR,
) -> VacuumDecision:
    """Run VACUUM when it is due, worthwhile, and safe for the disk.

    The checks run in order: enabled, interval since the last run, freelist
    ratio, then free disk space. The state file is only updated once VACUUM
    has actually run, so a skipped check is retried on the next startup.

    Args:
        db: A synchronous connection to the database
        cfg: Vacuum configuration
        now: Current time, defaults to datetime.datetime.now()
        config_dir: Directory holding the .vacuum state file

    Returns:
        Whether VACUUM ran and why
    """
    if not cfg.enabled:
        logger.debug("Skipping database vacuum, disabled in config")
        return VacuumDecision(ran=False, reason="disabled")

    if now is None:
        now = datetime.datetime.now()

    state_path = os.path.join(config_dir, VACUUM_STATE_FILE)
    last_vacuum = _read_last_vacuum(state_path)

    if (
        last_vacuum is not None
        and last_vacuum
        >= (now - datetime.timedelta(days=cfg.interval_days)).timestamp()
    ):
        logger.debug("Skipping database vacuum, last run is within the interval")
        return VacuumDecision(ran=False, reason="interval")

    freelist_ratio = _freelist_ratio(db)

    if cfg.min_freelist_ratio > 0 and freelist_ratio < cfg.min_freelist_ratio:
        logger.info(
            "Skipping database vacuum, free page ratio %.3f is below %.3f",
            freelist_ratio,
            cfg.min_freelist_ratio,
        )
        return VacuumDecision(
            ran=False, reason="freelist", freelist_ratio=freelist_ratio
        )

    db_path = str(db.database)

    if cfg.require_free_disk_ratio > 0 and os.path.exists(db_path):
        db_size = os.path.getsize(db_path)
        db_dir = os.path.dirname(os.path.abspath(db_path))
        free_bytes = shutil.disk_usage(db_dir).free
        required_bytes = db_size * cfg.require_free_disk_ratio

        if free_bytes < required_bytes:
            logger.warning(
                "Skipping database vacuum, %d bytes free but %d bytes required",
                free_bytes,
                int(required_bytes),
            )
            return VacuumDecision(
                ran=False, reason="disk_space", freelist_ratio=freelist_ratio
            )

    logger.info("Running database vacuum")
    db.execute_sql("VACUUM;")

    try:
        with open(state_path, "w") as f:
            f.write(str(now.timestamp()))
    except PermissionError:
        logger.error("Unable to write to %s to save DB state", config_dir)

    return VacuumDecision(ran=True, reason="vacuumed", freelist_ratio=freelist_ratio)


def checkpoint_wal_if_needed(cfg: DatabaseConfig, max_wal_mb: int) -> bool:
    """Truncate the WAL when it has grown past a size limit.

    SQLite checkpoints the WAL automatically, but sustained write activity can
    keep a checkpoint from ever finishing, which lets the WAL grow unbounded.

    Args:
        cfg: Database configuration
        max_wal_mb: WAL size in megabytes above which to checkpoint

    Returns:
        True if a checkpoint was run
    """
    wal_path = f"{cfg.path}-wal"

    try:
        wal_size = os.stat(wal_path).st_size
    except FileNotFoundError:
        logger.debug("Skipping WAL checkpoint, %s does not exist", wal_path)
        return False

    if wal_size / (1024 * 1024) <= max_wal_mb:
        return False

    logger.debug("Truncating WAL of %d bytes", wal_size)
    db = create_migration_database(cfg)

    try:
        db.execute_sql("PRAGMA wal_checkpoint(TRUNCATE);")
    finally:
        db.close()

    return True
