"""PostgreSQL to SQLite migration tool, the reverse of migrate_sqlite_to_pg.

Run as a module (the source defaults to the FRIGATE_DB_URL environment
variable, so the password never has to appear on the command line):

    FRIGATE_DB_URL=postgresql://user:pass@host:5432/frigate \\
    python3 -m frigate.db.tools.migrate_pg_to_sqlite --target /config/frigate.db

The new database is written to <target>.tmp and only moved into place once it
is complete and verified, so a failure never changes an existing target.

Two SQLite libraries are involved. The Frigate image runs peewee on pysqlite3,
which is compiled to sort in memory only, while the standard library driver can
sort on disk. They must never meet in one process: POSIX drops all locks a
process holds on a file as soon as any descriptor for it is closed, and vec0
keeps one global pointer to the library that loaded it last, so closing a
connection of the other one crashes. This process therefore only uses the
driver peewee uses, and the indexes are built by the standard library driver in
a child process while no connection is open here.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import math
import os
import resource
import signal
import sqlite3
import stat
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import peewee
import psycopg2
import psycopg2.extras
from peewee_migrate import Router
from playhouse.sqlite_ext import SqliteExtDatabase

from frigate.db.pg_schema.schema import (
    BASELINE_MIGRATIONS,
    FALCONVIEW_MIGRATIONS,
    IMPORT_SENTINEL,
    MIGRATIONS_PG_DIR,
)
from frigate.db.sqlitevecq import EMBEDDINGS_TABLES_SQL
from frigate.db.tools.common import (
    TABLE_SPECS,
    ColumnSpec,
    MigrationError,
    TableMigrationResult,
    TableSpec,
    TableVerificationResult,
    check_sqlite_schema,
    format_mismatch_value,
    open_sqlite_readonly,
    redact_message,
    sqlite_table_exists,
    try_load_sqlite_vec,
)
from frigate.db.url import parse_db_url, redact_database_url
from frigate.db.vector.base import VECTOR_TABLES, VectorKind
from frigate.db.vector.sqlite_numpy import (
    _CACHE_SCHEMA_SQL,
    DEFAULT_VECTOR_DIM,
    quantize_float32_batch,
    quantize_float32_vector,
)

logger = logging.getLogger(__name__)

# the SQLite library of this process, see the module docstring
_driver: Any = getattr(peewee, "sqlite3", sqlite3)

__all__ = [
    "ExportReport",
    "MigrationError",
    "migrate_postgres_to_sqlite",
]

SQLITE_MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"

# Rows fetched per round trip. psycopg2 holds a whole batch in memory, so the
# tables with thumbnails or embeddings use small ones.
DEFAULT_TABLE_BATCH = 2000
TABLE_BATCHES = {"event": 500, "recordings": 5000, "timeline": 5000}
VECTOR_BATCH = 500
DEFAULT_SAMPLE_SIZE = 20
PROGRESS_INTERVAL_SECONDS = 30.0

COPY_CACHE_KIB = 32_000
INDEX_CACHE_KIB = 16_000
AUTO_VACUUM_FULL = 1

# cosine similarity a stored vector must reach against its PostgreSQL source
VEC0_MIN_SIMILARITY = 0.9999
Q8_MIN_SIMILARITY = 0.99

SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")

# Every SQLite connection that is reading, and every WAL connection for as long
# as it is open, holds a read lock on this byte range of the database file. See
# https://www.sqlite.org/src/file/src/os.h
SQLITE_SHARED_LOCK_START = 0x40000002
SQLITE_SHARED_LOCK_LENGTH = 510

# argv: database path, page cache size in KiB. stdin: JSON list of
# [name, statement]. Prints "name<TAB>seconds" as each index is finished
INDEX_BUILD_SCRIPT = """
import json
import sqlite3
import sys
import time

conn = sqlite3.connect(sys.argv[1], isolation_level=None)
try:
    conn.execute("PRAGMA temp_store = 1")
    conn.execute(f"PRAGMA cache_size = -{int(sys.argv[2])}")
    conn.execute("PRAGMA journal_mode = OFF")
    conn.execute("PRAGMA synchronous = OFF")
    for name, statement in json.load(sys.stdin):
        started = time.monotonic()
        conn.execute(statement)
        print(name, round(time.monotonic() - started, 1), sep="\\t", flush=True)
except sqlite3.Error as err:
    sys.exit(f"{type(err).__name__}: {err}")
finally:
    conn.close()
