"""Create and migrate the Frigate schema on PostgreSQL."""

import logging
from importlib import resources
from pathlib import Path

from peewee import Database, DatabaseError
from peewee_migrate import Router

import frigate.db.migrations_pg

logger = logging.getLogger(__name__)

__all__ = [
    "BASELINE_MIGRATIONS",
    "FRIGATE_TABLES",
    "MIGRATIONS_PG_DIR",
    "apply_functions",
    "check_collation",
    "ensure_vector_extension",
    "frigate_tables_exist",
    "initialize_schema",
    "prepare_postgres_schema",
    "run_pg_migrations",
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
)

MIGRATIONS_PG_DIR = Path(frigate.db.migrations_pg.__file__).parent

# collations that order text by byte value, like SQLite's BINARY collation
_BYTE_ORDER_COLLATIONS = frozenset({"C", "POSIX", "C.UTF-8", "C.utf8", "ucs_basic"})


def _read_sql(name: str) -> str:
    return resources.files("frigate.db.pg_schema").joinpath(name).read_text()


def _execute_script(db: Database, sql: str) -> None:
    """Run a multi statement SQL script on the calling thread's connection.

    The script goes straight to a psycopg2 cursor without parameters, so the
    % characters in function bodies are not treated as placeholders.
    """
    conn = db.connection()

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


def _history_router(db: Database) -> Router:
    # peewee_migrate logs every step at info, which is noisy at startup
    del logging.getLogger("peewee_migrate").handlers[:]
    return Router(db, migrate_dir=MIGRATIONS_PG_DIR)


def stamp_baseline(db: Database) -> None:
    """Record migrations 001 to 035 as applied, since baseline.sql covers them."""
    history = _history_router(db).model
    done = {row.name for row in history.select(history.name)}
    missing = [name for name in BASELINE_MIGRATIONS if name not in done]

    if missing:
        history.insert_many([{"name": name} for name in missing]).execute()


def initialize_schema(db: Database) -> None:
    """Create the baseline tables, shims, and migration history in one transaction."""
    logger.info("Creating the Frigate schema in PostgreSQL")

    with db.atomic():
        _execute_script(db, _read_sql("baseline.sql"))
        apply_functions(db)
        stamp_baseline(db)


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
