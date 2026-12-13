"""PostgreSQL schema migrations that follow the 001-035 baseline.

frigate/db/pg_schema/baseline.sql already contains the schema produced by the
upstream SQLite migrations 001 through 035, which are recorded as applied in
migratehistory when the schema is created. Every upstream migration after 035
needs a PostgreSQL counterpart in this directory with the same file name, for
example 036_add_column.py, written against PostgreSQL types. peewee_migrate
runs them in name order and records them in the same migratehistory table.

FalconView extension tables use the 500+ range, for example
500_fv_create_notify_tables.py, so they never collide with the upstream
036+ numbers. Each one is paired with a SQLite migration of the same name in
migrations/, written against SQLite types.
"""