"""

# What the CLI reports without a traceback. peewee only wraps the SQLite errors
# raised by execute, so the errors of the driver are listed as well
_EXPECTED_ERRORS: tuple[type[Exception], ...] = (
    psycopg2.Error,
    peewee.PeeweeException,
    _driver.Error,
    ValueError,
    OSError,
    RuntimeError,
    MemoryError,
)


@dataclass
class ExportReport:
    """Full summary returned by migrate_postgres_to_sqlite, without secrets."""

    source_url_redacted: str
    target_path: str
    duration_seconds: float = 0.0
    snapshot_seconds: float = 0.0
    tables: list[TableMigrationResult] = field(default_factory=list)
    vectors: list[TableMigrationResult] = field(default_factory=list)
    index_build_seconds: dict[str, float] = field(default_factory=dict)
    verifications: list[TableVerificationResult] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    target_size_bytes: int = 0
    peak_rss_bytes: int = 0
    index_build_peak_rss_bytes: int | None = None
    index_build_temp_peak_bytes: int | None = None

    @property
    def verified_ok(self) -> bool:
        return bool(self.verifications) and all(v.ok for v in self.verifications)

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "verified_ok": self.verified_ok}


@dataclass
class _SourceFacts:
    """What the PostgreSQL snapshot holds, to check the SQLite file against."""

    count: int
    time_range: tuple[Any, Any] | None = None
    samples: list[tuple[Any, ...]] = field(default_factory=list)


# value conversion


def convert_cell(value: Any, spec: ColumnSpec) -> Any:
    """Convert a PostgreSQL value to what Frigate stores for it on SQLite.

    The declared column type then decides the storage class, for example a
    whole number of seconds in a DATETIME column is stored as an INTEGER.

    Raises:
        MigrationError: When a NOT NULL column holds NaN or Infinity
    """
    if value is None:
        return None

    match spec.kind:
        case "float":
            if math.isfinite(value):
                return float(value)
            if spec.nullable:
                return None
            raise MigrationError(f"{spec.name} holds the non-finite value {value}")
        case "bool":
            return int(value)
        case "json":
            # selected as text, so a JSON null stays distinct from SQL NULL
            return json.dumps(json.loads(value), separators=(",", ":"))
        case "timestamp":
            # TIMESTAMP has no time zone, peewee stores the same text
            return str(value)
        case "bytea":
            return bytes(value)
        case _:
            return value


def vector_from_pg(raw: bytes | memoryview) -> bytes:
    """Convert vector_send() output to the float32 bytes sqlite-vec stores.

    pgvector sends a uint16 dimension, a reserved uint16, then big-endian
    float32 values.

    Raises:
        MigrationError: When the vector does not have the expected dimension
    """
    data = bytes(raw)
    dim = struct.unpack_from(">H", data)[0] if len(data) >= 4 else 0
    if dim != DEFAULT_VECTOR_DIM or len(data) != 4 + dim * 4:
        raise MigrationError(
            f"Expected a {DEFAULT_VECTOR_DIM} dimension embedding, got {dim}"
        )
    return np.frombuffer(data, dtype=">f4", offset=4).astype("<f4").tobytes()


# PostgreSQL source


def _connect_source(source_url: str) -> psycopg2.extensions.connection:
    """Open the source with a single read-only snapshot for all statements."""
    params = parse_db_url(source_url)
    params.setdefault("application_name", "frigate-pg-to-sqlite")
    conn = psycopg2.connect(**params)

    try:
        conn.set_session(
            isolation_level=psycopg2.extensions.ISOLATION_LEVEL_REPEATABLE_READ,
            readonly=True,
            autocommit=False,
        )
        psycopg2.extras.register_default_jsonb(conn, loads=lambda text: text)
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = 0")
            cur.execute("SET LOCAL idle_in_transaction_session_timeout = 0")
            # the shortest text that round trips a double exactly
            cur.execute("SET LOCAL extra_float_digits = 1")
    except psycopg2.Error:
        conn.close()
        raise

    return conn


def _pg_scalar(
    conn: psycopg2.extensions.connection, sql: str, params: Sequence[Any] = ()
) -> Any:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
    return row[0] if row else None


def _pg_table_exists(conn: psycopg2.extensions.connection, table: str) -> bool:
    return _pg_scalar(conn, "SELECT to_regclass(%s)", (f'"{table}"',)) is not None


def _check_source(conn: psycopg2.extensions.connection) -> None:
    """Refuse a source whose schema this tool does not know completely.

    Raises:
        MigrationError: When migrations or columns are missing or unknown, or
            when a SQLite import into the source never finished
    """
    if not _pg_table_exists(conn, "migratehistory"):
        raise MigrationError("The source database has no Frigate schema")

    if _pg_table_exists(conn, "frigate_migration_state"):
        status = _pg_scalar(
            conn,
            'SELECT "status" FROM "frigate_migration_state" WHERE "table_name" = %s',
            (IMPORT_SENTINEL,),
        )
        if status is not None and status != "done":
            raise MigrationError(
                "The source database holds an unfinished SQLite import, finish "
                "it with migrate_sqlite_to_pg first"
            )

    with conn.cursor() as cur:
        cur.execute("SELECT name FROM migratehistory")
        applied = {row[0] for row in cur.fetchall()}
    expected = set(BASELINE_MIGRATIONS) | {
        path.stem for path in MIGRATIONS_PG_DIR.glob("[0-9]*.py")
    }
    if missing := sorted(expected - applied):
        raise MigrationError(
            f"The source database is missing migrations: {', '.join(missing)}. "
            "Start this Frigate release once on PostgreSQL to apply them"
        )
    if unknown := sorted(applied - expected):
        raise MigrationError(
            "The source database has migrations this tool does not support: "
            f"{', '.join(unknown)}. Use the tool from the Frigate release that "
            "created the database"
        )

    problems: list[str] = []
    for spec in TABLE_SPECS:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT attname FROM pg_attribute WHERE attrelid = to_regclass(%s) "
                "AND attnum > 0 AND NOT attisdropped",
                (f'"{spec.name}"',),
            )
            actual = {row[0] for row in cur.fetchall()}
        if actual != {column.name for column in spec.columns}:
            problems.append(spec.name)
    if problems:
        raise MigrationError(
            "The source columns do not match what this tool migrates for: "
            + ", ".join(problems)
        )


def _iter_batches(
    conn: psycopg2.extensions.connection, sql: str, batch_size: int
) -> Iterator[list[tuple[Any, ...]]]:
    """Stream a query through a server-side cursor."""
    with conn.cursor(name="frigate_export") as cur:
        cur.itersize = batch_size
        cur.execute(sql)
        while rows := cur.fetchmany(batch_size):
            yield rows


def _key_columns(spec: TableSpec) -> tuple[str, ...]:
    return ("camera", "name") if spec.name == "trigger" else (spec.pk_column,)


def _quoted(names: Sequence[str]) -> str:
    return ", ".join(f'"{name}"' for name in names)


def _sample_sql(table: str, keys: Sequence[str], columns_sql: str) -> str:
    """Select the first, the last, and random rows, the parameter is how many."""
    key_sql = _quoted(keys)
    last_sql = ", ".join(f'"{key}" DESC' for key in keys)
    return (
        f'WITH "picked" AS MATERIALIZED ('
        f'(SELECT {key_sql} FROM "{table}" ORDER BY random() LIMIT %s) UNION '
        f'(SELECT {key_sql} FROM "{table}" ORDER BY {key_sql} LIMIT 1) UNION '
        f'(SELECT {key_sql} FROM "{table}" ORDER BY {last_sql} LIMIT 1)) '
        f'SELECT {columns_sql} FROM "{table}" JOIN "picked" USING ({key_sql})'
    )


def _read_table_facts(
    conn: psycopg2.extensions.connection, spec: TableSpec, sample_size: int
) -> _SourceFacts:
    facts = _SourceFacts(
        count=int(_pg_scalar(conn, f'SELECT COUNT(*) FROM "{spec.name}"'))
    )
    with conn.cursor() as cur:
        if spec.time_column is not None:
            cur.execute(
                f'SELECT MIN("{spec.time_column}"), MAX("{spec.time_column}") '
                f'FROM "{spec.name}"'
            )
            facts.time_range = cur.fetchone()
        if sample_size > 0:
            columns = _quoted([column.name for column in spec.columns])
            cur.execute(
                _sample_sql(spec.name, _key_columns(spec), columns), (sample_size,)
            )
            facts.samples = cur.fetchall()
    return facts


def _read_vector_facts(
    conn: psycopg2.extensions.connection, table: str, column: str, sample_size: int
) -> _SourceFacts:
    if not _pg_table_exists(conn, table):
        return _SourceFacts(count=0)

    facts = _SourceFacts(count=int(_pg_scalar(conn, f'SELECT COUNT(*) FROM "{table}"')))
    if sample_size > 0:
        with conn.cursor() as cur:
            cur.execute(
                _sample_sql(table, ("id",), f'"id", vector_send("{column}")'),
                (sample_size,),
            )
            facts.samples = [
                (event_id, vector_from_pg(raw)) for event_id, raw in cur.fetchall()
            ]
    return facts


# building the SQLite file


def _create_schema(path: str) -> None:
    """Create an empty database by running every SQLite migration.

    run_migrations is not used, it would back up the database first.
    """
    if not SQLITE_MIGRATIONS_DIR.is_dir():
        raise MigrationError(f"{SQLITE_MIGRATIONS_DIR} does not exist")

    db = SqliteExtDatabase(path)
    # a migration starts a child process, which has no use for the password
    source_url = os.environ.pop("FRIGATE_DB_URL", None)
    try:
        # only takes effect before the first table is written
        db.execute_sql("PRAGMA auto_vacuum = FULL")
        # it logs every statement at info
        migrate_logger = logging.getLogger("peewee_migrate")
        del migrate_logger.handlers[:]
        migrate_logger.setLevel(logging.WARNING)
        router = Router(db, migrate_dir=SQLITE_MIGRATIONS_DIR)
        router.run()
        pending, done = router.diff, router.done
    finally:
        if source_url is not None:
            os.environ["FRIGATE_DB_URL"] = source_url
        db.close()

    if pending or done != [*BASELINE_MIGRATIONS, *FALCONVIEW_MIGRATIONS]:
        raise MigrationError(
            "The SQLite migrations in this build do not match the ones this "
            "tool supports"
        )


def _open_build_connection(path: str) -> sqlite3.Connection:
    """Open the unfinished database, which is thrown away on any failure."""
    conn: sqlite3.Connection = _driver.connect(path, isolation_level=None)
    conn.execute("PRAGMA journal_mode = OFF")
    conn.execute("PRAGMA synchronous = OFF")
    conn.execute(f"PRAGMA cache_size = -{COPY_CACHE_KIB}")
    return conn


def _detach_indexes(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """Drop the secondary indexes and return the statements to rebuild them."""
    indexes = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL"
    ).fetchall()
    for name, _ in indexes:
        conn.execute(f'DROP INDEX "{name}"')
    return indexes


class _Progress:
    """Logs how far a copy is, at most every PROGRESS_INTERVAL_SECONDS."""

    def __init__(self, table: str) -> None:
        self.table = table
        self.rows = 0
        self.started = self._logged = time.monotonic()

    def add(self, rows: int) -> None:
        self.rows += rows
        now = time.monotonic()
        if now - self._logged >= PROGRESS_INTERVAL_SECONDS:
            self._logged = now
            logger.info("Copying %s: %d rows", self.table, self.rows)

    def result(self) -> TableMigrationResult:
        seconds = round(time.monotonic() - self.started, 3)
        logger.info("Copied %s: %d rows in %.1fs", self.table, self.rows, seconds)
        return TableMigrationResult(
            table=self.table,
            rows_copied=self.rows,
            resumed_from_rowid=None,
            duration_seconds=seconds,
        )


def _batch_size(default: int, limit: int | None) -> int:
    return default if limit is None else min(default, limit)


def _convert_row(row: Sequence[Any], spec: TableSpec) -> list[Any]:
    try:
        return [convert_cell(value, column) for value, column in zip(row, spec.columns)]
    except (MigrationError, ValueError) as err:
        keys = _key_columns(spec)
        key = [v for v, column in zip(row, spec.columns) if column.name in keys]
        raise MigrationError(f"{spec.name}{key}: {err}") from None


def _copy_table(
    pg_conn: psycopg2.extensions.connection,
    conn: sqlite3.Connection,
    spec: TableSpec,
    batch_limit: int | None,
) -> TableMigrationResult:
    """Copy one table in primary key order."""
    progress = _Progress(spec.name)
    targets = ", ".join(c.sqlite_expr or f'"{c.name}"' for c in spec.columns)
    insert_sql = (
        f'INSERT INTO "{spec.name}" ({targets}) '
        f"VALUES ({', '.join('?' * len(spec.columns))})"
    )
    select_sql = (
        f'SELECT {_quoted([c.name for c in spec.columns])} FROM "{spec.name}" '
        f"ORDER BY {_quoted(_key_columns(spec))}"
    )
    batch_size = _batch_size(
        TABLE_BATCHES.get(spec.name, DEFAULT_TABLE_BATCH), batch_limit
    )

    for rows in _iter_batches(pg_conn, select_sql, batch_size):
        conn.execute("BEGIN")
        conn.executemany(insert_sql, (_convert_row(row, spec) for row in rows))
        conn.execute("COMMIT")
        progress.add(len(rows))

    return progress.result()


def _copy_vectors(
    pg_conn: psycopg2.extensions.connection,
    conn: sqlite3.Connection,
    kind: VectorKind,
    batch_limit: int | None,
    prebuild_cache: bool,
    warnings: list[str],
) -> TableMigrationResult:
    """Copy one embeddings table into vec0, and its quantized cache.

    The cache rows match what SqliteNumpyVectorIndex writes, so its first
    reconcile finds nothing to quantize again.
    """
    table, column = VECTOR_TABLES[kind]
    progress = _Progress(table)
    skipped = 0

    if _pg_table_exists(pg_conn, table):
        batches = _iter_batches(
            pg_conn,
            f'SELECT "id", vector_send("{column}") FROM "{table}" ORDER BY "id"',
            _batch_size(VECTOR_BATCH, batch_limit),
        )
    else:
        warnings.append(f"The source has no {table} table, it was created empty")
        batches = iter(())

    last_rowid = 0
    for rows in batches:
        vectors: dict[str, bytes] = {}
        for event_id, raw in rows:
            vector = vector_from_pg(raw)
            if np.isfinite(np.frombuffer(vector, dtype="<f4")).all():
                vectors[event_id] = vector
            else:
                skipped += 1

        conn.execute("BEGIN")
        conn.executemany(
            f'INSERT INTO "{table}" (id, "{column}") VALUES (?, ?)', vectors.items()
        )
        rowids = conn.execute(
            f'SELECT id, rowid FROM "{table}_rowids" WHERE rowid > ? ORDER BY rowid',
            (last_rowid,),
        ).fetchall()
        if rowids:
            last_rowid = rowids[-1][1]
        if prebuild_cache:
            valid, scales, q8 = quantize_float32_batch(
                [vectors[event_id] for event_id, _ in rowids]
            )
            conn.executemany(
                "INSERT INTO fv_vec_q8 (kind, id, scale, vec, src) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    # an empty vec marks an unsearchable vector, such as all zeros
                    (
                        kind,
                        event_id,
                        float(scales[i]),
                        q8[i].tobytes() if valid[i] else b"",
                        src,
                    )
                    for i, (event_id, src) in enumerate(rowids)
                ),
            )
        conn.execute("COMMIT")
        progress.add(len(vectors))

    if prebuild_cache:
        conn.execute(
            "INSERT INTO fv_vec_meta (kind, generation, backfilled, dim) "
            "VALUES (?, 1, 1, ?)",
            (kind, DEFAULT_VECTOR_DIM),
        )
    if skipped:
        warnings.append(f"Skipped {skipped} {table} rows with NaN or Infinity")

    result = progress.result()
    result.filtered_rows = skipped
    return result


# measuring


def _peak_rss_bytes(pid: int | None = None) -> int | None:
    """Return the peak resident memory of this process or, on Linux, another."""
    try:
        with open(f"/proc/{pid or 'self'}/status") as status:
            for line in status:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    if pid is not None:
        return None
    usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return usage if sys.platform == "darwin" else usage * 1024


def _deleted_file_bytes(pid: int) -> int | None:
    """Return the disk space held by files a process unlinked but keeps open.

    SQLite unlinks its temporary files right after creating them, so they never
    show up in a directory listing. Only available on Linux.
    """
    fd_dir = f"/proc/{pid}/fd"
    total = 0
    try:
        names = os.listdir(fd_dir)
    except OSError:
        return None
    for name in names:
        try:
            info = os.stat(f"{fd_dir}/{name}")
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 0:
            total += info.st_blocks * 512
    return total


def _build_indexes(
    path: str, indexes: list[tuple[str, str]], tmpdir: str, report: ExportReport
) -> None:
    """Build the indexes in a child process that sorts on disk.

    SQLite reads SQLITE_TMPDIR while the library is initialized, which already
    happened here, so only a new process picks the directory up.
    """
    env = {k: v for k, v in os.environ.items() if k != "FRIGATE_DB_URL"}
    env["SQLITE_TMPDIR"] = tmpdir
    logger.info("Building %d indexes, sorting in %s", len(indexes), tmpdir)

    with subprocess.Popen(
        [sys.executable, "-I", "-c", INDEX_BUILD_SCRIPT, path, str(INDEX_CACHE_KIB)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    ) as proc:
        assert proc.stdin and proc.stdout and proc.stderr
        done = threading.Event()

        def measure() -> None:
            while not done.wait(0.2):
                rss = _peak_rss_bytes(proc.pid)
                temp = _deleted_file_bytes(proc.pid)
                if rss is not None:
                    report.index_build_peak_rss_bytes = max(
                        rss, report.index_build_peak_rss_bytes or 0
                    )
                if temp is not None:
                    report.index_build_temp_peak_bytes = max(
                        temp, report.index_build_temp_peak_bytes or 0
                    )

        watcher = threading.Thread(target=measure, daemon=True)
        watcher.start()
        try:
            proc.stdin.write(json.dumps(indexes))
            proc.stdin.close()
            for line in proc.stdout:
                name, seconds = line.rstrip("\n").split("\t")
                report.index_build_seconds[name] = float(seconds)
                logger.info("Built %s in %ss", name, seconds)
            error = proc.stderr.read().strip()
            code = proc.wait()
        except BaseException:
            proc.kill()
            raise
        finally:
            done.set()
            watcher.join()

    if code != 0:
        raise MigrationError(
            f"Building the indexes failed with exit code {code}: {error}"
        )


# verification


def _values_match(stored: Any, expected: Any, spec: ColumnSpec) -> bool:
    if expected is None or stored is None:
        return stored is expected
    if spec.kind == "json":
        # a JSON column has numeric affinity, so a bare number is not text
        parsed = json.loads(stored) if isinstance(stored, str) else stored
        return bool(parsed == json.loads(expected))
    return bool(stored == expected)


def _verify_table(
    conn: sqlite3.Connection, spec: TableSpec, facts: _SourceFacts
) -> TableVerificationResult:
    count = int(conn.execute(f'SELECT COUNT(*) FROM "{spec.name}"').fetchone()[0])
    result = TableVerificationResult(
        table=spec.name,
        sqlite_count=count,
        postgres_count=facts.count,
        count_match=count == facts.count,
        fingerprint_match=True,
        sample_checked=0,
    )

    if facts.time_range is not None:
        stored_range = conn.execute(
            f'SELECT MIN("{spec.time_column}"), MAX("{spec.time_column}") '
            f'FROM "{spec.name}"'
        ).fetchone()
        result.fingerprint_match = tuple(stored_range) == tuple(facts.time_range)

    keys = _key_columns(spec)
    by_name = {column.name: column for column in spec.columns}
    columns = ", ".join(c.sqlite_expr or f'"{c.name}"' for c in spec.columns)
    where = " AND ".join(f"{by_name[k].sqlite_expr or k} = ?" for k in keys)
    for sample in facts.samples:
        expected = _convert_row(sample, spec)
        key = [v for v, column in zip(expected, spec.columns) if column.name in keys]
        label = f"{spec.name}[{', '.join(format_mismatch_value('id', k) for k in key)}]"
        stored = conn.execute(
            f'SELECT {columns} FROM "{spec.name}" WHERE {where}', key
        ).fetchone()
        result.sample_checked += 1
        if stored is None:
            result.sample_mismatches.append(f"{label}: missing in SQLite")
            continue
        for have, want, column in zip(stored, expected, spec.columns):
            if not _values_match(have, want, column):
                result.sample_mismatches.append(
                    f"{label}.{column.name}: "
                    f"sqlite={format_mismatch_value(column.name, have)} != "
                    f"pg={format_mismatch_value(column.name, want)}"
                )
    return result


def _similarity(left: np.ndarray, right: np.ndarray) -> float:
    norm = float(np.linalg.norm(left)) * float(np.linalg.norm(right))
    return float(left @ right) / norm if norm > 0 else 0.0


def _verify_vectors(
    conn: sqlite3.Connection,
    kind: VectorKind,
    facts: _SourceFacts,
    skipped: int,
    check_cache: bool,
) -> TableVerificationResult:
    table, column = VECTOR_TABLES[kind]
    if not sqlite_table_exists(conn, table):
        return TableVerificationResult(
            table=table,
            sqlite_count=0,
            postgres_count=facts.count,
            count_match=facts.count == 0,
            fingerprint_match=True,
            sample_checked=0,
            detail="table does not exist in SQLite",
        )

    count = int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
    result = TableVerificationResult(
        table=table,
        sqlite_count=count,
        postgres_count=facts.count,
        count_match=count == facts.count - skipped,
        fingerprint_match=True,
        sample_checked=0,
    )

    if check_cache:
        cached, wrong = conn.execute(
            "SELECT (SELECT COUNT(*) FROM fv_vec_q8 WHERE kind = ?), "
            f'(SELECT COUNT(*) FROM "{table}_rowids" AS r LEFT JOIN fv_vec_q8 AS q '
            "ON q.kind = ? AND q.id = r.id WHERE q.src IS NOT r.rowid)",
            (kind, kind),
        ).fetchone()
        if cached != count or wrong:
            result.fingerprint_match = False
            result.detail = f"fv_vec_q8 holds {cached} rows, {wrong} are out of date"

    for event_id, raw in facts.samples:
        source = np.frombuffer(raw, dtype="<f4")
        if not np.isfinite(source).all():
            continue
        result.sample_checked += 1
        label = f"{table}[{format_mismatch_value('id', event_id)}]"
        row = conn.execute(
            f'SELECT "{column}" FROM "{table}" WHERE id = ?', (event_id,)
        ).fetchone()
        if row is None:
            result.sample_mismatches.append(f"{label}: missing in SQLite")
            continue
        similarity = _similarity(source, np.frombuffer(row[0], dtype="<f4"))
        # a vector without a direction only has to be copied exactly
        if bytes(row[0]) != raw and similarity < VEC0_MIN_SIMILARITY:
            result.sample_mismatches.append(f"{label}: vec0 similarity {similarity}")

        if not check_cache:
            continue
        cache_row = conn.execute(
            "SELECT scale, vec FROM fv_vec_q8 WHERE kind = ? AND id = ?",
            (kind, event_id),
        ).fetchone()
        if cache_row is None:
            result.sample_mismatches.append(f"{label}: missing in fv_vec_q8")
        elif quantize_float32_vector(raw) is None:
            # all zero, or so small or large that its norm is not usable
            if cache_row != (0.0, b""):
                result.sample_mismatches.append(
                    f"{label}: vector without a direction is searchable"
                )
        else:
            similarity = 0.0
            if len(cache_row[1]) == DEFAULT_VECTOR_DIM:
                cached_vector = np.frombuffer(cache_row[1], dtype=np.int8)
                # score it the way a search does, so a wrong scale is noticed
                unit = source / np.linalg.norm(source)
                similarity = float(cached_vector.astype(np.float32) @ unit)
                similarity *= float(cache_row[0])
            if not Q8_MIN_SIMILARITY <= similarity <= 2 - Q8_MIN_SIMILARITY:
                result.sample_mismatches.append(
                    f"{label}: fv_vec_q8 similarity {similarity}"
                )
    return result


def _finish_database(
    conn: sqlite3.Connection, indexes: list[tuple[str, str]], full_check: bool
) -> None:
    """Switch to the runtime settings and check the file as a whole."""
    auto_vacuum = conn.execute("PRAGMA auto_vacuum").fetchone()[0]
    if auto_vacuum != AUTO_VACUUM_FULL:
        raise MigrationError(f"auto_vacuum is {auto_vacuum} instead of FULL")

    built = set(
        conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'index'")
    )
    if missing := [name for name, sql in indexes if (name, sql) not in built]:
        raise MigrationError(f"Indexes are missing: {', '.join(missing)}")

    if conn.execute("PRAGMA journal_mode = WAL").fetchone()[0] != "wal":
        raise MigrationError("Unable to switch the new database to WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    if conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] != 0:
        raise MigrationError("Unable to checkpoint the new database")

    check = "integrity_check" if full_check else "quick_check"
    logger.info("Running %s", check)
    problems = [row[0] for row in conn.execute(f"PRAGMA {check}(5)")]
    if problems != ["ok"]:
        raise MigrationError(f"{check} failed: {'; '.join(problems)}")


# target file handling


def _fsync(path: str) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _sidecars(path: str) -> list[str]:
    return [path + s for s in SIDECAR_SUFFIXES if os.path.lexists(path + s)]


def _file_identity(path: str) -> tuple[int, ...] | None:
    """Identify a file and its contents, inode numbers alone get reused."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _find_orphans(target: str) -> dict[str, tuple[int, ...]]:
    """Return the sidecar files of a target that itself does not exist."""
    found = {name: _file_identity(name) for name in _sidecars(target)}
    # checked last, a database created meanwhile owns the files found above
    if os.path.lexists(target):
        return {}
    return {name: identity for name, identity in found.items() if identity}


