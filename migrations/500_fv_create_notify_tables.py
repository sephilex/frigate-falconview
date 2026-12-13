"""Peewee migrations -- 500_fv_create_notify_tables.py.

Creates the FalconView notification tables: channels, rules and the delivery
history. FalconView migrations use the 500+ range so they never collide with
upstream migration numbers, and each one has a PostgreSQL counterpart with the
same file name in frigate/db/migrations_pg.

The column types match what peewee generates for the models in
frigate/models.py, timestamps are REAL like FloatField. Every statement is
idempotent, so running the migration again is a no-op.
"""

import peewee as pw

SQL = pw.SQL

TABLES = (
    """
    CREATE TABLE IF NOT EXISTS "fv_notify_channel" (
        "id" VARCHAR(36) NOT NULL PRIMARY KEY,
        "name" VARCHAR(100) NOT NULL,
        "channel_type" VARCHAR(32) NOT NULL,
        "enabled" INTEGER NOT NULL DEFAULT 1,
        "config" JSON NOT NULL,
        "secrets_encrypted" TEXT NOT NULL DEFAULT '',
        "created_at" REAL NOT NULL,
        "updated_at" REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS "fv_notify_rule" (
        "id" VARCHAR(36) NOT NULL PRIMARY KEY,
        "name" VARCHAR(100) NOT NULL,
        "enabled" INTEGER NOT NULL DEFAULT 1,
        "cameras" JSON NOT NULL,
        "zones" JSON NOT NULL,
        "labels" JSON NOT NULL,
        "severity" VARCHAR(16) NOT NULL DEFAULT 'alert',
        "days" JSON NOT NULL,
        "time_from" VARCHAR(5) NOT NULL DEFAULT '00:00',
        "time_to" VARCHAR(5) NOT NULL DEFAULT '24:00',
        "quiet_enabled" INTEGER NOT NULL DEFAULT 0,
        "quiet_from" VARCHAR(5) NOT NULL DEFAULT '23:00',
        "quiet_to" VARCHAR(5) NOT NULL DEFAULT '06:30',
        "profiles" JSON NOT NULL,
        "channel_ids" JSON NOT NULL,
        "cooldown_seconds" INTEGER NOT NULL DEFAULT 60,
        "media_mode" VARCHAR(16) NOT NULL DEFAULT 'snapshot',
        "created_at" REAL NOT NULL,
        "updated_at" REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS "fv_notify_delivery" (
        "id" VARCHAR(36) NOT NULL PRIMARY KEY,
        "channel_id" VARCHAR(36) NOT NULL,
        "channel_name" VARCHAR(100) NOT NULL DEFAULT '',
        "rule_id" VARCHAR(36) NULL,
        "rule_name" VARCHAR(100) NOT NULL DEFAULT '',
        "event_id" VARCHAR(64) NULL,
        "camera" VARCHAR(64) NULL,
        "summary" TEXT NOT NULL DEFAULT '',
        "status" VARCHAR(16) NOT NULL,
        "http_status" INTEGER NULL,
        "duration_ms" INTEGER NULL,
        "error_message" TEXT NULL,
        "is_test" INTEGER NOT NULL DEFAULT 0,
        "created_at" REAL NOT NULL
    )
    """,
)

# (index, table, column), the names peewee gives the model field indexes
INDEXES = (
    ("fvnotifychannel_channel_type", "fv_notify_channel", "channel_type"),
    ("fvnotifydelivery_channel_id", "fv_notify_delivery", "channel_id"),
    ("fvnotifydelivery_rule_id", "fv_notify_delivery", "rule_id"),
    ("fvnotifydelivery_event_id", "fv_notify_delivery", "event_id"),
    ("fvnotifydelivery_status", "fv_notify_delivery", "status"),
    ("fvnotifydelivery_created_at", "fv_notify_delivery", "created_at"),
)


def migrate(migrator, database, fake=False, **kwargs):
    for table in TABLES:
        migrator.sql(table)

    for index, table, column in INDEXES:
        migrator.sql(f'CREATE INDEX IF NOT EXISTS "{index}" ON "{table}" ("{column}")')


def rollback(migrator, database, fake=False, **kwargs):
    pass
