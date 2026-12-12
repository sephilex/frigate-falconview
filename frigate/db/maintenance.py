"""Database migrations, vacuum, and WAL checkpoint maintenance."""

import datetime
import importlib
import logging
import os
import shlex
import shutil
import sqlite3
import sys
import tempfile
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import quote

import peewee
from peewee import Database, DatabaseError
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
    "read_last_vacuum_at",
    "resume_incomplete_import",
    "run_migrations",
    "sqlite_database_has_data",
    "vacuum_if_needed",
    "vacuum_if_needed_for_config",
]

VACUUM_STATE_FILE = ".vacuum"

# the P4 data migration tool, run as python3 -m <module>
SQLITE_IMPORT_MODULE = "frigate.db.tools.migrate_sqlite_to_pg"

# tables whose rows mean an SQLite database holds Frigate data worth keeping
_SQLITE_DATA_TABLES = (
    "event",
    "export",
    "exportcase",
    "previews",
    "recordings",
    "regions",
    "reviewsegment",
    "timeline",
    "trigger",
    "user",
    "userreviewstatus",
)

# PRAGMA auto_vacuum value for FULL
_AUTO_VACUUM_FULL = 1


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

    # a ? or # in the path would otherwise end the file name in the URI
    uri = f"file:{quote(os.path.abspath(path))}?mode=ro"

    try:
        conn = sqlite3.connect(uri, uri=True)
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
    return (
        f"python3 -m {SQLITE_IMPORT_MODULE} --source {shlex.quote(cfg.path)} "
        f"--target {shlex.quote(target)}"
    )


def _run_sqlite_import_tool(cfg: DatabaseConfig, command: str) -> None:
    """Import the SQLite database with the P4 tool, which resumes where it stopped."""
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

    _run_sqlite_import_tool(cfg, command)


def resume_incomplete_import(cfg: DatabaseConfig) -> None:
    """Handle a SQLite import that stopped before it finished.

    The Frigate tables exist by then, so without this check Frigate would
    start on a partial copy of the data. What happens depends on
    sqlite_import: auto resumes the import, prompt raises after logging the
    command that resumes it, and ignore starts with the partial data.

    Args:
        cfg: Database configuration

    Raises:
        SqliteImportRequiredError: When the import has to be finished first
    """
    command = _sqlite_import_command(cfg)

    if cfg.sqlite_import == SqliteImportModeEnum.ignore:
        logger.warning(
            "A SQLite import into PostgreSQL did not finish, starting with the "
            "data imported so far because database.sqlite_import is ignore. "
            "Finish it with: %s",
            command,
        )
        return

    if cfg.sqlite_import == SqliteImportModeEnum.prompt:
        logger.error(
            "A SQLite import into PostgreSQL did not finish. Stop Frigate and "
            "resume it with: %s (replace the redacted password with the real "
            "one). To start with the data imported so far instead, set "
            "database.sqlite_import to ignore",
            command,
        )
        raise SqliteImportRequiredError(
            "An interrupted SQLite import must be finished before using PostgreSQL"
        )

    logger.info("Resuming an interrupted SQLite import into PostgreSQL")
    _run_sqlite_import_tool(cfg, command)


def _run_postgres_migrations(cfg: DatabaseConfig) -> None:
    """Create or migrate the PostgreSQL schema.

    The checks and the schema changes run under schema_lock, so instances
    starting together do not both create the schema. The lock and the
    connection are released while SQLite data is imported, which can take a
    long time and runs on the import tool's own connections.
    """
    from frigate.db.pg_schema.schema import (
        frigate_tables_exist,
        import_incomplete,
        prepare_postgres_schema,
        schema_lock,
    )

    migrate_db: FrigatePostgresDatabase = create_migration_database(cfg)  # type: ignore[assignment]

    try:
        with schema_lock(migrate_db):
            create = not frigate_tables_exist(migrate_db)
            resume = not create and import_incomplete(migrate_db)

        if create or resume:
            migrate_db.close_all()

            if resume:
                resume_incomplete_import(cfg)
            else:
                guard_sqlite_import(cfg)

        with schema_lock(migrate_db):
            # checked again, the import tool or another instance may have
            # created the schema in the meantime
            create = not frigate_tables_exist(migrate_db)
            prepare_postgres_schema(migrate_db, create=create)
    finally:
        migrate_db.close_all()


def _sqlite_backup_path(path: str) -> str:
    """Return where the pre-migration backup of an SQLite database goes."""
    directory, name = os.path.split(os.path.abspath(path))

    if name == "frigate.db":
        return os.path.join(directory, "backup.db")

    stem, ext = os.path.splitext(name)
    return os.path.join(directory, f"{stem}.backup{ext or '.db'}")


