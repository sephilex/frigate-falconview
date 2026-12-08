"""Offline SQLite to PostgreSQL migration tool using COPY FROM STDIN.

Run as a module:
    python3 -m frigate.db.tools.migrate_sqlite_to_pg \\
        --source /config/frigate.db \\
        --target postgresql://user:pass@host:5432/frigate
"""

from __future__ import annotations

import argparse
import datetime
import io
import json
import logging
import math
import os
import random
import sqlite3
import struct
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import quote

import psycopg2

from frigate.config.database import DatabaseConfig, PostgresPoolConfig
from frigate.db.pg_schema.schema import (
    BASELINE_MIGRATIONS,
    IMPORT_SENTINEL,
    apply_functions,
    check_collation,
    ensure_vector_extension,
    frigate_tables_exist,
    initialize_schema,
    run_pg_migrations,
)
from frigate.db.postgres import (
    EMBEDDING_DIMENSIONS,
    FrigatePostgresDatabase,
    hnsw_index_name,
)
from frigate.db.url import redact_database_url

logger = logging.getLogger(__name__)

__all__ = [
    "MigrationError",
    "MigrationReport",
    "TableMigrationResult",
    "TableVerificationResult",
    "import_sqlite_database",
    "migrate_sqlite_to_postgres",
]

# Fixed 64-bit advisory lock key ("FVMIGRAT" in ASCII) to prevent concurrent imports.
MIGRATION_ADVISORY_LOCK_KEY = 0x46564D4947524154
DEFAULT_BATCH_SIZE = 50_000
DEFAULT_SAMPLE_SIZE = 20
HNSW_M = 16
HNSW_EF_CONSTRUCTION = 64
SQLITE_VEC_SYSTEM_PATH = "/usr/local/lib/vec0"

