# FalconView

**面向 Frigate NVR `v0.18.4` 的增强版：大规模 SQLite 性能优化、内存治理，以及可选的 PostgreSQL 16 + `pgvector` 后端。**

[English](README.md) | \[简体中文\]

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Upstream Base](https://img.shields.io/badge/Upstream-Frigate%20v0.18.4-blue.svg)](https://github.com/blakeblackshear/frigate/releases/tag/v0.18.4)
[![PostgreSQL 16 + pgvector](https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-336791.svg)](docker/postgres/README.md)

**FalconView** 是基于上游 [Frigate NVR](https://github.com/blakeblackshear/frigate)（`v0.18.4`）的独立社区派生项目，与 Frigate, Inc. 无隶属、赞助或官方背书关系。

FalconView 保持与上游 `0.18.4` 配置文件和 API 的完整兼容（现有 SQLite 部署可直接原地替换镜像），重点解决多路摄像头、长周期连续录像（千万级录像分片）、十万级以上语义向量以及 8 GiB 级别紧凑宿主机（ARM64/x86）上的实际痛点：

- **SQLite 原地查询与清理加速**：补齐 `start_time` 索引边界、keyset 分页、递归索引跳跃扫描与线程池执行，将数十秒级卡顿压缩到毫秒级。
- **全链路内存治理**：默认限制 `MALLOC_ARENA_MAX=2`、周期性调用 glibc `malloc_trim(0)` 归还堆内存、支持语义搜索文本编码器空闲卸载、支持拆分版 `jina-clip-v2` 模型、可配置 SQLite 页缓存大小以及带磁盘空间检查的启动 `VACUUM`。
- **SQLite 语义搜索加速**：使用内存 `int8` 向量索引，13 万条向量热查约 0.2 秒，空闲时自动卸载。
- **可选 PostgreSQL 16 + `pgvector` 后端**：面向超大规模部署，提供 MVCC 读写并发、在线 `autovacuum` 与 HNSW 向量检索，并自带双向离线迁移与校验工具。
- **异构大小核 CPU 亲和性**：支持通过 `FRIGATE_DETECTOR_CPU_AFFINITY` 将检测器进程（如 RK3588 RKNN）绑定到性能大核。

---

## 容器镜像与标签

镜像由 [`.github/workflows/falconview-release.yml`](.github/workflows/falconview-release.yml) 自动构建并发布至 GitHub Container Registry：

| 版本类型 | 支持架构 | 镜像标签 | 说明 |
|---|---|---|---|
| 标准多架构版 | `linux/amd64`, `linux/arm64` | `ghcr.io/sephilex/frigate-falconview:latest`<br>`ghcr.io/sephilex/frigate-falconview:edge`<br>`ghcr.io/sephilex/frigate-falconview:<version>` | `:latest` 对应 `vX.Y.Z` 稳定版本；`:edge` 跟踪 `FalconView` 分支 |
| Rockchip 专用版（RKMPP + RKNN） | `linux/arm64` | `ghcr.io/sephilex/frigate-falconview:latest-rk`<br>`ghcr.io/sephilex/frigate-falconview:edge-rk`<br>`ghcr.io/sephilex/frigate-falconview:<version>-rk` | 基于 `docker/rockchip/rk.hcl` 构建，适配 RK3588 等瑞芯微平台 |

每次 CI 构建都会在真实容器内完成验证（包括 `amd64` 下连接真实 PostgreSQL 16 + `pgvector` 的集成测试、原生 `arm64` 核心模块与单元测试、`ruff`、`mypy` 以及 OpenAPI 鉴权规范校验）。

---

## 相对上游 `v0.18.4` 的核心改进

### 1. 千万级大表查询与后台清理优化（SQLite 与 PostgreSQL 通用）
- **索引边界下推**：`GET /{camera}/recordings`、`no_recordings`、`vod_ts`、`POST /api/reviews/delete`、`RecordingCleanup` 与 `EventCleanup`（新增 `has_snapshot`/`has_clip` 与 `start_time` 过滤）全部利用 `MAX_SEGMENT_DURATION` 约束 `start_time` 下界，直接走 `(camera, start_time)` 复合索引，避免扫描单路摄像头全部历史分片。
- **语义/事件搜索回溯加速**：`GET /api/events/search` 关联 `reviewsegment` 时，改为按当前查询摄像头的最大审核片段时长构造 `ReviewSegment.start_time` 窗口，避免每次检索对数万条 `reviewsegment` 全表执行 `json_extract` `LIKE` 解析。
- **同步路由进线程池，不卡事件循环**：录像和统计等重型数据库接口由 `async def` 改为同步 `def`，交由 FastAPI 工作线程池执行，防止在拖时间轴时连带阻塞 WebSocket 与 `nginx` `auth_request` 鉴权。
- **已删除摄像头跳跃扫描**：`RecordingCleanup` 使用递归 CTE 索引跳跃扫描（`WITH RECURSIVE cams(c) AS ...`）替代 `WHERE camera NOT IN (...)` 全表扫描。
- **带宽探测截断与 Keyset 分页清理**：`StorageMaintainer` 用 `LIMIT 50` 替代全量 `COUNT(*)` 统计，并在磁盘告警清理时按 5,000 行 keyset 分页读取（`RECORDINGS_PAGE_SIZE = 5000`），避免千万行级别触发容器 OOM。
- **温和批删与线程异常隔离**：清理批量大小从 100,000 降至 `MAX_DELETES = 5000`，为 `StorageMaintainer` / `RecordingCleanup` / `EventCleanup` 增加瞬时锁库或存储抖动的异常捕获，并修复过期边界误删 `pre_capture` 预录片段的问题。

### 2. 内存治理与向量模型瘦身
- **`MALLOC_ARENA_MAX=2` 与 `malloc_trim(0)`**：[`docker/main/rootfs/etc/s6-overlay/s6-rc.d/frigate/run`](docker/main/rootfs/etc/s6-overlay/s6-rc.d/frigate/run) 默认导出 `MALLOC_ARENA_MAX="${MALLOC_ARENA_MAX:-2}"` 让主进程及所有子进程继承；[`frigate/util/memory.py`](frigate/util/memory.py) 在每小时清理和模型卸载后主动调用 glibc `malloc_trim(0)` 归还空闲堆内存。
- **文本编码器空闲自动卸载（`semantic_search.text_model_idle_unload`）**：配置空闲秒数（建议 `600`）后，无检索请求时自动卸载 `jinav1`（或拆分版 `jinav2`）文本编码器 ONNX 会话并释放内存，同时保留本地 tokenizer，下次搜图离线快速重载。
- **拆分版 `jina-clip-v2` 自动识别**：[`frigate/embeddings/onnx/jina_v2_embedding.py`](frigate/embeddings/onnx/jina_v2_embedding.py) 在 `jinaai/jina-clip-v2` 缓存目录中检测到 `text_fp16.onnx` 与 `vision_fp16.onnx` 时自动按文本/视觉分离加载，纯文本搜索不再跑一次虚拟 `512x512` 图像编码（与原模型余弦相似度为 `1.0`）。
- **可控 SQLite 页缓存与安全 `VACUUM` 门控**：新增 `database.sqlite.cache_size_mb`（默认 `512`），内存紧张的主机可调小为 `128` 或 `256`；新增 `database.sqlite.vacuum`（`enabled`、`interval_days`、`min_freelist_ratio`、`require_free_disk_ratio` 默认 `2.0`），启动前检查数据库目录与 `/tmp` 剩余空间，防止数 GB 大库直接写爆小型 `/tmp` tmpfs。

### 3. 可选 PostgreSQL 16 + `pgvector` 后端与离线迁移
- **完整运行时支持**：配置 `database.engine: postgresql` 与 `database.url: "{FRIGATE_DB_URL}"` 即可启用；内置按进程角色划分的 `psycopg2` 连接池（`main: 48`、`embeddings: 8`、`record: 4`、`migrate: 2`、`tool: 4`）、可配置语句超时（`statement_timeout_ms`、`maintenance_statement_timeout_ms`）、`fork` 后连接安全清理、`C` 排序规则语义对齐、`recordings`/`timeline` BRIN 时间索引、LZ4 TOAST 压缩以及低阈值 `autovacuum`（`scale_factor=0.02`）。
- **`pgvector` HNSW 语义检索**：自动创建余弦 HNSW 索引（`m = 16`, `ef_construction = 64`），支持通过 `database.pool.hnsw_ef_search`（默认 `128`）调节检索精度与速度；带 `event_ids` 条件过滤时通过 `WITH candidates AS MATERIALIZED (...)` 执行精确重排，保证结果不丢失。
- **可断点续传的离线迁移与全表校验**：`python3 -m frigate.db.tools.migrate_sqlite_to_pg` 以严格只读快照打开 `frigate.db`，通过 `COPY FROM STDIN` 分批导入并在单事务内记录检查点（`frigate_migration_state`），迁移完成后自动核对全表行数、时间极值指纹、随机抽样字段和向量余弦距离，并输出脱敏 JSON 报告（`--report-path`）。
- **空库误覆盖保护（`database.sqlite_import`）**：默认为 `prompt`（若 PG 为空而本地已有带数据的 `frigate.db` 则拒绝启动并给出迁移命令），也支持 `auto` 或 `ignore`。

### 4. 异构大小核 CPU 绑核与停服建议
- **`FRIGATE_DETECTOR_CPU_AFFINITY`**：[`frigate/object_detection/base.py`](frigate/object_detection/base.py) 支持 Linux CPU 列表语法（如 `4-7` 或 `4-5,7`），将 `DetectorRunner` 与 `AsyncDetectorRunner`（及其子线程）锁定到性能大核，避免 RK3588 等大小核平台上推理提交延迟剧烈抖动。
- **优雅停服建议**：多路摄像头场景建议在 Compose 中配置 `stop_grace_period: 60s`（或手工停服使用 `docker stop -t 60 frigate`），给摄像头队列与 SQLite WAL 写入线程留足干净退出的时间，避免触发 Docker 默认 10 秒强杀（`137`）。

---

## 三方对比总览（官方 vs FalconView SQLite vs FalconView PG16）

| 对比维度 | 官方 Frigate `v0.18.4` | FalconView（SQLite 模式） | FalconView（PG16 + `pgvector` 模式） |
|---|---|---|---|
| **并发与写锁** | SQLite 单写锁 + 写队列，大批量删库易阻塞写入 | 仍为 SQLite，但毫秒级查询与 5,000 行分批大幅降低锁争用 | PostgreSQL 原生 MVCC 读写不互锁 + 按进程连接池 + 超时保护 |
| **大表查询与清理**（千万级 `recordings`） | 存在未下界扫描、`NOT IN` 全表扫描、`json_extract` 全扫，部分 `async def` 阻塞事件循环 | `start_time` 边界下推、递归索引跳扫、`LIMIT 50` 采样、线程池同步执行 | 继承全部查询裁剪优化，额外具备 BRIN 时间索引、LZ4 压缩与 SSD 成本模型调优 |
| **空间回收与维护** | 启动 `VACUUM` 无余量校验；硬编码 ~512 MB/连接页缓存 | 可调 `cache_size_mb` 与带空间门控/开关的 `VACUUM` | 后台 `autovacuum` 在线回收（`recordings`/`timeline` `scale_factor=0.02`），重启零卡顿 |
| **语义搜索** | `sqlite-vec` 全表线性暴力扫描；文本模型常驻内存 | 内存 `int8` 向量索引，空闲卸载（`vector_index_idle_unload`），异常时回退 `sqlite-vec`；支持 `text_model_idle_unload` 与拆分版 `jina-clip-v2` | `pgvector` HNSW 索引扫描 + `MATERIALIZED CTE` 精确过滤 + 空闲卸载 |
| **内存治理** | 无 `MALLOC_ARENA_MAX` 限制与堆裁剪；文本模型常驻 | `MALLOC_ARENA_MAX=2`、`malloc_trim(0)`、5,000 行分页清理、文本模型卸载、可控页缓存 | 继承应用层治理且释放掉各进程 SQLite 页缓存；PG16 独立容器可设内存上限 |
| **检测器 CPU 亲和性** | 无 | `FRIGATE_DETECTOR_CPU_AFFINITY` 绑定大核 | 同 FalconView（SQLite） |
| **磁盘占用** | 单文件最小：约 **6.91 GiB**（1,449 万行 + 12.2 万向量） | 单文件 **7.17 GiB**（1,493 万行 + 13 万向量，含覆盖索引与向量缓存） | 相同数据约为 SQLite 的 1.7 倍：**约 12 GiB**（含索引、477 MB HNSW 索引与 WAL） |
| **部署复杂度** | 零外部依赖，单容器 | 原地替换镜像即可，零外部依赖 | 需额外运行 `pgvector/pgvector:pg16` 容器、`.env` 凭据与一次离线迁移（可迁回） |

---

## 实测性能与内存对比（RK3588 + 1,449 万行真实数据集）

以下对比全部来自同一台生产规模 ARM64 NVR 测试平台（Rockchip RK3588：4 x Cortex-A55 + 4 x Cortex-A76，7.7 GiB 物理内存 + 3.9 GiB `zram0` Swap，NVMe/SSD 存储；配置 13 路摄像头且启用 10 路；双 RKNN `frigate-fp16-yolov9-s` 320x320 检测器绑定核心 `4-7`；278 天连续录像保留；语义搜索使用 `jinav1` `small`）。

- **真实数据规模**：`frigate.db` **6.91 GiB**，`recordings` 共 **14,493,835** 行（被测单路摄像头占 **2,236,735** 行），`timeline` **487,184** 行，`event` **202,088** 行，`reviewsegment` **108,788** 行，`previews` **49,092** 行，`vec_thumbnails` **122,496** 条 x 768 维向量。
- **测试参数**：SQLite 只读挂载（`cache_size = 128 MB`）；PG16 稳态容器（`mem_limit: 1536m`、`shm_size: 256mb`、`shared_buffers=384MB`、`work_mem=4MB`、`maintenance_work_mem=128MB`、`random_page_cost=1.1`、`jit=off`、`hnsw.ef_search=128`）。

### 1. 核心查询与语义搜索耗时实测

| 测试场景 | 返回结果 | 官方 `v0.18.4` SQL<br>（SQLite） | FalconView（SQLite）<br>冷查 / 热查 | FalconView（PG16 + `pgvector`）<br>冷查 / 热查 | 说明 |
|---|---|---:|---:|---:|---|
| **单路近 1 小时录像查询**<br>`GET /{cam}/recordings` | 115 行 | **42,618 ms**（42.6 秒） | **1.69 ms / 1.29 ms** | **16.79 ms / 1.01 ms** | 下推 `start_time` 边界，提速 **3.3 万至 4.2 万倍** |
| **录像过期清理扫描**<br>最老 1 小时候选段 | 101 行 | **39,932 ms**（39.9 秒） | **2.38 ms / 0.22 ms** | **0.90 ms / 0.52 ms** | 避免全扫单路 278 天历史，提速 **7.6 万至 18 万倍** |
| **已删除摄像头排查**<br>`NOT IN` vs 递归跳扫 | 12 路 / 0 孤儿 | **34,618 ms**（34.6 秒） | **6.82 ms / 0.22 ms** | **4.12 ms / 0.81 ms** | 避免全表扫描 1,449 万行，提速 **4.2 万至 15 万倍** |
| **摄像头带宽采样判断**<br>`COUNT(*)` vs `LIMIT 50` | 224 万 vs 50 | **776.11 ms / 189.82 ms** | **0.14 ms / 0.01 ms** | **2.45 ms / 0.37 ms** | 亚毫秒完成存在性判断 |
| **全局语义搜索 Top-20**<br>122,496 x 768 维向量 | 20 条 | **4,859 ms / 3,102 ms** | 见下方 SQLite 更新 | **82.29 ms / 2.39 ms**<br>（最低 **2.26 ms**） | HNSW 热查较 `sqlite-vec` 扫描快约 1,300 倍，Top-20 与精确扫描重合度 **20/20** |
| **条件过滤语义搜索 Top-20**<br>单路 2,000 个带向量事件 | 20 条 | **2,117 ms / 1,233 ms** | 见下方 SQLite 更新 | **185.75 ms / 36.60 ms**<br>（最低 **27.61 ms**） | `MATERIALIZED CTE` 精确过滤较 `sqlite-vec` 扫描快约 34 倍 |
| **单路 278 天按小时汇总**<br>224 万行聚合 -> ~6,540 小时桶 | 6,539 至 6,542 行 | **2,868 ms / 2,273 ms** | **2,868 ms / 2,273 ms** | **13,444 ms**（`work_mem=4MB`） | 诚实权衡项：见下方根因说明 |

> **为什么 PG16 在单路 278 天全量小时汇总上慢于 SQLite？**
> `recordings_summary` 按表达式 `start_time::integer / 3600` 分组，PostgreSQL 优化器缺少该表达式的统计信息，会把实际 `6,539` 个小时桶高估成约 `94.9 万` 组；在偏保守的 `work_mem=4MB` 下，PG16 认为内存装不下而拆分成 16 个磁盘分区做 `HashAggregate`；同时刚完成离线导入后 `recordings` 仍有约 `12.9%` 页面尚未 `VACUUM` 为 `all-visible`，导致 `Index Only Scan` 需要回表。此后迁移 `002` 的覆盖索引加上一次 `VACUUM`，已把未命中缓存的首次请求降到 **2,268 ms**，与 SQLite 相当。

**SQLite 更新（2026 年 12 月）**：同一台主机已用当前版本从 PostgreSQL 迁回 SQLite，现有 **14,925,252** 行录像和 **130,291** 条向量。

| 测试场景 | 冷查 | 热查 | 测试条件 |
|---|---:|---:|---|
| 单路近 1 小时录像查询，30 行 | **10.6 ms** | **5.2 ms** | 受限容器（A） |
| 全部摄像头有录像的日期，306 天 | **291 ms** | **18 ms** | 受限容器（A） |
| 近 24 小时 review 列表 | **435 ms** | **177 ms** | 受限容器（A） |
| 全局语义搜索 Top-100，130,289 条向量 | **5,740 ms** | **216 ms** | 受限容器（A） |
| 在 500 个事件内语义搜索 Top-100 | **53 ms** | **3.4 ms** | 受限容器（A） |
| 单路 309 天按小时汇总，230 万行 | 未测量 | **1,425 ms** | 生产容器（B） |

- （A）独立容器，限用 4 个 Cortex-A55 小核中的 2 CPU 配额和 768 MiB 内存，测试时 Frigate 正常运行。不加这些限制时会更快。
- （B）正在运行的 Frigate 容器，全部摄像头同时录像。相同结果用原来的单条分组查询需要 3,198 ms，现在 SQLite 改为逐小时汇总录像。
- 首次语义搜索需要把向量索引载入内存，约占 150 MiB。超过 `vector_index_idle_unload` 秒没有搜索时会释放。

补充早期生产补丁前后的实测对比（221 万行录像 / 约 9 万条 review 数据集）：
- **`POST /api/reviews/delete` 分片查询**：**63.55 秒 -> 9 毫秒**（返回结果完全一致）。
- **`GET /api/events/search` 关联 review**：**60 至 130 秒 -> 0.7 秒**（3 组各 200 个随机事件校验完全一致）。
- **拆分版 `jina-clip-v2` 文本检索耗时**（Intel UHD 630）：**约 2.7 秒 -> 约 0.12 秒**（余弦相似度 `1.0`）。

### 2. 内存、磁盘与运行演进实测（同台 RK3588 7.7 GiB 宿主机）

| 演进阶段 | `frigate` 容器内存 | 关键子进程 RSS | PG 容器内存 | 宿主机 Swap / 可用内存 | 备注 |
|---|---:|---|---:|---|---|
| **官方 `0.18.x`（无补丁）** | `3 GiB` 限额下直接 OOM | 无 `MALLOC_ARENA_MAX` 限制、每连接 ~512 MB 缓存、文本模型常驻 | 无 | 必须放宽至 `4 GiB` + Swap 才不崩 | 10 路录像高负载下触发容器 OOM |
| **官方 `0.18.3-rk` + 仅查询/绑核补丁** | **2.84 GiB / 4 GiB** | `main`: 646 MB<br>`embeddings_manager`: **214 至 220 MB**<br>`recording_manager`: **149 至 154 MB** | 无 | Swap `3.2 / 3.9 GiB` | 尚未引入 FalconView 的 arena、heap trim、cache 控制与模型卸载 |
| **FalconView（SQLite 模式）**<br>`cache_size_mb=128`、`text_model_idle_unload=600` | **2.60 至 3.26 GiB / 4 GiB** | `embeddings_manager`: **86 至 117 MB**<br>`recording_manager`: **97 MB** | 无 | Swap `1.7 / 3.9 GiB`<br>可用 `2.1 / 7.7 GiB` | 多小时连续运行稳定无 OOM；双 RKNN 41 至 49 ms |
| **FalconView（SQLite 模式），从 PG16 迁回后**<br>运行 30 分钟、`cache_size_mb=128` | **约 2.4 GiB / 4 GiB** | 未测量 | 无 | Swap `约 2.6 / 3.9 GiB`<br>可用 `约 2.8 / 7.7 GiB` | 不再需要 PostgreSQL 容器；导出 1,580 万行 + 13 万向量耗时 **1,008 秒（约 17 分钟）**，内存峰值 **112 MiB**，停服约 20 分钟 |
| **FalconView（PG16 + `pgvector` 模式）**<br>切库运行 13 小时、`shared_buffers=384MB` | **2.22 GiB / 4 GiB** | Frigate 进程内无需保留 SQLite 页缓存 | **428 MiB / 1.5 GiB** | 可用 **2.1 / 7.7 GiB** | Frigate + PG16 合计约 **2.64 GiB**；双 RKNN 稳态 **42.9 至 43.2 ms**；离线迁移 1,534 万行 + 12.25 万向量耗时 **1,565 秒（约 26 分钟）**，PG 数据目录占 **~13 GiB**（含 `477 MB` HNSW 索引） |

---

## 如何选择模式

SQLite 是默认后端，也是绝大多数用户的推荐选择。PostgreSQL 面向超大规模部署，保持稳定与兼容，但新功能不会优先在其上开发。

| 部署规模 | 推荐模式 |
|---|---|
| 家庭监控，最长 1 年连续录像 | **SQLite** |
| 中小型商业监控，16 路以内（上限 32 路），保留 7 天至半年 | **SQLite** |
| 独显主机上的 32 至 128 路，上亿行录像，或百万级语义向量 | **PostgreSQL 16 + `pgvector`** |

- 以上分层是选型建议。本页实测数据来自一台 10 路摄像头、约 1,500 万行录像的主机，更大规模尚未实测。
- **SQLite**：无需第二个容器和数据库凭据，相同数据比 PostgreSQL 少占约 40% 磁盘。
- **PostgreSQL**：适合大量客户端读取与大量摄像头写入同时进行，或向量多到不宜全部载入内存的场景。
- **官方 Frigate `v0.18.4`**：摄像头少、保留天数短（几十万行以内）、希望完全跟随上游默认行为时更合适。

---

## 快速开始

### 方案一：SQLite 原地替换（单容器零依赖）

在 `docker-compose.yml` 中把镜像替换为 `ghcr.io/sephilex/frigate-falconview:latest`（RK3588 用 `:latest-rk`，跟踪 `FalconView` 开发分支用 `:edge` / `:edge-rk`）：

```yaml
services:
  frigate:
    container_name: frigate
    image: ghcr.io/sephilex/frigate-falconview:latest
    restart: unless-stopped
    stop_grace_period: 60s
    shm_size: "512mb"
    environment:
      # 可选：在 RK3588 等大小核 SoC 上将检测器进程绑定到性能大核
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

在 8 GiB 内存或数 GB SQLite 大库场景下，推荐在 `config/config.yml` 增加：

```yaml
database:
  sqlite:
    cache_size_mb: 128 # 从默认 512 MB 下调，降低多进程连接缓存总占用
    vacuum:
      enabled: true
      interval_days: 14
      require_free_disk_ratio: 2.0 # 若 DB 目录或 /tmp 空间不足，启动时自动安全跳过

semantic_search:
  enabled: true
  text_model_idle_unload: 600 # 10 分钟无检索自动卸载文本编码器
```

> 如果你的 `frigate.db` 已经超过 `/tmp` tmpfs 容量的一半，建议先设 `database.sqlite.vacuum.enabled: false`，或挂载磁盘目录并设置 `SQLITE_TMPDIR` 后再执行 `VACUUM`。

### 方案二：PostgreSQL 16 + `pgvector` 模式

仅适用于[如何选择模式](#如何选择模式)中所述的大规模部署。

完整部署步骤、`.env` 密码 URL 编码细节、`PgBouncer` 注意事项和回滚方案请参阅 **[`docker/postgres/README.md`](docker/postgres/README.md)** 与 **[`docker/postgres/docker-compose.example.yml`](docker/postgres/docker-compose.example.yml)**。

1. 在 `docker-compose.yml` 同目录创建 `.env`（权限 `600`，勿提交至 Git；使用纯字母数字密码，或对 `FRIGATE_DB_URL` 中的特殊字符做 URL 编码）：

   ```dotenv
   POSTGRES_PASSWORD=replace-with-strong-password
   FRIGATE_DB_URL=postgresql://frigate:replace-with-strong-password@postgres:5432/frigate
   ```

2. 按示例配置添加 `postgres`（`pgvector/pgvector:pg16`），务必保留 `POSTGRES_INITDB_ARGS: "--locale=C --encoding=UTF8"` 以确保文本排序与 SQLite 字节序一致，然后先拉起数据库：

   ```bash
   docker compose up -d postgres
   ```

   > **构建 HNSW 索引的关键内存提示**：`pgvector` 并行建立 HNSW 索引时会在 `/dev/shm` 申请与 `maintenance_work_mem` 相近的共享内存，**务必保证 `shm_size` 大于 `maintenance_work_mem`**。在 8 GiB 宿主机上，建议迁移期间临时用 `shm_size: "768mb"` + `maintenance_work_mem=640MB`（此时 Frigate 已停服），迁完切回稳态 `shm_size: "256mb"`、`mem_limit: 1536m`、`shared_buffers=384MB`、`work_mem=4MB`、`maintenance_work_mem=128MB`、`jit=off`。

3. 若已有 `/config/frigate.db`，先优雅停止 Frigate（`docker stop -t 60 frigate`），再执行单命令离线迁移：

   ```bash
   docker compose run --rm --no-deps --entrypoint python3 frigate \
     -m frigate.db.tools.migrate_sqlite_to_pg \
     --source /config/frigate.db \
     --report-path /config/migration-report.json
   ```

4. 更新 `config/config.yml` 并启动 Frigate（建议先保留 `/config/frigate.db` 观察几天作为回滚兜底，确认稳定后再清理释放 SSD 空间）：

   ```yaml
   database:
     engine: postgresql
     url: "{FRIGATE_DB_URL}"
     sqlite_import: prompt # prompt（默认）、auto 或 ignore
     pool:
       stale_timeout: 300
       statement_timeout_ms: 30000
       hnsw_ef_search: 128
   ```

   ```bash
   docker compose up -d frigate
   ```

### SQLite 与 PostgreSQL 双向迁移

两个方向都是离线迁移，自动校验，且不修改源库，因此旧库可以留作回退：

| 方向 | 工具 | RK3588 主机实测 |
|---|---|---|
| SQLite 到 PostgreSQL | `frigate.db.tools.migrate_sqlite_to_pg`（见上方第 3 步） | 1,534 万行 + 12.2 万向量，1,565 秒 |
| PostgreSQL 到 SQLite | `frigate.db.tools.migrate_pg_to_sqlite` | 1,580 万行 + 13 万向量，1,008 秒 |

迁回 SQLite 的步骤：

1. 停止 Frigate（`docker compose stop -t 120 frigate`），PostgreSQL 保持运行。
2. 导出数据库，连接串从 `FRIGATE_DB_URL` 读取：

   ```bash
   docker compose run --rm --no-deps --entrypoint python3 frigate \
     -m frigate.db.tools.migrate_pg_to_sqlite \
     --target /config/frigate.db \
     --report-path /config/export-report.json
   ```

3. 在 `config/config.yml` 中设置 `database.engine: sqlite`，删除 `database.url`，然后启动 Frigate。

不停服试跑、磁盘空间、全部参数与回退方法见 [PostgreSQL 指南](docker/postgres/README.md#5-migrate-back-to-sqlite)（英文）。

---

## FalconView 配置项与环境变量说明

| 配置项 / 环境变量 | 默认值 | 说明 |
|---|---|---|
| `database.engine` | `sqlite` | 数据库引擎：`sqlite` 或 `postgresql` |
| `database.url` | `null` | PostgreSQL 连接串（支持 `"{FRIGATE_DB_URL}"` 变量替换） |
| `database.sqlite_import` | `prompt` | PG 为空库且存在非空 `frigate.db` 时的启动行为：`prompt` / `auto` / `ignore` |
| `database.sqlite.cache_size_mb` | `512` | 每条 SQLite 连接的页缓存大小（MiB） |
| `database.sqlite.vector_index_idle_unload` | `600` | 内存向量索引空闲卸载秒数（`0` 表示常驻） |
| `database.sqlite.vacuum.enabled` | `true` | 是否启用启动自动 `VACUUM` |
| `database.sqlite.vacuum.interval_days` | `14` | 两次 SQLite `VACUUM` 的最小间隔天数 |
| `database.sqlite.vacuum.min_freelist_ratio` | `0.15` | 非 `auto_vacuum=FULL` 时触发 `VACUUM` 的最小空闲页比例 |
| `database.sqlite.vacuum.require_free_disk_ratio` | `2.0` | 执行 `VACUUM` 前要求 DB 目录与 `SQLITE_TMPDIR`/`/tmp` 各自满足的可用空间倍数（同文件系统则要求翻倍） |
| `database.pool.max_connections` | 按角色默认（`main: 48`, `embeddings: 8`, `record: 4`） | Frigate 单进程 PostgreSQL 连接池上限 |
| `database.pool.stale_timeout` | `300` | 空闲连接回收时间（秒） |
| `database.pool.statement_timeout_ms` | `30000` | 常规接口与运行时单条语句超时（毫秒，`0` 为关闭） |
| `database.pool.maintenance_statement_timeout_ms` | `600000` | 后台清理维护单条语句超时（毫秒） |
| `database.pool.hnsw_ef_search` | `128` | `pgvector` HNSW 搜索候选集大小（`1` 至 `1000`，需不小于请求返回条数） |
| `semantic_search.text_model_idle_unload` | `0` | `jinav1`（或拆分版 `jinav2`）文本编码器空闲卸载秒数（`0` 表示常驻） |
| `FRIGATE_DETECTOR_CPU_AFFINITY` | 未设置 | 检测器进程 CPU 亲和性列表（如 `4-7` 或 `4-5,7`） |
| `MALLOC_ARENA_MAX` | `2` | 容器启动脚本默认导出的 glibc arena 数量上限 |
| `FRIGATE_DB_URL` | 未设置 | 注入容器环境的 PostgreSQL 连接串 |

---

## 继承的上游核心能力

FalconView 完整保留上游 Frigate NVR 的核心功能：
- 通过 [Home Assistant 官方集成](https://github.com/blakeblackshear/frigate-hass-integration) 深度联动
- 基于低开销运动检测触发 AI 目标检测，支持 TensorFlow、ONNX、OpenVINO、Coral、Hailo、Rockchip RKNN 等加速后端
- 面向实时性优化的多进程流水线与 MQTT 状态/事件通信
- 按检测对象分类配置录像/快照保留策略，支持 24/7 全天候录像
- 内置 RTSP 转推（`go2rtc`）、WebRTC 与 MSE 低延迟实时预览

通用摄像头配置、区域/遮罩绘制、检测器配置与 Home Assistant 集成指南请参考上游官方文档：https://docs.frigate.video 。

---

## 开源协议与商标声明

- **源代码协议**：与上游 Frigate NVR 一致，采用 **[MIT 许可证](LICENSE)**。
- **商标声明**：“Frigate”、“Frigate NVR”、“Frigate+” 名称及 Frigate Logo 均为 **Frigate, Inc. 的商标**，不在 MIT 许可证授权范围内，详见 [`TRADEMARK.md`](TRADEMARK.md)。

**Copyright © 2026 Frigate, Inc.**（上游 Frigate NVR）与 FalconView 贡献者。
