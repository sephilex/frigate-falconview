# FalconView WebUI 交互原型

依据 [`../DESIGN.md`](../DESIGN.md) 实现的高保真原型。纯静态页面（HTML、CSS、原生 JS），没有构建步骤，不请求外部网络。

> **全部为示例数据。** 画面由程序绘制，不是真实录像。所有修改只保存在内存中，刷新即恢复（主题选择、演示开关与待重启状态除外）。请勿在任何输入框中填写真实密码或密钥。

## 预览

在仓库内的任意目录执行：

```bash
python3 -m http.server 8765 --bind 127.0.0.1 --directory "$(git rev-parse --show-toplevel)/docs/falconview-ui/prototype"
```

如果页面显示 404，说明服务指向了错误的目录，请停止后用上面的命令重新启动。

然后打开 <http://127.0.0.1:8765>。也可以直接双击 `index.html`。

## 演示控制

点击左下角的「示例数据」标签可以切换：

- 角色：`admin`、`viewer`、自定义角色「前台值班」
- 数据库引擎：SQLite、PG16
- Home Assistant Ingress、与服务器断开、遥测接口未就绪、没有摄像头、安全模式
- 模拟故障：运动轨加载失败、日历活跃度加载失败、设置部分保存失败、配置被占用（503）
- 登录页、无权限页、组件展示页

主题在「设置 > 集成与网络 > 界面偏好与主题」，viewer 在「账户菜单 > 外观」。默认跟随系统，手动选择后才持久化。

## 流程入口

| 流程 | 地址 |
|---|---|
| a. 监看墙、单路详情 | `#/live`、`#/live/driveway`（云台）、`#/live/front_door`（双向语音） |
| b. 录像、时间轴、日历热力、多路同步、区间导出 | `#/live` 切到「录像」，或向右拖动底部的时间胶囊 |
| b. 指定时刻与锚定、运动搜索 | `#/live/driveway?t=<Unix 秒>`、`#/live?t=<Unix 秒>&anchor=front_door`。运动搜索在单路录像的底座中 |
| c. 回放（事件流） | `#/review`，指定事件 `#/review?id=` |
| c. 搜索首页、结果 | `#/search`、`#/search?label=person`、`#/search?q=快递员在门口` |
| c. 跨镜追踪、导出与合集 | `#/search/trace`、`#/exports` |
| c. 人脸库、车牌、分类模型、对话助手 | `#/library/faces`、`plates`、`classify`、`chat` |
| d. 渠道、规则、投递历史 | `#/alerts/channels`、`rules`、`history` |
| e. 系统 | `#/system/overview`、`database`、`storage`、`memory`、`detectors`、`cameras`、`logs`、`debug` |
| f. 设置 | `#/settings`，单路示例 `#/settings/cameras/front_door`，画布 `#/settings/canvas/workbench` |
| 登录、无权限、组件展示 | `login.html`、`#/unauthorized`、`#/components` |

旧地址（`#/playback`、`#/events/*`）与上游链接会自动转到新位置。

快捷键：`V` 切换直播与录像，`E` 事件面板，`F` 全屏墙。录像状态下空格或 `K` 播放，`J` 与 `L` 变速，左右方向键跳 10 秒，`Shift` 加方向键跳到上一个或下一个事件，`+` 与 `-` 缩放，`I` 与 `O` 设置区间。单路时 `[` 与 `]` 切换摄像头。

回放页：上下方向键换一条并播放，空格播放，左右方向键跳 5 秒，`R` 切换已读，`P` 切换置顶，`F` 全屏。

全局搜索为 `Ctrl` 或 `Cmd` 加 `K`。

## 数据与标注口径

- **计划新增**：通知渠道与规则、跨镜追踪、系统遥测、ONVIF 发现、文本编码器手动卸载、持久化的待重启状态。对应接口尚未实现，界面中带「计划新增」标签，说明见 [`../03-api-and-hot-reload-spec.md`](../03-api-and-hot-reload-spec.md) 第 2 节。
- **公开实测量级**：查询耗时、数据库体积、进程内存与检测延迟取自根目录 `README_CN.md`，仅作示例。
- **录像先预览后原片**：格子上的「预览」状态与切换时间为模拟。
- **模拟**：检测延迟的柱状分布、连接池使用数与空闲页比例为示意值，界面中已写明。通知测试的耗时是原型内部模拟等待的实际时长。
- **生命周期**：步骤与时间由示例事件推算，真实数据来自 `/timeline`。置顶与已读只保存在内存中，刷新即恢复。
- **计算**：存储占用由各摄像头的示例码率与保留天数算出。
- **生效方式**：`需重启` 依据 `web/src/components/config-form/section-configs/` 的 `restartRequired`。数据库、检测器与环境变量没有完整的字段标注，按需重启处理。`摄像头将短暂重连` 是 FalconView 需要在前端补充的映射，实现阶段应逐项核对。

## 与 DESIGN.md 的差异

- **等宽字体栈**：在中文字体之前补充了系统等宽字体，保证 Geist Mono 加载期间数字仍然对齐。
- **品牌标识**：使用 FalconView iOS 应用的鹰眼图标（深浅两版）。功能图标仍统一为 Lucide。

## 文件

| 文件 | 内容 |
|---|---|
| `css/tokens.css` | 语义令牌，取值与 DESIGN.md 的表格一一对应 |
| `css/base.css`、`components.css`、`views.css` | 外壳、共享组件、各页面布局 |
| `js/ui.js` | 对话框、菜单、toast、主题等通用能力 |
| `js/data.js`、`scene.js` | 示例数据与示意画面 |
| `js/schema.js`、`settings.js`、`workbench.js` | 设置元数据、保存流程、画布与接入向导 |
| `js/live.js` | 监看墙、单路详情、布局与全屏 |
| `js/playback.js`、`timeline.js` | 录像状态的共用时钟、底座、事件面板与时间轴 |
| `js/review.js` | 回放，以及搜索与追踪共用的列表、播放器、详情 |
| `js/search.js`、`exports.js`、`library.js` | 搜索与跨镜追踪，导出与合集，资料库 |
| `js/alerts.js`、`system.js` | 通知，系统 |
| `js/gallery.js`、`app.js` | 组件展示页（直接调用各页面的绘制函数，样式不会走样）、路由与外壳 |
| `fonts/` | Geist 与 Geist Mono 1.10.0 可变字体，自托管（SIL OFL 1.1，见 `fonts/OFL.txt`） |
| `js/icons.js` | Lucide 图标（ISC 许可，见 `LICENSE-lucide.txt`） |