STATE_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS "frigate_migration_state" (
    "table_name" TEXT PRIMARY KEY,
    "last_rowid" BIGINT NOT NULL DEFAULT 0,
    "rows_copied" BIGINT NOT NULL DEFAULT 0,
    "status" TEXT NOT NULL DEFAULT 'running',
    "updated_at" TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""


class MigrationError(RuntimeError):
    """Raised when migration preflight, copy, or verification fails."""


@dataclass(frozen=True)
class ColumnSpec:
    """Mapping between a SQLite column and its PostgreSQL target column."""

    name: str
    kind: str  # text, int, float, bool, json, timestamp, bytea
    sqlite_expr: str | None = None
    nullable: bool = True


@dataclass(frozen=True)
class TableSpec:
    """Table migration specification in foreign-key safe order."""

    name: str
    columns: tuple[ColumnSpec, ...]
    pk_column: str
    time_column: str | None = None
    sequence_column: str | None = None


@dataclass
class TableMigrationResult:
    """Progress summary for a single migrated table."""

    table: str
    rows_copied: int
    resumed_from_rowid: int
    duration_seconds: float
    skipped: bool = False


@dataclass
class TableVerificationResult:
    """Verification outcome for a single table."""

    table: str
    sqlite_count: int
    postgres_count: int
    count_match: bool
    fingerprint_match: bool
    sample_checked: int
    sample_mismatches: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return (
            self.count_match
            and self.fingerprint_match
            and len(self.sample_mismatches) == 0
        )


@dataclass
class MigrationReport:
    """Full summary returned by migrate_sqlite_to_postgres."""

    source_path: str
    target_url_redacted: str
    duration_seconds: float
    tables: list[TableMigrationResult] = field(default_factory=list)
    vectors: list[TableMigrationResult] = field(default_factory=list)
    verifications: list[TableVerificationResult] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def verified_ok(self) -> bool:
        return all(v.ok for v in self.verifications)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# Ordered so referenced parents (exportcase, reviewsegment) load before children.
TABLE_SPECS: tuple[TableSpec, ...] = (
    TableSpec(
        name="event",
        pk_column="id",
        time_column="start_time",
        columns=(
            ColumnSpec("id", "text", nullable=False),
            ColumnSpec("label", "text", nullable=False),
            ColumnSpec("camera", "text", nullable=False),
            ColumnSpec("start_time", "float", nullable=False),
            ColumnSpec("end_time", "float"),
            ColumnSpec("top_score", "float"),
            ColumnSpec("false_positive", "bool"),
            ColumnSpec("zones", "json", nullable=False),
            ColumnSpec("thumbnail", "text"),
            ColumnSpec("has_clip", "bool", nullable=False),
            ColumnSpec("has_snapshot", "bool", nullable=False),
            ColumnSpec("region", "json"),
            ColumnSpec("box", "json"),
            ColumnSpec("area", "int"),
            ColumnSpec("retain_indefinitely", "bool", nullable=False),
            ColumnSpec("sub_label", "text"),
            ColumnSpec("ratio", "float"),
            ColumnSpec("plus_id", "text"),
            ColumnSpec("score", "float"),
            ColumnSpec("model_hash", "text"),
            ColumnSpec("detector_type", "text"),
            ColumnSpec("model_type", "text"),
            ColumnSpec("data", "json", nullable=False),
        ),
    ),
    TableSpec(
        name="timeline",
        pk_column="id",
        time_column="timestamp",
        sequence_column="id",
        columns=(
            ColumnSpec("id", "int", sqlite_expr="rowid", nullable=False),
            ColumnSpec("timestamp", "float", nullable=False),
            ColumnSpec("camera", "text", nullable=False),
            ColumnSpec("source", "text", nullable=False),
            ColumnSpec("source_id", "text"),
            ColumnSpec("class_type", "text", nullable=False),
            ColumnSpec("data", "json"),
        ),
    ),
    TableSpec(
        name="regions",
        pk_column="camera",
        time_column="last_update",
        columns=(
            ColumnSpec("camera", "text", nullable=False),
            ColumnSpec("last_update", "float", nullable=False),
            ColumnSpec("grid", "json"),
        ),
    ),
    TableSpec(
        name="recordings",
        pk_column="id",
        time_column="start_time",
        columns=(
            ColumnSpec("id", "text", nullable=False),
            ColumnSpec("camera", "text", nullable=False),
            ColumnSpec("path", "text", nullable=False),
            ColumnSpec("start_time", "float", nullable=False),
            ColumnSpec("end_time", "float", nullable=False),
            ColumnSpec("duration", "float", nullable=False),
            ColumnSpec("objects", "int"),
            ColumnSpec("motion", "int"),
            ColumnSpec("segment_size", "float", nullable=False),
            ColumnSpec("dBFS", "int"),
            ColumnSpec("regions", "int"),
            ColumnSpec("motion_heatmap", "json"),
        ),
    ),
    TableSpec(
        name="previews",
        pk_column="id",
        time_column="start_time",
        columns=(
            ColumnSpec("id", "text", nullable=False),
            ColumnSpec("camera", "text", nullable=False),
            ColumnSpec("path", "text", nullable=False),
            ColumnSpec("start_time", "float", nullable=False),
            ColumnSpec("end_time", "float", nullable=False),
            ColumnSpec("duration", "float", nullable=False),
        ),
    ),
    TableSpec(
        name="reviewsegment",
        pk_column="id",
        time_column="start_time",
        columns=(
            ColumnSpec("id", "text", nullable=False),
            ColumnSpec("camera", "text", nullable=False),
            ColumnSpec("start_time", "float", nullable=False),
            ColumnSpec("end_time", "float"),
            ColumnSpec("severity", "text", nullable=False),
            ColumnSpec("thumb_path", "text", nullable=False),
            ColumnSpec("data", "json", nullable=False),
        ),
    ),
    TableSpec(
        name="exportcase",
        pk_column="id",
        columns=(
            ColumnSpec("id", "text", nullable=False),
            ColumnSpec("name", "text", nullable=False),
            ColumnSpec("description", "text"),
            ColumnSpec("created_at", "timestamp", nullable=False),
            ColumnSpec("updated_at", "timestamp", nullable=False),
        ),
    ),
    TableSpec(
        name="export",
        pk_column="id",
        time_column="date",
        columns=(
            ColumnSpec("id", "text", nullable=False),
            ColumnSpec("camera", "text", nullable=False),
            ColumnSpec("name", "text", nullable=False),
            ColumnSpec("date", "float", nullable=False),
            ColumnSpec("video_path", "text", nullable=False),
            ColumnSpec("thumb_path", "text", nullable=False),
            ColumnSpec("in_progress", "bool", nullable=False),
            ColumnSpec("export_case_id", "text"),
        ),
    ),
    TableSpec(
        name="user",
        pk_column="username",
        columns=(
            ColumnSpec("username", "text", nullable=False),
            ColumnSpec("password_hash", "text", nullable=False),
            ColumnSpec("notification_tokens", "json", nullable=False),
            ColumnSpec("role", "text", nullable=False),
            ColumnSpec("password_changed_at", "timestamp"),
        ),
    ),
    TableSpec(
        name="userreviewstatus",
        pk_column="id",
        sequence_column="id",
        columns=(
            ColumnSpec("id", "int", nullable=False),
            ColumnSpec("user_id", "text", nullable=False),
            ColumnSpec("review_segment_id", "text", nullable=False),
            ColumnSpec("has_been_reviewed", "bool", nullable=False),
        ),
    ),
    TableSpec(
        name="trigger",
        pk_column="camera",
        columns=(
            ColumnSpec("camera", "text", nullable=False),
            ColumnSpec("name", "text", nullable=False),
            ColumnSpec("type", "text", nullable=False),
            ColumnSpec("model", "text", nullable=False),
            ColumnSpec("data", "text", nullable=False),
            ColumnSpec("threshold", "float"),
            ColumnSpec("embedding", "bytea"),
            ColumnSpec("triggering_event_id", "text"),
            ColumnSpec("last_triggered", "timestamp"),
        ),
    ),
)

VECTOR_TABLES: tuple[tuple[str, str], ...] = (
    ("vec_thumbnails", "thumbnail_embedding"),
    ("vec_descriptions", "description_embedding"),
)


def _strip_nul(text: str) -> str:
    return text.replace("\x00", "")


def _clean_json_value(value: Any) -> Any:
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return value
    if isinstance(value, str):
        return _strip_nul(value)
    if isinstance(value, list):
        return [_clean_json_value(item) for item in value]
    if isinstance(value, dict):
        return {_strip_nul(str(k)): _clean_json_value(v) for k, v in value.items()}
    return value


def sanitize_json(value: Any, *, nullable: bool = True) -> str | None:
    """Clean a SQLite JSON value so PostgreSQL jsonb accepts it.

    Replaces NaN and Infinity floats with null and strips NUL bytes.
    """
    if value is None:
        return None if nullable else "{}"

    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value).decode("utf-8", errors="replace")
    elif isinstance(value, str):
        raw = value
    else:
        cleaned = _clean_json_value(value)
        return json.dumps(cleaned, allow_nan=False, separators=(",", ":"))

    cleaned_raw = _strip_nul(raw).strip()
    if not cleaned_raw:
        return None if nullable else "{}"

    try:
        parsed = json.loads(cleaned_raw)
    except json.JSONDecodeError:
        # Preserve malformed text as a JSON string instead of aborting migration.
        parsed = cleaned_raw

    cleaned = _clean_json_value(parsed)
    return json.dumps(cleaned, allow_nan=False, separators=(",", ":"))


