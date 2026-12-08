# PostgreSQL and pgvector Setup for FalconView

FalconView supports PostgreSQL 16+ with the `pgvector` extension as an optional backend for installations with large recording histories or high camera counts, while keeping SQLite as the default zero-config backend.

## 1. Start PostgreSQL with `pgvector`

Use the provided [docker-compose.example.yml](docker-compose.example.yml) as a starting point. It runs the FalconView image (`ghcr.io/sephilex/frigate-falconview:latest`) next to `pgvector/pgvector:pg16`. The database must be initialized with `--locale=C` so text sorting matches SQLite byte-order semantics:

```yaml
services:
  postgres:
    image: pgvector/pgvector:pg16
    shm_size: "256mb"
    command: ["postgres", "-c", "maintenance_work_mem=512MB"]
    environment:
      POSTGRES_DB: frigate
      POSTGRES_USER: frigate
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?set POSTGRES_PASSWORD in .env}
      POSTGRES_INITDB_ARGS: "--locale=C --encoding=UTF8"
```

Keep the secrets in a `.env` file next to the compose file (do not commit it):

```dotenv
POSTGRES_PASSWORD=your-password
FRIGATE_DB_URL=postgresql://frigate:your-password@postgres:5432/frigate
```

`FRIGATE_DB_URL` is a URL, so every character of the password other than letters, digits, and `-._~` must be percent-encoded in it (for example `@` is `%40`, `:` is `%3A`, `/` is `%2F`, and `%` is `%25`). `POSTGRES_PASSWORD` stays unencoded. To encode a password:

```bash
python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' 'p@ss:w/rd'
```

Tuning notes:
- `shm_size: "256mb"`: the Docker default of 64 MB for `/dev/shm` is too small for parallel queries and HNSW index builds.
- `maintenance_work_mem`: HNSW index builds after an import are much faster when the graph fits in memory. Raise it within the memory of the host (for example `1GB` for a few hundred thousand events).

## 2. Configure Frigate

Add the `database` section to your `config.yml`. The compose example passes `FRIGATE_DB_URL` into the Frigate container, so the password is never committed in plain text:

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

### PgBouncer

Frigate applies per-session settings (`statement_timeout`, `hnsw.ef_search`) through the libpq `options` startup parameter, and the migration tool holds a session advisory lock. PgBouncer rejects the `options` parameter unless it is listed in `ignore_startup_parameters`, in which case the settings are silently dropped, and in transaction pooling mode session settings and advisory locks do not persist between transactions. Connect Frigate and the migration tool to PostgreSQL directly. If PgBouncer is required, use session pooling, list `options` in `ignore_startup_parameters`, and set the settings as role defaults instead (for example `ALTER ROLE frigate SET statement_timeout = '30s'`).

## 3. Migrate an Existing SQLite Database

The migration tool opens `frigate.db` strictly read-only from one consistent snapshot and copies rows via `COPY FROM STDIN`. Each batch and its checkpoint commit in one transaction, so if the tool is interrupted, re-running the same command resumes cleanly without duplicates. The import is only marked complete once every table, embedding index, and verification check succeeded.

1. Stop your running Frigate container: `docker compose stop frigate`.
2. Make sure PostgreSQL is running: `docker compose up -d postgres`.
3. Run the one-command offline migration:

```bash
docker compose run --rm --no-deps --entrypoint python3 frigate \
  -m frigate.db.tools.migrate_sqlite_to_pg \
  --source /config/frigate.db \
  --report-path /config/migration-report.json
```

`--entrypoint python3` replaces the image's s6-overlay `/init`, so Frigate itself never starts next to the migration, and `--no-deps` leaves the running `postgres` service alone. The target URL is read from the `FRIGATE_DB_URL` environment variable, so the password does not appear in the process list; `--target` overrides it.

Useful flags:
- `--batch-size 50000`: Maximum rows copied per transaction batch. Batches also end early once about 16 MB of data is buffered, which bounds memory use for large thumbnails and embeddings.
- `--rebuild-vectors`: Skip copying `sqlite-vec` tables and let Frigate reindex embeddings after startup. Use it if an embedding contains NaN or Infinity, which pgvector rejects; the tool stops and names the affected event in that case.
- `--restart`: Truncate target PostgreSQL tables and restart from scratch. Required when the target tables already hold rows that no earlier migration run created.
- `--verify-only`: Re-run row count, fingerprint, and sampled field checks without copying data.
- `--immutable`: Open `frigate.db` with SQLite `immutable=1`, for read-only mounts where the `-shm` file cannot be created. Only use it when nothing writes to the database.

The report at `--report-path` is written even when verification fails, with password hashes redacted and large values truncated. Review status rows that reference deleted review segments are skipped (PostgreSQL enforces that foreign key) and listed as a warning.

4. Start Frigate normally with `database.engine: postgresql`: `docker compose up -d frigate`.

### Startup Import Guard (`sqlite_import`)

When `engine: postgresql` is configured, PostgreSQL has no Frigate tables yet, and an existing SQLite `frigate.db` with data is present:
- `prompt` (default): Refuses to start with an empty PostgreSQL database and logs the exact migration command.
- `auto`: Automatically runs the SQLite to PostgreSQL migration on first boot under a PostgreSQL advisory lock, then continues startup. Increase container healthcheck `start_period` if migrating multi-GB databases.
- `ignore`: Ignores the local SQLite file and initializes a brand-new empty PostgreSQL database.

## 4. Rollback Safety

The migration tool never modifies `frigate.db`. Before switching production writes over, you can revert at any time by changing `database.engine` back to `sqlite`. After Frigate has started writing new data to PostgreSQL, new events and recordings are not written back to SQLite.