def _remove_orphans(target: str, orphans: dict[str, tuple[int, ...]]) -> None:
    """Delete the orphaned sidecar files that were there before the export.

    Any other sidecar may belong to a process that is creating the target right
    now, and deleting its WAL would lose data.

    Raises:
        MigrationError: When a sidecar appeared or changed since then
    """
    current = {name: _file_identity(name) for name in _sidecars(target)}
    # checked last, the caller handles a target that was created meanwhile
    if os.path.lexists(target):
        return
    # one that is gone again has no identity, but was not there before either
    if changed := [
        name
        for name, identity in current.items()
        if name not in orphans or (identity and identity != orphans[name])
    ]:
        raise MigrationError(
            f"{', '.join(changed)} was written by another process during the "
            "export, stop that process, then retry"
        )
    for name, identity in current.items():
        if identity:
            os.remove(name)


def _remove_database(path: str) -> None:
    """Delete an unfinished database together with its sidecar files."""
    for name in (path, *(path + suffix for suffix in SIDECAR_SUFFIXES)):
        try:
            os.remove(name)
        except FileNotFoundError:
            pass


def _processes_using(path: str) -> list[int]:
    """Return the other processes that have a file open, where /proc shows it."""
    pids: list[int] = []
    try:
        entries = [name for name in os.listdir("/proc") if name.isdigit()]
    except OSError:
        return pids
    for pid in entries:
        if int(pid) == os.getpid():
            continue
        try:
            fds = os.listdir(f"/proc/{pid}/fd")
        except OSError:
            # the process ended, or belongs to another user
            continue
        for fd in fds:
            try:
                link = os.readlink(f"/proc/{pid}/fd/{fd}")
            except OSError:
                # closed since the directory was listed, the others still count
                continue
            if link == path:
                pids.append(int(pid))
                break
    return pids