def sanitize_bool(value: Any, *, nullable: bool = True) -> str | None:
    """Convert SQLite 0/1 or boolean values to PostgreSQL boolean literals."""
    if value is None:
        return None if nullable else "false"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return "true" if value != 0 else "false"
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "t", "yes"):
            return "true"
        if lowered in ("0", "false", "f", "no", ""):
            return "false"
    return "true" if bool(value) else "false"


def sanitize_timestamp(value: Any, *, nullable: bool = True) -> str | None:
    """Convert SQLite ISO strings or Unix epochs to PostgreSQL TIMESTAMP text."""
    if value is None:
        return None

    if isinstance(value, datetime.datetime):
        dt = (
            value.astimezone(datetime.UTC).replace(tzinfo=None)
            if value.tzinfo
            else value
        )
        return dt.isoformat(sep=" ")

    if isinstance(value, (int, float)):
        if math.isnan(value) or math.isinf(value):
            return None if nullable else "1970-01-01 00:00:00"
        dt = datetime.datetime.fromtimestamp(value, tz=datetime.UTC).replace(
            tzinfo=None
        )
        return dt.isoformat(sep=" ")

    cleaned = _strip_nul(str(value)).strip()
    if not cleaned:
        return None

    # Handle epoch numbers stored as text.
    try:
        epoch = float(cleaned)
    except ValueError:
        return cleaned

    if math.isnan(epoch) or math.isinf(epoch):
        return None if nullable else "1970-01-01 00:00:00"

    dt = datetime.datetime.fromtimestamp(epoch, tz=datetime.UTC).replace(tzinfo=None)
    return dt.isoformat(sep=" ")


def sanitize_float(value: Any, *, nullable: bool = True) -> str | None:
    """Format a float value, converting NaN/Infinity safely."""
    if value is None:
        return None if nullable else "0"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None if nullable else "0"
    if math.isnan(num) or math.isinf(num):
        return None if nullable else "0"
    return repr(num)


def sanitize_int(value: Any, *, nullable: bool = True) -> str | None:
    """Format an integer value for COPY."""
    if value is None:
        return None if nullable else "0"
    return str(int(value))


def sanitize_text(value: Any, *, nullable: bool = True) -> str | None:
    """Strip NUL bytes from a text value."""
    if value is None:
        return None if nullable else ""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return _strip_nul(bytes(value).decode("utf-8", errors="replace"))
    return _strip_nul(str(value))


def sanitize_bytea(value: Any) -> str | None:
    """Encode binary blobs using PostgreSQL hex bytea syntax."""
    if value is None:
        return None
    if isinstance(value, str):
        raw = value.encode("utf-8")
    else:
        raw = bytes(value)
    return "\\x" + raw.hex()


def sanitize_cell(value: Any, spec: ColumnSpec) -> str | None:
    """Convert a single SQLite cell into a PostgreSQL COPY CSV string."""
    if spec.kind == "text":
        return sanitize_text(value, nullable=spec.nullable)
    if spec.kind == "int":
        return sanitize_int(value, nullable=spec.nullable)
    if spec.kind == "float":
        return sanitize_float(value, nullable=spec.nullable)
    if spec.kind == "bool":
        return sanitize_bool(value, nullable=spec.nullable)
    if spec.kind == "json":
        return sanitize_json(value, nullable=spec.nullable)
    if spec.kind == "timestamp":
        return sanitize_timestamp(value, nullable=spec.nullable)
    if spec.kind == "bytea":
        return sanitize_bytea(value)
    raise ValueError(f"Unsupported column kind: {spec.kind}")


def format_csv_row(values: list[str | None]) -> str:
    """Format a row for PostgreSQL COPY WITH (FORMAT csv).

    NULL values are unquoted empty fields, while every non-NULL value (including
    empty strings) is double-quoted with internal quotes doubled.
    """
    return (
        ",".join(
            "" if v is None else f'"{v.replace(chr(34), chr(34) * 2)}"' for v in values
        )
        + "\n"
    )


def format_vector_literal(blob: bytes | memoryview) -> str:
    """Convert float32 embedding bytes into a pgvector text literal."""
    raw = bytes(blob)
    count = len(raw) // 4
    if count != EMBEDDING_DIMENSIONS or len(raw) % 4 != 0:
        raise MigrationError(
            f"Expected {EMBEDDING_DIMENSIONS}-dim float32 vector ({EMBEDDING_DIMENSIONS * 4} bytes), "
            f"got {len(raw)} bytes"
        )
    floats = struct.unpack(f"<{count}f", raw)
    return "[" + ",".join(f"{x:.8g}" for x in floats) + "]"


def _open_sqlite_readonly(source_path: str) -> sqlite3.Connection:
    """Open the source SQLite database strictly read-only."""
    if not os.path.isfile(source_path):
        raise MigrationError(f"SQLite source database does not exist: {source_path}")

    abs_path = os.path.abspath(source_path)
    uri = f"file:{quote(abs_path)}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.execute("PRAGMA query_only = ON;")
    return conn


def _try_load_sqlite_vec(conn: sqlite3.Connection) -> bool:
    """Attempt to load sqlite-vec from system path or installed Python package."""
    candidates: list[str] = [SQLITE_VEC_SYSTEM_PATH]
    try:
        import sqlite_vec  # type: ignore[import-not-found]

        pkg_path = sqlite_vec.loadable_path()
        if pkg_path:
            candidates.append(pkg_path)
    except ImportError:
        pass

    conn.enable_load_extension(True)
    try:
        for path in candidates:
            try:
                conn.load_extension(path)
                return True
            except sqlite3.OperationalError:
                continue
    finally:
        conn.enable_load_extension(False)

    return False


