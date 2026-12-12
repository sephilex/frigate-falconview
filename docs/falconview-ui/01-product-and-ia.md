# 01 产品需求与信息架构

> **2026-12-12 修订**：手机网页不再设计（见 [`DESIGN.md`](DESIGN.md) D11），录像回放并入「实时」（D12）。第 3 节为修订后的导航。第 4 节起沿用原模块名称描述功能需求，位置按下表换算。
>
> | 原名称 | 新位置 |
> |---|---|
> | 监看 | 实时 |
> | 回放（录像时间轴） | 实时 > 录像状态 |
> | 事件与发现 > 审核流 | 回放 |
> | 事件与发现 > 语义检索、跨镜追踪 | 搜索 |
> | 事件与发现 > 导出库 | 导出 |
> | 事件与发现 > AI 资产 | 资料库 |
> | 告警通知、系统观测 | 通知、系统 |

## 1. 产品愿景与目标用户

**愿景**：把 FalconView 做成「打开就能看、点几下就能配、不用碰配置文件」的本地 NVR。

**目标用户画像**

- 8 至 16 路以上摄像头、24/7 长周期录像的家庭与小型商用用户。
- 运行在紧凑宿主机上（ARM64 / RK3588、x86），关心内存、存储与检测器延迟。
- 日常在桌面大屏上使用网页（监看墙与管理），在手机上使用 FalconView iOS 客户端。
- 部分用户通过 Home Assistant Ingress 访问，部分用户直接访问 `8971` 端口。

## 2. 核心产品原则

1. **现代消费级美学（UniFi Protect / Apple Home 风格）**：视频内容优先，克制的界面外壳，渐进式披露，高效的键鼠操作。默认跟随系统偏好，完整支持浅色与深色。
2. **零 YAML、零重启优先**：摄像头、区域与遮罩、保留策略、AI 增强、通知、场景模式、用户与角色均可视化管理。每个设置项明确标注三级生效方式（`即时生效`、`摄像头将短暂重连`、`需重启`）。YAML 编辑器仅作为「高级」逃生口与 `safe_mode` 恢复视图。
3. **功能完整并突出 FalconView 差异化**：整合上游全部 17 个页面入口与约 56 个设置视图，不丢功能；同时把 PostgreSQL、`pgvector`、内存治理等后端优势可视化。
4. **生态兼容**：不改变上游 HTTP / WebSocket / MQTT 契约；兼容 Home Assistant Ingress（`BASE_PATH`）、独立登录页、`safe_mode` 与 RBAC。

## 3. 顶层信息架构

| 分组 | 目的地 | 一句话定位 |
|---|---|---|
| 查看 | 实时 | 监看墙与单路，直播与录像两种状态，含日历热力、时间轴、导出与运动搜索 |
| | 回放 | 告警与检测的事件流 |
| | 搜索 | 语义检索与跨镜追踪 |
| | 导出 | 导出库与合集 |
| 管理（仅 `admin`） | 通知 | 多渠道通知、可视化规则、投递历史 |
| | 资料库 | 人脸、车牌、分类模型、对话助手 |
| | 系统 | 总览、数据库、存储、内存、检测器、摄像头、日志、调试回放 |
| | 设置 | 按任务分组的零 YAML 设置 |

- 左侧悬浮侧栏（图标加文字，可折叠）。
- 顶部：页面标题、当前页工具、全局搜索（命令面板）、数据库引擎、场景模式（Profile）与用户菜单。
- **仅当存在待重启的修改时**才显示「待重启」提示。
- 上游路由与推送链接（`/#<摄像头>`、`/review?id=`、`/explore?event_id=`）必须继续有效。
- 手机策略见 `DESIGN.md` 第 7.1 节。

## 4. 六大模块详细需求

### 4.1 监看（Live）

