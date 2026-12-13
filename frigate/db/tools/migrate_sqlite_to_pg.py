"""Offline SQLite to PostgreSQL migration tool using COPY FROM STDIN.

Run as a module (the target defaults to the FRIGATE_DB_URL environment
variable, so the password never has to appear on the command line):

    FRIGATE_DB_URL=postgresql://user:pass@host:5432/frigate \\
    python3 -m frigate.db.tools.migrate_sqlite_to_pg --source /config/frigate.db
"""

from __future__ import annotations

import argparse
import datetime
import importlib
import io
import json
import logging
import math
import os
import random
import re
import sqlite3
import struct
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import peewee
import psycopg2

from frigate.config.database import DatabaseConfig, PostgresPoolConfig
from frigate.db.pg_schema.schema import (
    BASELINE_MIGRATIONS,
    FALCONVIEW_MIGRATIONS,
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
from frigate.db.url import (
    REDACTED_PASSWORD,
    redact_database_url,
    redact_secrets_in_text,
)

logger = logging.getLogger(__name__)

__all__ = [
    "MIGRATION_SENTINEL_TABLE",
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

# State row that marks the whole import as running or done. Frigate checks it
# at startup (maintenance.resume_incomplete_import), so it is only marked done
# once every table, vector index, sequence, VACUUM ANALYZE, and verification
# finished.
MIGRATION_SENTINEL_TABLE = IMPORT_SENTINEL

# Rows are streamed from SQLite in small chunks and flushed to PostgreSQL once
# a batch reaches batch_size rows or this many buffered characters, whichever
# comes first. Large event thumbnails and embeddings would otherwise buffer
# gigabytes of CSV text for a single batch.
SQLITE_FETCH_SIZE = 1000
COPY_BUFFER_MAX_BYTES = 16 * 1024 * 1024

# value ranges of the PostgreSQL INTEGER and BIGINT column types
INT_RANGES: dict[int, tuple[int, int]] = {
    32: (-(2**31), 2**31 - 1),
    64: (-(2**63), 2**63 - 1),
}

EPOCH_TIMESTAMP_TEXT = "1970-01-01 00:00:00"

# columns never written in clear text to logs or reports
REDACTED_COLUMNS = frozenset({"password_hash", "secrets_encrypted"})
MISMATCH_VALUE_MAX_CHARS = 120

# PostgreSQL enforces this foreign key while SQLite never did, so status rows
# for deleted review segments are skipped instead of failing the COPY
USERREVIEWSTATUS_FILTER = (
    'EXISTS (SELECT 1 FROM "reviewsegment" r '
    'WHERE r."id" = "userreviewstatus"."review_segment_id")'
)

STATE_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS "frigate_migration_state" (
    "table_name" TEXT PRIMARY KEY,
    "last_rowid" BIGINT,
    "rows_copied" BIGINT NOT NULL DEFAULT 0,
    "status" TEXT NOT NULL DEFAULT 'running',
    "updated_at" TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

# state tables created before last_rowid became nullable, a NULL last_rowid
# means no row was copied yet, so rowids <= 0 are not skipped
STATE_TABLE_UPGRADE_SQL = (
    'ALTER TABLE "frigate_migration_state" '
    'ALTER COLUMN "last_rowid" DROP NOT NULL, '
    'ALTER COLUMN "last_rowid" DROP DEFAULT'
)

_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")


class MigrationError(RuntimeError):
    """Raised when migration preflight, copy, or verification fails.

    When verification fails, report holds the partial MigrationReport so the
    CLI can still write --report-path.
    """

    def __init__(self, message: str, *, report: MigrationReport | None = None) -> None:
        super().__init__(message)
        self.report = report


@dataclass(frozen=True)
class ColumnSpec:
    """Mapping between a SQLite column and its PostgreSQL target column."""

    name: str
    kind: str  # text, int, float, bool, json, timestamp, bytea
    sqlite_expr: str | None = None
    nullable: bool = True
    # value written for NULL or empty JSON in a NOT NULL json column
    json_default: str = "{}"
    # 32 for INTEGER columns, 64 for BIGINT columns
    int_bits: int = 32


@dataclass(frozen=True)
class TableSpec:
    """Table migration specification in foreign-key safe order."""

    name: str
    columns: tuple[ColumnSpec, ...]
    pk_column: str
    time_column: str | None = None
    sequence_column: str | None = None
    # SQL condition on the SQLite table, rows that fail it are not copied
    source_filter: str | None = None


@dataclass
class TableMigrationResult:
    """Progress summary for a single migrated table."""

    table: str
    rows_copied: int
    resumed_from_rowid: int | None
    duration_seconds: float
    skipped: bool = False
    filtered_rows: int = 0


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
    verified: bool = True
    detail: str | None = None

    @property
    def ok(self) -> bool:
        return (
            self.verified
            and self.count_match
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
            ColumnSpec("zones", "json", nullable=False, json_default="[]"),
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
            ColumnSpec("id", "int", sqlite_expr="rowid", nullable=False, int_bits=64),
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
            ColumnSpec(
                "notification_tokens", "json", nullable=False, json_default="[]"
            ),
            ColumnSpec("role", "text", nullable=False),
            ColumnSpec("password_changed_at", "timestamp"),
        ),
    ),
    TableSpec(
        name="userreviewstatus",
        pk_column="id",
        sequence_column="id",
        source_filter=USERREVIEWSTATUS_FILTER,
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
    # FalconView tables from migration 500_fv_create_notify_tables. They have
    # no foreign keys, rule channel_ids and delivery ids are plain references.
    TableSpec(
        name="fv_notify_channel",
        pk_column="id",
        time_column="created_at",
        columns=(
            ColumnSpec("id", "text", nullable=False),
            ColumnSpec("name", "text", nullable=False),
            ColumnSpec("channel_type", "text", nullable=False),
            ColumnSpec("enabled", "bool", nullable=False),
            ColumnSpec("config", "json", nullable=False, json_default="{}"),
            # Fernet token, copied verbatim so the same key still decrypts it
            ColumnSpec("secrets_encrypted", "text", nullable=False),
            ColumnSpec("created_at", "float", nullable=False),
            ColumnSpec("updated_at", "float", nullable=False),
        ),
    ),
    TableSpec(
        name="fv_notify_rule",
        pk_column="id",
        time_column="created_at",
        columns=(
            ColumnSpec("id", "text", nullable=False),
            ColumnSpec("name", "text", nullable=False),
            ColumnSpec("enabled", "bool", nullable=False),
            ColumnSpec("cameras", "json", nullable=False, json_default="[]"),
            ColumnSpec("zones", "json", nullable=False, json_default="[]"),
            ColumnSpec("labels", "json", nullable=False, json_default="[]"),
            ColumnSpec("severity", "text", nullable=False),
            ColumnSpec(
                "days", "json", nullable=False, json_default="[0, 1, 2, 3, 4, 5, 6]"
            ),
            ColumnSpec("time_from", "text", nullable=False),
            ColumnSpec("time_to", "text", nullable=False),
            ColumnSpec("quiet_enabled", "bool", nullable=False),
            ColumnSpec("quiet_from", "text", nullable=False),
            ColumnSpec("quiet_to", "text", nullable=False),
            ColumnSpec("profiles", "json", nullable=False, json_default="[]"),
            ColumnSpec("channel_ids", "json", nullable=False, json_default="[]"),
            ColumnSpec("cooldown_seconds", "int", nullable=False),
            ColumnSpec("media_mode", "text", nullable=False),
            ColumnSpec("created_at", "float", nullable=False),
            ColumnSpec("updated_at", "float", nullable=False),
        ),
    ),
    TableSpec(
        name="fv_notify_delivery",
        pk_column="id",
        time_column="created_at",
        columns=(
            ColumnSpec("id", "text", nullable=False),
            ColumnSpec("channel_id", "text", nullable=False),
            ColumnSpec("channel_name", "text", nullable=False),
            ColumnSpec("rule_id", "text"),
            ColumnSpec("rule_name", "text", nullable=False),
            ColumnSpec("event_id", "text"),
            ColumnSpec("camera", "text"),
            ColumnSpec("summary", "text", nullable=False),
            ColumnSpec("status", "text", nullable=False),
            ColumnSpec("http_status", "int"),
            ColumnSpec("duration_ms", "int"),
            ColumnSpec("error_message", "text"),
            ColumnSpec("is_test", "bool", nullable=False),
            ColumnSpec("created_at", "float", nullable=False),
        ),
    ),
)

VECTOR_TABLES: tuple[tuple[str, str], ...] = (
    ("vec_thumbnails", "thumbnail_embedding"),
    ("vec_descriptions", "description_embedding"),
)


# sanitizers


def _strip_nul(text: str) -> str:
    return text.replace("\x00", "")


def _clean_text(text: str) -> str:
    """Strip NUL bytes and lone UTF-16 surrogates, which PostgreSQL rejects."""
    return _SURROGATE_RE.sub("", _strip_nul(text))


def _clean_json_value(value: Any) -> Any:
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return value
    if isinstance(value, str):
        return _clean_text(value)
    if isinstance(value, list):
        return [_clean_json_value(item) for item in value]
    if isinstance(value, dict):
        return {_clean_text(str(k)): _clean_json_value(v) for k, v in value.items()}
    return value


def sanitize_json(
    value: Any, *, nullable: bool = True, default: str = "{}"
) -> str | None:
    """Clean a SQLite JSON value so PostgreSQL jsonb accepts it.

    Replaces NaN and Infinity floats with null and strips NUL bytes and lone
    UTF-16 surrogates. NULL or empty values in a NOT NULL column become
    default ("{}" for objects, "[]" for list columns).
    """
    fallback = None if nullable else default

    if value is None:
        return fallback

    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value).decode("utf-8", errors="replace")
    elif isinstance(value, str):
        raw = value
    else:
        cleaned = _clean_json_value(value)
        return json.dumps(cleaned, allow_nan=False, separators=(",", ":"))

    cleaned_raw = _clean_text(raw).strip()
    if not cleaned_raw:
        return fallback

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


def _format_datetime(value: datetime.datetime) -> str:
    """Format a datetime as naive UTC text, the way TIMESTAMP columns store it."""
    if value.tzinfo is not None:
        value = value.astimezone(datetime.UTC).replace(tzinfo=None)
    return value.isoformat(sep=" ")


def _epoch_to_text(epoch: float, fallback: str | None) -> str | None:
    if math.isnan(epoch) or math.isinf(epoch):
        return fallback
    try:
        dt = datetime.datetime.fromtimestamp(epoch, tz=datetime.UTC)
    except (OverflowError, OSError, ValueError):
        return fallback
    return _format_datetime(dt)


def sanitize_timestamp(value: Any, *, nullable: bool = True) -> str | None:
    """Convert SQLite ISO strings or Unix epochs to PostgreSQL TIMESTAMP text.

    NULL, empty, non-finite, and out of range values become NULL, or the Unix
    epoch for NOT NULL columns. ISO strings (with a space or T separator and
    an optional offset) are normalized to naive UTC.
    """
    fallback = None if nullable else EPOCH_TIMESTAMP_TEXT

    if value is None:
        return fallback

    if isinstance(value, datetime.datetime):
        return _format_datetime(value)

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _epoch_to_text(float(value), fallback)

    if isinstance(value, (bytes, bytearray, memoryview)):
        value = bytes(value).decode("utf-8", errors="replace")

    cleaned = _clean_text(str(value)).strip()
    if not cleaned:
        return fallback

    # Handle epoch numbers stored as text.
    try:
        epoch = float(cleaned)
    except ValueError:
        pass
    else:
        return _epoch_to_text(epoch, fallback)

    try:
        parsed = datetime.datetime.fromisoformat(cleaned)
    except ValueError:
        # left for PostgreSQL to parse, it accepts more formats than Python
        return cleaned

    return _format_datetime(parsed)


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


def sanitize_int(value: Any, *, nullable: bool = True, bits: int = 32) -> str | None:
    """Format an integer value for COPY.

    Floats and numeric text are truncated toward zero ("12.5" becomes 12).
    Empty, non-numeric, and non-finite values become NULL, or 0 for NOT NULL
    columns. Values outside the signed range of the column become NULL in a
    nullable column and raise MigrationError in a NOT NULL column, since
    clamping a key would silently change which row it points at.
    """
    fallback = None if nullable else "0"

    if value is None:
        return fallback

    if isinstance(value, (bytes, bytearray, memoryview)):
        value = bytes(value).decode("utf-8", errors="replace")

    num: int
    if isinstance(value, int):
        num = int(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            return fallback
        num = int(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return fallback
        try:
            num = int(text)
        except ValueError:
            try:
                as_float = float(text)
            except ValueError:
                return fallback
            if not math.isfinite(as_float):
                return fallback
            num = int(as_float)
    else:
        try:
            num = int(value)
        except (TypeError, ValueError):
            return fallback

    low, high = INT_RANGES[bits]
    if not low <= num <= high:
        if nullable:
            return None
        raise MigrationError(f"Integer value {num} is outside the {bits}-bit range")

    return str(num)


def sanitize_text(value: Any, *, nullable: bool = True) -> str | None:
    """Strip NUL bytes and lone surrogates from a text value."""
    if value is None:
        return None if nullable else ""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return _clean_text(bytes(value).decode("utf-8", errors="replace"))
    return _clean_text(str(value))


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
        return sanitize_int(value, nullable=spec.nullable, bits=spec.int_bits)
    if spec.kind == "float":
        return sanitize_float(value, nullable=spec.nullable)
    if spec.kind == "bool":
        return sanitize_bool(value, nullable=spec.nullable)
    if spec.kind == "json":
        return sanitize_json(value, nullable=spec.nullable, default=spec.json_default)
    if spec.kind == "timestamp":
        return sanitize_timestamp(value, nullable=spec.nullable)
    if spec.kind == "bytea":
        return sanitize_bytea(value)
    raise ValueError(f"Unsupported column kind: {spec.kind}")


def format_csv_row(values: Sequence[str | None]) -> str:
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


def format_vector_literal(
    blob: bytes | memoryview | None,
    *,
    event_id: Any = None,
    table: str | None = None,
) -> str:
    """Convert float32 embedding bytes into a pgvector text literal.

    Each value is written with 9 significant digits, which is enough for the
    float32 stored by pgvector to round-trip bit for bit.

    pgvector rejects NaN and Infinity, so a NULL or non-finite embedding
    raises MigrationError naming the event instead of failing the COPY with
    an opaque error. Rerunning with --rebuild-vectors skips copying the
    embeddings and lets Frigate regenerate them.
    """
    where = f"{table or 'embedding'}[{event_id!r}]"

    if blob is None:
        raise MigrationError(f"{where}: embedding is NULL")

    raw = bytes(blob)
    count = len(raw) // 4
    if count != EMBEDDING_DIMENSIONS or len(raw) % 4 != 0:
        raise MigrationError(
            f"{where}: expected {EMBEDDING_DIMENSIONS}-dim float32 vector "
            f"({EMBEDDING_DIMENSIONS * 4} bytes), got {len(raw)} bytes"
        )
    floats = struct.unpack(f"<{count}f", raw)
    if not all(math.isfinite(x) for x in floats):
        raise MigrationError(
            f"{where}: embedding contains NaN or Infinity, which pgvector "
            "rejects. Rerun with --rebuild-vectors to let Frigate regenerate "
            "embeddings instead of copying them"
        )
    return "[" + ",".join(f"{x:.9g}" for x in floats) + "]"


# SQLite source helpers


def _open_sqlite_readonly(
    source_path: str, *, immutable: bool = False
) -> sqlite3.Connection:
    """Open the source SQLite database strictly read-only.

    A read transaction is opened right away, so every table is copied and
    verified from one consistent snapshot.
    """
    if not os.path.isfile(source_path):
        raise MigrationError(f"SQLite source database does not exist: {source_path}")

    abs_path = os.path.abspath(source_path)
    wal_path = f"{abs_path}-wal"
    try:
        wal_size = os.path.getsize(wal_path)
    except OSError:
        wal_size = 0

    if wal_size > 0:
        if immutable:
            logger.warning(
                "%s holds %d bytes that are not checkpointed, --immutable may "
                "ignore them. Checkpoint the database first or run without "
                "--immutable",
                wal_path,
                wal_size,
            )
        else:
            logger.warning(
                "%s is not empty, make sure Frigate is stopped so the migration "
                "reads a complete and consistent copy of the database",
                wal_path,
            )

    params = "mode=ro&immutable=1" if immutable else "mode=ro"
    uri = f"file:{quote(abs_path)}?{params}"

    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as err:
        raise MigrationError(f"Unable to open {abs_path}: {err}") from err

    # undecodable bytes in TEXT columns must not abort the whole migration
    conn.text_factory = lambda b: b.decode("utf-8", errors="replace")

    try:
        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")
        conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    except sqlite3.OperationalError as err:
        conn.close()
        raise MigrationError(
            f"Unable to read {abs_path} read-only ({err}). A WAL mode database "
            "needs a writable or existing -shm file next to it; make the "
            "directory writable, or pass --immutable if no process is writing "
            "to the database"
        ) from err

    return conn


def _try_load_sqlite_vec(conn: sqlite3.Connection) -> bool:
    """Attempt to load sqlite-vec from system path or installed Python package."""
    if not hasattr(conn, "enable_load_extension"):
        logger.warning(
            "This Python sqlite3 build cannot load extensions, sqlite-vec is "
            "unavailable"
        )
        return False

    candidates: list[str] = [SQLITE_VEC_SYSTEM_PATH]
    try:
        sqlite_vec = importlib.import_module("sqlite_vec")
    except ImportError:
        pass
    else:
        pkg_path = sqlite_vec.loadable_path()
        if pkg_path:
            candidates.append(str(pkg_path))

    try:
        conn.enable_load_extension(True)
    except sqlite3.Error:
        return False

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
    """Verify the SQLite source is exactly at the baseline migration head.

    Migrations newer than BASELINE_MIGRATIONS may add columns this tool does
    not know, which would otherwise be silently dropped. The FalconView
    migrations are known, their tables are in TABLE_SPECS and the target gets
    them from the PostgreSQL migration of the same name.
    """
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

    unknown = sorted(applied - set(BASELINE_MIGRATIONS) - set(FALCONVIEW_MIGRATIONS))
    if unknown:
        raise MigrationError(
            "Source SQLite database has migrations this tool does not support: "
            f"{', '.join(unknown)}. Use a migration tool from the same Frigate "
            "release that created the database"
        )
    return warnings


def _check_sqlite_schema(conn: sqlite3.Connection) -> None:
    """Fail when SQLite columns differ from TABLE_SPECS.

    An unknown column would otherwise be dropped silently by the COPY, and a
    missing one would be filled with defaults.
    """
    problems: list[str] = []
    for spec in TABLE_SPECS:
        if not _sqlite_table_exists(conn, spec.name):
            continue
        actual = _sqlite_columns(conn, spec.name)
        expected = {c.name for c in spec.columns if c.sqlite_expr is None}
        unknown = sorted(actual - expected)
        missing = sorted(expected - actual)
        if unknown:
            problems.append(f"{spec.name} has unknown columns {unknown}")
        if missing:
            problems.append(f"{spec.name} is missing columns {missing}")

    if problems:
        raise MigrationError(
            "Source SQLite schema does not match what this tool migrates: "
            + "; ".join(problems)
        )


def _filter_sql(spec: TableSpec, prefix: str) -> str:
    return f" {prefix} ({spec.source_filter})" if spec.source_filter else ""


def _count_filtered_rows(conn: sqlite3.Connection, spec: TableSpec) -> int:
    """Count SQLite rows the table's source_filter excludes from the copy."""
    if spec.source_filter is None:
        return 0
    row = conn.execute(
        f'SELECT COUNT(*) FROM "{spec.name}" WHERE NOT ({spec.source_filter})'
    ).fetchone()
    return int(row[0])


def _active_columns(
    conn: sqlite3.Connection, spec: TableSpec
) -> tuple[list[ColumnSpec], list[str]]:
    existing_cols = _sqlite_columns(conn, spec.name)
    active: list[ColumnSpec] = []
    exprs: list[str] = []
    for col in spec.columns:
        if col.sqlite_expr is not None:
            active.append(col)
            exprs.append(col.sqlite_expr)
        elif col.name in existing_cols:
            active.append(col)
            exprs.append(f'"{col.name}"')
    return active, exprs


# PostgreSQL target helpers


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
        # an aborted transaction would reject the unlock, peewee connections
        # run in autocommit mode, so an open BEGIN is ended explicitly
        pg_conn.rollback()
        if (
            pg_conn.get_transaction_status()
            != psycopg2.extensions.TRANSACTION_STATUS_IDLE
        ):
            with pg_conn.cursor() as cur:
                cur.execute("ROLLBACK")
        with pg_conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_ADVISORY_LOCK_KEY,))
        pg_conn.commit()
    except psycopg2.Error:
        logger.debug("Failed to release migration advisory lock")


def _pg_table_exists(pg_conn: psycopg2.extensions.connection, table: str) -> bool:
    with pg_conn.cursor() as cur:
        cur.execute("SELECT to_regclass(%s)", (f'"{table}"',))
        row = cur.fetchone()
    return bool(row and row[0] is not None)


def _ensure_state_table(pg_conn: psycopg2.extensions.connection) -> None:
    with pg_conn.cursor() as cur:
        cur.execute(STATE_TABLE_DDL)
        cur.execute(STATE_TABLE_UPGRADE_SQL)
    pg_conn.commit()


def _has_migration_state(pg_conn: psycopg2.extensions.connection) -> bool:
    with pg_conn.cursor() as cur:
        cur.execute('SELECT 1 FROM "frigate_migration_state" LIMIT 1')
        return cur.fetchone() is not None


def _target_tables_with_rows(pg_conn: psycopg2.extensions.connection) -> list[str]:
    """Return the Frigate and embeddings tables in PostgreSQL that hold rows."""
    names = [spec.name for spec in TABLE_SPECS] + [t for t, _ in VECTOR_TABLES]
    non_empty: list[str] = []
    for name in names:
        if not _pg_table_exists(pg_conn, name):
            continue
        with pg_conn.cursor() as cur:
            cur.execute(f'SELECT EXISTS (SELECT 1 FROM "{name}")')
            row = cur.fetchone()
        if row and row[0]:
            non_empty.append(name)
    return non_empty


def _get_table_state(
    pg_conn: psycopg2.extensions.connection, table: str
) -> tuple[int | None, int, str] | None:
    with pg_conn.cursor() as cur:
        cur.execute(
            'SELECT "last_rowid", "rows_copied", "status" '
            'FROM "frigate_migration_state" WHERE "table_name" = %s',
            (table,),
        )
        row = cur.fetchone()
    if not row:
        return None
    last_rowid = None if row[0] is None else int(row[0])
    return last_rowid, int(row[1]), str(row[2])


def _upsert_table_state(
    cur: psycopg2.extensions.cursor,
    table: str,
    last_rowid: int | None,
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
        _upsert_table_state(cur, MIGRATION_SENTINEL_TABLE, 0, 0, status)
    pg_conn.commit()


def _drop_vector_hnsw_index(
    cur: psycopg2.extensions.cursor, table: str, column: str
) -> None:
    cur.execute(f'DROP INDEX IF EXISTS "{hnsw_index_name(table, column)}"')


def _create_vector_hnsw_index(
    cur: psycopg2.extensions.cursor, table: str, column: str
) -> None:
    cur.execute(
        f"""
        CREATE INDEX IF NOT EXISTS "{hnsw_index_name(table, column)}"
        ON "{table}" USING hnsw ("{column}" vector_cosine_ops)
        WITH (m = {HNSW_M}, ef_construction = {HNSW_EF_CONSTRUCTION})
        """
    )


def _reset_target_tables(pg_conn: psycopg2.extensions.connection) -> None:
    """Truncate all Frigate target tables and migration state for --restart.

    The HNSW indexes are dropped too, so the bulk COPY does not update them
    row by row; they are rebuilt once each vector table is copied.
    """
    with pg_conn.cursor() as cur:
        for spec in reversed(TABLE_SPECS):
            if _pg_table_exists(pg_conn, spec.name):
                cur.execute(f'TRUNCATE TABLE "{spec.name}" RESTART IDENTITY CASCADE')
        for vec_tbl, vec_col in VECTOR_TABLES:
            if _pg_table_exists(pg_conn, vec_tbl):
                _drop_vector_hnsw_index(cur, vec_tbl, vec_col)
                cur.execute(f'TRUNCATE TABLE "{vec_tbl}"')
        cur.execute('TRUNCATE TABLE "frigate_migration_state"')
    pg_conn.commit()


# copying


def _iter_copy_batches(
    cursor: sqlite3.Cursor,
    render: Callable[[Any], tuple[Any, str]],
    batch_size: int,
    max_buffer_bytes: int,
) -> Iterator[tuple[io.StringIO, int, Any]]:
    """Stream SQLite rows into bounded COPY buffers.

    Rows are fetched SQLITE_FETCH_SIZE at a time, and a buffer is yielded
    once it holds batch_size rows or about max_buffer_bytes characters.

    Yields:
        (buffer rewound to the start, row count, key of the last row)
    """
    buf = io.StringIO()
    count = 0
    size = 0
    last_key: Any = None

    while True:
        rows = cursor.fetchmany(SQLITE_FETCH_SIZE)
        if not rows:
            break
        for row in rows:
            last_key, line = render(row)
            buf.write(line)
            count += 1
            size += len(line)
            if count >= batch_size or size >= max_buffer_bytes:
                buf.seek(0)
                yield buf, count, last_key
                buf = io.StringIO()
                count = 0
                size = 0

    if count:
        buf.seek(0)
        yield buf, count, last_key


def _commit_copy_batch(
    pg_db: FrigatePostgresDatabase,
    copy_sql: str,
    buf: io.StringIO,
    table: str,
    last_rowid: int | None,
    rows_copied: int,
) -> None:
    """COPY one batch and checkpoint it in a single transaction.

    Peewee runs psycopg2 in autocommit mode, so without atomic() the COPY and
    the checkpoint would commit separately, and a crash between them would
    duplicate the batch on resume.
    """
    with pg_db.atomic():
        with pg_db.connection().cursor() as cur:
            cur.copy_expert(copy_sql, buf)
            _upsert_table_state(cur, table, last_rowid, rows_copied, "running")


def _copy_relational_table(
    sqlite_conn: sqlite3.Connection,
    pg_db: FrigatePostgresDatabase,
    spec: TableSpec,
    batch_size: int,
    on_batch: Callable[[str, int, int], None] | None = None,
    *,
    max_buffer_bytes: int = COPY_BUFFER_MAX_BYTES,
) -> TableMigrationResult:
    """Copy one relational table in rowid-ordered transactional batches."""
    t0 = time.monotonic()
    pg_conn = pg_db.connection()

    if not _sqlite_table_exists(sqlite_conn, spec.name):
        logger.debug("Skipping %s, table does not exist in source", spec.name)
        return TableMigrationResult(
            table=spec.name,
            rows_copied=0,
            resumed_from_rowid=None,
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

    total_copied = state[1] if state is not None else 0
    # None means nothing was copied yet, so rowids <= 0 are not skipped
    last_rowid: int | None = (
        state[0] if state is not None and total_copied > 0 else None
    )
    resumed_from = last_rowid

    filtered = _count_filtered_rows(sqlite_conn, spec)
    if filtered:
        logger.warning(
            "Skipping %d orphaned %s rows that reference missing rows",
            filtered,
            spec.name,
        )

    active_specs, select_exprs = _active_columns(sqlite_conn, spec)
    pg_col_list = ", ".join(f'"{c.name}"' for c in active_specs)
    copy_sql = f'COPY "{spec.name}" ({pg_col_list}) FROM STDIN WITH (FORMAT csv)'

    conditions: list[str] = []
    params: list[Any] = []
    if last_rowid is not None:
        conditions.append("rowid > ?")
        params.append(last_rowid)
    if spec.source_filter is not None:
        conditions.append(f"({spec.source_filter})")
    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    select_sql = (
        f'SELECT rowid, {", ".join(select_exprs)} FROM "{spec.name}"'
        f"{where} ORDER BY rowid"
    )

    def render(row: Any) -> tuple[int, str]:
        cells = [
            sanitize_cell(val, col_spec) for val, col_spec in zip(row[1:], active_specs)
        ]
        return int(row[0]), format_csv_row(cells)

    cursor = sqlite_conn.execute(select_sql, params)
    for buf, count, batch_last_rowid in _iter_copy_batches(
        cursor, render, batch_size, max_buffer_bytes
    ):
        new_total = total_copied + count
        _commit_copy_batch(pg_db, copy_sql, buf, spec.name, batch_last_rowid, new_total)

        last_rowid = batch_last_rowid
        total_copied = new_total
        logger.info(
            "Migrated %s: %d rows (last_rowid=%d)",
            spec.name,
            total_copied,
            batch_last_rowid,
        )
        if on_batch is not None:
            on_batch(spec.name, total_copied, batch_last_rowid)

    with pg_db.atomic():
        with pg_conn.cursor() as cur:
            _upsert_table_state(cur, spec.name, last_rowid, total_copied, "done")

    return TableMigrationResult(
        table=spec.name,
        rows_copied=total_copied,
        resumed_from_rowid=resumed_from,
        duration_seconds=time.monotonic() - t0,
        filtered_rows=filtered,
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


def _copy_vector_table(
    sqlite_conn: sqlite3.Connection,
    pg_db: FrigatePostgresDatabase,
    table: str,
    column: str,
    batch_size: int,
    vec_loaded: bool,
    *,
    max_buffer_bytes: int = COPY_BUFFER_MAX_BYTES,
) -> TableMigrationResult:
    """Copy a sqlite-vec virtual table into PostgreSQL pgvector via COPY.

    The HNSW index is built after the bulk COPY and in the same transaction
    that marks the table done, so a done table always has its index.
    """
    t0 = time.monotonic()
    pg_conn = pg_db.connection()

    if not _sqlite_table_exists(sqlite_conn, table):
        return TableMigrationResult(
            table=table,
            rows_copied=0,
            resumed_from_rowid=None,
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
        # a run that stopped between marking done and building the index on
        # an older tool version still gets its index
        with pg_conn.cursor() as cur:
            _create_vector_hnsw_index(cur, table, column)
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
    # streaming cleanly from SQLite so retries stay duplicate-free. The HNSW
    # index is dropped so the bulk COPY does not maintain it row by row.
    with pg_db.atomic():
        with pg_conn.cursor() as cur:
            _drop_vector_hnsw_index(cur, table, column)
            if state is not None:
                cur.execute(f'TRUNCATE TABLE "{table}"')

    total_copied = 0
    copy_sql = f'COPY "{table}" ("id", "{column}") FROM STDIN WITH (FORMAT csv)'

    def render(row: Any) -> tuple[None, str]:
        event_id, blob = row
        vec_literal = format_vector_literal(blob, event_id=event_id, table=table)
        return None, format_csv_row(
            [sanitize_text(event_id, nullable=False), vec_literal]
        )

    vec_cursor = sqlite_conn.execute(f'SELECT id, "{column}" FROM "{table}"')
    for buf, count, _ in _iter_copy_batches(
        vec_cursor, render, batch_size, max_buffer_bytes
    ):
        new_total = total_copied + count
        _commit_copy_batch(pg_db, copy_sql, buf, table, new_total, new_total)
        total_copied = new_total
        logger.info("Migrated %s: %d vectors", table, total_copied)

    logger.info("Building HNSW index on %s", table)
    with pg_db.atomic():
        with pg_conn.cursor() as cur:
            _create_vector_hnsw_index(cur, table, column)
            _upsert_table_state(cur, table, total_copied, total_copied, "done")

    return TableMigrationResult(
        table=table,
        rows_copied=total_copied,
        resumed_from_rowid=None,
        duration_seconds=time.monotonic() - t0,
    )


def _sync_sequences(pg_conn: psycopg2.extensions.connection) -> None:
    """Sync identity sequences after explicit ID copy.

    GREATEST keeps setval at 1 or above, the sequence minimum, even when
    every copied id is zero or negative.
    """
    with pg_conn.cursor() as cur:
        for spec in TABLE_SPECS:
            if spec.sequence_column is not None:
                cur.execute(
                    f"""
                    SELECT setval(
                        pg_get_serial_sequence('"{spec.name}"', %s),
                        GREATEST((SELECT MAX("{spec.sequence_column}") FROM "{spec.name}"), 1),
                        (SELECT COUNT(*) > 0 FROM "{spec.name}")
                    )
                    """,
                    (spec.sequence_column,),
                )
    pg_conn.commit()


def _vacuum_analyze_tables(
    pg_db: FrigatePostgresDatabase, pg_conn: psycopg2.extensions.connection
) -> None:
    """Run VACUUM (ANALYZE) on every imported table.

    COPY leaves freshly written pages out of the visibility map, so index only
    scans still visit the heap for every row until the first vacuum, and
    autovacuum may not reach a large insert only table for a long time.
    VACUUM cannot run inside a transaction block, so the connection switches
    to autocommit for the duration and is restored afterwards.

    Raises:
        MigrationError: When a transaction is still open on the connection
    """
    if (
        pg_db.in_transaction()
        or pg_conn.get_transaction_status()
        != psycopg2.extensions.TRANSACTION_STATUS_IDLE
    ):
        raise MigrationError(
            "Cannot run VACUUM ANALYZE while a transaction is open on the "
            "PostgreSQL connection"
        )

    tables = [spec.name for spec in TABLE_SPECS] + [t for t, _ in VECTOR_TABLES]
    prev_autocommit = pg_conn.autocommit
    try:
        if not prev_autocommit:
            pg_conn.autocommit = True

        for table in tables:
            if not _pg_table_exists(pg_conn, table):
                continue

            logger.info("Running VACUUM ANALYZE on %s", table)
            t0 = time.monotonic()
            with pg_conn.cursor() as cur:
                cur.execute(f'VACUUM (ANALYZE) "{table}"')
                cur.execute(
                    "SELECT relpages, relallvisible FROM pg_class "
                    "WHERE oid = to_regclass(%s)",
                    (f'"{table}"',),
                )
                row = cur.fetchone()

            relpages, relallvisible = row if row else (0, 0)
            logger.info(
                "VACUUM ANALYZE on %s finished in %.1f seconds "
                "(relpages=%s, relallvisible=%s)",
                table,
                time.monotonic() - t0,
                relpages,
                relallvisible,
            )
    finally:
        if pg_conn.autocommit != prev_autocommit:
            pg_conn.autocommit = prev_autocommit


# verification


def _normalize_timestamp(value: Any) -> str:
    """Normalize a timestamp to naive UTC text with microseconds."""
    if isinstance(value, datetime.datetime):
        parsed = value
    else:
        text = str(value).strip()
        try:
            parsed = datetime.datetime.fromisoformat(text)
        except ValueError:
            return text.replace("T", " ", 1)[:19]
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(datetime.UTC).replace(tzinfo=None)
    return parsed.isoformat(sep=" ", timespec="microseconds")


def _compare_values(sqlite_val: Any, pg_val: Any, spec: ColumnSpec) -> bool:
    """Compare a SQLite cell against the migrated PostgreSQL cell.

    The SQLite value goes through the same sanitizer the COPY used, so values
    the migration changes on purpose (NaN to NULL, NUL bytes stripped, epoch
    to TIMESTAMP) compare equal.
    """
    expected = sanitize_cell(sqlite_val, spec)
    if expected is None:
        return pg_val is None
    if pg_val is None:
        return False

    match spec.kind:
        case "json":
            actual = json.loads(pg_val) if isinstance(pg_val, str) else pg_val
            return bool(json.loads(expected) == actual)
        case "bool":
            return isinstance(pg_val, bool) and (expected == "true") is pg_val
        case "float":
            e_num = float(expected)
            return abs(e_num - float(pg_val)) <= 1e-6 * max(1.0, abs(e_num))
        case "int":
            return int(expected) == int(pg_val)
        case "bytea":
            actual_bytes = pg_val.encode() if isinstance(pg_val, str) else pg_val
            return expected == "\\x" + bytes(actual_bytes).hex()
        case "timestamp":
            return _normalize_timestamp(expected) == _normalize_timestamp(pg_val)
        case "text":
            return bool(expected == pg_val)
        case _:
            return expected == str(pg_val)


def _format_mismatch_value(column: str, value: Any) -> str:
    """Render a value for a mismatch message without leaking or flooding."""
    if column in REDACTED_COLUMNS:
        return "<redacted>"
    text = repr(value)
    if len(text) > MISMATCH_VALUE_MAX_CHARS:
        return f"{text[:MISMATCH_VALUE_MAX_CHARS]}...<{len(text)} chars>"
    return text


def _sample_rowids(
    conn: sqlite3.Connection,
    spec: TableSpec,
    sample_size: int,
    rng: random.Random | None = None,
) -> list[int]:
    """Pick rowids spread over the whole [MIN(rowid), MAX(rowid)] range.

    The first and last rows are always included, the rest are the first row
    at or after random points in the range, so gaps in rowids are handled.
    """
    if sample_size <= 0:
        return []

    rng = rng or random.Random()
    where = _filter_sql(spec, "WHERE")
    lo, hi = conn.execute(
        f'SELECT MIN(rowid), MAX(rowid) FROM "{spec.name}"{where}'
    ).fetchone()
    if lo is None or hi is None:
        return []

    lo, hi = int(lo), int(hi)
    chosen: set[int] = {lo, hi} if sample_size >= 2 else {hi}
    probe_sql = (
        f'SELECT rowid FROM "{spec.name}" WHERE rowid >= ?'
        f"{_filter_sql(spec, 'AND')} ORDER BY rowid LIMIT 1"
    )

    attempts = 0
    while len(chosen) < sample_size and attempts < sample_size * 4:
        attempts += 1
        row = conn.execute(probe_sql, (rng.randint(lo, hi),)).fetchone()
        if row is not None:
            chosen.add(int(row[0]))

    return sorted(chosen)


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

    where = _filter_sql(spec, "WHERE")
    sqlite_count = int(
        sqlite_conn.execute(f'SELECT COUNT(*) FROM "{spec.name}"{where}').fetchone()[0]
    )

    if not _pg_table_exists(pg_conn, spec.name):
        return TableVerificationResult(
            table=spec.name,
            sqlite_count=sqlite_count,
            postgres_count=0,
            count_match=sqlite_count == 0,
            fingerprint_match=sqlite_count == 0,
            sample_checked=0,
            detail="table does not exist in PostgreSQL",
        )

    with pg_conn.cursor() as cur:
        cur.execute(f'SELECT COUNT(*) FROM "{spec.name}"')
        pg_count = int(cur.fetchone()[0])

    count_match = sqlite_count == pg_count
    fingerprint_match = True

    if sqlite_count > 0 and count_match and spec.time_column is not None:
        s_min, s_max = sqlite_conn.execute(
            f'SELECT MIN("{spec.time_column}"), MAX("{spec.time_column}") '
            f'FROM "{spec.name}"{where}'
        ).fetchone()
        with pg_conn.cursor() as cur:
            cur.execute(
                f'SELECT MIN("{spec.time_column}"), MAX("{spec.time_column}") FROM "{spec.name}"'
            )
            p_min, p_max = cur.fetchone()
        time_spec = next(c for c in spec.columns if c.name == spec.time_column)
        if not (
            _compare_values(s_min, p_min, time_spec)
            and _compare_values(s_max, p_max, time_spec)
        ):
            fingerprint_match = False

    mismatches: list[str] = []
    sample_checked = 0

    if sqlite_count > 0 and count_match and sample_size > 0:
        active_specs, select_exprs = _active_columns(sqlite_conn, spec)
        pk_idx = next(i for i, c in enumerate(active_specs) if c.name == spec.pk_column)
        pg_cols_sql = ", ".join(f'"{c.name}"' for c in active_specs)

        for rid in _sample_rowids(sqlite_conn, spec, sample_size):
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
            pk_text = _format_mismatch_value(spec.pk_column, pk_val)
            if p_row is None:
                mismatches.append(f"{spec.name}[{pk_text}]: missing in PostgreSQL")
                continue

            for s_val, p_val, col_spec in zip(s_row, p_row, active_specs):
                if not _compare_values(s_val, p_val, col_spec):
                    mismatches.append(
                        f"{spec.name}[{pk_text}].{col_spec.name}: "
                        f"sqlite={_format_mismatch_value(col_spec.name, s_val)} != "
                        f"pg={_format_mismatch_value(col_spec.name, p_val)}"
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


def _sample_vector_ids(
    conn: sqlite3.Connection, table: str, sample_size: int
) -> list[Any]:
    """Reservoir sample ids over the whole vec0 table, which has no rowid."""
    rng = random.Random()
    sample: list[Any] = []
    cursor = conn.execute(f'SELECT id FROM "{table}"')
    seen = 0
    while True:
        rows = cursor.fetchmany(SQLITE_FETCH_SIZE)
        if not rows:
            break
        for (event_id,) in rows:
            seen += 1
            if len(sample) < sample_size:
                sample.append(event_id)
            else:
                slot = rng.randrange(seen)
                if slot < sample_size:
                    sample[slot] = event_id
    return sample


def _verify_vector_table(
    sqlite_conn: sqlite3.Connection,
    pg_conn: psycopg2.extensions.connection,
    table: str,
    column: str,
    sample_size: int,
    vec_loaded: bool,
) -> TableVerificationResult:
    if not _sqlite_table_exists(sqlite_conn, table):
        return TableVerificationResult(
            table=table,
            sqlite_count=0,
            postgres_count=0,
            count_match=True,
            fingerprint_match=True,
            sample_checked=0,
        )

    if not vec_loaded:
        # the vec0 module is needed to read the table at all, so nothing can
        # be checked; pass --rebuild-vectors to skip the embeddings explicitly
        return TableVerificationResult(
            table=table,
            sqlite_count=0,
            postgres_count=0,
            count_match=False,
            fingerprint_match=False,
            sample_checked=0,
            verified=False,
            detail="sqlite-vec could not be loaded, embeddings were not verified",
        )

    sqlite_count = int(
        sqlite_conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    )
    if not _pg_table_exists(pg_conn, table):
        return TableVerificationResult(
            table=table,
            sqlite_count=sqlite_count,
            postgres_count=0,
            count_match=sqlite_count == 0,
            fingerprint_match=sqlite_count == 0,
            sample_checked=0,
            detail="table does not exist in PostgreSQL",
        )

    with pg_conn.cursor() as cur:
        cur.execute(f'SELECT COUNT(*) FROM "{table}"')
        pg_count = int(cur.fetchone()[0])

    count_match = sqlite_count == pg_count
    mismatches: list[str] = []
    sample_checked = 0

    if sqlite_count > 0 and count_match and sample_size > 0:
        for event_id in _sample_vector_ids(sqlite_conn, table, sample_size):
            row = sqlite_conn.execute(
                f'SELECT "{column}" FROM "{table}" WHERE id = ?', (event_id,)
            ).fetchone()
            sample_checked += 1
            id_text = _format_mismatch_value("id", event_id)
            try:
                vec_literal = format_vector_literal(
                    row[0] if row else None, event_id=event_id, table=table
                )
            except MigrationError as err:
                mismatches.append(str(err))
                continue
            with pg_conn.cursor() as cur:
                cur.execute(
                    f'SELECT "{column}" <=> %s::vector FROM "{table}" WHERE "id" = %s',
                    (vec_literal, sanitize_text(event_id, nullable=False)),
                )
                res = cur.fetchone()
            if res is None:
                mismatches.append(f"{table}[{id_text}]: missing in PostgreSQL")
                continue
            distance = None if res[0] is None else float(res[0])
            if distance is None or not math.isfinite(distance):
                mismatches.append(
                    f"{table}[{id_text}]: invalid cosine distance {res[0]!r}"
                )
            elif distance > 1e-5:
                mismatches.append(
                    f"{table}[{id_text}]: cosine distance {distance} > 1e-5"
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
    immutable: bool = False,
    on_batch: Callable[[str, int, int], None] | None = None,
    max_buffer_bytes: int = COPY_BUFFER_MAX_BYTES,
) -> MigrationReport:
    """Migrate a Frigate SQLite database into PostgreSQL via COPY FROM STDIN.

    The SQLite source is opened strictly read-only and is never modified.
    Each batch and its checkpoint in frigate_migration_state commit in one
    transaction, so an interrupted migration resumes cleanly without
    duplicate rows. The import as a whole is only marked done once every
    table, vector index, sequence sync, VACUUM ANALYZE, and verification
    succeeded.

    Args:
        source_path: Path to the source frigate.db SQLite file
        target_url: PostgreSQL connection URL
        batch_size: Maximum number of rows copied per transaction batch
        restart: Truncate target tables and restart from the first row
        rebuild_vectors: Skip copying sqlite-vec tables (reindex later)
        verify: Run post-migration row count, fingerprint, and sample checks
        verify_only: Only run verification without copying data
        sample_size: Number of random rows per table to verify field-by-field
        immutable: Open SQLite with immutable=1, for read-only media
        on_batch: Optional callback(table_name, total_copied, last_rowid)
        max_buffer_bytes: Approximate COPY buffer size that ends a batch early

    Returns:
        Structured MigrationReport with per-table copy and verification metrics

    Raises:
        MigrationError: When preflight, copy, or verification fails. On a
            verification failure the exception's report attribute is set.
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

    sqlite_conn = _open_sqlite_readonly(source_path, immutable=immutable)
    pg_db: FrigatePostgresDatabase | None = None
    pg_conn: psycopg2.extensions.connection | None = None

    try:
        report.warnings.extend(_check_sqlite_migrations(sqlite_conn))
        _check_sqlite_schema(sqlite_conn)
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
            elif not _has_migration_state(pg_conn):
                non_empty = _target_tables_with_rows(pg_conn)
                if non_empty:
                    raise MigrationError(
                        "PostgreSQL tables already hold rows but no migration "
                        f"state exists: {', '.join(non_empty)}. Copying would "
                        "mix or duplicate data; rerun with --restart to "
                        "truncate them and import from scratch"
                    )

            # Frigate checks this row at startup, so an import that stops
            # before finishing is resumed instead of serving partial data
            _set_import_status(pg_conn, "running")

            for spec in TABLE_SPECS:
                res = _copy_relational_table(
                    sqlite_conn,
                    pg_db,
                    spec,
                    batch_size,
                    on_batch=on_batch,
                    max_buffer_bytes=max_buffer_bytes,
                )
                report.tables.append(res)
                if res.filtered_rows:
                    report.warnings.append(
                        f"Skipped {res.filtered_rows} orphaned {res.table} rows"
                    )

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
                            pg_db,
                            vec_table,
                            vec_col,
                            batch_size,
                            vec_loaded=vec_loaded,
                            max_buffer_bytes=max_buffer_bytes,
                        )
                        report.vectors.append(vec_res)

            _sync_sequences(pg_conn)
            _vacuum_analyze_tables(pg_db, pg_conn)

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
                f"Post-migration verification failed for tables: {', '.join(failed)}",
                report=report,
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
        default=None,
        help=(
            "Target PostgreSQL connection URL "
            "(postgresql://user:pass@host:5432/frigate). Defaults to the "
            "FRIGATE_DB_URL environment variable, which keeps the password "
            "out of the process list"
        ),
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=f"Maximum rows per COPY transaction batch (default: {DEFAULT_BATCH_SIZE})",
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
        "--immutable",
        action="store_true",
        help=(
            "Open the SQLite file with immutable=1, for databases on read-only "
            "media where the -shm file cannot be created. Only safe when no "
            "process writes to the database"
        ),
    )
    parser.add_argument(
        "--report-path",
        default=None,
        help="Optional path to write the JSON migration report, also on failure",
    )
    return parser


def _redact_message(message: str, target_url: str) -> str:
    """Remove the target URL password from an error message."""
    redacted = message.replace(target_url, redact_database_url(target_url))
    try:
        password = urlsplit(target_url).password
    except ValueError:
        password = None
    if password:
        for secret in {password, unquote(password)}:
            redacted = redacted.replace(secret, REDACTED_PASSWORD)
    return redact_secrets_in_text(redacted)


def _write_report(path: str, report: MigrationReport) -> None:
    try:
        with open(path, "w") as f:
            json.dump(report.to_dict(), f, indent=2)
    except OSError as err:
        logger.error("Unable to write the migration report to %s: %s", path, err)
        return
    logger.info("Wrote migration report to %s", path)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    target = args.target or os.environ.get("FRIGATE_DB_URL", "").strip()
    if not target:
        parser.error("--target is required unless FRIGATE_DB_URL is set")

    try:
        report = migrate_sqlite_to_postgres(
            source_path=args.source,
            target_url=target,
            batch_size=args.batch_size,
            restart=args.restart,
            rebuild_vectors=args.rebuild_vectors,
            verify=not args.skip_verify,
            verify_only=args.verify_only,
            sample_size=args.sample_size,
            immutable=args.immutable,
        )
    except MigrationError as err:
        logger.error("Migration failed: %s", _redact_message(str(err), target))
        if err.report is not None:
            for result in err.report.verifications:
                if not result.ok:
                    logger.error(
                        "%s: sqlite=%d pg=%d %s",
                        result.table,
                        result.sqlite_count,
                        result.postgres_count,
                        result.detail or "; ".join(result.sample_mismatches[:5]),
                    )
            if args.report_path:
                _write_report(args.report_path, err.report)
        return 1
    except (
        psycopg2.Error,
        peewee.PeeweeException,
        sqlite3.Error,
        ValueError,
        OSError,
    ) as err:
        logger.error(
            "Migration failed with %s: %s",
            type(err).__name__,
            _redact_message(str(err), target),
        )
        return 1

    if args.report_path:
        _write_report(args.report_path, report)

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
