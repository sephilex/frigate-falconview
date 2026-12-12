# 03 API 契约与零重启热更新规格

本文件分三部分：

1. **既有 API（上游与 FalconView 已有，必须保持兼容）**：新 UI 的数据来源。
2. **计划新增的 FalconView 扩展 API**：当前**尚不存在**，设计时可围绕其能力规划界面，实现在后端阶段完成。均为纯增量、对上游客户端向后兼容。
3. **热更新（零重启）分级矩阵**：现状与目标。

> 兼容性硬约束（来自根目录 `AGENTS.md`）：不得删除或更改上游端点的 URL、方法、鉴权与状态码语义，不得改变既有请求与响应字段的类型与含义；SQLite 与 PostgreSQL 后端对每个端点必须返回一致的响应。新增端点需运行 `python3 generate_api_auth_spec.py` 同步 OpenAPI 鉴权规范，且 WebSocket 外发的新主题必须在 `frigate/comms/ws.py` 的分类器中登记，否则会被静默丢弃。

---

## 1. 既有 API（已核对源码，均在 `/api` 前缀下）

### 1.1 直播

| 能力 | 端点或机制 |
|---|---|
| go2rtc 流列表与增删 | `GET /go2rtc/streams`、`GET/PUT/DELETE /go2rtc/streams/{stream_name}` |
| 最新帧 | `GET /{camera_name}/latest.{extension}` |
| PTZ 信息 | `GET /{camera_name}/ptz/info` |
| 实时协议 | go2rtc 的 `WebRTC`、`MSE` 与 `JSMpeg`、Birdseye（由 nginx 与 go2rtc 提供，详见现有播放器实现 `web/src/components/player/`；注：`HLS` 仅用于回放 VOD，不用于直播） |
| 控制与状态 | WebSocket（`frigate/comms/ws.py`），按接收者的摄像头授权做外发过滤，**未分类的主题默认丢弃** |

### 1.2 回放与录像

| 能力 | 端点 |
|---|---|
| 录像汇总（日历热力） | `GET /recordings/summary`（FalconView 已加速，按天返回有无录像布尔值）；选定单路后使用 `GET /{camera_name}/recordings/summary`（返回小时级 `duration`、`motion`、`objects`、`events`，日历热力默认按 `events` 着色并支持切换为 `duration`） |
| 单摄像头录像片段 | `GET /{camera_name}/recordings` |
| 时间范围内录像 | `GET /recordings/start/{start}/end/{end}`、`GET /recordings/unavailable` |
| 存储占用 | `GET /recordings/storage`（admin） |
| VOD（HLS 清单） | `GET /vod/{camera_name}/start/{start_ts}/end/{end_ts}`、`/vod/{year_month}/{day}/{hour}/{camera_name}`、`/vod/clip/...`、`/vod/event/{event_id}` |
| 预览（精灵图与帧） | `GET /preview/{camera_name}/start/{start_ts}/end/{end_ts}`、`.../frames`、`/preview/{year_month}/{day}/{hour}/{camera_name}/{tz_name}` |
| 运动搜索 | `POST /{camera_name}/search/motion`、`GET /{camera_name}/search/motion/{job_id}`、`POST .../cancel` |
| 时间线 | `GET /timeline`、`GET /timeline/hourly` |

### 1.3 事件、审核、语义检索与导出

| 能力 | 端点 |
|---|---|
| 事件 | `GET /events`、`GET /events/search`（语义与过滤）、`GET /events/summary` |
| 审核 | `GET /review`、`GET /review/summary`、`GET /review/activity/motion`、`POST /reviews/viewed`、`POST /reviews/delete`、`GET /review/{review_id}` |
| 导出 | `GET /exports`、`POST /export/{camera_name}/start/{start_time}/end/{end_time}`、`POST /export/custom/...`、`DELETE`/`PATCH` 导出、`POST /exports/batch`、`/exports/reassign` |
| 合集（cases） | `GET /cases`、`GET /cases/{case_id}`、`GET /cases/{case_id}/download` |
| 人脸 | `GET /faces`、`POST /faces/{name}/register`、`/faces/recognize`、`/faces/reprocess` 等 |
| 车牌 | `GET /recognized_license_plates`、`POST /lpr/reprocess` |
| 分类模型 | `/classification/{name}`、`/classification/{name}/dataset`、`/classification/{name}/train` 等 |
| 对话 | `POST /chat/completion`、`POST /chat/execute`、`GET /chat/tools` |
| 其他 | `POST /reindex`、`GET /labels`、`GET /sub_labels`、`GET /audio_labels` |

### 1.4 配置、认证与系统

