# 07 FalconView 工程落地总纲（已拍板）

本文汇总用户、Antigravity 与 Claude Code 共同磋商并已确认的工程实施方案，作为阶段 1（后端增强）与阶段 2（WebUI 重写）的唯一执行基线。

## 1. 已确认的核心架构决策

| 编号 | 决策事项 | 最终方案 |
|---|---|---|
| D1 | 推进节奏 | **双轨小步交错**：`B1` 与 `F0` 并行起步；前端各业务页排在其依赖的后端模块合入之后，由 Antigravity 审查并合入 `FalconView` |
| D2 / D3 | 双前端并存与入口翻转 | 旧版 Frigate UI 保持零改动留在 `/`；新版代码放在仓库根目录 `falconview-web/`，构建到镜像 `/opt/frigate/web/fv/`，通过 `/fv/` 提供服务。入口路径（`/`、`/index.html`、`/review`、`/explore`）按 Cookie `fv_ui` 与环境变量 `FALCONVIEW_UI_DEFAULT`（默认 `classic`）执行 `302` 跳转（nginx 启用 `absolute_redirect off;`）。**待 `F6` 全量验收通过后再将镜像默认值翻转为 `fv`** |
| A3 / D9 | 新前端技术栈与目录规范 | React 19 + TypeScript（严格模式）+ Vite 6 + 原生 CSS 令牌（继承 `DESIGN.md` 与 `tokens.css`）+ CSS Modules，不引入 Tailwind；请求层用 SWR（携带 `X-CSRF-TOKEN: 1` 与 `X-CACHE-BYPASS: 1`），界面状态用 Zustand；协议内核采用「复制后接管」放入 `falconview-web/src/kernel/`（目录命名避开 `.gitignore` 中未锚定的 `core`、`models`、`debug`）；共享字典经 `${window.baseUrl}locales/` 读取旧版资产，新版独立文案放入 `falconview-web/public/locales/`；WebPush 共用 `/notifications-worker.js`（根作用域 `/`） |
| D4 / D5 | 零重启多渠道通知（B2） | 渠道、规则与投递历史采用 `fv_` 前缀数据库表（高号段迁移 `500_fv_*.py`，SQLite 与 PostgreSQL `migrations_pg/` 成对维护，登记 `FRIGATE_TABLES` 与 `TABLE_SPECS`）；密钥采用 Fernet 加密，密钥默认存 `CONFIG_DIR/.fv_secret.key` 并支持环境变量覆盖；SSRF 策略允许 RFC1918/ULA 私网，**硬性拦截环回（`127/8`、`::1`）、链路本地（`169.254/16`、`fe80::/10`）、`0.0.0.0`、组播及本机内部端口（`5000`、`5001`、`5002`、`8082`、`1984`）**，并做单次 DNS 绑定防 rebinding |
| D6 | Tier-2 热更新分期（B3） | 本期优先落地低风险高收益的 `B3a`（`logger` 级别、go2rtc 边界完善、`ui.unit_system`、`telemetry.version_check`、`semantic_search.text_model_idle_unload`、PostgreSQL 查询级 `SET LOCAL hnsw.ef_search` 等）；高风险项 `B3b`（常规摄像头改 `detect` 分辨率/FPS 单路回收）与 MQTT/AI 热重载延后为独立专项，暂维持明确标注 `需重启` |
| D7 | 品牌图标归属 | `docs/falconview-ui/prototype/assets/` 与 `falconview-web/public/assets/` 中的 FalconView 鹰眼图标版权归项目所有者并按 MIT 随仓库归档 |
| D8 | 9 路真流探针阈值 | 1080p 主流浏览器下 9 路真实直播叠加玻璃模糊时，目标阈值为 **丢帧率小于 1% 且主线程长任务每秒少于 2 次**；不达标则自动关闭视频上的背景模糊并降级为纯色半透明 |

## 2. 里程碑与并行依赖