@contextmanager
def _exclusive_target(path: str) -> Iterator[None]:
    """Hold the lock that keeps SQLite connections out of an existing database.

    Taking it fails while any process has the database open in WAL mode, which
    Frigate always uses, even from another container on the same host. A
    rollback journal connection that is idle holds no lock, so open file
    descriptors are checked as well.

    The database must not be opened through SQLite in this process meanwhile.

    Raises:
        MigrationError: When the database is in use
    """
    in_use = (
        f"{path} is in use by another process, stop Frigate before replacing its "
        "database"
    )
    fd = os.open(path, os.O_RDWR)
    try:
        try:
            fcntl.lockf(
                fd,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
                SQLITE_SHARED_LOCK_LENGTH,
                SQLITE_SHARED_LOCK_START,
            )
        except (BlockingIOError, PermissionError):
            raise MigrationError(in_use) from None
        if pids := _processes_using(path):
            raise MigrationError(f"{in_use} (process {', '.join(map(str, pids))})")
        yield
    finally:
        os.close(fd)


def _settle_old_database(path: str) -> None:
    """Fold the WAL or hot journal of the old target into its main file.

    After this the old database is complete in a single file, so replacing that
    file is atomic: whenever the machine stops, the target is either the whole
    old database or the whole new one, never a new file next to an old WAL.

    Raises:
        MigrationError: When it is in use or is not a readable database
    """
    try:
        conn = _driver.connect(path, timeout=5.0, isolation_level=None)
        try:
            conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
            mode = conn.execute("PRAGMA journal_mode = DELETE").fetchone()[0]
        finally:
            conn.close()
    except _driver.Error as err:
        raise MigrationError(
            f"Unable to close the existing database {path} cleanly ({err}). Move "
            "it away together with its -wal, -shm, and -journal files, then retry"
        ) from None
    if mode != "delete":
        raise MigrationError(f"Unable to checkpoint the existing database {path}")


