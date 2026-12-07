# PostgreSQL and pgvector Setup for FalconView

FalconView supports PostgreSQL 16+ with the `pgvector` extension as an optional backend for installations with large recording histories or high camera counts, while keeping SQLite as the default zero-config backend.

## 1. Start PostgreSQL with `pgvector`

Use the provided [docker-compose.example.yml](docker-compose.example.yml) as a starting point. The database must be initialized with `--locale=C` so text sorting matches SQLite byte-order semantics:

```yaml
services:
  postgres:
    image: pgvector/pgvector:pg16
    environment:
      POSTGRES_DB: frigate
      POSTGRES_USER: frigate
      POSTGRES_PASSWORD: change_me
      POSTGRES_INITDB_ARGS: "--locale=C --encoding=UTF8"
```

## 2. Configure Frigate

Add the `database` section to your `config.yml`. Store the connection string in an environment variable (such as `FRIGATE_DB_URL`) so passwords are not committed in plain text:

```yaml
database:
  engine: postgresql
  url: "{FRIGATE_DB_URL}"
  sqlite_import: prompt # prompt (default), auto, or ignore
  pool:
    stale_timeout: 300
    statement_timeout_ms: 30000
    hnsw_ef_search: 128
```

## 3. Migrate an Existing SQLite Database

The migration tool opens `frigate.db` strictly read-only and copies rows via `COPY FROM STDIN` with per-batch transactional checkpoints. If interrupted, re-running the same command resumes cleanly without duplicates.

1. Stop your running Frigate container.
2. Run the one-command offline migration:

```bash
docker compose run --rm frigate \
  python3 -m frigate.db.tools.migrate_sqlite_to_pg \
  --source /config/frigate.db \
  --target "$FRIGATE_DB_URL" \
  --report-path /config/migration-report.json
```

Useful flags:
- `--batch-size 50000`: Rows copied per transaction batch.
- `--rebuild-vectors`: Skip copying `sqlite-vec` tables and let Frigate reindex embeddings after startup.
- `--restart`: Truncate target PostgreSQL tables and restart from scratch.
- `--verify-only`: Re-run row count, fingerprint, and sampled field checks without copying data.

3. Start Frigate normally with `database.engine: postgresql`.

### Startup Import Guard (`sqlite_import`)

When `engine: postgresql` is configured, PostgreSQL has no Frigate tables yet, and an existing SQLite `frigate.db` with data is present:
- `prompt` (default): Refuses to start with an empty PostgreSQL database and logs the exact migration command.
- `auto`: Automatically runs the SQLite to PostgreSQL migration on first boot under a PostgreSQL advisory lock, then continues startup. Increase container healthcheck `start_period` if migrating multi-GB databases.
- `ignore`: Ignores the local SQLite file and initializes a brand-new empty PostgreSQL database.

## 4. Rollback Safety

The migration tool never modifies `frigate.db`. Before switching production writes over, you can revert at any time by changing `database.engine` back to `sqlite`. After Frigate has started writing new data to PostgreSQL, new events and recordings are not written back to SQLite.
