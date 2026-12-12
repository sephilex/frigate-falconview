"""PostgreSQL migration 002_recordings_summary_covering.

Replaces recordings_api_recordings_summary, a five key column index with a
descending start_time, with recordings_camera_start_time_covering. Ascending
start_time keeps monotonic appends on the right edge of the index instead of
splitting the leftmost leaf, backward scans cost the same as forward ones,
and the INCLUDE columns keep branch pages compact while still letting the
recordings summary run as an index only scan. It also lowers
autovacuum_vacuum_insert_scale_factor on the insert heavy recordings and
timeline tables, so the visibility map those scans rely on stays current.
Does nothing on a database created from the current baseline.sql.
"""

import logging
from typing import Any

import peewee as pw

SQL = pw.SQL

logger = logging.getLogger(__name__)

COVERING_INDEX = "recordings_camera_start_time_covering"

# a CREATE INDEX CONCURRENTLY that was interrupted leaves an invalid index
# behind, which CREATE INDEX IF NOT EXISTS would otherwise keep forever
DROP_INVALID_INDEX_SQL = (
    "DO $migration$\n"
    "BEGIN\n"
    "    IF EXISTS (\n"
    "        SELECT 1\n"
    "        FROM pg_index AS i\n"
    "        JOIN pg_class AS c ON c.oid = i.indexrelid\n"
    "        JOIN pg_namespace AS n ON n.oid = c.relnamespace\n"
    f"        WHERE c.relname = '{COVERING_INDEX}'\n"
    "            AND n.nspname = current_schema()\n"
    "            AND NOT i.indisvalid\n"
    "    ) THEN\n"
    "        EXECUTE 'DROP INDEX ' || quote_ident(current_schema())\n"
    f"            || '.' || quote_ident('{COVERING_INDEX}');\n"
    "    END IF;\n"
    "END\n"
    "$migration$"
)


def migrate(migrator: Any, database: Any, fake: bool = False, **kwargs: Any) -> None:
    migrator.sql(DROP_INVALID_INDEX_SQL)

    # migrate also runs in fake mode on every startup to rebuild model state
    if not fake:
        logger.info(
            "Building recordings summary covering index, this can take several "
            "minutes on large databases"
        )
    migrator.sql(
        f'CREATE INDEX IF NOT EXISTS "{COVERING_INDEX}" ON "recordings" '
        '("camera", "start_time") INCLUDE ("end_time", "duration", "motion", "objects")'
    )
    migrator.sql('DROP INDEX IF EXISTS "recordings_api_recordings_summary"')

    for table in ("recordings", "timeline"):
        migrator.sql(
            f'ALTER TABLE "{table}" SET (autovacuum_vacuum_insert_scale_factor = 0.01)'
        )


def rollback(migrator: Any, database: Any, fake: bool = False, **kwargs: Any) -> None:
    pass