def _sqlite_table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone()
    return row is not None


def _sqlite_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    return {row[1] for row in rows}


def _check_sqlite_migrations(conn: sqlite3.Connection) -> list[str]:
    """Verify the SQLite source has reached the expected baseline migration head."""
    warnings: list[str] = []
    if not _sqlite_table_exists(conn, "migratehistory"):
        raise MigrationError(
            "Source SQLite database has no migratehistory table; start Frigate "
            "once on SQLite to initialize it before migrating"
        )

    applied = {
        row[0] for row in conn.execute("SELECT name FROM migratehistory").fetchall()
    }
    expected_head = BASELINE_MIGRATIONS[-1]
    if expected_head not in applied:
        missing = [m for m in BASELINE_MIGRATIONS if m not in applied]
        raise MigrationError(
            f"Source SQLite database is missing {len(missing)} migrations "
            f"(latest expected: {expected_head}). Start Frigate once on SQLite "
            "to finish schema migrations before running this tool"
        )
    return warnings


def _acquire_advisory_lock(pg_conn: psycopg2.extensions.connection) -> None:
    with pg_conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s)", (MIGRATION_ADVISORY_LOCK_KEY,))
        locked = cur.fetchone()
    if not locked or not locked[0]:
        raise MigrationError(
            "Another SQLite to PostgreSQL migration is already running on this database"
        )


def _release_advisory_lock(pg_conn: psycopg2.extensions.connection) -> None:
    try:
        with pg_conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_ADVISORY_LOCK_KEY,))
        pg_conn.commit()
    except psycopg2.Error:
        logger.debug("Failed to release migration advisory lock")


def _ensure_state_table(pg_conn: psycopg2.extensions.connection) -> None:
    with pg_conn.cursor() as cur:
        cur.execute(STATE_TABLE_DDL)
    pg_conn.commit()


def _get_table_state(
    pg_conn: psycopg2.extensions.connection, table: str
) -> tuple[int, int, str] | None:
    with pg_conn.cursor() as cur:
        cur.execute(
            'SELECT "last_rowid", "rows_copied", "status" '
            'FROM "frigate_migration_state" WHERE "table_name" = %s',
            (table,),
        )
        row = cur.fetchone()
    if not row:
        return None
    return int(row[0]), int(row[1]), str(row[2])


def _upsert_table_state(
    cur: psycopg2.extensions.cursor,
    table: str,
    last_rowid: int,
    rows_copied: int,
    status: str,
) -> None:
    cur.execute(
        """
        INSERT INTO "frigate_migration_state"
            ("table_name", "last_rowid", "rows_copied", "status", "updated_at")
        VALUES (%s, %s, %s, %s, NOW())
        ON CONFLICT ("table_name") DO UPDATE SET
            "last_rowid" = EXCLUDED."last_rowid",
            "rows_copied" = EXCLUDED."rows_copied",
            "status" = EXCLUDED."status",
            "updated_at" = NOW()
        """,
        (table, last_rowid, rows_copied, status),
    )


def _set_import_status(pg_conn: psycopg2.extensions.connection, status: str) -> None:
    """Record whether the import as a whole is running or done."""
    with pg_conn.cursor() as cur:
        _upsert_table_state(cur, IMPORT_SENTINEL, 0, 0, status)
    pg_conn.commit()


def _reset_target_tables(pg_conn: psycopg2.extensions.connection) -> None:
    """Truncate all Frigate target tables and migration state for --restart."""
    table_names = [spec.name for spec in reversed(TABLE_SPECS)]
    with pg_conn.cursor() as cur:
        for tbl in table_names:
            cur.execute("SELECT to_regclass(%s)", (tbl,))
            if cur.fetchone()[0] is not None:
                cur.execute(f'TRUNCATE TABLE "{tbl}" RESTART IDENTITY CASCADE')
        for vec_tbl, _ in VECTOR_TABLES:
            cur.execute("SELECT to_regclass(%s)", (vec_tbl,))
            if cur.fetchone()[0] is not None:
                cur.execute(f'TRUNCATE TABLE "{vec_tbl}"')
        cur.execute('TRUNCATE TABLE "frigate_migration_state"')
    pg_conn.commit()