def _backup_sqlite_database(db: Database, backup_path: str) -> None:
    """Copy a consistent snapshot of the database, including its WAL.

    Copying the file alone would miss the changes still in the WAL. The copy
    is written next to the backup and moved into place once complete.
    """
    tmp_path = f"{backup_path}.tmp"

    if os.path.exists(tmp_path):
        os.remove(tmp_path)

    source = db.connection()
    driver = sys.modules.get(type(source).__module__)
    connect = (
        getattr(driver, "connect", None) or getattr(peewee, "sqlite3", sqlite3).connect
    )
    dest = connect(tmp_path)

    try:
        source.backup(dest)
    finally:
        dest.close()

    os.replace(tmp_path, backup_path)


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
            _backup_sqlite_database(migrate_db, _sqlite_backup_path(cfg.path))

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


def read_last_vacuum_at(config_dir: str = CONFIG_DIR) -> float | None:
    """Return when VACUUM last ran on the SQLite database.

    Args:
        config_dir: Directory holding the .vacuum state file

    Returns:
        The UTC timestamp, None if it never ran or the state file is unreadable
    """
    last_vacuum = _read_last_vacuum(os.path.join(config_dir, VACUUM_STATE_FILE))
    return float(last_vacuum) if last_vacuum else None


def _freelist_ratio(db: SqliteExtDatabase) -> float:
    """Return the fraction of database pages that are on the freelist."""
    freelist_count = db.execute_sql("PRAGMA freelist_count").fetchone()[0]
    page_count = db.execute_sql("PRAGMA page_count").fetchone()[0]

    if not page_count:
        return 0.0

    return float(freelist_count) / float(page_count)


def _auto_vacuum_mode(db: SqliteExtDatabase) -> int:
    row = db.execute_sql("PRAGMA auto_vacuum").fetchone()
    return int(row[0]) if row else 0


def _sqlite_temp_dir() -> str:
    """Return the directory SQLite writes the temporary VACUUM copy to."""
    for var in ("SQLITE_TMPDIR", "TMPDIR"):
        path = os.environ.get(var)

        if path and os.path.isdir(path):
            return path

    return tempfile.gettempdir()


def _vacuum_disk_shortfall(db_path: str, ratio: float) -> tuple[int, int] | None:
    """Check there is room for the copies VACUUM writes.

    VACUUM builds the new database in the SQLite temporary directory and then
    writes it back through the WAL next to the database, so both places need
    room for a full copy, twice as much when they share a filesystem.

    Returns:
        (free bytes, required bytes) for the first location that is short,
        or None when there is enough space
    """
    db_size = os.path.getsize(db_path)
    wal_path = f"{db_path}-wal"

    if os.path.exists(wal_path):
        db_size += os.path.getsize(wal_path)

    required = db_size * ratio
    db_dir = os.path.dirname(os.path.abspath(db_path))
    temp_dir = _sqlite_temp_dir()

    try:
        same_fs = os.stat(db_dir).st_dev == os.stat(temp_dir).st_dev
    except OSError:
        same_fs = False

    if same_fs:
        checks = [(db_dir, required * 2)]
    else:
        checks = [(db_dir, required), (temp_dir, required)]

    for directory, needed in checks:
        free = shutil.disk_usage(directory).free

        if free < needed:
            return free, int(needed)

    return None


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

    With auto_vacuum FULL, which Frigate sets, free pages are released on
    every commit, so the freelist ratio stays near zero and says nothing about
    fragmentation. The ratio check is skipped then, and VACUUM runs once per
    interval to defragment the file.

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
    auto_vacuum_full = _auto_vacuum_mode(db) == _AUTO_VACUUM_FULL

    if (
        not auto_vacuum_full
        and cfg.min_freelist_ratio > 0
        and freelist_ratio < cfg.min_freelist_ratio
    ):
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
        shortfall = _vacuum_disk_shortfall(db_path, cfg.require_free_disk_ratio)

        if shortfall is not None:
            logger.warning(
                "Skipping database vacuum, %d bytes free but %d bytes required",
                shortfall[0],
                shortfall[1],
            )
            return VacuumDecision(
                ran=False, reason="disk_space", freelist_ratio=freelist_ratio
            )

    logger.info("Running database vacuum")

    # a failed VACUUM leaves the database as it was, so it is retried on the
    # next startup rather than stopping this one
    try:
        db.execute_sql("VACUUM;")
    except (DatabaseError, sqlite3.Error):
        logger.exception("Database vacuum failed")
        return VacuumDecision(ran=False, reason="error", freelist_ratio=freelist_ratio)

    try:
        with open(state_path, "w") as f:
            f.write(str(now.timestamp()))
    except OSError:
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
        row = db.execute_sql("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()
    except (DatabaseError, sqlite3.Error):
        logger.warning("Unable to checkpoint the WAL of %s", cfg.path, exc_info=True)
        return False
    finally:
        db.close()

    busy = row[0] if row else 1

    if busy != 0:
        logger.warning(
            "WAL checkpoint of %s did not finish, the database is busy", cfg.path
        )
        return False

    return True