- **画面墙布局预设**：1 路、2x2、1+5、3x3、4x4、自动适配；支持摄像头分组（对应上游 `camera_groups`）与自定义排序。
- **轮巡**：按间隔自动切换分组或单路。
- **Birdseye 总览**视图入口。
- **清晰度与协议**：根据格子大小在主码流与子码流之间智能切换；格子角标显示当前直播协议（WebRTC、MSE、JSMpeg，注：HLS 仅用于回放 VOD）与状态，用户可强制指定。
- **单路沉浸详情**：PTZ 控制（依据 `/{camera}/ptz/info`）、双向语音、即时开关（检测、录像、快照、通知）、一键跳转到该时刻回放、全屏与画中画。
- **空闲克制**：无交互时仅显示摄像头名、实时点与必要状态，悬停或点按才浮现玻璃质感控件。

### 4.2 回放（Playback）【重点增强】

- **单路回放**与**多路同步回放**（同一时间戳下同时播放 2 至 4 路）。
- **日历录像热力图**：先由 `GET /api/recordings/summary`（FalconView 已加速）绘制每日「有或无录像」；选定单路摄像头后读取 `GET /api/{camera_name}/recordings/summary` 获取小时级数据，默认按事件活跃度（`events`）着色（适配 24/7 连续录像场景），并支持切换为录像时长（`duration`）。
- **分层时间轴**：24/7 连续录像轨、运动强度轨、告警与检测事件标记轨；支持从 24 小时缩放到 1 分钟精度（滚轮或双指）；悬停显示预览缩略图（依据 `/api/preview/{camera}/start/{start}/end/{end}`）。
- **倍速**：0.5x 到 16x。
- **区间选择即导出**：在时间轴上拖选区间，一键创建导出（依据 `POST /api/export/{camera}/start/{start}/end/{end}`）。
- **运动搜索**：在画面上框选区域，查找该区域有运动的时间段（依据 `POST /api/{camera}/search/motion`，结果可取消）。

### 4.3 事件与发现（Events and AI）【重点增强】

- **审核流**：Alerts 与 Detections 两类，支持批量标记已读（`POST /api/reviews/viewed`）、批量删除、按摄像头、区域、标签、严重级别与时间过滤。
- **AI 语义检索**：自然语言文搜与以图搜图（依据 `GET /api/events/search`）。在 PG16 模式下界面可展示检索耗时。
- **跨镜追踪**（计划新增 API，见 `03`）：选中一个人物、车辆、人脸或车牌的事件，在时间窗口内串联出跨摄像头的时间线与缩略图链，并给出相似度。
- **导出库**：导出列表、重命名、批量删除、合集（`/api/cases`）分组、下载。
- **AI 资产管理子页**：人脸库、自定义分类模型、车牌识别、GenAI 对话助手。

### 4.4 告警通知（Alerts and Notifications）【重点增强，计划新增后端】

- **渠道**：Webhook、飞书、企业微信、Telegram、Bark、邮件、浏览器 WebPush（上游已有 WebPush，见 `/api/notifications/pubkey`、`/api/notifications/register`）。
- **零重启 CRUD**：新增、编辑、停用渠道；密钥在读取时脱敏；渠道的启用与停用开关及「发送测试」按钮均为即时提交并立即生效，测试后即时回显延迟与响应码。
- **可视化规则编辑**：摄像头、区域、标签、严重级别、时间段（含静默时段）、场景模式绑定 -> 目标渠道，附带冷却时间与是否附带快照或片段。
- **快速静音**：全局或单摄像头一键暂停一段时间。
- **投递历史**：状态、耗时、错误详情、重试。

### 4.5 系统观测（System and Health）【FalconView 差异化】

面向普通用户的健康总览（一眼看出是否正常），并可下钻到：