| 里程碑 | 范围 | 前置依赖 | 可并行项 |
|---|---|---|---|
| **M0** | 归档 `docs/falconview-ui/` 至 `FalconView` 分支 | 无 | 无 |
| **B1** | 持久化待重启状态（主进程内存 + 外部手改检测）、`GET /api/falconview/system/telemetry`、文本编码器手动卸载 IPC | M0 | F0 |
| **F0** | `falconview-web/` 脚手架、nginx `/fv/` 双前端路由、Dockerfile 并行构建、CI 作业、内核剥离与 `/fv/probe` 9 路真流探针 | M0 | B1、B2a |
| **B2a** | 通知表模型（`fv_notify_*`）、500 段双库迁移、Fernet 密钥、渠道/规则 CRUD | B1（共用双库测试基建） | F0、F1 |
| **B2b** | 无条件挂载 `FalconNotifyClient`、async aiohttp 投递执行器、SSRF 防护、投递历史、即时测试端点与 ZMQ 热重载 | B2a | F1 |
| **B3a** | 低风险 Tier-2 热更新（日志、`hnsw_ef_search`、`text_model_idle_unload`、`ui.unit_system`、`telemetry.version_check`、go2rtc） | B1 | B2b、F1 |
| **B4** | 跨镜追踪 `POST /api/falconview/search/trajectory`（修复 SQLite 空过滤越权、`upsert=False` 图像检索、RBAC） | 无 | B2、B3a |
| **B5** | ONVIF 发现 `POST /api/falconview/cameras/discover`（组播 / CIDR 单播 / 端口三级探测） | 无 | B2 至 B4 |
| **F1** | Liquid Glass 外壳、鉴权与角色视图、HA Ingress、WebPush 共享 SW、旧深链路由跳转、`safe_mode` 转接 | F0 | B2、B3a |
| **F2** | 监看墙（2x2 放大补位、拖动互换）+ 共用时钟录像回放（预览垫底原片覆盖、三轨时间轴、区间导出） | F0 探针结论、F1 | B3a、B4 |
| **F3** | 回放事件流、搜索首页、跨镜追踪、导出合集与资料库 | F1、B4 | B5 |
| **F4** | 告警通知中心（渠道 CRUD、即时测试、可视化规则、投递历史） | F1、B2a、B2b |  |
| **F5** | 系统观测与零 YAML 设置（生效方式三级标签、视觉画布、接入向导、YAML 高级抽屉） | F1、B1、B3a、B5 |  |
| **F6** | 登录页、PWA manifest、默认入口翻转为 `fv`、全量对照验收清单 | F1 至 F5 |  |
| **B3b（延后）** | 常规摄像头 `detect` 分辨率与 FPS 单路回收（`/dev/shm` 重算与降级） | B3a | 独立专项 |

## 3. 协同开发与验收合入约定

1. **分支与工作区**：每个子里程碑从 `FalconView` 拉出独立分支 `fv/<milestone>-<topic>`；并行轨道使用独立 `git worktree` 隔离，禁止跨目录修改。
2. **代码与规范红线**（见根目录 [`AGENTS.md`](../../AGENTS.md)）：
   - 所有 HTTP / WebSocket / MQTT 上游端点 100% 向后兼容；SQLite 与 PostgreSQL 行为一致。
   - 新增 API 必须同步运行 `python3 generate_api_auth_spec.py` 并通过 `--check` 校验。
   - 新增 WS 主题必须在 `frigate/comms/ws.py` 分类器登记。
   - 文档、注释与字符串禁用 Unicode 破折号（U+2014）。
   - `falconview-release.yml` 中的 `unittest` 与 `mypy` 为显式模块清单，新增测试与模块必须追加登记。
3. **交付与合入**：Claude Code 完成实现与全量自检并提交到任务分支，由 Antigravity 逐行审阅 diff 与实测证据，验收通过后 squash 合入 `FalconView`（合并后由人工按需推送远程）。
