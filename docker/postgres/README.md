# PostgreSQL and pgvector Setup for FalconView

FalconView supports PostgreSQL 16+ with the `pgvector` extension as an optional backend for installations with large recording histories or high camera counts, while keeping SQLite as the default zero-config backend.

## 1. Start PostgreSQL with `pgvector`

Use the provided [docker-compose.example.yml](docker-compose.example.yml) as a starting point. It runs the FalconView image (`ghcr.io/sephilex/frigate-falconview:latest`) next to `pgvector/pgvector:pg16`. The database must be initialized with `--locale=C` so text sorting matches SQLite byte-order semantics:

```yaml
services:
  postgres:
    image: pgvector/pgvector:pg16
    shm_size: "1gb"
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
- `shm_size`: the Docker default of 64 MB for `/dev/shm` is too small for parallel queries and HNSW index builds. Parallel HNSW builds keep the graph in shared memory, so set `shm_size` larger than `maintenance_work_mem`.
- `maintenance_work_mem`: HNSW index builds after an import are much faster when the graph fits in memory. Raise it within the memory of the host (for example `1GB` for a few hundred thousand events).
- `jit=off`: Frigate's queries are short, and JIT compilation can add more time to them than it saves.
- `random_page_cost=1.1`: on SSD or NVMe storage, this lets the planner prefer index scans, such as the covering index behind the recordings summary, over sequential scans.
- `effective_cache_size`: set it to roughly half to three quarters of the memory available to PostgreSQL, so the planner knows how much of the indexes stay cached.
- `shared_buffers`: about a quarter of the memory available to PostgreSQL is a common starting point.
- `work_mem`: memory per sort or hash step of a query. The default is enough for Frigate; raise it carefully, since many connections can use it at once.

Settings are passed as extra `-c` arguments, for example:

```yaml
    command:
      - postgres
      - -c
      - maintenance_work_mem=512MB
      - -c
      - jit=off
      - -c
      - random_page_cost=1.1
```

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

After the import, the tool runs `VACUUM (ANALYZE)` on every imported table, before verification and before the import is marked complete. Rows written by `COPY` are not yet in the visibility map, so without it index only scans still read every heap page, and autovacuum may not reach a large insert only table for a long time. The log shows the elapsed time and the `relpages` and `relallvisible` counts for each table.

Databases migrated with an earlier build of the tool did not get this step. On a large database, run it once:

```bash
docker compose exec postgres psql -U frigate -d frigate -c 'VACUUM (ANALYZE, VERBOSE) recordings;'
```

### Recordings Summary Index (migration `002`)

PostgreSQL migration `002_recordings_summary_covering` replaces the `recordings_api_recordings_summary` index with `recordings_camera_start_time_covering`, which lets the recordings summary endpoints run as index only scans, and lowers `autovacuum_vacuum_insert_scale_factor` on `recordings` and `timeline` so the visibility map stays current. Frigate builds the index at startup, which blocks writes to `recordings` while it runs and can take several minutes on a large database.

To avoid that downtime, build the index ahead of time while Frigate is running. The migration then finds it and only drops the old index:

```bash
docker compose exec postgres psql -U frigate -d frigate -c 'CREATE INDEX CONCURRENTLY IF NOT EXISTS "recordings_camera_start_time_covering" ON "recordings" ("camera", "start_time") INCLUDE ("end_time", "duration", "motion", "objects");'
```

If a concurrent build is interrupted, it leaves an invalid index behind. Migration `002` drops an invalid `recordings_camera_start_time_covering` and builds it again.

### Startup Import Guard (`sqlite_import`)

When `engine: postgresql` is configured, PostgreSQL has no Frigate tables yet, and an existing SQLite `frigate.db` with data is present:
- `prompt` (default): Refuses to start with an empty PostgreSQL database and logs the exact migration command.
- `auto`: Automatically runs the SQLite to PostgreSQL migration on first boot under a PostgreSQL advisory lock, then continues startup. Increase container healthcheck `start_period` if migrating multi-GB databases.
- `ignore`: Ignores the local SQLite file and initializes a brand-new empty PostgreSQL database.

## 4. Rollback Safety

The migration tool never modifies `frigate.db`. Before switching production writes over, you can revert at any time by changing `database.engine` back to `sqlite`. After Frigate has started writing new data to PostgreSQL, new events and recordings are not written back to SQLite.