- **数据库引擎**：SQLite（页缓存、上次 `VACUUM`、空闲页比例）或 PostgreSQL 16 + `pgvector`（连接池、`hnsw_ef_search`）。
- **存储与保留预测**：剩余可录天数、每路摄像头每日占用与码率。
- **内存治理**：各进程 RSS，语义搜索文本编码器当前为「已加载」或「已空闲卸载」，并提供手动卸载与预热入口。
- **检测器性能**：推理延迟分布、检测器类型状态，以及 `FRIGATE_DETECTOR_CPU_AFFINITY` 的核心绑定展示。
- **摄像头健康**：FPS、掉线、重连次数。
- **实时日志**（`GET /api/logs/{service}`）与 Debug Replay 入口。
- 现有可用数据：`GET /api/stats`、`GET /api/stats/history`、`GET /api/recordings/storage`、`GET /api/metrics`。其余 FalconView 专属字段依赖计划新增的遥测接口。

### 4.6 设置（Settings）【零 YAML 重设计】

按「任务」而不是按 YAML 树分组：

| 分组 | 内容 |
|---|---|
| 摄像头管理 | 接入向导（ONVIF 发现、Reolink 检测、ffprobe 流测试、码流角色分配）、克隆摄像头、启停、删除；单路热应用 |
| 视觉画布工作台 | 每路摄像头一个统一画布：区域（Zones）、运动遮罩、对象遮罩、运动调参（Motion Tuner，实时反馈）、语义与对象触发器 |
| 录像、快照与审核策略 | 全局默认加每路覆盖，明确显示 `继承全局` 与 `已覆盖` |
| AI 与智能增强 | 语义搜索（含 `text_model_idle_unload`）、人脸识别、车牌识别、音频事件与转写、GenAI、自定义分类 |
| 场景模式（Profiles） | 可视化切换与覆盖管理（在家、离家、夜间、自定义） |
| 用户、角色与安全 | 用户、自定义角色（按摄像头授权）、认证、代理、TLS |
| 集成与网络 | go2rtc 流、MQTT、网络、Birdseye、界面偏好与主题（跟随系统、浅色、深色）、Frigate+（若已配置） |
| 维护与高级 | 存储媒体同步、Region Grid、日志级别、数据库与 PostgreSQL 设置、原始 YAML 编辑器（明确标注为高级与 `safe_mode` 逃生口） |

## 5. 上游页面与路由的 100% 去向映射

依据 `web/src/App.tsx` 的路由表。

| 上游路由 | 上游页面 | 新位置 |
|---|---|---|
| `/` | Live | 监看 |
| `/review` | Events | 事件与发现 > 审核流 |
| `/explore` | Explore | 事件与发现 > 语义检索与跨镜追踪 |
| `/export` | Exports | 事件与发现 > 导出库 |
| `/settings` | Settings | 设置 |
| `/system` | System | 系统观测 |
| `/config` | ConfigEditor | 设置 > 维护与高级 > 原始 YAML 编辑器（同时作为 `safe_mode` 唯一视图） |
| `/logs` | Logs | 系统观测 > 日志 |
| `/faces` | FaceLibrary | 事件与发现 > AI 资产 > 人脸库 |
| `/classification` | ClassificationModel | 事件与发现 > AI 资产 > 分类模型 |
| `/chat` | Chat | 事件与发现 > AI 资产 > 对话助手 |
| `/replay` | Replay（Debug Replay） | 系统观测 > Debug Replay |
| `/playground` | UIPlayground | 不进入产品导航；设计原型阶段用组件展示页替代 |
| `/unauthorized` | AccessDenied | 保留（无权限页） |
| `login.html` | 独立登录页 | 保留独立页面与 `/api/login` 流程 |
| `safe_mode` | 仅 ConfigEditor | 保留：当 `config.safe_mode` 为真时仅展示 YAML 恢复视图 |
| 回放（上游为事件内嵌的 recording view） | Recording view | 回放 |
| 运动搜索（上游 `views/motion-search`） | MotionSearch | 回放 > 运动搜索 |

## 6. 设置视图的 100% 去向映射

依据 `web/src/pages/Settings.tsx` 中 `allSettingsViews` 列表。