| 能力 | 端点 |
|---|---|
| 配置读取 | `GET /config`、`GET /config/schema.json`（public）、`GET /config/raw`（admin） |
| 配置写入 | `PUT /config/set`（admin；见下文 `requires_restart` 与 `update_topic`）、`POST /config/save`（admin；`save_option` 可为 `restart`） |
| 重启 | `POST /restart`（admin） |
| 场景模式 | `GET /profiles`、`GET /profile/active`；切换使用 `PUT /camera/*/set/profile`（body 为 `{"value": "<profile 名称或 none>"}`，见 `web/src/views/settings/ProfilesView.tsx`） |
| 系统状态 | `GET /stats`、`GET /stats/history`（admin）、`GET /metrics`、`GET /version`、`GET /vainfo`、`GET /nvinfo` |
| 日志 | `GET /logs/{service}` |
| 认证 | `POST /login`、`GET /logout`、`GET /auth`、`GET /auth/first_time_login`、`GET /profile` |
| 用户 | `GET/POST /users`、`DELETE /users/{username}`、`PUT /users/{username}/password`、`PUT /users/{username}/role` |
| 通知（WebPush） | `GET /notifications/pubkey`、`POST /notifications/register` |
| 摄像头探测与向导 | `GET /ffprobe`、`GET /ffprobe/snapshot`、`GET /keyframe_analysis`、`GET /reolink/detect`、`PUT/DELETE` 摄像头相关端点（`frigate/api/camera.py`） |
| 媒体同步 | `POST /media/sync`、`GET /media/sync/current`、`GET /media/sync/status/{job_id}` |

> **关于角色**：上游**没有** `/api/roles` 端点。自定义角色保存在配置的 `auth.roles` 中（见 `frigate/api/auth.py` 的 `require_role`），通过 `PUT /config/set` 修改。UI 中的「角色」页面应基于配置读写实现。
>
> 实现阶段对以上端点应再次以源码与生成的 OpenAPI（`docs/static/frigate-api.yaml`）为准核对，本表为设计依据而非最终契约。

### 1.5 部署与 Home Assistant Ingress 契约（必须保持）

- 构建使用 `--base=/BASE_PATH/`；nginx 通过 `sub_filter` 把 `/BASE_PATH/` 改写为 `$http_x_ingress_path`（见 `docker/main/rootfs/usr/local/nginx/conf/nginx.conf`）。
- 前端通过 `window.baseUrl` 取得基础路径，路由使用 `basename={window.baseUrl}`。
- `web/login.html` 是独立登录页，与主应用分离。
- `safe_mode`：当配置损坏时，应用只展示配置编辑器用于修复。
- `Dockerfile` 在构建后会移动 Monaco worker 资源并清理 `dist/BASE_PATH`；新前端的构建产物需要保持兼容或同步调整该步骤。
- PWA 的 `site.webmanifest` 中 `start_url` 与 `src` 同样会被 nginx 改写。

---

## 2. 计划新增的 FalconView 扩展 API（尚未实现）

统一前缀建议为 `/api/falconview/`，避免与上游路径冲突。以下为界面设计所依据的能力描述，字段为建议，可在后端阶段调整。

### 2.1 多渠道通知引擎（零重启）

| 端点 | 说明 |
|---|---|
| `GET/POST /falconview/notifications/channels` | 列表与新增渠道。类型：`webhook`、`feishu`、`wecom`、`telegram`、`bark`、`email`、`webpush`。读取时密钥脱敏 |
| `PUT/DELETE /falconview/notifications/channels/{id}` | 编辑、停用、删除 |
| `POST /falconview/notifications/channels/{id}/test` | 立即发送测试消息，返回耗时与对端响应码 |
| `GET/POST/PUT/DELETE /falconview/notifications/rules` | 规则：摄像头、区域、标签、严重级别、时间段与静默时段、场景模式绑定、冷却、是否附带快照或片段、目标渠道扇出 |
| `GET /falconview/notifications/history` | 投递历史：状态、耗时、错误详情；可重试 |

**热更新机制**：渠道与规则持久化后，通过现有的 `ConfigPublisher`（ZMQ）广播给通知分发进程，由其在运行时重建渠道客户端，**无需重启 Frigate**。现状参考：`frigate/comms/webpush.py` 中的 `WebPushClient` 已订阅 `config/` 与摄像头的 `notifications` 更新。

### 2.2 跨镜追踪与增强语义检索

| 端点 | 说明 |
|---|---|
| `POST /falconview/search/trajectory` | 入参：`event_id`、上传图片、文本、人脸或车牌之一 + 时间窗口 + 可选摄像头范围。返回按时间排序的跨摄像头「跳转链」，含相似度与缩略图。PostgreSQL 模式下使用 `pgvector` HNSW；SQLite 模式下降级为现有 `sqlite-vec` 扫描并在响应中标注 `engine` 与耗时 |

### 2.3 系统遥测

| 端点 | 说明 |
|---|---|
| `GET /falconview/system/telemetry` | 汇总：`database.engine`；PostgreSQL 连接池统计与 `hnsw_ef_search`，或 SQLite `cache_size_mb`、上次 `VACUUM`、空闲页比例；存储预测（剩余天数、每路 GB/日）；内存治理（各进程 RSS、`text_model_idle_unload` 配置与当前加载状态）；检测器（`FRIGATE_DETECTOR_CPU_AFFINITY` 与延迟分位数）；持久化的待重启状态（`restart_required` 布尔值与待生效项列表，供跨刷新与跨管理员持久展示待重启横幅） |
| `POST /falconview/embeddings/text-model/unload` | 可选：手动卸载文本编码器 |