def _place_new_target(tmp_path: str, target: str) -> bool:
    """Move the finished database to a name that must still be free.

    Unlike a rename, a hard link never replaces a file, so a database that
    another process creates at the last moment is not overwritten and its WAL
    does not end up next to the new one.

    Returns:
        False when the target exists by now, nothing was changed then
    """
    try:
        os.link(tmp_path, target)
    except FileExistsError:
        return False
    os.remove(tmp_path)
    return True


def _replace_target(
    tmp_path: str, target: str, force: bool, orphans: dict[str, tuple[int, ...]]
) -> None:
    """Move the finished database into place.

    A WAL left over from the old database would be replayed on top of the new
    one, which then serves old rows while quick_check still reports ok, so no
    sidecar file may survive next to the target. Those in orphans were left
    without a database before the export started and are deleted.
    """
    if _sidecars(tmp_path):
        raise MigrationError("The new database was not closed cleanly")
    _fsync(tmp_path)

    # it may have been created while the export was running
    _check_target_free(target, force)

    directory = os.path.dirname(target)
    placed = False
    if not force or not os.path.exists(target):
        # without force there are none, the check above refuses them
        if force:
            _remove_orphans(target, orphans)
        _fsync(directory)
        placed = _place_new_target(tmp_path, target)
        if not placed and not force:
            raise MigrationError(
                f"{target} was created by another process during the export, stop "
                "that process, then pass --force to replace it"
            )

    if not placed:
        # Settling reports a database in use as locked. Asking first gives the
        # user the actual reason and leaves idle connections alone.
        with _exclusive_target(target):
            pass
        _settle_old_database(target)
        with _exclusive_target(target):
            for name in _sidecars(target):
                if not name.endswith("-shm") and os.path.getsize(name) > 0:
                    raise MigrationError(
                        f"{name} still holds data after closing the old database, "
                        "make sure nothing uses it, then retry"
                    )
                os.remove(name)
            _fsync(directory)
            os.replace(tmp_path, target)

    _fsync(directory)


