# 02 设计系统简报

> **2026-12-12 修订**：本文是最初的设计简报。移动端布局（第 6.5、7 节中的手机部分）与视频控件的材质取值已被 [`DESIGN.md`](DESIGN.md) 取代。

本文件是交给设计型 AI 的视觉与交互简报，用于产出规范的 `DESIGN.md`（设计系统）与高保真交互原型。所有取值为**建议起点**，设计师可在保持意图的前提下微调，但必须满足对比度与可访问性要求。

## 1. 视觉氛围

- 参考：UniFi Protect、Apple Home。冷静、精致、有触感、不拥挤。
- 信息密度：日常使用为均衡（约 5/10）；系统观测与回放时间轴区域允许更高密度，但数字必须清晰。
- 视频第一：外壳界面退后，让画面成为主角。
- 渐进披露：默认只展示必要信息，细节在悬停、点按、展开后出现。

## 2. 色彩系统（语义令牌，默认跟随系统，同时给出深浅两套）

### 2.1 中性表面阶梯

不使用纯黑 `#000000` 作为界面表面色。仅视频黑边（letterbox）可使用接近黑的深色。

| 令牌 | 深色 | 浅色 | 用途 |
|---|---|---|---|
| `--surface-canvas` | `#0B0D10` | `#F5F6F8` | 应用底色 |
| `--surface-1` | `#111419` | `#FFFFFF` | 卡片、面板 |
| `--surface-2` | `#181C23` | `#ECEFF3` | 抬升层、输入框、悬停 |
| `--text-primary` | `#E8EAED` | `#14181F` | 主要文字 |
| `--text-secondary` | `#9AA3AF` | `#5B6472` | 次要文字、说明 |
| `--border-hairline` | `rgba(255,255,255,0.08)` | `rgba(15,23,42,0.10)` | 1px 结构线 |

### 2.2 品牌强调色（只用一种）

- 冷静的钴蓝，饱和度低于 80%。
- 深色：`#5E9BEB`（HSL 饱和度约 78%，满足低于 80% 约束）；浅色：`#1D64D8`。
- 用于主按钮、选中态、焦点环、时间轴播放头。
- 深色主按钮上必须使用深色文字（`#0B0D10`）以满足 WCAG AA（4.5:1）对比度，白字在浅蓝主按钮上对比不足。

### 2.3 语义状态色（仅表示真实状态，不做装饰）

| 状态 | 颜色 |
|---|---|
| 直播与录制中 | `#E5484D` |
| 告警（Alert） | `#F5A524` |
| 健康 | `#2FB36D` |
| 检测与信息 | `#38BDF8` |

### 2.4 阴影与边框

- 以 1px 发丝边框为主；阴影轻且带背景色相，不使用外发光。

## 3. 字体

- 拉丁字母界面与标题：`Geist` 或 `Plus Jakarta Sans`。**禁用 `Inter` 与通用衬线体。**
- 中文搭配：`"PingFang SC"`, `"Hiragino Sans GB"`, `"Noto Sans SC"`, `system-ui`, `sans-serif`。
- 等宽（强制用于时间戳、时长、FPS、码率、延迟毫秒、IP 与 RTSP 地址、数据库指标）：`Geist Mono` 或 `JetBrains Mono`，并启用 `font-variant-numeric: tabular-nums`。
- 标题使用 `clamp()` 做流式缩放；正文不小于 14px，行高舒展。
- 字重与颜色建立层级，不依赖超大字号。

## 4. 组件与交互工艺

- **摄像头格子**：16:9 或自适应；空闲时仅显示名称、实时点与必要状态；悬停或点按浮现玻璃质感控件；离线、重连、加载有专门的状态外观。
- **时间轴与播放头**：精准播放头；颜色编码的事件条带；悬停缩略图提示；滚轮或双指从 24 小时缩放到 1 分钟。
- **设置卡片与热更新反馈**：修改后保存成功，显示绿色 `即时生效` 胶囊与轻量 toast；仅当修改了「需重启」项时，在页面顶部出现「待重启」横幅，并附一键重启按钮。
- **继承状态**：每路摄像头的覆盖项旁显示 `继承全局` 或 `已覆盖`，可一键还原。
- **表单**：标签在输入框上方，错误信息在下方；不使用浮动标签。
- **加载**：骨架屏与真实布局尺寸一致，不使用泛用旋转圆圈。
- **空状态**：有构图的引导式空状态，指明如何产生数据。
- **图标**：统一使用线性图标（如 Lucide），**界面中不使用 emoji**。

## 5. 动效与性能

- 缓动：`cubic-bezier(0.22, 1, 0.36, 1)`，或弹簧物理 `stiffness: 100, damping: 20`。
- 仅对 `transform` 与 `opacity` 做动画；不对 `top`、`left`、`width`、`height` 做动画；**不要对 `scrollbar-color` 做过渡**（WebKit 会闪烁）。
- 列表入场使用错峰（stagger），不要一次性瞬间出现。
- 必须尊重 `prefers-reduced-motion: reduce`，该模式下关闭位移类动画。

## 6. 现代 Web 平台规范（来自 `modern-web-guidance`）

以下做法已核对对应的指南 id，原型与后续实现应遵守。

### 6.1 深色、浅色与跟随系统（`dark-mode`、`dark-mode-toggle`）

