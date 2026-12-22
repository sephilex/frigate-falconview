# FalconView

**High-scale SQLite performance, memory governance, and an optional PostgreSQL 16 + `pgvector` backend for Frigate NVR `v0.18.4`.**

\[English\] | [简体中文](README_CN.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Upstream Base](https://img.shields.io/badge/Upstream-Frigate%20v0.18.4-blue.svg)](https://github.com/blakeblackshear/frigate/releases/tag/v0.18.4)
[![PostgreSQL 16 + pgvector](https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-336791.svg)](docker/postgres/README.md)

**FalconView** is an independent community fork based on upstream [Frigate NVR](https://github.com/blakeblackshear/frigate) (`v0.18.4`). It is not affiliated with, sponsored by, or endorsed by Frigate, Inc.

FalconView keeps full configuration and API compatibility with upstream `0.18.4` (so existing SQLite setups can drop it in directly), while solving the real-world bottlenecks that appear on long-retention multi-camera NVR hosts (10M+ recording segments, 100K+ semantic embeddings, and compact 8 GiB ARM64/x86 SBCs):

- **Drop-in SQLite query & cleanup acceleration**: index-bounded time predicates, keyset pagination, recursive index jump scans, and threadpool offloading cut multi-second API and cleanup stalls down to milliseconds.
- **Memory governance**: default `MALLOC_ARENA_MAX=2`, glibc `malloc_trim(0)` heap reclamation, idle unloading for the semantic search text encoder, split `jina-clip-v2` model support, configurable SQLite page cache, and disk-space-gated startup `VACUUM`.
- **Fast semantic search on SQLite**: an in-memory `int8` vector index answers warm searches over 130K embeddings in about 0.2 s, and is unloaded when idle.
- **Optional PostgreSQL 16 + `pgvector` backend**: lock-free MVCC reads/writes, online `autovacuum`, and HNSW vector search for very large installations, with verified offline migration tools in both directions.
- **Heterogeneous CPU affinity**: pin detector processes (such as RK3588 RKNN runners) to big cores via `FRIGATE_DETECTOR_CPU_AFFINITY`.

---

## Container Images

Multi-architecture and Rockchip RK3588 images are published to GitHub Container Registry by [`.github/workflows/falconview-release.yml`](.github/workflows/falconview-release.yml):

| Variant | Platforms | Image Tags | Notes |
|---|---|---|---|
| Standard | `linux/amd64`, `linux/arm64` | `ghcr.io/sephilex/frigate-falconview:latest`<br>`ghcr.io/sephilex/frigate-falconview:edge`<br>`ghcr.io/sephilex/frigate-falconview:<version>` | `:latest` tracks stable `vX.Y.Z` tags; `:edge` tracks the `FalconView` branch |
| Rockchip (RKMPP + RKNN) | `linux/arm64` | `ghcr.io/sephilex/frigate-falconview:latest-rk`<br>`ghcr.io/sephilex/frigate-falconview:edge-rk`<br>`ghcr.io/sephilex/frigate-falconview:<version>-rk` | Built via `docker/rockchip/rk.hcl` for RK3588 and compatible Rockchip SoCs |

Every CI run verifies the built images against live unit and integration suites (including SQLite + PostgreSQL 16 with `pgvector` on `amd64`, core runtime + unit tests on native `arm64`, `ruff`, `mypy`, and OpenAPI auth spec validation).

---

## What FalconView Changes vs. Upstream `v0.18.4`

### 1. Large-Table Query & Cleanup Optimization (SQLite and PostgreSQL)
- **Index-bounded recording & retention queries**: `GET /{camera}/recordings`, `no_recordings`, `vod_ts`, `POST /api/reviews/delete`, `RecordingCleanup`, and `EventCleanup` bound `start_time` using `MAX_SEGMENT_DURATION` (plus `has_snapshot` / `has_clip` filters on event cleanup) so database engines seek on composite `(camera, start_time)` indexes instead of scanning every historical row for a camera.
- **Bounded `GET /api/events/search` review join**: replaces unbounded `reviewsegment` scans (`json_extract(data) LIKE '%id%'` across tens of thousands of segments) with a `ReviewSegment.start_time` window derived from the cached maximum review segment duration for the queried cameras.
- **Non-blocking FastAPI handlers**: heavy database routes (`/recordings`, `/recordings/summary`, and related event/review endpoints) run as synchronous handlers in the worker threadpool instead of blocking the `async` event loop (preventing WebSocket and `nginx` `auth_request` stalls).
- **Orphan camera jump scan**: `RecordingCleanup` replaces `WHERE camera NOT IN (...)` full-table scans with a recursive CTE loose index scan (`WITH RECURSIVE cams(c) AS ...`).
- **Bounded storage bandwidth probe & keyset cleanup**: `StorageMaintainer` caps the `>= 50` segment check with `LIMIT 50` instead of counting millions of rows, and iterates expired segment eviction in 5,000-row keyset pages (`RECORDINGS_PAGE_SIZE = 5000`) so emergency disk cleanup never loads 10M+ rows into memory.
- **Smaller delete batches & resilient background loops**: `RecordingCleanup` caps `DELETE ... IN (...)` batches at `MAX_DELETES = 5000` (down from 100,000), isolates transient lock/filesystem errors in cleanup threads, and fixes `pre_capture` boundary retention.

### 2. Memory Governance & Embedding Efficiency
- **`MALLOC_ARENA_MAX=2` + `malloc_trim(0)`**: `docker/main/rootfs/etc/s6-overlay/s6-rc.d/frigate/run` exports `MALLOC_ARENA_MAX="${MALLOC_ARENA_MAX:-2}"` for the main process and all child workers, and [`frigate/util/memory.py`](frigate/util/memory.py) calls glibc `malloc_trim(0)` after periodic cleanup and model unload to return freed heap pages to the OS.
- **Idle text-encoder unloading (`semantic_search.text_model_idle_unload`)**: unloads the `jinav1` (or split `jinav2`) text encoder ONNX session after the configured idle seconds (recommended: `600`) while keeping the tokenizer in memory for fast offline reload on the next search query.
- **Split `jina-clip-v2` model support**: [`frigate/embeddings/onnx/jina_v2_embedding.py`](frigate/embeddings/onnx/jina_v2_embedding.py) automatically uses `text_fp16.onnx` and `vision_fp16.onnx` when present in the `jinaai/jina-clip-v2` model cache directory, so text queries skip executing the vision tower on a dummy `512x512` image (cosine similarity `1.0` against the combined model).
- **Configurable SQLite cache & safe startup `VACUUM`**: `database.sqlite.cache_size_mb` (default `512`) lets memory-constrained hosts reduce per-connection page cache (for example to `128` or `256` MB). `database.sqlite.vacuum` adds `enabled`, `interval_days`, `min_freelist_ratio`, and `require_free_disk_ratio` (default `2.0`), automatically checking free space on both the database directory and `/tmp` before running `VACUUM` so multi-GB databases never fill a small `/tmp` tmpfs.

### 3. Optional PostgreSQL 16 + `pgvector` Backend & Offline Migration
- **Full runtime parity**: configured via `database.engine: postgresql` and `database.url: "{FRIGATE_DB_URL}"`, with per-process `psycopg2` connection pools (`main: 48`, `embeddings: 8`, `record: 4`, `migrate: 2`, `tool: 4`), configurable timeouts (`statement_timeout_ms`, `maintenance_statement_timeout_ms`), fork-safe pool cleanup, `C` collation byte-order parity, BRIN time indexes on `recordings` and `timeline`, LZ4 TOAST compression, and aggressive `autovacuum` (`scale_factor=0.02`) on high-churn tables.
- **`pgvector` HNSW semantic search**: builds cosine HNSW indexes (`m = 16`, `ef_construction = 64`) with session-level `database.pool.hnsw_ef_search` (default `128`). Filtered searches (`event_ids` present) use `WITH candidates AS MATERIALIZED (...)` for exact recall instead of approximate post-filtering.
- **Resumable offline migration tool**: `python3 -m frigate.db.tools.migrate_sqlite_to_pg` reads SQLite strictly read-only from one consistent snapshot, streams batches via `COPY FROM STDIN` with per-batch transactional checkpoints (`frigate_migration_state`), verifies row counts, time min/max fingerprints, sampled rows, and vector cosine distances, and writes a redacted JSON report (`--report-path`).
- **Startup import guard (`database.sqlite_import`)**: defaults to `prompt` (refuses to start on an empty PostgreSQL database when an existing `frigate.db` holds data), with `auto` and `ignore` options.

### 4. Heterogeneous CPU Affinity & Operational Tuning
- **`FRIGATE_DETECTOR_CPU_AFFINITY`**: accepts standard Linux CPU list syntax (`4-7`, `4-5,7`) in [`frigate/object_detection/base.py`](frigate/object_detection/base.py) to pin `DetectorRunner` and `AsyncDetectorRunner` (plus child ZMQ/NPU threads) to performance cores on big.LITTLE SoCs like RK3588.
- **Graceful shutdown recommendation**: for multi-camera deployments, set `stop_grace_period: 60s` in Docker Compose (or `docker stop -t 60 frigate`) so all camera pipelines and SQLite WAL threads exit cleanly rather than hitting Docker's default 10s `SIGKILL` (`137`).

---

## Three-Way Comparison

| Dimension | Upstream Frigate `v0.18.4` | FalconView (SQLite) | FalconView (PostgreSQL 16 + `pgvector`) |
|---|---|---|---|
| **Concurrency & locking** | SQLite single writer lock + write queue; bulk deletes stall writes | Same SQLite engine, but sub-ms queries and 5,000-row batches cut lock contention dramatically | Native MVCC concurrent reads/writes; per-process pools + `statement_timeout` protection |
| **Large-table queries & cleanup** (10M+ rows) | Unbounded `end_time` / `NOT IN` / `json_extract` scans; `async def` routes can stall the event loop | Index-bounded `start_time` queries, recursive index jump scan, `LIMIT 50` probe, threadpool execution | Same query optimizations plus BRIN time indexes, LZ4 TOAST compression, and SSD planner tuning (`random_page_cost=1.1`) |
| **Vacuum & space reclamation** | Startup `VACUUM` lacks a disk-space check; fixed ~512 MB/conn cache | Configurable `cache_size_mb` and space-gated/toggleable startup `VACUUM` | Online background `autovacuum` (`scale_factor=0.02` on `recordings` and `timeline`); zero startup `VACUUM` stalls |
| **Semantic vector search** | `sqlite-vec` brute-force scan; text encoder stays resident | In-memory `int8` index with idle unload (`vector_index_idle_unload`), falls back to `sqlite-vec`; plus `text_model_idle_unload` and split `jina-clip-v2` | `pgvector` HNSW index scan + `MATERIALIZED CTE` exact filtered search + idle model unload |
| **Memory governance** | Default glibc arenas; no heap trim; resident text encoder | `MALLOC_ARENA_MAX=2`, `malloc_trim(0)`, 5,000-row cleanup paging, idle model unload, tunable DB cache | Same app-level memory governance + drops Frigate's SQLite page cache; separate bounded `postgres` container |
| **Detector CPU affinity** | None | `FRIGATE_DETECTOR_CPU_AFFINITY` pins detector processes to big cores | Same as FalconView (SQLite) |
| **Disk footprint** | Smallest single file: **~6.91 GiB** (14.49M rows + 122.5K vectors) | Single file: **7.17 GiB** (14.93M rows + 130.3K vectors, including the covering index and vector cache) | ~1.7x SQLite: **~12 GiB** for the same data (tables, indexes, 477 MB HNSW index, and WAL) |
| **Deployment complexity** | Zero external dependencies | Drop-in image replacement, zero external dependencies | Adds a `pgvector/pgvector:pg16` container, `.env` secrets, and a one-time offline migration (reversible) |

---

## Real-World Benchmarks (RK3588 + 14.49M Rows)

All measurements below were collected on a single production-scale ARM64 NVR host (Rockchip RK3588: 4 x Cortex-A55 + 4 x Cortex-A76, 7.7 GiB RAM + 3.9 GiB `zram0` swap, NVMe/SSD storage, 10 active cameras out of 13 configured, dual RKNN `frigate-fp16-yolov9-s` 320x320 detectors pinned to cores `4-7`, 278-day continuous retention, JinaV1 `small` semantic search).

- **Dataset size**: `frigate.db` **6.91 GiB**, `recordings` **14,493,835** rows (**2,236,735** rows in the tested single camera), `timeline` **487,184**, `event` **202,088**, `reviewsegment` **108,788**, `previews` **49,092**, `vec_thumbnails` **122,496** x 768-dim vectors.
- **Database settings**: SQLite read-only benchmark with `cache_size = 128 MB`; PostgreSQL 16 steady-state container (`mem_limit: 1536m`, `shm_size: 256mb`, `shared_buffers=384MB`, `work_mem=4MB`, `maintenance_work_mem=128MB`, `random_page_cost=1.1`, `jit=off`, `hnsw.ef_search=128`).

### 1. Query & Semantic Search Latency

| Workload | Result Size | Upstream `v0.18.4` SQL<br>(SQLite) | FalconView (SQLite)<br>Cold / Warm | FalconView (PG16 + `pgvector`)<br>Cold / Warm | Notes |
|---|---|---:|---:|---:|---|
| **1h camera recordings**<br>`GET /{cam}/recordings` | 115 rows | **42,618 ms** (42.6 s) | **1.69 ms / 1.29 ms** | **16.79 ms / 1.01 ms** | ~33,000x to 42,000x faster via `start_time` lower bound |
| **Oldest-1h expiration scan**<br>`RecordingCleanup` | 101 rows | **39,932 ms** (39.9 s) | **2.38 ms / 0.22 ms** | **0.90 ms / 0.52 ms** | ~76,000x to 180,000x faster; avoids 278-day per-camera scan |
| **Orphan camera discovery**<br>`NOT IN` vs recursive scan | 12 cams / 0 orphan | **34,618 ms** (34.6 s) | **6.82 ms / 0.22 ms** | **4.12 ms / 0.81 ms** | ~42,000x to 150,000x faster; avoids 14.49M-row full scan |
| **Bandwidth segment check**<br>`COUNT(*)` vs `LIMIT 50` | 2.24M vs 50 | **776.11 ms / 189.82 ms** | **0.14 ms / 0.01 ms** | **2.45 ms / 0.37 ms** | Sub-ms existence probe |
| **Global semantic search Top-20**<br>122,496 x 768-dim vectors | 20 hits | **4,859 ms / 3,102 ms** | See the SQLite update below | **82.29 ms / 2.39 ms**<br>(min **2.26 ms**) | HNSW is ~1,300x faster warm than the `sqlite-vec` scan; **20/20** exact Top-20 overlap |
| **Filtered semantic search Top-20**<br>2,000 embedded camera events | 20 hits | **2,117 ms / 1,233 ms** | See the SQLite update below | **185.75 ms / 36.60 ms**<br>(min **27.61 ms**) | ~34x faster than the `sqlite-vec` scan via `MATERIALIZED CTE` exact filtering |
| **Full 278-day hourly summary**<br>2.24M rows -> 6,539 to 6,542 buckets | ~6.5K rows | **2,868 ms / 2,273 ms** | **2,868 ms / 2,273 ms** | **13,444 ms** (at `work_mem=4MB`) | Honest trade-off: see note below |

> **Why PG16 was slower on the full 278-day hourly summary**:
> `recordings_summary` groups by an expression (`start_time::integer / 3600`), so PostgreSQL lacks expression statistics and overestimates 6,539 actual hourly buckets as ~949K groups. Under a conservative `work_mem=4MB`, PG16 chose a 16-partition disk-spilling `HashAggregate`, and ~12.9% of `recordings` pages had not yet been `VACUUM`ed to `all-visible` right after bulk import (forcing heap fetches during `Index Only Scan`). Since then, the covering index of migration `002` and a `VACUUM` brought the first uncached request down to **2,268 ms**, about the same as SQLite.

**SQLite update (December 2026)**: the same host was moved back from PostgreSQL to SQLite with the current version. It now holds **14,925,252** recordings and **130,291** embeddings.

| Workload | Cold | Warm | Conditions |
|---|---:|---:|---|
| 1h camera recordings, 30 rows | **10.6 ms** | **5.2 ms** | Limited container (A) |
| Recorded days, all cameras, 306 days | **291 ms** | **18 ms** | Limited container (A) |
| Reviews of the last 24 hours | **435 ms** | **177 ms** | Limited container (A) |
| Global semantic search Top-100, 130,289 vectors | **5,740 ms** | **216 ms** | Limited container (A) |
| Semantic search Top-100 within 500 events | **53 ms** | **3.4 ms** | Limited container (A) |
| Full 309-day hourly summary of one camera, 2.30M rows | Not measured | **1,425 ms** | Live production container (B) |

- (A) An isolated container limited to 2 CPUs on the four small Cortex-A55 cores and 768 MiB of memory, while Frigate kept running. Expect faster results without these limits.
- (B) The live Frigate container with all cameras recording. The previous single grouped query took 3,198 ms for the same response, SQLite now sums up the recordings hour by hour.
- The first semantic search loads the vector index into memory, which takes about 150 MiB. After `vector_index_idle_unload` seconds without a search the memory is released again.

Additional historical pre-patch production measurements on 2.21M-row / ~90K-review datasets:
- **`POST /api/reviews/delete` segment lookup**: **63.55 s -> 9 ms** (identical result set).
- **`GET /api/events/search` review-segment join**: **60 to 130 s -> 0.7 s** (verified identical across 3 x 200 random events).
- **Split `jina-clip-v2` text query latency** (Intel UHD 630): **~2.7 s -> ~0.12 s** (cosine similarity `1.0`).

### 2. Memory, Disk & Runtime Progression (Same RK3588 7.7 GiB Host)

| Stage | `frigate` Container RAM | Key Process RSS | PostgreSQL Container RAM | Host `zram0` Swap / Avail RAM | Notes |
|---|---:|---|---:|---|---|
| **Upstream `0.18.x` (unpatched)** | OOM at `3 GiB` limit | Unbounded glibc arenas; ~512 MB/conn cache; resident text encoder | None | Required raising `mem_limit` to `4g` + swap | 10-camera workload triggered container OOM at 3 GiB |
| **Upstream `0.18.3-rk` + query/affinity patches only** | **2.84 GiB / 4 GiB** | `main`: 646 MB<br>`embeddings_manager`: **214 to 220 MB**<br>`recording_manager`: **149 to 154 MB** | None | Swap `3.2 / 3.9 GiB` | Before FalconView `MALLOC_ARENA_MAX=2`, `malloc_trim`, `cache_size_mb`, and idle unload |
| **FalconView (SQLite mode)**<br>`cache_size_mb=128`, `text_model_idle_unload=600` | **2.60 to 3.26 GiB / 4 GiB** | `embeddings_manager`: **86 to 117 MB**<br>`recording_manager`: **97 MB** | None | Swap `1.7 / 3.9 GiB`<br>Avail `2.1 / 7.7 GiB` | Steady across multi-hour runs; dual RKNN at 41 to 49 ms |
| **FalconView (SQLite mode), after moving back from PG16**<br>30 min live uptime, `cache_size_mb=128` | **~2.4 GiB / 4 GiB** | Not measured | None | Swap `~2.6 / 3.9 GiB`<br>Avail `~2.8 / 7.7 GiB` | No PostgreSQL container needed; export of 15.8M rows + 130K vectors took **1,008 s (~17 min)** with a peak of **112 MiB** RSS, for about 20 minutes of downtime |
| **FalconView (PG16 + `pgvector` mode)**<br>13h live uptime, `shared_buffers=384MB` | **2.22 GiB / 4 GiB** | Frigate drops per-process SQLite page caches | **428 MiB / 1.5 GiB** | Avail **2.1 / 7.7 GiB** | Combined Frigate + PG16 RAM is **~2.64 GiB**; dual RKNN steady at **42.9 to 43.2 ms**; offline migration took **1,565 s (~26 min)** and PG data dir is **~13 GiB** (incl. `477 MB` HNSW index) |

---

## Which Mode Should You Choose?

SQLite is the default and the recommended choice for almost everyone. PostgreSQL is kept stable and compatible for very large installations, but is not where new features are developed first.

| Installation | Recommended mode |
|---|---|
| Home, up to 1 year of continuous recordings | **SQLite** |
| Small business, up to 16 cameras (32 at most), 7 days to 6 months of retention | **SQLite** |
| 32 to 128 cameras on a host with a dedicated GPU, 100M+ recording segments, or around a million embeddings | **PostgreSQL 16 + `pgvector`** |

- These tiers are guidance. The measurements on this page come from one host with 10 active cameras and about 15M recording segments, larger installations have not been measured.
- **SQLite** needs no second container, no credentials, and about 40% less disk space than PostgreSQL for the same data.
- **PostgreSQL** pays off when many clients read while many cameras write, or when the embeddings no longer fit in memory comfortably.
- **Upstream Frigate `v0.18.4`** is the better choice if you have few cameras, short retention (under a few hundred thousand rows), and want zero deviations from upstream.

---

## Quick Start

### Option A: Drop-In SQLite Mode

Replace the upstream image tag in `docker-compose.yml` with `ghcr.io/sephilex/frigate-falconview:latest` (or `:latest-rk` for RK3588, `:edge` / `:edge-rk` for the development branch):

```yaml
services:
  frigate:
    container_name: frigate
    image: ghcr.io/sephilex/frigate-falconview:latest
    restart: unless-stopped
    stop_grace_period: 60s
    shm_size: "512mb"
    environment:
      # Optional: pin detector runners to big cores on big.LITTLE ARM64 SoCs (e.g. RK3588 A76 cores)
      - FRIGATE_DETECTOR_CPU_AFFINITY=4-7
    volumes:
      - ./config:/config
      - ./storage:/media/frigate
      - type: tmpfs
        target: /tmp/cache
        tmpfs:
          size: 1000000000
    ports:
      - "8971:8971"
      - "8554:8554"
```

Recommended additions in `config/config.yml` for memory-constrained or multi-GB SQLite hosts:

```yaml
database:
  sqlite:
    cache_size_mb: 128 # Lower from 512 MB default to save RAM across worker processes
    vacuum:
      enabled: true
      interval_days: 14
      require_free_disk_ratio: 2.0 # Automatically skips VACUUM if DB dir or /tmp lacks space

semantic_search:
  enabled: true
  text_model_idle_unload: 600 # Unload text encoder after 10 min idle
```

> If your `frigate.db` exceeds half of your `/tmp` tmpfs size, either set `database.sqlite.vacuum.enabled: false` or mount a disk-backed directory and set `SQLITE_TMPDIR` if you want periodic `VACUUM` to run.

### Option B: PostgreSQL 16 + `pgvector` Mode

Only needed for the large installations described in [Which Mode Should You Choose?](#which-mode-should-you-choose).

Full instructions, `.env` password URL-encoding rules, `PgBouncer` caveats, and rollback notes are documented in **[`docker/postgres/README.md`](docker/postgres/README.md)** and **[`docker/postgres/docker-compose.example.yml`](docker/postgres/docker-compose.example.yml)**.

1. Create `.env` (permissions `600`, never committed) next to `docker-compose.yml` (use alphanumeric characters or percent-encode special characters in `FRIGATE_DB_URL`):

   ```dotenv
   POSTGRES_PASSWORD=replace-with-strong-password
   FRIGATE_DB_URL=postgresql://frigate:replace-with-strong-password@postgres:5432/frigate
   ```

2. Add `postgres` (`pgvector/pgvector:pg16`) with `POSTGRES_INITDB_ARGS: "--locale=C --encoding=UTF8"` (required so text sorting matches SQLite byte order) and start PostgreSQL:

   ```bash
   docker compose up -d postgres
   ```

   > **Important sizing tip for parallel HNSW index builds**: PostgreSQL uses `/dev/shm` up to `maintenance_work_mem` when creating HNSW indexes in parallel. Ensure `shm_size` is larger than `maintenance_work_mem` (for example, on an 8 GiB host you can temporarily run `shm_size: "768mb"` + `maintenance_work_mem=640MB` during migration, then reduce to `shm_size: "256mb"`, `mem_limit: 1536m`, `shared_buffers=384MB`, `work_mem=4MB`, `maintenance_work_mem=128MB`, and `jit=off` for steady state).

3. If you have an existing `/config/frigate.db`, stop Frigate gracefully (`docker stop -t 60 frigate`) and run the offline, resumable `COPY` migration tool:

   ```bash
   docker compose run --rm --no-deps --entrypoint python3 frigate \
     -m frigate.db.tools.migrate_sqlite_to_pg \
     --source /config/frigate.db \
     --report-path /config/migration-report.json
   ```

4. Update `config/config.yml` and start Frigate (keep `/config/frigate.db` temporarily as a rollback fallback until you verify stability):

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

   ```bash
   docker compose up -d frigate
   ```

### Moving Between SQLite and PostgreSQL

Both directions are offline, verified, and leave the source database unmodified, so the old database stays available as a fallback:

| Direction | Tool | Measured on the RK3588 host |
|---|---|---|
| SQLite to PostgreSQL | `frigate.db.tools.migrate_sqlite_to_pg` (step 3 above) | 15.3M rows + 122K vectors in 1,565 s |
| PostgreSQL to SQLite | `frigate.db.tools.migrate_pg_to_sqlite` | 15.8M rows + 130K vectors in 1,008 s |

To move back to SQLite:

1. Stop Frigate (`docker compose stop -t 120 frigate`) and keep PostgreSQL running.
2. Export the database. The connection is read from `FRIGATE_DB_URL`:

   ```bash
   docker compose run --rm --no-deps --entrypoint python3 frigate \
     -m frigate.db.tools.migrate_pg_to_sqlite \
     --target /config/frigate.db \
     --report-path /config/export-report.json
   ```

3. Set `database.engine: sqlite` in `config/config.yml`, remove `database.url`, and start Frigate.

See the [PostgreSQL guide](docker/postgres/README.md#5-migrate-back-to-sqlite) for a trial run without downtime, disk space, all options, and rollback.

---

## FalconView Configuration & Environment Reference

| Option / Variable | Default | Description |
|---|---|---|
| `database.engine` | `sqlite` | Database backend: `sqlite` or `postgresql` |
| `database.url` | `null` | PostgreSQL connection URL (supports `{FRIGATE_*}` substitution such as `"{FRIGATE_DB_URL}"`) |
| `database.sqlite_import` | `prompt` | Startup guard when PostgreSQL is empty and `frigate.db` has data: `prompt`, `auto`, or `ignore` |
| `database.sqlite.cache_size_mb` | `512` | Per-connection SQLite page cache size in MiB |
| `database.sqlite.vector_index_idle_unload` | `600` | Seconds of inactivity before the in-memory vector search index is unloaded (`0` keeps it loaded) |
| `database.sqlite.vacuum.enabled` | `true` | Enable/disable automatic startup `VACUUM` |
| `database.sqlite.vacuum.interval_days` | `14` | Minimum days between SQLite `VACUUM` runs |
| `database.sqlite.vacuum.min_freelist_ratio` | `0.15` | Minimum freelist page ratio required when `auto_vacuum != FULL` |
| `database.sqlite.vacuum.require_free_disk_ratio` | `2.0` | Required free disk multiple across DB directory and `SQLITE_TMPDIR`/`/tmp` (doubled if on the same filesystem) |
| `database.pool.max_connections` | Role-based (`48` main, `8` embeddings, `4` record) | Max pooled PostgreSQL connections per Frigate process |
| `database.pool.stale_timeout` | `300` | Seconds before idle pooled PostgreSQL connections are recycled |
| `database.pool.statement_timeout_ms` | `30000` | Per-statement timeout (ms) for regular API and runtime queries (`0` disables) |
| `database.pool.maintenance_statement_timeout_ms` | `600000` | Per-statement timeout (ms) for background cleanup tasks |
| `database.pool.hnsw_ef_search` | `128` | `pgvector` HNSW candidate list size (`1` to `1000`; must be at least the requested result count) |
| `semantic_search.text_model_idle_unload` | `0` | Seconds of inactivity before unloading the `jinav1` (or split `jinav2`) text encoder (`0` keeps loaded) |
| `FRIGATE_DETECTOR_CPU_AFFINITY` | unset | Linux CPU list (for example `4-7` or `4-5,7`) applied to detector runner processes |
| `MALLOC_ARENA_MAX` | `2` | glibc malloc arena cap exported in the container startup script |
| `FRIGATE_DB_URL` | unset | PostgreSQL connection string injected into the container environment |

---

## Inherited Frigate NVR Capabilities

FalconView preserves all core upstream Frigate features:
- Tight integration with Home Assistant via the [official custom component](https://github.com/blakeblackshear/frigate-hass-integration)
- Low-overhead motion detection gating AI object detection across TensorFlow, ONNX, OpenVINO, Coral, Hailo, and Rockchip RKNN accelerators
- Multiprocessing pipeline built for real-time camera streams
- MQTT event and state integration
- Flexible object-based clip/snapshot retention and 24/7 continuous recording
- Built-in RTSP re-streaming (`go2rtc`), WebRTC, and MSE low-latency live view

For standard camera, zone, mask, detector, and Home Assistant documentation, refer to the upstream docs at https://docs.frigate.video.

---

## License & Trademarks

- **Code**: Licensed under the **[MIT License](LICENSE)**, matching upstream Frigate NVR.
- **Trademarks**: "Frigate", "Frigate NVR", "Frigate+", and the Frigate logo are trademarks of **Frigate, Inc.** and are not covered by the MIT License. See [`TRADEMARK.md`](TRADEMARK.md) for details.

**Copyright © 2026 Frigate, Inc.** (upstream Frigate NVR) and FalconView contributors.