def _check_target_free(target: str, force: bool) -> None:
    existing = [target] if os.path.lexists(target) else []
    existing += _sidecars(target)
    if existing and not force:
        raise MigrationError(
            f"{', '.join(existing)} already exists, pass --force to replace it"
        )


@contextmanager
def _export_lock(tmp_path: str) -> Iterator[None]:
    """Keep a second export from writing the same temporary file."""
    lock_path = f"{tmp_path}.lock"
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise MigrationError(f"Another export to {tmp_path} is running") from None
        try:
            yield
        finally:
            os.remove(lock_path)
    finally:
        os.close(fd)


def _resolve_tmpdir(requested: str | None, target: str) -> str:
    """Pick where the index build sorts, by default next to the target.

    The usual fallback is /tmp, which is often small or kept in memory.
    """
    path = os.path.abspath(
        requested or os.environ.get("SQLITE_TMPDIR") or os.path.dirname(target)
    )
    if not os.path.isdir(path) or not os.access(path, os.W_OK | os.X_OK):
        raise MigrationError(f"{path} is not a writable directory for SQLite to use")
    return path


# entry points


def migrate_postgres_to_sqlite(
    source_url: str,
    target_path: str,
    *,
    batch_size: int | None = None,
    force: bool = False,
    skip_vectors: bool = False,
    prebuild_vector_cache: bool = True,
    sqlite_tmpdir: str | None = None,
    verify_only: bool = False,
    full_check: bool = False,
    sample_size: int = DEFAULT_SAMPLE_SIZE,
) -> ExportReport:
    """Export a Frigate PostgreSQL database into a new SQLite database.

    The source is read in one read-only snapshot and never modified. Frigate
    can start on the result without running migrations or building indexes.

    Args:
        source_url: PostgreSQL connection URL
        target_path: Where to put the finished SQLite database
        batch_size: Upper limit for the per table number of rows per fetch
        force: Replace an existing target, which must not be in use
        skip_vectors: Leave out the embeddings, Frigate has to reindex them
        prebuild_vector_cache: Also fill the quantized vector search cache
        sqlite_tmpdir: Where the index build writes its temporary files
        verify_only: Compare an existing target with the source instead
        full_check: Run integrity_check instead of quick_check
        sample_size: Random rows per table to compare field by field

    Returns:
        What was copied, how long it took, and the verification results

    Raises:
        MigrationError: When a check, the copy, or the verification fails. On a
            verification failure the exception's report attribute is set.
    """
    if batch_size is not None and batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    if sample_size < 0:
        raise ValueError("sample_size must not be negative")

    # replacing a symlink would leave the file it points to in place
    target = os.path.realpath(target_path)
    report = ExportReport(
        source_url_redacted=redact_database_url(source_url), target_path=target
    )
    started = time.monotonic()

    if verify_only:
        _verify_existing(source_url, target, report, skip_vectors, sample_size)
    else:
        if os.path.isdir(target):
            raise MigrationError(f"{target} is a directory")
        if not os.path.isdir(os.path.dirname(target)):
            raise MigrationError(f"{os.path.dirname(target)} does not exist")
        _check_target_free(target, force)
        orphans = _find_orphans(target)
        if os.path.exists(target):
            # checked again before the switch, this only avoids a wasted export
            with _exclusive_target(target):
                pass
        tmpdir = _resolve_tmpdir(sqlite_tmpdir, target)
        tmp_path = f"{target}.tmp"

        with _export_lock(tmp_path):
            _remove_database(tmp_path)
            try:
                _build_database(
                    source_url,
                    tmp_path,
                    report,
                    batch_limit=batch_size,
                    vectors=not skip_vectors,
                    prebuild_cache=prebuild_vector_cache,
                    tmpdir=tmpdir,
                    full_check=full_check,
                    sample_size=sample_size,
                )
                report.target_size_bytes = os.path.getsize(tmp_path)
                _replace_target(tmp_path, target, force, orphans)
            finally:
                _remove_database(tmp_path)

    report.duration_seconds = round(time.monotonic() - started, 3)
    report.peak_rss_bytes = _peak_rss_bytes() or 0
    return report


