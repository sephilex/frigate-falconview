# 04 给 Claude Code 的提示词

使用方式：在仓库根目录 `/Users/sephilex/Desktop/WorkSpace/OtherProject/frigate` 启动 Claude Code，把下面「提示词 A」整段粘贴即可。若希望先审阅设计系统再做原型，使用「提示词 B」的三步流程。

> 说明：Claude Code 会读取根目录的 `AGENTS.md`（`CLAUDE.md` 是它的软链接），其中包含项目规则（如不使用破折号、上游 API 兼容）。提示词中也重复了关键护栏。

---

## 提示词 A：一次性产出设计系统与交互原型

```text
你是一位资深产品设计师兼前端工程师。请为 FalconView（基于 Frigate NVR v0.18.4 的派生项目）设计全新的 WebUI，并产出可交互的高保真原型。

## 先阅读（必须）
1. AGENTS.md（项目规则）
2. docs/falconview-ui/README.md
3. docs/falconview-ui/01-product-and-ia.md（产品需求与信息架构）
4. docs/falconview-ui/02-design-system-brief.md（设计简报）
5. docs/falconview-ui/03-api-and-hot-reload-spec.md（API 契约与热更新）
可按需浏览 web/src/App.tsx、web/src/pages/Settings.tsx 了解上游页面与设置项，但本任务不修改它们。

## 产出
1. docs/falconview-ui/DESIGN.md
   规范的设计系统文档：氛围、色彩（深色与浅色两套语义令牌，附十六进制）、字体、间距与圆角、阴影与边框、组件（含默认、悬停、聚焦、禁用、加载、空、错误状态）、布局与响应式、动效、可访问性、禁用项。以简报中的取值为起点，可在保持意图的前提下微调并说明理由。
2. docs/falconview-ui/prototype/ 下一个独立、可运行的高保真交互原型
   - 技术：优先零构建依赖的静态页面（HTML + CSS + 原生 JS 或少量 ES 模块），双击 index.html 或 `python3 -m http.server` 即可预览。如确需构建工具，请提供一条命令启动并写入 prototype/README.md。
   - 覆盖桌面与移动两种视口（移动端为底部 5 标签导航），同一套代码通过容器查询与视口自适应，不要按设备类型硬切换。
   - 提供主题切换：跟随系统、浅色、深色，三态，并严格遵循简报第 6.1 节的实现方式。
   - 可点击完成以下流程（数据全部为内存中的示例数据，并在界面角落显著标注“示例数据”）：
     a. 监看：切换布局预设（1、2x2、1+5、3x3、自动）、轮巡开关、单路沉浸详情（PTZ、双向语音、即时开关、跳转回放）、协议与清晰度角标。
     b. 回放：日历录像热力图、分层时间轴（连续录像、运动、事件）、缩放、悬停缩略图、倍速、2x2 多路同步回放、拖选区间导出、框选运动搜索。
     c. 事件与发现：审核流（批量标记已读与过滤）、语义检索（文搜与以图搜图）、跨镜追踪时间线与缩略图链、导出库、人脸库、车牌、分类、对话助手的入口与代表性界面。
     d. 告警通知：新增飞书、Webhook、Telegram、Bark 渠道，点击“发送测试”后即时显示结果与“已即时生效，无需重启”反馈；可视化规则编辑；投递历史。
     e. 系统观测：健康总览，数据库引擎面板（可切换展示 SQLite 与 PostgreSQL 16 + pgvector 两种状态）、存储与保留预测、内存治理（含文本编码器已加载与已空闲卸载状态）、检测器延迟与 CPU 亲和性、摄像头健康、日志。
     f. 设置：按任务分组的零 YAML 设置；摄像头接入向导（ONVIF 发现、测流、码流角色）；摄像头视觉画布（区域与遮罩的多边形绘制示意）；每个设置项带有“即时生效 / 摄像头将短暂重连 / 需重启”标签；仅在修改“需重启”项时出现顶部待重启横幅；“继承全局 / 已覆盖”状态；高级里的原始 YAML 抽屉；用户与自定义角色（按摄像头授权）。
   - 另含：登录页、无权限页、safe_mode 恢复视图（只显示 YAML 编辑）、Home Assistant Ingress 的提示说明、admin 与 viewer 角色的界面差异演示开关。
   - 同时提供一个组件展示页（替代上游 UIPlayground），列出所有组件及其各状态。

## 设计要求（摘要，细则见简报）
- 风格：现代消费级，参考 UniFi Protect 与 Apple Home。视频优先、克制的外壳、渐进披露、默认跟随系统（支持三态切换）。
- 直播协议仅包含 WebRTC、MSE 与 JSMpeg（HLS 仅用于回放 VOD）。
- 字体：Geist 或 Plus Jakarta Sans；等宽用于时间与数值并启用 tabular-nums；禁用 Inter。
- 色彩：单一冷静的钴蓝强调色；语义状态色仅用于真实状态；不使用纯黑 #000000 作为界面背景。
- 界面中不使用 emoji，图标统一线性风格。
- 使用原生 <dialog closedby="any"> 并为 Safari 提供点击空白关闭的回退；容器查询驱动组件自适应；标准 scrollbar-color 与 scrollbar-width 并提供回退；整屏高度用 100dvh；触控目标不小于 44px；动效仅用 transform 与 opacity 并尊重 prefers-reduced-motion。
- 示例数据要真实可信（例如 10 路家庭与办公摄像头，RK3588 与 PostgreSQL 16 + pgvector 场景），不要使用 John Doe、Acme 之类占位名，也不要虚构未提供的性能数字。

## 护栏（必须遵守）
- 只在 docs/falconview-ui/ 内创建或修改文件。**不要修改 web/、frigate/、docker/、.github/ 及任何其他目录。**
- 遵守 AGENTS.md：所有文档、注释与字符串中不得使用破折号（em dash，U+2014），请改用逗号、冒号、括号或分句；所有 UI 文案使用简体中文，代码标识使用英文。
- 不得设计会破坏上游 HTTP、WebSocket、MQTT 兼容性的交互；计划新增的 /api/falconview/* 能力在界面中可展示，但请在 DESIGN.md 或原型说明里注明其为“计划新增”。
- 完成后：运行一次自检，确认原型在 390px 宽与 1440px 宽下无横向溢出、三种主题均可用；然后在最终回复里给出预览命令、已覆盖的流程清单，以及你做出的主要设计决策与需要我确认的问题。
```

