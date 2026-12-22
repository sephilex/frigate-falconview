"""Create and migrate the Frigate schema on PostgreSQL."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cached_property
from importlib import resources
from pathlib import Path

import peewee
from peewee import Database, DatabaseError
from peewee_migrate import Migrator, Router

import frigate.db.migrations_pg

logger = logging.getLogger(__name__)

__all__ = [
    "BASELINE_MIGRATIONS",
    "FALCONVIEW_MIGRATIONS",
    "FRIGATE_TABLES",
    "IMPORT_SENTINEL",
    "LZ4_COLUMNS",
    "MIGRATIONS_PG_DIR",
    "SCHEMA_ADVISORY_LOCK_KEY",
    "SQLITE_ONLY_MIGRATIONS",
    "apply_functions",
    "apply_lz4_compression",
    "check_collation",
    "ensure_vector_extension",
    "frigate_tables_exist",
    "import_incomplete",
    "initialize_schema",
    "prepare_postgres_schema",
    "run_pg_migrations",
    "schema_lock",
    "stamp_baseline",
]

# upstream SQLite migrations whose final schema baseline.sql reproduces
BASELINE_MIGRATIONS: tuple[str, ...] = (
    "001_create_events_table",
    "002_add_clip_snapshot",
    "003_create_recordings_table",
    "004_add_bbox_region_area",
    "005_make_end_time_nullable",
    "006_add_motion_active_objects",
    "007_add_retain_indefinitely",
    "008_add_sub_label",
    "009_add_object_filter_ratio",
    "010_add_plus_image_id",
    "011_update_indexes",
    "012_add_segment_size",
    "013_create_timeline_table",
    "014_event_updates_for_fp",
    "015_event_refactor",
    "016_sublabel_increase",
    "017_update_indexes",
    "018_add_dbfs",
    "019_create_regions_table",
    "020_update_index_recordings",
    "021_create_previews_table",
    "022_create_review_segment_table",
    "023_add_regions",
    "024_create_export_table",
    "025_create_user_table",
    "026_add_notification_tokens",
    "027_create_explore_index",
    "028_optional_event_thumbnail",
    "029_add_user_role",
    "030_create_user_review_status",
    "031_create_trigger_table",
    "032_add_password_changed_at",
    "033_create_export_case_table",
    "034_add_export_case_to_exports",
    "035_add_motion_heatmap",
)

FRIGATE_TABLES: tuple[str, ...] = (
    "event",
    "timeline",
    "regions",
    "recordings",
    "previews",
    "reviewsegment",
    "exportcase",
    "export",
    "user",
    "userreviewstatus",
    "trigger",
    "fv_notify_channel",
    "fv_notify_rule",
    "fv_notify_delivery",
)

# FalconView migrations after the baseline, in the 500+ range so they never
# collide with upstream numbers. Schema-table migrations have a matching file
# in migrations_pg/, while SQLite-only index parity migrations (such as 501)
# are covered on PostgreSQL by baseline.sql and 002_recordings_summary_covering.
FALCONVIEW_MIGRATIONS: tuple[str, ...] = (
    "500_fv_create_notify_tables",
    "501_fv_recordings_summary_covering",
)

# SQLite-only FalconView migrations whose index or tuning effect is already
# covered on PostgreSQL by baseline.sql and earlier PostgreSQL migrations.
SQLITE_ONLY_MIGRATIONS: tuple[str, ...] = ("501_fv_recordings_summary_covering",)

MIGRATIONS_PG_DIR = Path(frigate.db.migrations_pg.__file__).parent

# session advisory lock held while the schema is created or migrated, so two
# Frigate instances starting against one empty database do not both create it
# ("FVSCHEMA" in ASCII, distinct from the SQLite import tool's lock)
SCHEMA_ADVISORY_LOCK_KEY = 0x4656534348454D41

# row the SQLite import tool keeps in frigate_migration_state while an import
# is running, it is marked done once the import finished
IMPORT_SENTINEL = "__migration__"

# large JSON and text columns that benefit from lz4 TOAST compression
LZ4_COLUMNS: tuple[tuple[str, str], ...] = (
    ("event", "zones"),
    ("event", "thumbnail"),
    ("event", "region"),
    ("event", "box"),
    ("event", "data"),
    ("recordings", "motion_heatmap"),
)

# collations that order text by byte value, like SQLite's BINARY collation
_BYTE_ORDER_COLLATIONS = frozenset({"C", "POSIX", "C.UTF-8", "C.utf8", "ucs_basic"})


def _read_sql(name: str) -> str:
    return resources.files("frigate.db.pg_schema").joinpath(name).read_text()


def _execute_script(db: Database, sql: str) -> None:
    """Run a multi statement SQL script on the calling thread's connection.

    The script goes straight to a psycopg2 cursor without parameters, so the
    % characters in function bodies are not treated as placeholders. psycopg2
    errors are raised as the matching peewee DatabaseError subclass, like
    errors from execute_sql.
    """
    conn = db.connection()

    # the wrapper peewee uses in execute_sql, it is not exported by name
    with peewee.__exception_wrapper__:  # type: ignore[attr-defined]
        with conn.cursor() as cursor:
            cursor.execute(sql)


def frigate_tables_exist(db: Database) -> bool:
    """Return whether any Frigate table exists in the current schema."""
    placeholders = ", ".join(["%s"] * len(FRIGATE_TABLES))
    row = db.execute_sql(
        "SELECT count(*) FROM pg_catalog.pg_tables "
        f"WHERE schemaname = current_schema() AND tablename IN ({placeholders})",
        FRIGATE_TABLES,
    ).fetchone()
    return bool(row and row[0])


@contextmanager
def schema_lock(db: Database) -> Iterator[None]:
    """Hold the schema advisory lock on the calling thread's connection.

    The lock is a session lock, so it stays held across the transactions run
    inside the block and is released even if the block fails. Callers should
    check frigate_tables_exist again once the lock is held, since another
    instance may have created the schema while this one waited.
    """
    db.execute_sql("SELECT pg_advisory_lock(%s)", (SCHEMA_ADVISORY_LOCK_KEY,))

    try:
        yield
    finally:
        try:
            db.execute_sql("SELECT pg_advisory_unlock(%s)", (SCHEMA_ADVISORY_LOCK_KEY,))
        except DatabaseError:
            # the session is gone, and with it the lock
            logger.debug("Unable to release the schema lock, the session ended")


def import_incomplete(db: Database) -> bool:
    """Return whether a SQLite import into this database was interrupted."""
    row = db.execute_sql(
        "SELECT to_regclass('frigate_migration_state') IS NOT NULL"
    ).fetchone()

    if not row or not row[0]:
        return False

    row = db.execute_sql(
        'SELECT "status" FROM "frigate_migration_state" WHERE "table_name" = %s',
        (IMPORT_SENTINEL,),
    ).fetchone()
    return bool(row) and row[0] != "done"


def ensure_vector_extension(db: Database) -> bool:
    """Create the pgvector extension if it is missing.

    Returns:
        Whether the vector type is available
    """
    row = db.execute_sql("SELECT to_regtype('vector') IS NOT NULL").fetchone()

    if row and row[0]:
        return True

    try:
        db.execute_sql("CREATE EXTENSION IF NOT EXISTS vector")
    except DatabaseError:
        logger.warning(
            "Unable to create the pgvector extension, semantic search will not "
            "work until a superuser runs CREATE EXTENSION vector in this database"
        )
        return False

    logger.info("Created the pgvector extension")
    return True


def check_collation(db: Database) -> bool:
    """Warn when the database does not sort text by byte value like SQLite.

    Returns:
        Whether the database collation matches SQLite ordering
    """
    row = db.execute_sql(
        "SELECT datcollate FROM pg_catalog.pg_database WHERE datname = current_database()"
    ).fetchone()
    collation = row[0] if row else None

    if collation in _BYTE_ORDER_COLLATIONS:
        return True

    logger.warning(
        "PostgreSQL database collation is %s, text ordering can differ from "
        "SQLite, create the database with --locale=C to avoid this",
        collation,
    )
    return False


def apply_functions(db: Database) -> None:
    """Create or replace the SQLite function shims."""
    _execute_script(db, _read_sql("functions.sql"))


class _PostgresRouter(Router):
    """Router that does not replay the baseline migrations.

    Before running pending migrations, peewee_migrate replays every applied
    one in fake mode to rebuild its model state, reading each from the
    migrations directory. The baseline names recorded by stamp_baseline have
    no file here, since baseline.sql replaces them, so only applied
    migrations that exist in the directory are replayed.
    """

    @cached_property
    def migrator(self) -> Migrator:
        migrator = self.migrator_class(self.database)
        available = set(self.todo)

        for name in self.done:
            if name in available:
                self.run_one(name, migrator)

        return migrator


def _history_router(db: Database) -> Router:
    # peewee_migrate logs every step at info, which is noisy at startup
    del logging.getLogger("peewee_migrate").handlers[:]
    return _PostgresRouter(db, migrate_dir=MIGRATIONS_PG_DIR)


def stamp_baseline(db: Database) -> None:
    """Record migrations 001 to 035 as applied, since baseline.sql covers them.

    Names already recorded, possibly more than once by an older build, are
    left alone, so running this again never adds duplicate rows.
    """
    history = _history_router(db).model
    done = {row.name for row in history.select(history.name)}
    missing = [name for name in dict.fromkeys(BASELINE_MIGRATIONS) if name not in done]

    if missing:
        history.insert_many([{"name": name} for name in missing]).execute()


def _lz4_supported(db: Database) -> bool:
    row = db.execute_sql(
        "SELECT 'lz4' = ANY(enumvals) FROM pg_catalog.pg_settings "
        "WHERE name = 'default_toast_compression'"
    ).fetchone()
    return bool(row and row[0])


def apply_lz4_compression(db: Database) -> bool:
    """Switch the large JSON and text columns to lz4 when the server has it.

    lz4 is optional when PostgreSQL is built, so it is not part of
    baseline.sql. Only values written afterwards are compressed with lz4.

    Returns:
        Whether lz4 was applied
    """
    if not _lz4_supported(db):
        logger.debug("PostgreSQL was built without lz4, keeping pglz compression")
        return False

    try:
        with db.atomic():
            for table, column in LZ4_COLUMNS:
                db.execute_sql(
                    f'ALTER TABLE "{table}" ALTER COLUMN "{column}" SET COMPRESSION lz4'
                )
    except DatabaseError:
        # FeatureNotSupported when the server cannot use lz4 after all
        logger.warning("Unable to enable lz4 compression, keeping pglz compression")
        return False

    return True


def initialize_schema(db: Database) -> None:
    """Create the baseline tables, shims, and migration history in one transaction."""
    logger.info("Creating the Frigate schema in PostgreSQL")

    with db.atomic():
        _execute_script(db, _read_sql("baseline.sql"))
        apply_functions(db)
        stamp_baseline(db)

    apply_lz4_compression(db)


def run_pg_migrations(db: Database) -> list[str]:
    """Apply the PostgreSQL migrations in migrations_pg that have not run yet.

    Returns:
        The names of the migrations that were applied
    """
    router = _history_router(db)
    pending = router.diff

    if pending:
        logger.info("Applying %d PostgreSQL migrations", len(pending))

    return router.run()


def prepare_postgres_schema(db: Database, create: bool) -> None:
    """Bring a PostgreSQL database up to the current Frigate schema.

    Callers hold schema_lock around this and the frigate_tables_exist check
    that decides create.

    Args:
        db: A migration connection to the database
        create: Whether to create the baseline schema, only when no Frigate
            tables exist yet
    """
    ensure_vector_extension(db)
    check_collation(db)

    if create:
        initialize_schema(db)
    else:
        apply_functions(db)

    run_pg_migrations(db)