| 上游视图 id | 新分组 |
|---|---|
| `uiSettings`、`systemUi` | 集成与网络 > 界面偏好与主题 |
| `profiles` | 场景模式 |
| `globalDetect`、`cameraDetect` | 摄像头管理 > 检测；全局默认在 录像、快照与审核策略 同级的「检测」 |
| `globalRecording`、`cameraRecording` | 录像、快照与审核策略 |
| `globalSnapshots`、`cameraSnapshots` | 录像、快照与审核策略 |
| `globalFfmpeg`、`cameraFfmpeg` | 摄像头管理 > 流与 FFmpeg |
| `globalMotion`、`cameraMotion`、`motionTuner` | 视觉画布工作台 > 运动 |
| `globalObjects`、`cameraObjects` | 视觉画布工作台 > 对象过滤 |
| `globalReview`、`cameraReview` | 录像、快照与审核策略 > 审核 |
| `globalAudioEvents`、`cameraAudioEvents` | AI 与智能增强 > 音频事件 |
| `globalLivePlayback`、`cameraLivePlayback` | 监看设置（摄像头管理 > 直播） |
| `globalTimestampStyle`、`cameraTimestampStyle` | 摄像头管理 > 时间戳样式 |
| `systemDatabase` | 维护与高级 > 数据库 |
| `systemTls`、`systemAuthentication`、`systemProxy` | 用户、角色与安全 |
| `systemNetworking` | 集成与网络 > 网络（需重启项明确标注） |
| `systemLogging` | 维护与高级 > 日志级别（目标：热更新） |
| `systemEnvironmentVariables` | 维护与高级 > 环境变量（只读展示） |
| `systemTelemetry` | 维护与高级 > 遥测 |
| `systemBirdseye`、`cameraBirdseye` | 集成与网络 > Birdseye |
| `systemDetectorsAndModel` | 系统观测 > 检测器；设置 > 维护与高级 > 检测器与模型（需重启项明确标注） |
| `systemMqtt`、`cameraMqttConfig` | 集成与网络 > MQTT |
| `systemGo2rtcStreams` | 集成与网络 > go2rtc 流（目标：热同步） |
| `integrationSemanticSearch` | AI 与智能增强 > 语义搜索 |
| `integrationGenerativeAi` | AI 与智能增强 > GenAI |
| `integrationFaceRecognition`、`cameraFaceRecognition` | AI 与智能增强 > 人脸识别 |
| `integrationLpr`、`cameraLpr` | AI 与智能增强 > 车牌识别 |
| `integrationObjectClassification` | AI 与智能增强 > 自定义分类 |
| `integrationAudioTranscription`、`cameraAudioTranscription` | AI 与智能增强 > 音频转写 |
| `cameraNotifications` | 告警通知 > 规则（摄像头级通知开关并入规则） |
| `cameraOnvif` | 摄像头管理 > ONVIF 与 PTZ 自动跟踪 |
| `cameraManagement` | 摄像头管理 |
| `masksAndZones` | 视觉画布工作台 |
| `enrichments` | AI 与智能增强 |
| `triggers` | 视觉画布工作台 > 触发器 |
| `debug` | 系统观测 > Debug |
| `users`、`roles` | 用户、角色与安全 |
| 其余（媒体同步、Region Grid、Frigate+ 等） | 维护与高级；集成与网络 |

> 提示：`allSettingsViews` 列表在 `Settings.tsx` 第 125 行起，实现阶段应以最新源码为准逐项核对，确保零遗漏。

## 7. 角色与权限差异

- `admin`：全部功能，含系统观测、设置、YAML、用户管理。
- `viewer` 与自定义角色：仅可见被授权的摄像头；无设置与系统观测入口；可使用监看、回放、事件与告警订阅（自己的 WebPush）。
- 上游当前把 `/system`、`/config`、`/logs`、`/faces`、`/classification`、`/chat`、`/replay` 限制为 admin（见 `App.tsx` 的 `ProtectedRoute requiredRoles={["admin"]}`）。新设计需保持同等或更严格的访问控制，不得放宽。
