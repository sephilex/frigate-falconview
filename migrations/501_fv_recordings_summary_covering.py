"""Peewee migrations -- 501_fv_recordings_summary_covering.py.

Replaces the legacy recordings_api_recordings_summary index on SQLite with
recordings_camera_start_time_covering, adding end_time and using ascending
start_time so recordings summary queries run as covering index scans without
random table heap lookups.

PostgreSQL already creates the equivalent INCLUDE covering index through
baseline.sql and frigate/db/migrations_pg/002_recordings_summary_covering.py.

When peewee uses a driver compiled with TEMP_STORE=3 (such as pysqlite3),
SQLite ignores PRAGMA temp_store=1 and sorts millions of index rows purely in
RAM. In that case, run the index build through Python's stdlib sqlite3 driver
when it supports disk-backed temp stores so large databases stay within a
small memory footprint.
"""

import os
import sqlite3
import sys

import peewee as pw

SQL = pw.SQL

COVERING_INDEX = "recordings_camera_start_time_covering"
LEGACY_INDEX = "recordings_api_recordings_summary"

CREATE_INDEX_SQL = (
    f'CREATE INDEX IF NOT EXISTS "{COVERING_INDEX}" ON "recordings" '
    '("camera", "start_time", "end_time", "duration", "motion", "objects")'
)
DROP_INDEX_SQL = f'DROP INDEX IF EXISTS "{LEGACY_INDEX}"'


def _driver_forces_memory_temp_store(database) -> bool:
    """Return True if the active database driver compiles TEMP_STORE=3."""
    conn = database.connection()
    driver = sys.modules.get(type(conn).__module__)
    connect = getattr(driver, "connect", None)
    if connect is None:
        return False

    probe = connect(":memory:")
    try:
        rows = probe.execute("PRAGMA compile_options").fetchall()
    finally:
        probe.close()

    return any(str(row[0]).upper() == "TEMP_STORE=3" for row in rows)


def _stdlib_supports_file_temp_store() -> bool:
    """Return True if stdlib sqlite3 allows spilling sort runs to disk."""
    probe = sqlite3.connect(":memory:")
    try:
        rows = probe.execute("PRAGMA compile_options").fetchall()
    finally:
        probe.close()

    return not any(str(row[0]).upper() == "TEMP_STORE=3" for row in rows)


def migrate(migrator, database, fake=False, **kwargs):
    db_path = getattr(database, "database", None)
    use_stdlib_sqlite = (
        not fake
        and isinstance(db_path, str)
        and bool(db_path)
        and db_path != ":memory:"
        and not db_path.startswith("file:")
        and os.path.exists(db_path)
        and _driver_forces_memory_temp_store(database)
        and _stdlib_supports_file_temp_store()
    )

    if use_stdlib_sqlite:

        def _apply_with_file_temp_store() -> None:
            conn = sqlite3.connect(db_path, timeout=60.0)
            try:
                conn.execute("PRAGMA temp_store = 1")
                conn.execute("PRAGMA cache_size = -16000")
                conn.execute("PRAGMA synchronous = NORMAL")
                conn.execute(CREATE_INDEX_SQL)
                conn.execute(DROP_INDEX_SQL)
                conn.commit()
            finally:
                conn.close()

        migrator.run(_apply_with_file_temp_store)
        return

    migrator.sql(CREATE_INDEX_SQL)
    migrator.sql(DROP_INDEX_SQL)


def rollback(migrator, database, fake=False, **kwargs):
    pass