---

## 提示词 B：分步流程

### 步骤 1：先出设计系统

```text
请阅读 AGENTS.md 与 docs/falconview-ui/ 下的 README.md、01、02、03 文档，然后只产出 docs/falconview-ui/DESIGN.md（FalconView WebUI 设计系统），包含：氛围、深浅两套语义色彩令牌（十六进制）、字体、间距与圆角、阴影与边框、组件及其各状态、布局与响应式、动效、可访问性、禁用项。同时给出 3 个关键界面的文字线框（监看墙、回放时间轴、设置页的“即时生效/需重启”标签）。不要修改 docs/falconview-ui/ 之外的任何文件，不要使用破折号（U+2014）。完成后列出需要我确认的设计决策。
```

### 步骤 2：基于定稿的设计系统做原型

```text
请先完整阅读以下文件再动手：
1. AGENTS.md
2. docs/falconview-ui/DESIGN.md（已定稿，作为唯一视觉依据）
3. docs/falconview-ui/01-product-and-ia.md
4. docs/falconview-ui/02-design-system-brief.md
5. docs/falconview-ui/03-api-and-hot-reload-spec.md
6. docs/falconview-ui/04-claude-code-prompt.md

然后严格依据 DESIGN.md 在 docs/falconview-ui/prototype/ 下实现可交互高保真原型，覆盖 01-product-and-ia.md 中的六大模块与本文件中“提示词 A”里 a 到 f 的全部流程（直播协议为 WebRTC、MSE、JSMpeg，HLS 仅用于回放；含桌面与移动视口、三态主题且默认跟随系统、登录页、无权限页、safe_mode 视图、admin 与 viewer 演示开关、组件展示页）。静态页面优先，一条命令可预览。只在 docs/falconview-ui/ 内改动，遵守 AGENTS.md（不使用破折号 U+2014）。数据为示例数据并显著标注。
```

> 提示词 A 与步骤 1、2 为历史记录，其中的移动端要求已取消。

### 步骤 3：视觉打磨与逐页评审

```text
请审阅 docs/falconview-ui/prototype/，在 1024px、1440px、1920px 三种宽度和三种主题下逐页检查（登录页与 safe_mode 另查 390px）：横向溢出、pointer: coarse 下触控目标不足 44px、对比度不达标（玻璃上的文字用纯白与纯黑画面做最不利测试）、文字重叠、动效违反 prefers-reduced-motion、对话框在 Safari 下无法点击空白关闭、滚动条对比度不足。逐项修复并输出一份问题与修复清单。只在 docs/falconview-ui/ 内改动。
```

---

## 收到产出后的验收

逐项对照 [`README.md`](README.md) 末尾的「设计验收清单」。设计定稿后，回到本仓库的规划对话，确定阶段 1 的工程方案（新 UI 外壳加复用底层内核的分阶段上线路线）。