def _copy_relational_table(
    sqlite_conn: sqlite3.Connection,
    pg_conn: psycopg2.extensions.connection,
    spec: TableSpec,
    batch_size: int,
    on_batch: Callable[[str, int, int], None] | None = None,
) -> TableMigrationResult:
    """Copy one relational table in rowid-ordered transactional batches."""
    t0 = time.monotonic()

    if not _sqlite_table_exists(sqlite_conn, spec.name):
        logger.debug("Skipping %s, table does not exist in source", spec.name)
        return TableMigrationResult(
            table=spec.name,
            rows_copied=0,
            resumed_from_rowid=0,
            duration_seconds=time.monotonic() - t0,
            skipped=True,
        )

    state = _get_table_state(pg_conn, spec.name)
    if state is not None and state[2] == "done":
        logger.info("Skipping %s, already migrated (%d rows)", spec.name, state[1])
        return TableMigrationResult(
            table=spec.name,
            rows_copied=state[1],
            resumed_from_rowid=state[0],
            duration_seconds=time.monotonic() - t0,
            skipped=True,
        )

    last_rowid = state[0] if state is not None else 0
    total_copied = state[1] if state is not None else 0
    resumed_from = last_rowid

    existing_cols = _sqlite_columns(sqlite_conn, spec.name)
    active_specs: list[ColumnSpec] = []
    select_exprs: list[str] = ["rowid"]
    for col in spec.columns:
        if col.sqlite_expr is not None:
            active_specs.append(col)
            select_exprs.append(col.sqlite_expr)
        elif col.name in existing_cols:
            active_specs.append(col)
            select_exprs.append(f'"{col.name}"')

    pg_col_list = ", ".join(f'"{c.name}"' for c in active_specs)
    copy_sql = f'COPY "{spec.name}" ({pg_col_list}) FROM STDIN WITH (FORMAT csv)'
    select_sql = (
        f'SELECT {", ".join(select_exprs)} FROM "{spec.name}" '
        f"WHERE rowid > ? ORDER BY rowid LIMIT ?"
    )

    while True:
        rows = sqlite_conn.execute(select_sql, (last_rowid, batch_size)).fetchall()
        if not rows:
            with pg_conn.cursor() as cur:
                _upsert_table_state(cur, spec.name, last_rowid, total_copied, "done")
            pg_conn.commit()
            break

        buf = io.StringIO()
        for row in rows:
            cells = [
                sanitize_cell(val, col_spec)
                for val, col_spec in zip(row[1:], active_specs)
            ]
            buf.write(format_csv_row(cells))
        buf.seek(0)

        batch_last_rowid = int(rows[-1][0])
        new_total = total_copied + len(rows)

        with pg_conn.cursor() as cur:
            cur.copy_expert(copy_sql, buf)
            _upsert_table_state(cur, spec.name, batch_last_rowid, new_total, "running")
        pg_conn.commit()

        last_rowid = batch_last_rowid
        total_copied = new_total
        logger.info(
            "Migrated %s: %d rows (last_rowid=%d)",
            spec.name,
            total_copied,
            last_rowid,
        )
        if on_batch is not None:
            on_batch(spec.name, total_copied, last_rowid)

    return TableMigrationResult(
        table=spec.name,
        rows_copied=total_copied,
        resumed_from_rowid=resumed_from,
        duration_seconds=time.monotonic() - t0,
    )


