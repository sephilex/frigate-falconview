"""Table definitions and helpers shared by the database migration tools.

This module stays free of imports from frigate.config, which pulls in the
detector runtimes and costs a tool more memory than the whole copy does.
"""

from __future__ import annotations

import importlib
import logging
import os
import sqlite3
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, unquote, urlsplit

from frigate.db.url import (
    REDACTED_PASSWORD,
    redact_database_url,
    redact_secrets_in_text,
)

logger = logging.getLogger(__name__)

SQLITE_VEC_SYSTEM_PATH = "/usr/local/lib/vec0"

# columns never written in clear text to logs or reports
REDACTED_COLUMNS = frozenset({"password_hash", "secrets_encrypted"})
MISMATCH_VALUE_MAX_CHARS = 120

# PostgreSQL enforces this foreign key while SQLite never did, so status rows
# for deleted review segments are skipped instead of failing the COPY
USERREVIEWSTATUS_FILTER = (
    'EXISTS (SELECT 1 FROM "reviewsegment" r '
    'WHERE r."id" = "userreviewstatus"."review_segment_id")'
)


class MigrationError(RuntimeError):
    """Raised when migration preflight, copy, or verification fails.

    When verification fails, report holds the partial report of the tool that
    raised it, so its CLI can still write --report-path.
    """

    def __init__(self, message: str, *, report: Any = None) -> None:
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


# SQLite helpers


def open_sqlite_readonly(
    source_path: str, *, immutable: bool = False, driver: Any = sqlite3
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
        conn: sqlite3.Connection = driver.connect(uri, uri=True)
    except driver.Error as err:
        raise MigrationError(f"Unable to open {abs_path}: {err}") from err

    # undecodable bytes in TEXT columns must not abort the whole migration
    conn.text_factory = lambda b: b.decode("utf-8", errors="replace")

    try:
        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")
        conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    except driver.OperationalError as err:
        conn.close()
        raise MigrationError(
            f"Unable to read {abs_path} read-only ({err}). A WAL mode database "
            "needs a writable or existing -shm file next to it; make the "
            "directory writable, or pass --immutable to migrate_sqlite_to_pg if "
            "no process is writing to the database"
        ) from err

    return conn


def try_load_sqlite_vec(conn: sqlite3.Connection) -> bool:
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
    except conn.Error:
        return False

    try:
        for path in candidates:
            try:
                conn.load_extension(path)
                return True
            except conn.OperationalError:
                continue
    finally:
        conn.enable_load_extension(False)

    return False


def sqlite_table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone()
    return row is not None


def sqlite_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    return {row[1] for row in rows}


def check_sqlite_schema(conn: sqlite3.Connection) -> None:
    """Fail when SQLite columns differ from TABLE_SPECS.

    An unknown column would otherwise be dropped silently by the COPY, and a
    missing one would be filled with defaults.
    """
    problems: list[str] = []
    for spec in TABLE_SPECS:
        if not sqlite_table_exists(conn, spec.name):
            continue
        actual = sqlite_columns(conn, spec.name)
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


# reporting


def format_mismatch_value(column: str, value: Any) -> str:
    """Render a value for a mismatch message without leaking or flooding."""
    if column in REDACTED_COLUMNS:
        return "<redacted>"
    text = repr(value)
    if len(text) > MISMATCH_VALUE_MAX_CHARS:
        return f"{text[:MISMATCH_VALUE_MAX_CHARS]}...<{len(text)} chars>"
    return text


def redact_message(message: str, target_url: str) -> str:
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