def _raise_on_mismatch(report: ExportReport) -> None:
    if not report.verified_ok:
        failed = ", ".join(v.table for v in report.verifications if not v.ok)
        report.peak_rss_bytes = _peak_rss_bytes() or 0
        raise MigrationError(f"Verification failed for: {failed}", report=report)


def _build_database(
    source_url: str,
    tmp_path: str,
    report: ExportReport,
    *,
    batch_limit: int | None,
    vectors: bool,
    prebuild_cache: bool,
    tmpdir: str,
    full_check: bool,
    sample_size: int,
) -> None:
    """Write the complete, verified database to tmp_path and close it."""
    snapshot_started = time.monotonic()
    pg_conn = _connect_source(source_url)
    conn: sqlite3.Connection | None = None
    try:
        _check_source(pg_conn)
        _create_schema(tmp_path)

        conn = _open_build_connection(tmp_path)
        check_sqlite_schema(conn)
        indexes = _detach_indexes(conn)
        if vectors:
            if not try_load_sqlite_vec(conn):
                raise MigrationError(
                    "The sqlite-vec extension could not be loaded. Run inside the "
                    "Frigate container or pass --skip-vectors"
                )
            for statement in EMBEDDINGS_TABLES_SQL:
                conn.execute(statement)
            if prebuild_cache:
                for statement in _CACHE_SCHEMA_SQL:
                    conn.execute(statement)
        else:
            report.warnings.append(
                "Embeddings were skipped, semantic search needs a reindex"
            )

        for spec in TABLE_SPECS:
            report.tables.append(_copy_table(pg_conn, conn, spec, batch_limit))
        if vectors:
            for kind in VECTOR_TABLES:
                report.vectors.append(
                    _copy_vectors(
                        pg_conn,
                        conn,
                        kind,
                        batch_limit,
                        prebuild_cache,
                        report.warnings,
                    )
                )

        # Read with separate queries, so a bug in the copy is not repeated in
        # the check. The snapshot is released before the slow index build.
        logger.info("Reading the source counts and samples")
        table_facts = [_read_table_facts(pg_conn, s, sample_size) for s in TABLE_SPECS]
        vector_facts = {
            kind: _read_vector_facts(pg_conn, *VECTOR_TABLES[kind], sample_size)
            for kind in (VECTOR_TABLES if vectors else ())
        }
    finally:
        pg_conn.close()
        if conn is not None:
            conn.close()
    report.snapshot_seconds = round(time.monotonic() - snapshot_started, 3)

    _build_indexes(tmp_path, indexes, tmpdir, report)

    conn = _open_build_connection(tmp_path)
    try:
        # quick_check also asks the vec0 module about its tables
        if vectors and not try_load_sqlite_vec(conn):
            raise MigrationError("The sqlite-vec extension could not be loaded")
        _finish_database(conn, indexes, full_check)
        logger.info("Verifying the copied rows")
        for spec, facts in zip(TABLE_SPECS, table_facts):
            report.verifications.append(_verify_table(conn, spec, facts))
        for result, (kind, facts) in zip(report.vectors, vector_facts.items()):
            report.verifications.append(
                _verify_vectors(conn, kind, facts, result.filtered_rows, prebuild_cache)
            )
    finally:
        conn.close()

    _raise_on_mismatch(report)


