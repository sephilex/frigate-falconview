# FalconView WebUI 重设计与功能增强资料包

本目录是 FalconView（基于 Frigate `v0.18.4`）WebUI 重新设计与功能增强的**规格资料包**，用于交给设计型 AI（如 Claude Code）产出设计系统与高保真交互原型。本目录只含文档，不影响 `web/`、`frigate/` 与任何 CI。

> 注意：`docs/falconview-ui/` 位于 `docs/` 根下，不属于 Docusaurus 的 `docs/docs/` 文档树，不会进入上游文档站构建。

## 1. 背景与动机

FalconView 后端已完成的里程碑（详见根目录 [`README_CN.md`](../../README_CN.md)）：

- SQLite 大表查询与后台清理加速（`start_time` 边界下推、keyset 分页、递归索引跳扫）。
- 内存治理（`MALLOC_ARENA_MAX=2`、`malloc_trim(0)`、语义搜索文本编码器空闲卸载 `semantic_search.text_model_idle_unload`、拆分版 `jina-clip-v2`）。
- 可选 PostgreSQL 16 + `pgvector` HNSW 后端与离线迁移工具。
- 检测器 CPU 亲和性 `FRIGATE_DETECTOR_CPU_AFFINITY`。

上游前端（`web/`）的现状：

- 524 个 TS/TSX 文件，约 10.8 万行。技术栈本身不旧（React 19、Vite 6、TypeScript、Tailwind、Radix UI）。
- 布局依赖 `react-device-detect` 在桌面与移动端之间硬切换（见 `web/src/App.tsx`）。
- 页面单文件过度膨胀：`Settings.tsx` 约 80 KB，`Exports.tsx` 约 49 KB，`components/timeline/DetailStream.tsx` 约 38 KB。
- 配置体验仍偏向 YAML 树，大量设置需要重启或不清楚是否需要重启。
- 视觉与信息架构围绕上游品牌与「事件审核流」，且 Frigate 名称与 Logo 受 [`TRADEMARK.md`](../../TRADEMARK.md) 限制。

后端的毫秒级大表查询、HNSW 语义检索、内存与存储可观测能力，在现有 UI 中几乎没有体现。

## 2. 已与用户对齐的决策

| 主题 | 决策 |
|---|---|
| UI 路线 | 倾向重写而非在旧 UI 上硬改；**先产出设计系统与高保真交互原型，定稿后再确定工程方案** |
| 风格 | 现代消费级（类似 UniFi Protect / Apple Home）：极简、直观，桌面优先，材质与命名对齐 FalconView iOS 客户端（Liquid Glass），默认跟随系统并完整支持深色与浅色切换 |
| 手机 | 网页不做手机适配，也不封禁。iPhone 用户引导到 FalconView App |
| 功能增强方向 | 专业监看与回放、AI 语义检索与跨镜追踪、告警通知中心、摄像头接入与可视化配置、运维观测面板 |
| 配置体验 | 尽可能让用户脱离配置文件；新增通知 URL 无须重启；优化一系列目前需要重启的功能 |
| 兼容性 | 兼容 Home Assistant Ingress 与鉴权；功能完整；所有 HTTP / WebSocket / MQTT API 与上游 100% 兼容（见根目录 [`AGENTS.md`](../../AGENTS.md)） |

### 阶段规划

- **阶段 0（当前）**：由 Claude Code 产出 `DESIGN.md`（设计系统）与高保真交互原型（桌面优先）。
- **阶段 1（设计定稿后）**：确定工程方案。倾向「新 UI 外壳 + 抽离复用经过实战检验的底层内核」，即复用直播 WebRTC / MSE / JSMpeg 与回放 VOD（HLS）播放器、WebSocket 订阅层、API 类型层与 `BASE_PATH` 构建契约；按「高频日常功能、增强特性、长尾管理页」分阶段上线。
- **阶段 2**：后端增强 API 落地（通知引擎、跨镜追踪、系统遥测、热更新扩展），详见 [`03-api-and-hot-reload-spec.md`](03-api-and-hot-reload-spec.md)。

## 3. 文档索引

| 文档 | 内容 |
|---|---|
| [`01-product-and-ia.md`](01-product-and-ia.md) | 产品愿景、原则、信息架构、六大模块用户流程，以及上游页面与设置项的 100% 去向映射 |
| [`02-design-system-brief.md`](02-design-system-brief.md) | 视觉与交互设计简报：色彩、字体、组件、动效、现代 Web 平台规范、禁用项 |
| [`03-api-and-hot-reload-spec.md`](03-api-and-hot-reload-spec.md) | 既有 API 契约、计划新增的 FalconView 扩展 API、零重启热更新分级矩阵、HA Ingress 契约 |
| [`04-claude-code-prompt.md`](04-claude-code-prompt.md) | 可直接粘贴给 Claude Code 的提示词（一次性版本与分步版本） |
| [`DESIGN.md`](DESIGN.md) | 设计系统（已定稿）：语义令牌、组件状态、布局、线框与已确认决策。视觉与交互以此为准 |
| [`05-liquid-glass-redesign-plan.md`](05-liquid-glass-redesign-plan.md) | 桌面优先与 Liquid Glass 的重构规划、步骤与进度 |
| [`06-audit-and-fixes.md`](06-audit-and-fixes.md) | 逐页检查的范围、问题与修复清单，以及尚未验证的项目 |
| [`07-engineering-roadmap.md`](07-engineering-roadmap.md) | 工程落地总纲：已拍板的双轨交错、`/fv/` 双前端切换、后端 B1-B5 与前端 F0-F6 里程碑及验收约定 |
| [`prototype/`](prototype/README.md) | 依据 `DESIGN.md` 的可交互高保真原型（静态页面，全部为示例数据） |

建议阅读顺序：`01` -> `02` -> `03` -> `DESIGN.md` -> `05` -> `07` -> `04`。

## 4. 设计验收清单

- [ ] 视觉达到「现代消费级」质感，信息密度均衡，视频内容优先，无多余装饰。
- [ ] 1024px 至 1920px 体验完整，基于容器与视口自适应。窄窗口与 400% 缩放可读、可操作。登录页与 `safe_mode` 在手机宽度下可用。
- [ ] 覆盖上游 `v0.18.4` 的全部页面与设置项（映射表无遗漏）。
- [ ] 每个设置项都明确标注 `即时生效`、`摄像头将短暂重连` 或 `需重启`（三级），并且需重启项被压缩到极少数底层开关。
- [ ] 新增通知渠道（Webhook、飞书、企业微信、Telegram、Bark、邮件、WebPush）可添加、测试并即时生效，无须重启。
- [ ] 完整支持浅色、深色、跟随系统三态主题。
- [ ] 明确体现 Home Assistant Ingress、登录页、`safe_mode` 与基于角色（admin、viewer、自定义摄像头授权角色）的界面差异。
- [ ] 原型中的数据明确标注为示例数据，不伪造性能指标。