在该接口落地前，系统观测页可先基于 `GET /stats`、`GET /stats/history`、`GET /recordings/storage` 渲染既有可得数据。

### 2.4 摄像头接入发现

| 端点 | 说明 |
|---|---|
| `POST /falconview/cameras/discover` | ONVIF WS-Discovery 或局域网扫描，返回候选设备。后续测流复用既有 `GET /ffprobe`、`GET /ffprobe/snapshot`、`GET /reolink/detect`、`GET /keyframe_analysis` |

---

## 3. 热更新（零重启）分级矩阵

### 3.1 现状事实（已核对源码）

- `PUT /config/set` 接受 `requires_restart`（默认 `1`）与可选 `update_topic`。当 `requires_restart == 0` 或带有 `update_topic` 时，后端会 `swap_runtime_config` 并通过 `config_publisher` 向相关进程发布更新（见 `frigate/api/app.py` 第 1139 行起）。
- `frigate/config/camera/updater.py` 定义了摄像头级的热更新主题 `CameraConfigUpdateEnum`：`add`、`remove`、`enabled`、`audio`、`audio_transcription`、`autotracking`、`birdseye`、`detect`、`ffmpeg`、`live`、`motion`、`mqtt`、`notifications`、`objects`、`object_genai`、`onvif`、`record`、`refresh`、`review`、`review_genai`、`semantic_search`、`face_recognition`、`lpr`、`snapshots`、`timestamp_style`、`ui`、`zones`。
- 前端用每个配置分区的 `restartRequired` 字段列表（`web/src/components/config-form/section-configs/*.ts`）标记哪些字段需重启，并由 `requiresRestartForOverrides` 汇总判断。

### 3.2 分级

| 层级 | 含义 | 范围 |
|---|---|---|
| **Tier 1：已可热更新** | 现版本无需重启 | 区域、运动与对象遮罩、运动调参、场景模式（Profiles）、摄像头分组、语义触发器、摄像头启停与新增删除（经 `add`、`remove`、`enabled` 主题）、摄像头级通知开关 |
| **Tier 2：目标热更新（FalconView 升级点）** | 当前部分字段被标记为需重启，或缺少运行时通路；目标改为单摄像头进程回收或运行时同步，不影响其他摄像头 | 见下表 |
| **Tier 3：确需重启（压缩到最少并明确标注）** | 进程级或系统级资源改变 | 数据库引擎切换与路径变更、监听端口与 IPv6、TLS 启用、全局检测器类型与基础模型替换 |

### 3.3 Tier 2 待办清单（每项实施前需核实现状）

| 项目 | 现状线索 | 目标机制 |
|---|---|---|
| 通知渠道与规则（新增 URL、编辑、测试） | 现无自有渠道引擎，仅 WebPush | 见 2.1，运行时重建客户端 |
| 摄像头流地址与 FFmpeg 输入 | `ffmpeg` 主题已存在于更新器；`CameraWizardDialog` 新增摄像头时使用 `requires_restart: 1` | 以 `add` 或 `refresh` 主题回收**单个**摄像头进程 |
| `detect` 宽高与 FPS | `detect.ts` 中部分字段列入 `restartRequired` | 单摄像头回收 |
| `live.streams`、`height`、`quality` | `live.ts` 标记为需重启 | 直播相关，评估为客户端侧即时生效或单摄像头刷新 |
| `motion.frame_height` | `motion.ts` 标记为需重启 | 单摄像头回收 |
| go2rtc 流增删改 | `Go2RtcStreamsSettingsView` 已使用 `requires_restart: 0` 并有 `/go2rtc/streams` 端点 | 确认与 go2rtc 实时同步完整，补齐边界情况 |
| 日志级别（`logger`） | `logger.ts` 标记 `default`、`logs` 需重启 | 运行时向各进程广播 |
| `ui.unit_system`、`telemetry.version_check` | 已标记需重启 | 改为读取即时配置 |
| `semantic_search.text_model_idle_unload`、`database.pool.hnsw_ef_search` | FalconView 新增项 | 运行时读取最新配置 |
| 增强功能开关（语义搜索、人脸、车牌、音频转写、鸟类分类） | `enabled`、`model_size`、`device` 标记为需重启 | 惰性加载与卸载模型；设备变更仍可能需要重建工作进程 |
| MQTT | `mqtt.ts` 部分字段需重启 | 工作进程重连 |

### 3.4 界面层规则

- 每个设置字段与分区都必须有**明确的生效方式标签**：`即时生效`、`摄像头将短暂重连`（单路回收）、`需重启`。
- 保存成功后以绿色 `即时生效` 胶囊与 toast 反馈；`摄像头将短暂重连` 在保存前提示并显示受影响的摄像头。
- 只有修改了当前标为 `需重启` 的字段时（Tier 3 项，以及后端热更新尚未落地的 Tier 2 项），才在页面顶部出现「待重启」横幅与一键重启；其他情况下绝不出现。
- 所有变更保存前提供差异预览（与现有 `SaveAllPreviewPopover` 类似的思路），并支持一键撤销到上一次保存。
