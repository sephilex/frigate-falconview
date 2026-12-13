"""PostgreSQL migration 500_fv_create_notify_tables.

PostgreSQL counterpart of migrations/500_fv_create_notify_tables.py, it
creates the FalconView notification channel, rule and delivery tables. Text
columns are TEXT like the relaxed baseline, JSON columns are JSONB, booleans
are BOOLEAN and the FloatField timestamps are DOUBLE PRECISION. Every
statement is idempotent, so running the migration again is a no-op.
"""

from typing import Any

import peewee as pw

SQL = pw.SQL

TABLES = (
    """
    CREATE TABLE IF NOT EXISTS "fv_notify_channel" (
        "id" TEXT NOT NULL PRIMARY KEY,
        "name" TEXT NOT NULL,
        "channel_type" TEXT NOT NULL,
        "enabled" BOOLEAN NOT NULL DEFAULT TRUE,
        "config" JSONB NOT NULL DEFAULT '{}'::jsonb,
        "secrets_encrypted" TEXT NOT NULL DEFAULT '',
        "created_at" DOUBLE PRECISION NOT NULL,
        "updated_at" DOUBLE PRECISION NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS "fv_notify_rule" (
        "id" TEXT NOT NULL PRIMARY KEY,
        "name" TEXT NOT NULL,
        "enabled" BOOLEAN NOT NULL DEFAULT TRUE,
        "cameras" JSONB NOT NULL DEFAULT '[]'::jsonb,
        "zones" JSONB NOT NULL DEFAULT '[]'::jsonb,
        "labels" JSONB NOT NULL DEFAULT '[]'::jsonb,
        "severity" TEXT NOT NULL DEFAULT 'alert',
        "days" JSONB NOT NULL DEFAULT '[0, 1, 2, 3, 4, 5, 6]'::jsonb,
        "time_from" TEXT NOT NULL DEFAULT '00:00',
        "time_to" TEXT NOT NULL DEFAULT '24:00',
        "quiet_enabled" BOOLEAN NOT NULL DEFAULT FALSE,
        "quiet_from" TEXT NOT NULL DEFAULT '23:00',
        "quiet_to" TEXT NOT NULL DEFAULT '06:30',
        "profiles" JSONB NOT NULL DEFAULT '[]'::jsonb,
        "channel_ids" JSONB NOT NULL DEFAULT '[]'::jsonb,
        "cooldown_seconds" INTEGER NOT NULL DEFAULT 60,
        "media_mode" TEXT NOT NULL DEFAULT 'snapshot',
        "created_at" DOUBLE PRECISION NOT NULL,
        "updated_at" DOUBLE PRECISION NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS "fv_notify_delivery" (
        "id" TEXT NOT NULL PRIMARY KEY,
        "channel_id" TEXT NOT NULL,
        "channel_name" TEXT NOT NULL DEFAULT '',
        "rule_id" TEXT NULL,
        "rule_name" TEXT NOT NULL DEFAULT '',
        "event_id" TEXT NULL,
        "camera" TEXT NULL,
        "summary" TEXT NOT NULL DEFAULT '',
        "status" TEXT NOT NULL,
        "http_status" INTEGER NULL,
        "duration_ms" INTEGER NULL,
        "error_message" TEXT NULL,
        "is_test" BOOLEAN NOT NULL DEFAULT FALSE,
        "created_at" DOUBLE PRECISION NOT NULL
    )
    """,
)

# the same index names as the SQLite migration and the peewee models
INDEXES = (
    ("fvnotifychannel_channel_type", "fv_notify_channel", "channel_type"),
    ("fvnotifydelivery_channel_id", "fv_notify_delivery", "channel_id"),
    ("fvnotifydelivery_rule_id", "fv_notify_delivery", "rule_id"),
    ("fvnotifydelivery_event_id", "fv_notify_delivery", "event_id"),
    ("fvnotifydelivery_status", "fv_notify_delivery", "status"),
    ("fvnotifydelivery_created_at", "fv_notify_delivery", "created_at"),
)


def migrate(migrator: Any, database: Any, fake: bool = False, **kwargs: Any) -> None:
    for table in TABLES:
        migrator.sql(table)

    for index, table, column in INDEXES:
        migrator.sql(f'CREATE INDEX IF NOT EXISTS "{index}" ON "{table}" ("{column}")')


def rollback(migrator: Any, database: Any, fake: bool = False, **kwargs: Any) -> None:
    pass