- 在 `<head>` 中声明 `<meta name="color-scheme" content="light dark">`。
- 在 `:root` 上设置 `color-scheme: light dark;`（不是只设在 `body`，否则根滚动条与画布仍为浅色）。
- 颜色令牌使用 `light-dark()`；为不支持的浏览器用 `@media (prefers-color-scheme: dark)` 提供回退。
- 用户手动覆盖通过更新 `<meta name="color-scheme">` 的 `content` 实现，并在 CSS 中映射回属性：

```css
:root {
  color-scheme: light dark;

  &:has(> head > meta[name="color-scheme"][content="dark"]) {
    color-scheme: dark;
  }
  &:has(> head > meta[name="color-scheme"][content="light"]) {
    color-scheme: light;
  }
}
```

- 在 `<meta>` 之后放一段**同步的**极小内联脚本（不是 `type=module`，不是 `defer`）读取 `localStorage` 以避免主题闪烁。
- 持久化：选择「跟随系统」时删除存储项；不要因为系统偏好恰好与存储值相同就自动清除存储。
- 设置页中的主题控件使用三态：`跟随系统`（并显示当前解析结果，如「跟随系统（当前为深色）」）、`浅色`、`深色`。不要在主界面外壳放常驻切换按钮。
- Safari 不会把 `color-scheme` 传给 iframe：若通过 Home Assistant Ingress 内嵌，需要用 URL 参数或 `postMessage` 显式同步主题。
- 任何读取 `matchMedia("(prefers-color-scheme: dark)")` 的 JS 都必须同时处理其 `change` 事件。

### 6.2 原生对话框与点击空白关闭（`light-dismiss-a-dialog`）

- 使用原生 `<dialog closedby="any">`，并用 `showModal()` 打开（获得顶层、焦点陷阱与 Esc 处理）。
- 使用 `dialog::backdrop` 做轻微模糊与半透明遮罩。
- 必须有可见的关闭按钮，并用 `aria-labelledby` 提供可访问名称。
- Safari 不支持 `closedby`：需要在 `!('closedBy' in HTMLDialogElement.prototype)` 时，用「点击目标为 dialog 自身且坐标落在对话框矩形之外」的回退逻辑调用 `dialog.close()`。
- 对话框内若有会占用 Esc 的组件（菜单、组合框），需确保这些组件聚焦时先消费 Esc。

### 6.3 容器查询（`size-aware-styling`）

- 在摄像头格子、事件卡片、遥测组件上设置 `container-type: inline-size`，用 `@container` 根据自身宽度切换布局（例如 1x1、2x2、3x3、侧栏与手机宽度下各自合理）。
- 不使用 `react-device-detect` 式的设备硬切换；视口媒体查询只用于外壳级布局。
- 提供安全的默认堆叠布局作为不支持时的回退。

### 6.4 滚动条（`customize-scrollbar-color-and-thickness`）

- 使用标准的 `scrollbar-color` 与 `scrollbar-width: thin`。
- 滚动条滑块与轨道的对比度至少 3:1（WCAG 1.4.11）。
- 为旧 WebKit 提供 `@supports not (scrollbar-color: auto)` 回退；在该块内把 `scrollbar-width` 重置为 `auto`，并为 `::-webkit-scrollbar` 设定基础尺寸。
- 永远不要对 `scrollbar-color` 做动画或过渡。

### 6.5 移动端视口

- 整屏高度使用 `100dvh`（不要用 `100vh` 或 `h-screen`）。
- 遵守 `env(safe-area-inset-*)`，PWA 下底部导航不被系统手势条遮挡。
- 触控目标不小于 `44px x 44px`。

## 7. 响应式规则

- 小于 768px：多列布局折叠为单列，不允许出现横向滚动。
- 桌面：内容区限制最大宽度，监看墙与回放页例外（可铺满）。
- 导航：桌面为左侧窄栏，移动为底部 5 标签。

## 8. 禁用项（Anti-patterns）

- 界面中不使用 emoji。
- 不使用 `Inter`、通用衬线体；不使用纯黑 `#000000` 作为应用背景。
- 不使用紫色或霓虹发光、渐变文字标题、按钮外发光。
- 不使用自定义鼠标光标。
- 控件文字不得相互重叠；不使用三个等宽卡片的营销式布局；不使用 `LABEL // 2025` 之类的伪科幻标签。
- 不使用泛用占位名（如 John Doe、Acme）。
- 不使用「系统性能指标」之类的虚构数据面板。
- **原型数据须真实可信且显式标注为示例**：使用贴近家庭或办公室 NVR 的数据（例如 10 路摄像头；RK3588 与 PostgreSQL 16 + `pgvector` 场景），并在原型界面角落标注「示例数据」。不要编造未经用户提供的性能数字（可使用 `README_CN.md` 中已公开的实测量级作为参考，且标注为示例）。

## 9. 交付要求（给设计型 AI）

1. `DESIGN.md`：包含氛围、色彩（深浅两套令牌与十六进制）、字体、间距与圆角、组件、布局、动效、可访问性、禁用项。
2. 原型须覆盖桌面与移动两种视口，主题可在 `浅色 / 深色 / 跟随系统` 间切换。
3. 每个关键组件至少展示：默认、悬停、聚焦、禁用、加载、空、错误状态。
