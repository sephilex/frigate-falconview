"""Database migrations, vacuum, and WAL checkpoint maintenance."""

import datetime
import importlib
import logging
import os
import shutil
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING

from peewee_migrate import Router
from playhouse.sqlite_ext import SqliteExtDatabase

from frigate.config.database import (
    DatabaseConfig,
    SqliteImportModeEnum,
    SqliteVacuumConfig,
)
from frigate.const import CONFIG_DIR
from frigate.db.factory import create_migration_database, is_postgres
from frigate.db.url import redact_database_url

if TYPE_CHECKING:
    from frigate.db.postgres import FrigatePostgresDatabase

logger = logging.getLogger(__name__)

__all__ = [
    "SQLITE_IMPORT_MODULE",
    "SqliteImportRequiredError",
    "VacuumDecision",
    "checkpoint_wal_if_needed",
    "guard_sqlite_import",
    "initialize_database",
    "run_migrations",
    "sqlite_database_has_data",
    "vacuum_if_needed",
    "vacuum_if_needed_for_config",
]

VACUUM_STATE_FILE = ".vacuum"

# the P4 data migration tool, run as python3 -m <module>
SQLITE_IMPORT_MODULE = "frigate.db.tools.migrate_sqlite_to_pg"

# tables whose rows mean an SQLite database holds Frigate data worth keeping
_SQLITE_DATA_TABLES = ("event", "recordings", "reviewsegment", "timeline", "user")


class SqliteImportRequiredError(RuntimeError):
    """PostgreSQL is empty while an SQLite database with Frigate data exists."""


def sqlite_database_has_data(path: str) -> bool:
    """Return whether an SQLite file holds rows in any Frigate data table.

    The file is opened read only, and anything that cannot be read is treated
    as holding data so that an unreadable database is never silently skipped.

    Args:
        path: Path to the SQLite database file

    Returns:
        True if the file exists and holds, or may hold, Frigate data
    """
    try:
        if os.path.getsize(path) == 0:
            return False
    except OSError:
        return False

    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return True

    try:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }

        for table in _SQLITE_DATA_TABLES:
            if (
                table in tables
                and conn.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone()
            ):
                return True
    except sqlite3.Error:
        return True
    finally:
        conn.close()

    return False


def _sqlite_import_command(cfg: DatabaseConfig) -> str:
    target = redact_database_url(cfg.url or "")
    return f"python3 -m {SQLITE_IMPORT_MODULE} --source {cfg.path} --target '{target}'"


def guard_sqlite_import(cfg: DatabaseConfig) -> None:
    """Stop an empty PostgreSQL database from hiding existing SQLite data.

    Called before the PostgreSQL schema is created. What happens when the
    SQLite database at cfg.path holds Frigate data depends on sqlite_import:
    prompt raises after logging the migration command, auto runs the import
    tool, and ignore lets Frigate start with an empty database.

    Args:
        cfg: Database configuration

    Raises:
        SqliteImportRequiredError: When the SQLite data has to be imported
            first, or could not be imported automatically
    """
    if cfg.sqlite_import == SqliteImportModeEnum.ignore:
        return

    if not sqlite_database_has_data(cfg.path):
        return

    command = _sqlite_import_command(cfg)

    if cfg.sqlite_import == SqliteImportModeEnum.prompt:
        logger.error(
            "PostgreSQL has no Frigate tables but the SQLite database at %s holds "
            "Frigate data. Stop Frigate and import it with: %s (replace the "
            "redacted password with the real one). To start with an empty "
            "PostgreSQL database instead, set database.sqlite_import to ignore",
            cfg.path,
            command,
        )
        raise SqliteImportRequiredError(
            "Existing SQLite data must be imported before using PostgreSQL"
        )

    try:
        tool = importlib.import_module(SQLITE_IMPORT_MODULE)
    except ImportError:
        logger.error(
            "database.sqlite_import is auto but the SQLite import tool is not "
            "available in this build. Import the data manually with: %s, or set "
            "database.sqlite_import to ignore to start with an empty database",
            command,
        )
        raise SqliteImportRequiredError(
            "Automatic SQLite import is not available in this build"
        ) from None

    logger.info("Importing the SQLite database at %s into PostgreSQL", cfg.path)
    tool.import_sqlite_database(cfg)


def _run_postgres_migrations(cfg: DatabaseConfig) -> None:
    """Create or migrate the PostgreSQL schema."""
    from frigate.db.pg_schema.schema import (
        frigate_tables_exist,
        prepare_postgres_schema,
    )

    migrate_db: FrigatePostgresDatabase = create_migration_database(cfg)  # type: ignore[assignment]

    try:
        create = not frigate_tables_exist(migrate_db)

        if create:
            guard_sqlite_import(cfg)

            # the import tool creates the schema itself
            create = not frigate_tables_exist(migrate_db)

        prepare_postgres_schema(migrate_db, create=create)
    finally:
        migrate_db.close_all()


def run_migrations(cfg: DatabaseConfig) -> None:
    """Apply pending schema migrations, backing up the database first.

    On PostgreSQL the baseline schema is created when the database is empty,
    and the migrations in frigate/db/migrations_pg are applied instead.

    Args:
        cfg: Database configuration

    Raises:
        SqliteImportRequiredError: On PostgreSQL, see guard_sqlite_import
    """
    if is_postgres(cfg):
        _run_postgres_migrations(cfg)
        return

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


def vacuum_if_needed_for_config(cfg: DatabaseConfig) -> VacuumDecision:
    """Open the configured database and run VACUUM when it is due.

    PostgreSQL reclaims space through autovacuum, so nothing runs there.

    Args:
        cfg: Database configuration

    Returns:
        Whether VACUUM ran and why
    """
    if is_postgres(cfg):
        logger.debug("Skipping database vacuum, PostgreSQL uses autovacuum")
        return VacuumDecision(ran=False, reason="postgresql")

    maintenance_db = create_migration_database(cfg)
    assert isinstance(maintenance_db, SqliteExtDatabase)

    try:
        return vacuum_if_needed(maintenance_db, cfg.sqlite.vacuum)
    finally:
        maintenance_db.close()


def initialize_database(cfg: DatabaseConfig) -> None:
    """Migrate the database and run startup maintenance for either engine.

    Args:
        cfg: Database configuration

    Raises:
        SqliteImportRequiredError: On PostgreSQL, see guard_sqlite_import
    """
    run_migrations(cfg)
    vacuum_if_needed_for_config(cfg)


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
    if is_postgres(cfg):
        return False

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
