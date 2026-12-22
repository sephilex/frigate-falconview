# PostgreSQL and pgvector Setup for FalconView

FalconView supports PostgreSQL 16+ with the `pgvector` extension as an optional backend. SQLite remains the default and needs no setup.

## Do You Need PostgreSQL?

| Installation | Recommended backend |
|---|---|
| Up to 32 cameras, including up to 1 year of continuous recordings at home | SQLite |
| 32 to 128 cameras on a host with a dedicated GPU, 100M+ recording segments, or around a million embeddings | PostgreSQL 16 + `pgvector` |

These tiers are guidance, the larger one has not been measured. For the same 15M recording segments, PostgreSQL used about 12 GiB of disk space and SQLite 7.17 GiB. PostgreSQL support is maintained and tested together with SQLite, and the database can be moved in both directions: [to PostgreSQL](#3-migrate-an-existing-sqlite-database) and [back to SQLite](#5-migrate-back-to-sqlite).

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
- `--skip-verify`: Skip the verification after the copy. Not recommended.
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

The migration tool never modifies `frigate.db`. Before switching production writes over, you can revert at any time by changing `database.engine` back to `sqlite`. After Frigate has started writing new data to PostgreSQL, new events and recordings are not written back to SQLite. To keep them, export the database as described in the next section instead of reusing the old file.

## 5. Migrate Back to SQLite

`migrate_pg_to_sqlite` reads PostgreSQL in one read-only snapshot and never modifies it. The new database is built as `<target>.tmp`, verified, and only then moved into place, so a failed export leaves nothing behind. It already contains the migration history, all indexes, and the vector search cache, so Frigate starts on it without any further conversion.

On the RK3588 test host, with Frigate stopped and no CPU or memory limits, 15.8M rows and 130K embeddings took 1,008 s, with 112 MiB of memory, a 7.17 GiB database, and about 1 GiB of temporary files. Time and disk space grow with the size of the database.

### Trial Run Without Downtime

The export can run while Frigate is recording. Write to a different file to measure the time and disk space first. This takes a consistent snapshot, but recordings made afterwards are missing from it, so do not use it for the switch:

```bash
docker compose run --rm --no-deps --entrypoint python3 frigate \
  -m frigate.db.tools.migrate_pg_to_sqlite \
  --target /config/trial.db \
  --report-path /config/trial-report.json
```

Delete `trial.db` afterwards.

### Switch

1. Make sure the disk with `/config` has room for the new database and the temporary files of the index build, about 1 GiB for every 15M recording segments. The trial run shows the size of the database.
2. Stop Frigate and keep PostgreSQL running: `docker compose stop -t 120 frigate`. Nothing is recorded until step 6.
3. If an old `/config/frigate.db` is still there, move it away together with its `-wal` and `-shm` files. Use `--force` only to replace it for good.
4. Export the database:

```bash
docker compose run --rm --no-deps --entrypoint python3 frigate \
  -m frigate.db.tools.migrate_pg_to_sqlite \
  --target /config/frigate.db \
  --report-path /config/export-report.json
```

5. When the command succeeded, change `config.yml` and remove `url`:

```yaml
database:
  engine: sqlite
```

6. Remove `postgres` from the `depends_on` of the `frigate` service, then start Frigate: `docker compose up -d --no-deps frigate`.
7. Check that new recordings appear, then stop PostgreSQL: `docker compose stop postgres`. Keep `postgres-data` until you no longer need a way back.

The source URL is read from `FRIGATE_DB_URL`; `--source` overrides it, but then the password shows up in the process list.

Useful flags:
- `--force`: Replace an existing target. The tool refuses while another process uses it. If the target is missing, only sidecar files (`-wal`, `-shm`, `-journal`) that were already there when the export started are removed.
- `--sqlite-tmpdir`: Directory for the temporary files of the index build. Defaults to `SQLITE_TMPDIR`, then to the directory of the target.
- `--batch-size`: Upper limit for the rows fetched at once, to lower the memory use.
- `--skip-vectors`: Leave out the embeddings. Semantic search then needs a reindex.
- `--no-prebuild-vector-cache`: Let Frigate build the vector search cache on the first search instead.
- `--verify-only`: Compare an existing target with PostgreSQL without copying anything.
- `--full-check`: Run the slower `PRAGMA integrity_check` instead of `quick_check`.
- `--sample-size`: Random rows per table to compare field by field (default: 20).

### Going Back to PostgreSQL

- **Shortly after the switch**: restore the previous `config.yml` and `depends_on`, then start both services. Everything recorded since the switch is missing from PostgreSQL. Do not run the media sync in this state, it deletes the files of those recordings because the database does not know them.
- **To keep the new data**: run `migrate_sqlite_to_pg` again with `--restart`. This empties the PostgreSQL tables first, so make a backup with `pg_dump` before.
