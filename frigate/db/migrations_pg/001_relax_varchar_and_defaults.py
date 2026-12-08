"""PostgreSQL migration 001_relax_varchar_and_defaults.

Databases created from the first baseline.sql limit text columns with the
peewee max_length, which SQLite never enforced, so camera names, labels, ids,
and paths imported from SQLite or written by Frigate could be rejected. They
also lack the defaults the SQLite migrations add. This brings them in line
with the current baseline.sql, and does nothing on a database created from it.
"""

from typing import Any

import peewee as pw

SQL = pw.SQL

# tables created by baseline.sql
FRIGATE_TABLES = (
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

# defaults added by the upstream SQLite migrations, see baseline.sql
DEFAULTS = (
    ("event", "false_positive", "FALSE"),
    ("event", "has_clip", "TRUE"),
    ("event", "has_snapshot", "TRUE"),
    ("event", "retain_indefinitely", "FALSE"),
    ("event", "ratio", "1.0"),
    ("event", "data", "'{}'::jsonb"),
    ("recordings", "segment_size", "0"),
    ("user", "notification_tokens", "'[]'::jsonb"),
)

# changing varchar to text needs no table rewrite, and columns that are text
# already are skipped, so running this again is a no-op
RELAX_VARCHAR_SQL = (
    "DO $migration$\n"
    "DECLARE\n"
    "    col record;\n"
    "BEGIN\n"
    "    FOR col IN\n"
    "        SELECT c.table_name, c.column_name\n"
    "        FROM information_schema.columns AS c\n"
    "        WHERE c.table_schema = current_schema()\n"
    "            AND c.data_type = 'character varying'\n"
    "            AND c.table_name = ANY (ARRAY["
    + ", ".join(f"'{table}'" for table in FRIGATE_TABLES)
    + "])\n"
    "    LOOP\n"
    "        EXECUTE 'ALTER TABLE ' || quote_ident(col.table_name)\n"
    "            || ' ALTER COLUMN ' || quote_ident(col.column_name)\n"
    "            || ' TYPE TEXT';\n"
    "    END LOOP;\n"
    "END\n"
    "$migration$"
)


def migrate(migrator: Any, database: Any, fake: bool = False, **kwargs: Any) -> None:
    migrator.sql(RELAX_VARCHAR_SQL)

    for table, column, default in DEFAULTS:
        migrator.sql(
            f'ALTER TABLE "{table}" ALTER COLUMN "{column}" SET DEFAULT {default}'
        )

    migrator.sql(
        'CREATE INDEX IF NOT EXISTS "userreviewstatus_review_segment_id" '
        'ON "userreviewstatus" ("review_segment_id")'
    )


def rollback(migrator: Any, database: Any, fake: bool = False, **kwargs: Any) -> None:
    pass
