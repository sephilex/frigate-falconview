/* Settings metadata. "eff" states how the current version really behaves:
   now = applies immediately, recon = the camera reconnects, restart = full restart.
   Restart values follow restartRequired in web/src/components/config-form/section-configs.
   The "recon" level is the mapping FalconView has to add on the client side. */
(() => {
  const FV = window.FV;
  const f = (key, label, type, def, eff, desc, x = {}) => ({ key, label, type, def, eff, desc, ...x });
  const days = { unit: "天", min: 0, max: 3650 };
  const objs = Object.entries(FV.labels).map(([k, v]) => [k, v[0]]);
  const dev = [["CPU", "CPU"], ["GPU", "GPU"]];
  const size = [["small", "小"], ["large", "大"]];
  const modes = [["all", "全部片段"], ["motion", "有运动的片段"], ["active_objects", "有活动目标的片段"]];

  /* s(id, title, scope, fields): scope is both, global or cam. */
  const s = (id, title, scope, fields, x = {}) => ({ id, title, scope, fields, ...x });
  const c = (id, title, custom) => ({ id, title, custom });

  FV.settings = [
    { id: "cameras", name: "摄像头管理", icon: "cctv", sections: [
      c("manage", "摄像头", "manage"),
      s("detect", "检测", "both", [
        f("detect.enabled", "检测", "bool", true, "now", "分析画面并识别目标。"),
        f("detect.fps", "检测帧率", "num", 5, "restart", "每秒分析的帧数，通常 5 已足够。", { unit: "FPS", min: 1, max: 30 }),
        f("detect.width", "检测宽度", "num", 640, "restart", "需为 4 的倍数，并与子码流比例一致。", { unit: "px", min: 64, max: 3840, step: 4 }),
        f("detect.height", "检测高度", "num", 360, "restart", "需为 4 的倍数。", { unit: "px", min: 64, max: 2160, step: 4 }),
        f("detect.min_initialized", "最少连续命中帧数", "num", 2, "restart", "连续命中达到这个数量后才开始跟踪。", { unit: "帧", min: 1, max: 100 }),
        f("detect.max_disappeared", "目标消失判定", "num", 25, "restart", "连续这么多帧没有命中后结束跟踪。", { unit: "帧", min: 1, max: 1000 }),
        f("detect.stationary.interval", "静止目标复查间隔", "num", 50, "now", "静止目标每隔多少帧重新确认一次。", { unit: "帧", min: 1, max: 1000 }),
      ]),
      s("ffmpeg", "流与 FFmpeg", "both", [
        f("ffmpeg.inputs.0.path", "主码流地址", "url", "", "recon", "用于录像与大画面。", { cam: 1 }),
        f("ffmpeg.inputs.1.path", "子码流地址", "url", "", "recon", "用于检测与小画面。", { cam: 1 }),
        f("ffmpeg.hwaccel_args", "硬件加速", "sel", "preset-rk-h265", "recon", "解码时使用的硬件加速预设。", { opts: [["auto", "自动"], ["preset-rk-h264", "Rockchip H.264"], ["preset-rk-h265", "Rockchip H.265"], ["preset-vaapi", "VAAPI"], ["preset-nvidia", "NVIDIA"]] }),
        f("ffmpeg.input_args", "输入参数", "sel", "preset-rtsp-restream", "recon", "连接视频流时使用的参数预设。", { opts: [["preset-rtsp-restream", "RTSP 转发"], ["preset-rtsp-generic", "通用 RTSP"], ["preset-rtsp-udp", "RTSP over UDP"], ["preset-http-reolink", "Reolink HTTP"]] }),
        f("ffmpeg.retry_interval", "重试间隔", "num", 10, "recon", "断流后等待多久再次连接。", { unit: "秒", min: 1, max: 600 }),
        f("ffmpeg.apple_compatibility", "Apple 设备兼容", "bool", false, "recon", "改善 H.265 录像在 Apple 设备上的播放。"),
      ]),
      s("live", "直播", "both", [
        f("live.height", "JSMpeg 高度", "num", 720, "restart", "仅影响 JSMpeg 画面。", { unit: "px", min: 180, max: 2160 }),
        f("live.quality", "JSMpeg 画质", "num", 8, "restart", "1 为最好，31 为最低。", { unit: "", min: 1, max: 31 }),
        f("live.streams", "可选直播流", "text", "", "now", "实时页中可供选择的 go2rtc 流名称，用逗号分隔。", { cam: 1 }),
      ]),
      s("timestamp", "时间戳样式", "both", [
        f("timestamp_style.position", "位置", "sel", "tl", "now", "时间戳在画面中的角落。", { opts: [["tl", "左上"], ["tr", "右上"], ["bl", "左下"], ["br", "右下"]] }),
        f("timestamp_style.format", "格式", "text", "%m/%d/%Y %H:%M:%S", "now", "使用 strftime 格式。"),
        f("timestamp_style.thickness", "粗细", "num", 2, "now", "文字线条的粗细。", { unit: "px", min: 1, max: 10 }),
        f("timestamp_style.effect", "效果", "sel", "none", "now", "为文字添加底色或阴影。", { opts: [["none", "无"], ["solid", "底色"], ["shadow", "阴影"]] }),
      ]),
      s("onvif", "ONVIF 与自动跟踪", "cam", [
        f("onvif.host", "ONVIF 地址", "text", "", "now", "摄像头的 IP 地址。", { cam: 1 }),
        f("onvif.port", "ONVIF 端口", "num", 8000, "now", "", { min: 1, max: 65535 }),
        f("onvif.user", "ONVIF 用户名", "text", "viewer", "now", ""),
        f("onvif.password", "ONVIF 密码", "secret", "••••9f", "now", ""),
        f("onvif.autotracking.enabled", "自动跟踪", "bool", false, "now", "云台自动跟随移动目标。"),
        f("onvif.autotracking.return_preset", "返回预置位", "text", "home", "now", "跟踪结束后回到的预置位。"),
        f("onvif.autotracking.calibrate_on_startup", "启动时校准", "bool", false, "restart", "启动时测量云台移动速度，校准完成后应关闭。"),
      ]),
    ] },
    { id: "canvas", name: "视觉画布工作台", icon: "pentagon", sections: [
      c("workbench", "画布", "workbench"),
      s("motion", "运动", "both", [
        f("motion.enabled", "运动检测", "bool", true, "now", "检测依赖运动检测，关闭时检测也会停止。"),
        f("motion.threshold", "运动阈值", "num", 30, "now", "像素变化超过这个值才算运动。", { min: 1, max: 255, slider: 1 }),
        f("motion.contour_area", "最小变化面积", "num", 10, "now", "忽略比这更小的变化。", { min: 1, max: 200, slider: 1 }),
        f("motion.improve_contrast", "增强对比度", "bool", true, "now", "改善夜间与低对比画面。"),
        f("motion.lightning_threshold", "闪电阈值", "num", 0.8, "now", "画面大面积突变时忽略运动。", { min: 0.3, max: 1, step: 0.05 }),
        f("motion.frame_height", "运动分析高度", "num", 100, "restart", "数值越大越精细，也更占用 CPU。", { unit: "px", min: 50, max: 1080 }),
      ]),
      s("objects", "对象过滤", "both", [
        f("objects.track", "跟踪的目标", "tags", ["person", "car", "dog", "package"], "now", "只记录选中的目标类型。", { opts: objs }),
        f("objects.filters.person.min_score", "人：最低得分", "num", 0.5, "now", "低于此得分的识别会被忽略。", { min: 0, max: 1, step: 0.05 }),
        f("objects.filters.person.threshold", "人：确认阈值", "num", 0.7, "now", "历史得分中位数达到后才确认。", { min: 0, max: 1, step: 0.05 }),
        f("objects.filters.person.min_area", "人：最小面积", "num", 1500, "now", "忽略比这更小的目标。", { unit: "px", min: 0, max: 1000000 }),
      ]),
    ] },
    { id: "record", name: "录像、快照与审核", icon: "film", sections: [
      s("record", "录像", "both", [
        f("record.enabled", "录像", "bool", true, "now", "持续写入录像片段。"),
        f("record.continuous.days", "连续录像保留天数", "num", 14, "now", "无论有无事件都保留。", days),
        f("record.motion.days", "运动录像保留天数", "num", 14, "now", "检测到运动的片段保留多久。", days),
        f("record.alerts.retain.days", "告警录像保留天数", "num", 30, "now", "", days),
        f("record.detections.retain.days", "检测录像保留天数", "num", 14, "now", "", days),
        f("record.alerts.retain.mode", "告警保留方式", "sel", "motion", "now", "", { opts: modes }),
        f("record.alerts.pre_capture", "事件前预录", "num", 5, "now", "", { unit: "秒", min: 0, max: 60 }),
        f("record.alerts.post_capture", "事件后续录", "num", 5, "now", "", { unit: "秒", min: 0, max: 60 }),
        f("record.preview.quality", "预览画质", "sel", "medium", "now", "时间轴缩略图的清晰度。", { opts: [["low", "低"], ["medium", "中"], ["high", "高"]] }),
      ]),
      s("snapshots", "快照", "both", [
        f("snapshots.enabled", "快照", "bool", true, "now", "为跟踪到的目标保存一张图片。"),
        f("snapshots.bounding_box", "显示边框", "bool", true, "now", ""),
        f("snapshots.timestamp", "显示时间戳", "bool", false, "now", ""),
        f("snapshots.crop", "裁切到目标", "bool", false, "now", ""),
        f("snapshots.retain.default", "快照保留天数", "num", 14, "now", "", days),
        f("snapshots.quality", "图片质量", "num", 60, "now", "", { unit: "%", min: 1, max: 100, slider: 1 }),
      ]),
      s("review", "审核", "both", [
        f("review.alerts.enabled", "生成告警", "bool", true, "now", ""),
        f("review.alerts.labels", "视为告警的目标", "tags", ["person", "car"], "now", "其他目标会归入检测。", { opts: objs }),
        f("review.detections.enabled", "生成检测", "bool", true, "now", ""),
        f("review.genai.enabled", "用 GenAI 生成摘要", "bool", false, "now", "为告警生成文字说明，需要先配置 GenAI。"),
      ]),
    ] },
    { id: "ai", name: "AI 与智能增强", icon: "sparkles", sections: [
      s("semantic", "语义搜索", "global", [
        f("semantic_search.enabled", "语义搜索", "bool", true, "restart", "用文字或图片查找事件。"),
        f("semantic_search.model", "模型", "sel", "jinav1", "restart", "更换模型后需要重建索引。", { opts: [["jinav1", "jina-clip-v1"], ["jinav2", "jina-clip-v2"]] }),
        f("semantic_search.model_size", "模型大小", "sel", "small", "restart", "", { opts: size }),
        f("semantic_search.device", "运行设备", "sel", "CPU", "restart", "", { opts: dev }),
        f("semantic_search.text_model_idle_unload", "文本编码器空闲卸载", "num", 600, "restart", "空闲达到这个时间后释放内存，0 表示常驻。", { unit: "秒", min: 0, max: 86400 }),
      ], { action: ["重建索引", "refresh-cw", "set.reindex"] }),
      s("genai", "GenAI", "global", [
        f("genai.provider", "服务商", "sel", "ollama", "now", "", { opts: [["ollama", "Ollama（本地）"], ["openai", "OpenAI 兼容接口"], ["gemini", "Gemini"], ["azure_openai", "Azure OpenAI"]] }),
        f("genai.base_url", "接口地址", "url", "http://192.168.1.12:11434", "now", ""),
        f("genai.model", "模型名称", "text", "qwen2.5vl:7b", "now", ""),
        f("genai.api_key", "API 密钥", "secret", "", "now", "本地服务通常不需要。"),
      ]),
      s("face", "人脸识别", "both", [
        f("face_recognition.enabled", "人脸识别", "bool", true, { global: "restart", cam: "now" }, "识别已登记的人。"),
        f("face_recognition.min_area", "最小人脸面积", "num", 750, "now", "", { unit: "px", min: 0, max: 100000 }),
        f("face_recognition.recognition_threshold", "识别阈值", "num", 0.9, "now", "", { min: 0, max: 1, step: 0.05, glob: 1 }),
        f("face_recognition.model_size", "模型大小", "sel", "small", "restart", "", { opts: size, glob: 1 }),
      ]),
      s("lpr", "车牌识别", "both", [
        f("lpr.enabled", "车牌识别", "bool", true, "now", ""),
        f("lpr.min_area", "最小车牌面积", "num", 1000, "now", "", { unit: "px", min: 0, max: 100000 }),
        f("lpr.recognition_threshold", "识别阈值", "num", 0.9, "now", "", { min: 0, max: 1, step: 0.05, glob: 1 }),
        f("lpr.enhancement", "图像增强", "num", 0, { global: "restart", cam: "now" }, "0 为关闭，数值越大增强越强。", { min: 0, max: 10 }),
        f("lpr.device", "运行设备", "sel", "CPU", "restart", "", { opts: dev, glob: 1 }),
      ]),
      s("classification", "自定义分类", "global", [
        f("classification.bird.enabled", "鸟类分类", "bool", false, "restart", "识别常见鸟类。"),
        f("classification.bird.threshold", "鸟类分类阈值", "num", 0.9, "now", "", { min: 0, max: 1, step: 0.05 }),
      ], { link: ["管理分类模型", "library/classify"] }),
      s("audio", "音频事件", "both", [
        f("audio.enabled", "音频检测", "bool", false, "now", "识别尖叫、犬吠、警报等声音。"),
        f("audio.min_volume", "最小音量", "num", 500, "now", "低于此音量时不分析。", { min: 0, max: 10000 }),
        f("audio.listen", "监听的声音", "tags", ["bark", "scream", "fire_alarm"], "now", "", { opts: [["bark", "犬吠"], ["scream", "尖叫"], ["fire_alarm", "火警"], ["speech", "说话"], ["yell", "喊叫"]] }),
        f("audio.num_threads", "检测线程", "num", 2, "restart", "", { min: 1, max: 16, glob: 1 }),
      ]),
      s("transcription", "音频转写", "both", [
        f("audio_transcription.enabled", "音频转写", "bool", false, { global: "restart", cam: "now" }, "把语音事件转成文字。"),
        f("audio_transcription.live_enabled", "直播时转写", "bool", false, "now", ""),
        f("audio_transcription.language", "语言", "sel", "zh", "restart", "", { opts: [["zh", "中文"], ["en", "英文"]], glob: 1 }),
        f("audio_transcription.model_size", "模型大小", "sel", "small", "restart", "", { opts: size, glob: 1 }),
      ]),
    ] },
    { id: "profiles", name: "场景模式", icon: "layers", sections: [c("profiles", "场景模式", "profiles")] },
    { id: "users", name: "用户、角色与安全", icon: "users", sections: [
      c("users", "用户", "users"),
      c("roles", "角色", "roles"),
      s("auth", "认证", "global", [
        f("auth.enabled", "要求登录", "bool", true, "restart", "关闭后，能访问 8971 端口的人都可以使用。"),
        f("auth.session_length", "会话时长", "num", 86400, "now", "", { unit: "秒", min: 60, max: 31536000 }),
        f("auth.refresh_time", "会话刷新窗口", "num", 1800, "now", "", { unit: "秒", min: 30, max: 86400 }),
        f("auth.failed_login_rate_limit", "登录失败限制", "text", "1/second;5/minute;20/hour", "restart", "使用 SlowAPI 的限制格式。"),
        f("auth.cookie_secure", "仅通过 HTTPS 发送 Cookie", "bool", false, "now", "启用 TLS 时应开启。"),
      ]),
      s("proxy", "代理", "global", [
        f("proxy.header_map.user", "用户名请求头", "text", "", "now", "由反向代理传入的用户名请求头。", { ph: "x-forwarded-user" }),
        f("proxy.header_map.role", "角色请求头", "text", "", "now", "", { ph: "x-forwarded-groups" }),
        f("proxy.default_role", "默认角色", "sel", "viewer", "now", "代理没有传入角色时使用。", { opts: [["viewer", "viewer"], ["admin", "admin"]] }),
        f("proxy.logout_url", "退出地址", "text", "", "now", "", { ph: "https://auth.home.lan/logout" }),
        f("proxy.auth_secret", "代理密钥", "secret", "", "now", ""),
      ]),
      s("tls", "TLS", "global", [f("tls.enabled", "启用 TLS", "bool", true, "restart", "8971 端口使用 HTTPS。双向语音需要 HTTPS。")]),
    ] },
    { id: "network", name: "集成与网络", icon: "network", sections: [
      s("ui", "界面偏好与主题", "global", [
        f("ui.time_format", "时间格式", "sel", "24hour", "now", "", { opts: [["browser", "跟随浏览器"], ["24hour", "24 小时制"], ["12hour", "12 小时制"]] }),
        f("ui.timezone", "时区", "sel", "", "now", "", { opts: [["", "跟随浏览器"], ["Asia/Shanghai", "Asia/Shanghai"], ["UTC", "UTC"]] }),
        f("ui.unit_system", "单位", "sel", "metric", "restart", "", { opts: [["metric", "公制"], ["imperial", "英制"]] }),
      ], { before: "theme" }),
      c("go2rtc", "go2rtc 流", "go2rtc"),
      s("mqtt", "MQTT", "both", [
        f("mqtt.enabled", "MQTT", "bool", true, { global: "restart", cam: "now" }, "向 Home Assistant 等系统发布状态。"),
        f("mqtt.host", "服务器地址", "text", "192.168.1.10", "restart", "", { glob: 1 }),
        f("mqtt.port", "端口", "num", 1883, "restart", "", { min: 1, max: 65535, glob: 1 }),
        f("mqtt.user", "用户名", "text", "falconview", "restart", "", { glob: 1 }),
        f("mqtt.password", "密码", "secret", "••••x2", "restart", "", { glob: 1 }),
        f("mqtt.topic_prefix", "主题前缀", "text", "frigate", "restart", "修改后，Home Assistant 集成也需要同步调整。", { glob: 1 }),
        f("mqtt.bounding_box", "图片显示边框", "bool", true, "now", "", { cam: 1 }),
      ]),
      s("networking", "网络", "global", [
        f("networking.listen.external", "监听端口", "num", 8971, "restart", "需要登录的访问端口。", { min: 1, max: 65535 }),
        f("networking.listen.internal", "内部端口", "num", 5000, "restart", "不需要登录，请勿暴露到外网。", { min: 1, max: 65535 }),
        f("networking.ipv6.enabled", "IPv6", "bool", false, "restart", ""),
      ]),
      s("birdseye", "Birdseye", "both", [
        f("birdseye.enabled", "Birdseye", "bool", true, { global: "restart", cam: "now" }, "把有活动的画面拼成一个总览。"),
        f("birdseye.mode", "显示条件", "sel", "motion", "now", "", { opts: [["objects", "有目标时"], ["motion", "有运动时"], ["continuous", "始终显示"]] }),
        f("birdseye.width", "宽度", "num", 1280, "restart", "", { unit: "px", min: 320, max: 3840, glob: 1 }),
        f("birdseye.height", "高度", "num", 720, "restart", "", { unit: "px", min: 180, max: 2160, glob: 1 }),
        f("birdseye.restream", "转发为 RTSP 流", "bool", false, "restart", "", { glob: 1 }),
      ]),
      s("webpush", "浏览器推送", "both", [
        f("notifications.enabled", "浏览器推送", "bool", true, "now", "上游兼容的 WebPush 通知。"),
        f("notifications.email", "联系邮箱", "text", "nvr@home.lan", "now", "推送服务要求提供的联系地址。", { glob: 1 }),
        f("notifications.cooldown", "冷却时间", "num", 0, "now", "", { unit: "秒", min: 0, max: 86400 }),
      ], { link: ["管理渠道与规则", "alerts/channels"] }),
      c("plus", "Frigate+", "plus"),
    ] },
    { id: "advanced", name: "维护与高级", icon: "wrench", sections: [
      c("media", "存储媒体同步", "media"),
      c("region", "Region Grid", "region"),
      s("logger", "日志级别", "global", [
        f("logger.default", "默认级别", "sel", "info", "restart", "", { opts: [["debug", "debug"], ["info", "info"], ["warning", "warning"], ["error", "error"]] }),
        f("logger.logs", "单独设置", "text", "frigate.record=debug", "restart", "按模块指定级别，用逗号分隔。"),
      ]),
      s("database", "数据库", "global", [
        f("database.engine", "数据库引擎", "sel", "postgresql", "restart", "切换前请先完成离线迁移，见 PostgreSQL 部署说明。", { opts: [["sqlite", "SQLite"], ["postgresql", "PostgreSQL 16 + pgvector"]] }),
        f("database.url", "连接地址", "text", "{FRIGATE_DB_URL}", "restart", "支持引用环境变量，避免在配置中写入密码。", { if: "pg" }),
        f("database.pool.statement_timeout_ms", "语句超时", "num", 30000, "restart", "0 表示不限制。", { unit: "ms", min: 0, max: 600000, if: "pg" }),
        f("database.pool.hnsw_ef_search", "HNSW 候选集大小", "num", 128, "restart", "数值越大结果越准确，检索也越慢。", { min: 1, max: 1000, if: "pg" }),
        f("database.path", "数据库路径", "text", "/config/frigate.db", "restart", "", { if: "sqlite" }),
        f("database.sqlite.cache_size_mb", "每连接页缓存", "num", 128, "restart", "内存紧张时可以调小。", { unit: "MB", min: 8, max: 4096, if: "sqlite" }),
        f("database.sqlite.vacuum.enabled", "启动时自动 VACUUM", "bool", true, "restart", "执行前会检查磁盘剩余空间。", { if: "sqlite" }),
        f("database.sqlite.vacuum.interval_days", "VACUUM 最小间隔", "num", 14, "restart", "", { unit: "天", min: 1, max: 365, if: "sqlite" }),
      ]),
      s("detectors", "检测器与模型", "global", [
        f("detectors.rknn.type", "检测器类型", "sel", "rknn", "restart", "", { opts: [["cpu", "CPU"], ["edgetpu", "EdgeTPU"], ["openvino", "OpenVINO"], ["onnx", "ONNX"], ["rknn", "RKNN"], ["tensorrt", "TensorRT"], ["hailo8l", "Hailo-8/8L"]] }),
        f("detectors.rknn.num_cores", "NPU 核心数", "num", 0, "restart", "0 表示自动。", { min: 0, max: 3 }),
        f("model.path", "模型", "text", "frigate-fp16-yolov9-s", "restart", ""),
        f("model.width", "模型输入宽度", "num", 320, "restart", "", { unit: "px", min: 32, max: 1280 }),
        f("model.height", "模型输入高度", "num", 320, "restart", "", { unit: "px", min: 32, max: 1280 }),
      ], { link: ["查看检测器性能", "system/detectors"] }),
      s("telemetry", "遥测", "global", [
        f("telemetry.stats.network_bandwidth", "统计网络带宽", "bool", false, "now", "按进程统计网络用量。"),
        f("telemetry.version_check", "检查新版本", "bool", true, "restart", ""),
      ]),
      s("environment", "环境变量", "global", [
        f("FRIGATE_DETECTOR_CPU_AFFINITY", "FRIGATE_DETECTOR_CPU_AFFINITY", "ro", "4-7", "restart", "检测器进程绑定的 CPU 核心。"),
        f("MALLOC_ARENA_MAX", "MALLOC_ARENA_MAX", "ro", "2", "restart", "glibc 内存分配区数量上限。"),
        f("FRIGATE_DB_URL", "FRIGATE_DB_URL", "ro", "postgresql://••••@postgres:5432/frigate", "restart", "PostgreSQL 连接地址，密码已隐藏。"),
      ], { before: "env" }),
      c("yaml", "原始 YAML", "yaml"),
    ] },
  ];
  FV.settingsIndex = () =>
    FV.settings.flatMap((g) => g.sections.flatMap((x) => [
      { t: x.title, s: g.name, icon: g.icon, h: `settings/${g.id}/${x.id}`, k: x.id },
      ...(x.fields || []).filter((q) => !q.if || q.if === FV.S.engine).map((q) => ({ t: q.label, s: `${g.name} > ${x.title}`, icon: "sliders-horizontal", h: `settings/${g.id}/${x.id}?f=${q.key}`, k: q.key })),
    ]));

  /* Stored values: global defaults plus per-camera overrides. */
  const G = {};
  const C = {};
  const F = (FV.fieldByKey = {});
  FV.settings.forEach((g) => g.sections.forEach((x) => (x.fields || []).forEach((q) => {
    F[q.key] = q;
    G[q.key] = q.def;
  })));
  const PTZ = { driveway: 1, backyard: 1 };
  FV.cams.forEach((m) => initCam(m));
  function initCam(m) {
    C[m.id] = {
      "ffmpeg.inputs.0.path": `rtsp://${m.ip}:554/main`, "ffmpeg.inputs.1.path": `rtsp://${m.ip}:554/sub`,
      "live.streams": `${m.id}, ${m.id}_sub`, "onvif.host": PTZ[m.id] ? m.ip : "",
    };
  }
  FV.initCam = initCam;
  Object.assign(C.front_door, { "record.continuous.days": 21, "record.alerts.retain.days": 60 });
  Object.assign(C.backyard, { "motion.threshold": 38 });
  Object.assign(C.office, { "record.continuous.days": 7, "detect.stationary.interval": 80 });
  Object.assign(C.garage, { "objects.track": ["person", "car"] });

  FV.cfg = {
    raw: { G, C },
    get: (scope, key) => (scope === "global" ? G[key] : key in (C[scope] || {}) ? C[scope][key] : G[key]),
    own: (scope, key) => scope !== "global" && key in (C[scope] || {}),
    put: (scope, key, v) => {
      if (scope === "global") G[key] = v;
      else if (v === undefined) delete C[scope][key];
      else C[scope][key] = v;
    },
    clone: (from, to) => (C[to] = { ...C[from] }),
  };
  FV.effOf = (q, scope) => (typeof q.eff === "string" ? q.eff : q.eff[scope === "global" ? "global" : "cam"]);
})();