def _verify_existing(
    source_url: str,
    target: str,
    report: ExportReport,
    skip_vectors: bool,
    sample_size: int,
) -> None:
    """Compare an existing database with the source, without changing either."""
    conn = open_sqlite_readonly(target, driver=_driver)
    try:
        check_sqlite_schema(conn)
        missing = [s.name for s in TABLE_SPECS if not sqlite_table_exists(conn, s.name)]
        if missing:
            raise MigrationError(f"{target} has no tables: {', '.join(missing)}")
        if not skip_vectors and not try_load_sqlite_vec(conn):
            raise MigrationError(
                "The sqlite-vec extension could not be loaded. Run inside the "
                "Frigate container or pass --skip-vectors"
            )
        cached = sqlite_table_exists(conn, "fv_vec_q8")

        pg_conn = _connect_source(source_url)
        try:
            _check_source(pg_conn)
            for spec in TABLE_SPECS:
                report.verifications.append(
                    _verify_table(
                        conn, spec, _read_table_facts(pg_conn, spec, sample_size)
                    )
                )
            for kind in () if skip_vectors else VECTOR_TABLES:
                facts = _read_vector_facts(pg_conn, *VECTOR_TABLES[kind], sample_size)
                report.verifications.append(
                    _verify_vectors(conn, kind, facts, 0, cached)
                )
        finally:
            pg_conn.close()
    finally:
        conn.close()

    report.target_size_bytes = os.path.getsize(target)
    _raise_on_mismatch(report)


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for migrate_pg_to_sqlite."""
    parser = argparse.ArgumentParser(
        prog="python3 -m frigate.db.tools.migrate_pg_to_sqlite",
        description="Export a Frigate PostgreSQL database into a new SQLite database.",
    )
    parser.add_argument(
        "--source",
        default=None,
        help=(
            "PostgreSQL connection URL. Defaults to the FRIGATE_DB_URL environment "
            "variable, which keeps the password out of the process list"
        ),
    )
    parser.add_argument(
        "--target",
        required=True,
        help="Path of the SQLite database to create (e.g. /config/frigate.db)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace an existing target, Frigate must be stopped",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=None,
        help=(
            "Upper limit for the rows fetched at once, to lower the memory use. "
            "Every table has its own default"
        ),
    )
    parser.add_argument(
        "--sqlite-tmpdir",
        default=None,
        help=(
            "Directory for the temporary files of the index build. Defaults to "
            "SQLITE_TMPDIR, then to the directory of the target"
        ),
    )
    parser.add_argument(
        "--skip-vectors",
        action="store_true",
        help="Leave out the embeddings, semantic search then needs a reindex",
    )
    parser.add_argument(
        "--no-prebuild-vector-cache",
        action="store_true",
        help="Let Frigate quantize the embeddings on the first search instead",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Compare an existing target with the source without copying anything",
    )
    parser.add_argument(
        "--full-check",
        action="store_true",
        help="Run the slower PRAGMA integrity_check instead of quick_check",
    )
    parser.add_argument(
        "--sample-size",
        type=int,
        default=DEFAULT_SAMPLE_SIZE,
        help=f"Random rows compared per table (default: {DEFAULT_SAMPLE_SIZE})",
    )
    parser.add_argument(
        "--report-path",
        default=None,
        help="Write a JSON report here, also when the verification fails",
    )
    return parser


def _write_report(path: str, report: ExportReport) -> None:
    try:
        with open(path, "w") as f:
            json.dump(report.to_dict(), f, indent=2)
    except OSError as err:
        logger.error("Unable to write the report to %s: %s", path, err)
        return
    logger.info("Wrote the report to %s", path)


def _raise_exit(signum: int, _frame: Any) -> None:
    # unwinds the stack, so the unfinished database is removed
    raise SystemExit(128 + signum)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    source = args.source or os.environ.get("FRIGATE_DB_URL", "").strip()
    if not source:
        parser.error("--source is required unless FRIGATE_DB_URL is set")
    if not source.startswith(("postgresql://", "postgres://")):
        parser.error("the source must be a postgresql:// URL")

    previous_handler = signal.signal(signal.SIGTERM, _raise_exit)
    try:
        report = migrate_postgres_to_sqlite(
            source,
            args.target,
            batch_size=args.batch_size,
            force=args.force,
            skip_vectors=args.skip_vectors,
            prebuild_vector_cache=not args.no_prebuild_vector_cache,
            sqlite_tmpdir=args.sqlite_tmpdir,
            verify_only=args.verify_only,
            full_check=args.full_check,
            sample_size=args.sample_size,
        )
    except MigrationError as err:
        logger.error("Export failed: %s", redact_message(str(err), source))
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
    except _EXPECTED_ERRORS as err:
        logger.error(
            "Export failed with %s: %s",
            type(err).__name__,
            redact_message(str(err), source),
        )
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous_handler)

    if args.report_path:
        _write_report(args.report_path, report)
    for warning in report.warnings:
        logger.warning("%s", warning)

    if args.verify_only:
        print(f"{report.target_path} matches the source.")
        return 0

    rows = sum(t.rows_copied for t in report.tables)
    vectors = sum(v.rows_copied for v in report.vectors)
    print(
        f"Export complete in {report.duration_seconds:.1f}s ({rows} rows, {vectors} "
        f"vectors, {report.target_size_bytes} bytes, "
        f"peak memory {report.peak_rss_bytes // 2**20} MiB)."
    )
    print("\nSet this in your config.yml to switch to SQLite:")
    print("database:")
    print("  engine: sqlite")
    print(f"  path: {report.target_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