def _create_vector_table_without_index(
    pg_conn: psycopg2.extensions.connection, table: str, column: str
) -> None:
    with pg_conn.cursor() as cur:
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS "{table}" (
                "id" TEXT PRIMARY KEY,
                "{column}" vector({EMBEDDING_DIMENSIONS}) NOT NULL
            )
            """
        )
    pg_conn.commit()


def _create_vector_hnsw_index(
    pg_conn: psycopg2.extensions.connection, table: str, column: str
) -> None:
    with pg_conn.cursor() as cur:
        cur.execute(
            f"""
            CREATE INDEX IF NOT EXISTS "{hnsw_index_name(table, column)}"
            ON "{table}" USING hnsw ("{column}" vector_cosine_ops)
            WITH (m = {HNSW_M}, ef_construction = {HNSW_EF_CONSTRUCTION})
            """
        )
    pg_conn.commit()


def _copy_vector_table(
    sqlite_conn: sqlite3.Connection,
    pg_conn: psycopg2.extensions.connection,
    table: str,
    column: str,
    batch_size: int,
    vec_loaded: bool,
) -> TableMigrationResult:
    """Copy a sqlite-vec virtual table into PostgreSQL pgvector via COPY."""
    t0 = time.monotonic()

    if not _sqlite_table_exists(sqlite_conn, table):
        return TableMigrationResult(
            table=table,
            rows_copied=0,
            resumed_from_rowid=0,
            duration_seconds=time.monotonic() - t0,
            skipped=True,
        )

    if not vec_loaded:
        raise MigrationError(
            f"Source SQLite database contains {table} but the sqlite-vec "
            "extension could not be loaded. Run inside the Frigate container "
            "or pass --rebuild-vectors to skip copying vectors"
        )

    _create_vector_table_without_index(pg_conn, table, column)

    state = _get_table_state(pg_conn, table)
    if state is not None and state[2] == "done":
        logger.info("Skipping %s, already migrated (%d rows)", table, state[1])
        return TableMigrationResult(
            table=table,
            rows_copied=state[1],
            resumed_from_rowid=state[0],
            duration_seconds=time.monotonic() - t0,
            skipped=True,
        )

    # vec0 virtual tables with TEXT PRIMARY KEY do not expose rowid. If a prior
    # run was interrupted mid-copy, truncate the target vector table before
    # streaming cleanly from SQLite so retries stay duplicate-free.
    if state is not None and state[2] != "done":
        with pg_conn.cursor() as cur:
            cur.execute(f'TRUNCATE TABLE "{table}"')
        pg_conn.commit()

    total_copied = 0
    copy_sql = f'COPY "{table}" ("id", "{column}") FROM STDIN WITH (FORMAT csv)'
    vec_cursor = sqlite_conn.execute(f'SELECT id, "{column}" FROM "{table}"')

    while True:
        rows = vec_cursor.fetchmany(batch_size)
        if not rows:
            with pg_conn.cursor() as cur:
                _upsert_table_state(cur, table, total_copied, total_copied, "done")
            pg_conn.commit()
            break

        buf = io.StringIO()
        for event_id, blob in rows:
            vec_literal = format_vector_literal(blob)
            buf.write(
                format_csv_row([sanitize_text(event_id, nullable=False), vec_literal])
            )
        buf.seek(0)

        new_total = total_copied + len(rows)

        with pg_conn.cursor() as cur:
            cur.copy_expert(copy_sql, buf)
            _upsert_table_state(cur, table, new_total, new_total, "running")
        pg_conn.commit()

        total_copied = new_total
        logger.info("Migrated %s: %d vectors", table, total_copied)

    _create_vector_hnsw_index(pg_conn, table, column)

    return TableMigrationResult(
        table=table,
        rows_copied=total_copied,
        resumed_from_rowid=0,
        duration_seconds=time.monotonic() - t0,
    )


def _sync_sequences_and_analyze(pg_conn: psycopg2.extensions.connection) -> None:
    """Sync identity sequences after explicit ID copy and run ANALYZE."""
    with pg_conn.cursor() as cur:
        for spec in TABLE_SPECS:
            if spec.sequence_column is not None:
                cur.execute(
                    f"""
                    SELECT setval(
                        pg_get_serial_sequence('"{spec.name}"', %s),
                        COALESCE((SELECT MAX("{spec.sequence_column}") FROM "{spec.name}"), 1),
                        (SELECT COUNT(*) > 0 FROM "{spec.name}")
                    )
                    """,
                    (spec.sequence_column,),
                )
        cur.execute("ANALYZE")
    pg_conn.commit()


def _compare_values(sqlite_val: Any, pg_val: Any, spec: ColumnSpec) -> bool:
    """Compare a normalized SQLite cell against the migrated PostgreSQL cell."""
    if spec.kind == "json":
        expected_str = sanitize_json(sqlite_val, nullable=spec.nullable)
        expected = json.loads(expected_str) if expected_str is not None else None
        actual = json.loads(pg_val) if isinstance(pg_val, str) else pg_val
        return expected == actual
    if spec.kind == "bool":
        expected_str = sanitize_bool(sqlite_val, nullable=spec.nullable)
        expected_bool = None if expected_str is None else expected_str == "true"
        return expected_bool == pg_val
    if spec.kind == "float":
        if sqlite_val is None and pg_val is None:
            return True
        if sqlite_val is None or pg_val is None:
            return False
        s_num = float(sqlite_val)
        if math.isnan(s_num) or math.isinf(s_num):
            return pg_val is None or pg_val == 0.0
        return abs(s_num - float(pg_val)) <= 1e-6 * max(1.0, abs(s_num))
    if spec.kind == "bytea":
        if sqlite_val is None and pg_val is None:
            return True
        if sqlite_val is None or pg_val is None:
            return False
        return bytes(sqlite_val) == bytes(pg_val)
    if spec.kind == "timestamp":
        if sqlite_val is None and pg_val is None:
            return True
        expected_str = sanitize_timestamp(sqlite_val, nullable=spec.nullable)
        if expected_str is None:
            return pg_val is None
        pg_str = (
            pg_val.isoformat(sep=" ")
            if isinstance(pg_val, datetime.datetime)
            else str(pg_val)
        )
        return expected_str[:19] == pg_str[:19]
    if spec.kind == "text":
        expected_text = sanitize_text(sqlite_val, nullable=spec.nullable)
        return expected_text == pg_val
    if spec.kind == "int":
        expected_int = None if sqlite_val is None else int(sqlite_val)
        return expected_int == pg_val
    return sqlite_val == pg_val


def _verify_relational_table(
    sqlite_conn: sqlite3.Connection,
    pg_conn: psycopg2.extensions.connection,
    spec: TableSpec,
    sample_size: int,
) -> TableVerificationResult:
    if not _sqlite_table_exists(sqlite_conn, spec.name):
        return TableVerificationResult(
            table=spec.name,
            sqlite_count=0,
            postgres_count=0,
            count_match=True,
            fingerprint_match=True,
            sample_checked=0,
        )

    sqlite_count = int(
        sqlite_conn.execute(f'SELECT COUNT(*) FROM "{spec.name}"').fetchone()[0]
    )
    with pg_conn.cursor() as cur:
        cur.execute(f'SELECT COUNT(*) FROM "{spec.name}"')
        pg_count = int(cur.fetchone()[0])

    count_match = sqlite_count == pg_count
    fingerprint_match = True

    if sqlite_count > 0 and count_match and spec.time_column is not None:
        s_min, s_max = sqlite_conn.execute(
            f'SELECT MIN("{spec.time_column}"), MAX("{spec.time_column}") FROM "{spec.name}"'
        ).fetchone()
        with pg_conn.cursor() as cur:
            cur.execute(
                f'SELECT MIN("{spec.time_column}"), MAX("{spec.time_column}") FROM "{spec.name}"'
            )
            p_min, p_max = cur.fetchone()
        if s_min is not None and p_min is not None:
            if (
                abs(float(s_min) - float(p_min)) > 1e-6
                or abs(float(s_max) - float(p_max)) > 1e-6
            ):
                fingerprint_match = False

    mismatches: list[str] = []
    sample_checked = 0

    if sqlite_count > 0 and count_match and sample_size > 0:
        existing_cols = _sqlite_columns(sqlite_conn, spec.name)
        active_specs = [
            c
            for c in spec.columns
            if c.sqlite_expr is not None or c.name in existing_cols
        ]
        select_exprs = [
            c.sqlite_expr if c.sqlite_expr is not None else f'"{c.name}"'
            for c in active_specs
        ]
        all_rowids = [
            r[0]
            for r in sqlite_conn.execute(
                f'SELECT rowid FROM "{spec.name}" LIMIT 10000'
            ).fetchall()
        ]
        chosen = random.sample(all_rowids, min(sample_size, len(all_rowids)))
        pk_idx = next(i for i, c in enumerate(active_specs) if c.name == spec.pk_column)
        pg_cols_sql = ", ".join(f'"{c.name}"' for c in active_specs)

        for rid in chosen:
            s_row = sqlite_conn.execute(
                f'SELECT {", ".join(select_exprs)} FROM "{spec.name}" WHERE rowid = ?',
                (rid,),
            ).fetchone()
            if s_row is None:
                continue
            pk_val = sanitize_cell(s_row[pk_idx], active_specs[pk_idx])
            if spec.name == "trigger":
                name_idx = next(
                    i for i, c in enumerate(active_specs) if c.name == "name"
                )
                name_val = sanitize_cell(s_row[name_idx], active_specs[name_idx])
                with pg_conn.cursor() as cur:
                    cur.execute(
                        f'SELECT {pg_cols_sql} FROM "trigger" WHERE "camera" = %s AND "name" = %s',
                        (pk_val, name_val),
                    )
                    p_row = cur.fetchone()
            else:
                with pg_conn.cursor() as cur:
                    cur.execute(
                        f'SELECT {pg_cols_sql} FROM "{spec.name}" WHERE "{spec.pk_column}" = %s',
                        (pk_val,),
                    )
                    p_row = cur.fetchone()

            sample_checked += 1
            if p_row is None:
                mismatches.append(f"{spec.name}[{pk_val}]: missing in PostgreSQL")
                continue

            for s_val, p_val, col_spec in zip(s_row, p_row, active_specs):
                if not _compare_values(s_val, p_val, col_spec):
                    mismatches.append(
                        f"{spec.name}[{pk_val}].{col_spec.name}: "
                        f"sqlite={s_val!r} != pg={p_val!r}"
                    )

    return TableVerificationResult(
        table=spec.name,
        sqlite_count=sqlite_count,
        postgres_count=pg_count,
        count_match=count_match,
        fingerprint_match=fingerprint_match,
        sample_checked=sample_checked,
        sample_mismatches=mismatches,
    )


def _verify_vector_table(
    sqlite_conn: sqlite3.Connection,
    pg_conn: psycopg2.extensions.connection,
    table: str,
    column: str,
    sample_size: int,
    vec_loaded: bool,
) -> TableVerificationResult:
    if not _sqlite_table_exists(sqlite_conn, table) or not vec_loaded:
        return TableVerificationResult(
            table=table,
            sqlite_count=0,
            postgres_count=0,
            count_match=True,
            fingerprint_match=True,
            sample_checked=0,
        )

    sqlite_count = int(
        sqlite_conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    )
    with pg_conn.cursor() as cur:
        cur.execute("SELECT to_regclass(%s)", (table,))
        if cur.fetchone()[0] is None:
            return TableVerificationResult(
                table=table,
                sqlite_count=sqlite_count,
                postgres_count=0,
                count_match=sqlite_count == 0,
                fingerprint_match=sqlite_count == 0,
                sample_checked=0,
            )
        cur.execute(f'SELECT COUNT(*) FROM "{table}"')
        pg_count = int(cur.fetchone()[0])

    count_match = sqlite_count == pg_count
    mismatches: list[str] = []
    sample_checked = 0

    if sqlite_count > 0 and count_match and sample_size > 0:
        rows = sqlite_conn.execute(
            f'SELECT id, "{column}" FROM "{table}" LIMIT ?',
            (sample_size,),
        ).fetchall()
        for event_id, blob in rows:
            sample_checked += 1
            vec_literal = format_vector_literal(blob)
            with pg_conn.cursor() as cur:
                cur.execute(
                    f'SELECT "{column}" <=> %s::vector FROM "{table}" WHERE "id" = %s',
                    (vec_literal, sanitize_text(event_id, nullable=False)),
                )
                res = cur.fetchone()
            if res is None:
                mismatches.append(f"{table}[{event_id}]: missing in PostgreSQL")
            elif float(res[0]) > 1e-5:
                mismatches.append(
                    f"{table}[{event_id}]: cosine distance {res[0]} > 1e-5"
                )

    return TableVerificationResult(
        table=table,
        sqlite_count=sqlite_count,
        postgres_count=pg_count,
        count_match=count_match,
        fingerprint_match=True,
        sample_checked=sample_checked,
        sample_mismatches=mismatches,
    )


def migrate_sqlite_to_postgres(
    source_path: str,
    target_url: str,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    restart: bool = False,
    rebuild_vectors: bool = False,
    verify: bool = True,
    verify_only: bool = False,
    sample_size: int = DEFAULT_SAMPLE_SIZE,
    on_batch: Callable[[str, int, int], None] | None = None,
) -> MigrationReport:
    """Migrate a Frigate SQLite database into PostgreSQL via COPY FROM STDIN.

    The SQLite source is opened strictly read-only and is never modified.
    Progress is committed per batch in frigate_migration_state so an
    interrupted migration resumes cleanly without duplicate rows.

    Args:
        source_path: Path to the source frigate.db SQLite file
        target_url: PostgreSQL connection URL
        batch_size: Number of rows copied per transaction batch
        restart: Truncate target tables and restart from rowid 0
        rebuild_vectors: Skip copying sqlite-vec tables (reindex later)
        verify: Run post-migration row count, fingerprint, and sample checks
        verify_only: Only run verification without copying data
        sample_size: Number of random rows per table to verify field-by-field
        on_batch: Optional callback(table_name, total_copied, last_rowid)

    Returns:
        Structured MigrationReport with per-table copy and verification metrics
    """
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")

    t_start = time.monotonic()
    redacted_url = redact_database_url(target_url)
    report = MigrationReport(
        source_path=source_path,
        target_url_redacted=redacted_url,
        duration_seconds=0.0,
    )

    sqlite_conn = _open_sqlite_readonly(source_path)
    pg_db: FrigatePostgresDatabase | None = None
    pg_conn: psycopg2.extensions.connection | None = None

    try:
        report.warnings.extend(_check_sqlite_migrations(sqlite_conn))
        vec_loaded = _try_load_sqlite_vec(sqlite_conn)

        pg_db = FrigatePostgresDatabase(
            target_url,
            role="tool",
            pool=PostgresPoolConfig(
                max_connections=2,
                stale_timeout=300,
                statement_timeout_ms=0,
            ),
        )
        pg_conn = pg_db.connection()
        _acquire_advisory_lock(pg_conn)

        if not verify_only:
            has_vector = ensure_vector_extension(pg_db)
            if not check_collation(pg_db):
                report.warnings.append(
                    "PostgreSQL database collation is not C/POSIX; text ordering may differ from SQLite"
                )

            if not frigate_tables_exist(pg_db):
                initialize_schema(pg_db)
            else:
                apply_functions(pg_db)
            run_pg_migrations(pg_db)
            pg_conn.commit()

            _ensure_state_table(pg_conn)
            if restart:
                logger.info("Restart requested, truncating PostgreSQL target tables")
                _reset_target_tables(pg_conn)

            # Frigate checks this row at startup, so an import that stops
            # before finishing is resumed instead of serving partial data
            _set_import_status(pg_conn, "running")

            for spec in TABLE_SPECS:
                res = _copy_relational_table(
                    sqlite_conn, pg_conn, spec, batch_size, on_batch=on_batch
                )
                report.tables.append(res)

            if not rebuild_vectors:
                for vec_table, vec_col in VECTOR_TABLES:
                    if _sqlite_table_exists(sqlite_conn, vec_table):
                        if not has_vector:
                            raise MigrationError(
                                "pgvector extension is required to copy embeddings; "
                                "install pgvector or pass --rebuild-vectors"
                            )
                        vec_res = _copy_vector_table(
                            sqlite_conn,
                            pg_conn,
                            vec_table,
                            vec_col,
                            batch_size,
                            vec_loaded=vec_loaded,
                        )
                        report.vectors.append(vec_res)

            _sync_sequences_and_analyze(pg_conn)

        if verify or verify_only:
            for spec in TABLE_SPECS:
                report.verifications.append(
                    _verify_relational_table(sqlite_conn, pg_conn, spec, sample_size)
                )
            if not rebuild_vectors:
                for vec_table, vec_col in VECTOR_TABLES:
                    if _sqlite_table_exists(sqlite_conn, vec_table):
                        report.verifications.append(
                            _verify_vector_table(
                                sqlite_conn,
                                pg_conn,
                                vec_table,
                                vec_col,
                                sample_size,
                                vec_loaded=vec_loaded,
                            )
                        )

        report.duration_seconds = round(time.monotonic() - t_start, 3)

        if (verify or verify_only) and not report.verified_ok:
            failed = [v.table for v in report.verifications if not v.ok]
            raise MigrationError(
                f"Post-migration verification failed for tables: {', '.join(failed)}"
            )

        if not verify_only:
            _set_import_status(pg_conn, "done")

        return report
    finally:
        sqlite_conn.close()
        if pg_conn is not None:
            _release_advisory_lock(pg_conn)
        if pg_db is not None:
            pg_db.close_all()


def import_sqlite_database(cfg: DatabaseConfig) -> MigrationReport:
    """Entry point invoked by maintenance.guard_sqlite_import when sqlite_import=auto."""
    if not cfg.url:
        raise MigrationError("database.url is required for automatic SQLite import")

    return migrate_sqlite_to_postgres(
        source_path=cfg.path,
        target_url=cfg.url,
        verify=True,
    )


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for migrate_sqlite_to_pg."""
    parser = argparse.ArgumentParser(
        prog="python3 -m frigate.db.tools.migrate_sqlite_to_pg",
        description="Copy a Frigate SQLite database into PostgreSQL via COPY FROM STDIN.",
    )
    parser.add_argument(
        "--source",
        required=True,
        help="Path to the source SQLite database file (e.g. /config/frigate.db)",
    )
    parser.add_argument(
        "--target",
        required=True,
        help="Target PostgreSQL connection URL (postgresql://user:pass@host:5432/frigate)",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=f"Rows per COPY transaction batch (default: {DEFAULT_BATCH_SIZE})",
    )
    parser.add_argument(
        "--restart",
        action="store_true",
        help="Truncate PostgreSQL target tables and restart migration from scratch",
    )
    parser.add_argument(
        "--rebuild-vectors",
        action="store_true",
        help="Skip copying sqlite-vec embeddings so Frigate rebuilds them on startup",
    )
    parser.add_argument(
        "--skip-verify",
        action="store_true",
        help="Skip post-migration verification checks",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Only verify an already migrated database without copying rows",
    )
    parser.add_argument(
        "--sample-size",
        type=int,
        default=DEFAULT_SAMPLE_SIZE,
        help=f"Random rows sampled per table during verification (default: {DEFAULT_SAMPLE_SIZE})",
    )
    parser.add_argument(
        "--report-path",
        default=None,
        help="Optional path to write the JSON migration report",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        report = migrate_sqlite_to_postgres(
            source_path=args.source,
            target_url=args.target,
            batch_size=args.batch_size,
            restart=args.restart,
            rebuild_vectors=args.rebuild_vectors,
            verify=not args.skip_verify,
            verify_only=args.verify_only,
            sample_size=args.sample_size,
        )
    except MigrationError as err:
        logger.error("Migration failed: %s", err)
        return 1

    if args.report_path:
        with open(args.report_path, "w") as f:
            json.dump(report.to_dict(), f, indent=2)
        logger.info("Wrote migration report to %s", args.report_path)

    total_rows = sum(t.rows_copied for t in report.tables)
    total_vecs = sum(v.rows_copied for v in report.vectors)
    print(
        f"Migration complete in {report.duration_seconds:.2f}s "
        f"({total_rows} rows, {total_vecs} vectors copied, verified={report.verified_ok})."
    )
    print("\nAdd this to your config.yml to switch to PostgreSQL:")
    print("database:")
    print("  engine: postgresql")
    print(f"  url: {report.target_url_redacted}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
