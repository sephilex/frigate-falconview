/* Sample data. Everything here is fictional demo content kept in memory.
   Measured figures (latency, memory, database size) reuse the magnitudes
   already published in README_CN.md and are labelled as samples in the UI. */
(() => {
  const FV = window.FV;
  const T0 = new Date(2026, 11, 11, 14, 46, 20).getTime() / 1000;
  const boot = performance.now();
  FV.now = () => T0 + (performance.now() - boot) / 1000;
  const today = FV.dayStart(T0);
  FV.today = today;
  const at = (h, m, s = 0, day = 0) => FV.addDays(today, -day) + h * 3600 + m * 60 + s;

  /* Deterministic random numbers so every reload shows the same story. */
  const hash = (str) => {
    let h = 2166136261;
    for (let i = 0; i < str.length; i++) h = Math.imul(h ^ str.charCodeAt(i), 16777619);
    return h >>> 0;
  };
  const rng = (seed) => {
    let a = hash(String(seed));
    return () => {
      a = (a + 0x6d2b79f5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  };
  FV.rng = rng;

  const cam = (id, name, ip, o) => ({
    id, name, ip: `192.168.1.${ip}`, state: "live", enabled: true, place: "out",
    width: 2560, height: 1440, kbps: 4096, fps: 15, det: "640x360", detFps: 5,
    proto: "WebRTC", protoMode: "auto", quality: "auto", ptz: false, talk: false,
    zones: [], sw: { detect: true, recordings: true, snapshots: true, notifications: true },
    reconnects: 0, rate: 1, ...o,
  });
  FV.cams = [
    cam("front_door", "前门", 21, { talk: true, rate: 1.2, zones: ["门廊", "台阶"] }),
    cam("driveway", "车道", 22, { ptz: true, kbps: 6144, width: 3840, height: 2160, rate: 1.4, zones: ["车道入口", "停车位"], active: "alert" }),
    cam("garage", "车库", 23, { rate: 0.6, zones: ["卷帘门"] }),
    cam("backyard", "后院", 24, { ptz: true, state: "reconnecting", since: at(14, 46, 7), reconnects: 6, rate: 0.8, zones: ["草坪", "围栏"] }),
    cam("side_gate", "侧门", 25, { proto: "JSMpeg", reason: "网络受限，已切换到 JSMpeg", width: 1920, height: 1080, kbps: 2048, reconnects: 3, rate: 0.7, zones: ["侧门通道"] }),
    cam("living", "客厅", 26, { place: "in", talk: true, width: 1920, height: 1080, kbps: 3072, rate: 0.9, zones: ["沙发区"] }),
    cam("office", "办公区", 27, { place: "in", kbps: 3072, rate: 1.1, zones: ["工位区"] }),
    cam("reception", "前台", 28, { place: "in", proto: "MSE", rate: 1.3, zones: ["接待台", "入口"], active: "detection" }),
    cam("warehouse", "仓库", 29, { place: "in", state: "offline", since: at(14, 34, 20), reconnects: 11, rate: 0.5, zones: ["货架", "装卸口"] }),
    cam("corridor", "走廊", 30, { place: "in", state: "disabled", enabled: false, width: 1920, height: 1080, kbps: 2048, rate: 0.4, zones: ["通道"] }),
  ];
  FV.camById = (id) => FV.cams.find((c) => c.id === id);
  FV.camName = (id) => FV.camById(id)?.name || id;
  FV.groups = [
    { id: "all", name: "全部摄像头" },
    { id: "outdoor", name: "室外", cams: ["front_door", "driveway", "backyard", "side_gate"] },
    { id: "home", name: "住宅", cams: ["front_door", "living", "garage", "backyard"] },
    { id: "work", name: "办公与仓库", cams: ["office", "reception", "warehouse", "corridor"] },
  ];
  FV.RETAIN = 14;

  FV.labels = {
    person: ["人", "person-standing"], car: ["汽车", "car-front"], dog: ["狗", "dog"],
    cat: ["猫", "cat"], package: ["包裹", "package"], bicycle: ["自行车", "bike"],
  };
  const looks = [
    ["穿深蓝外套的人", "#33496b", "#23272f"], ["穿黄色工作服的快递员", "#c79a3a", "#3a3f48"],
    ["穿灰色卫衣的人", "#7d838c", "#2b2f36"], ["穿红色外套的人", "#9d4340", "#2d3138"],
    ["穿白色衬衫的人", "#c9cdd2", "#30353d"], ["背黑色双肩包的人", "#3b4048", "#4a4f57"],
  ];
  const paths = {
    front_door: "走上台阶", driveway: "沿车道走向大门", garage: "从卷帘门旁经过", backyard: "穿过草坪",
    side_gate: "从侧门通道走过", living: "从沙发旁走过", office: "在工位之间走动", reception: "在接待台前停留",
    warehouse: "在货架之间搬运", corridor: "穿过走廊",
  };
  const people = ["林晓", "周明远", "陈阿姨"];

  const mk = (camId, start, len, label, o = {}) => {
    const r = rng(camId + start);
    const look = o.look ?? Math.floor(r() * looks.length);
    const c = FV.camById(camId);
    const zone = o.zone ?? c.zones[Math.floor(r() * c.zones.length)];
    const desc = o.desc || (label === "person" ? `${looks[look][0]}${paths[camId]}` : {
      car: `${["银色轿车", "白色面包车", "深灰色 SUV"][look % 3]}${camId === "driveway" ? "驶入车道后停下" : "从画面中经过"}`,
      dog: "一只棕色的狗在画面中走动", cat: "一只橘猫沿墙边经过", package: "一个纸箱被放在门口", bicycle: "有人骑自行车经过",
    }[label]);
    return {
      id: `${start}-${camId}`, cam: camId, start, end: start + len, label, zone, desc, look,
      sub: o.sub, plate: o.plate, sev: o.sev || "detection", score: o.score ?? 0.68 + r() * 0.28,
      clip: o.clip ?? true, seen: o.seen ?? false, ent: o.ent,
    };
  };
  FV.looks = looks;

  /* Hand-written story for today: one visitor crosses several cameras. */
  const story = [
    mk("driveway", at(14, 22, 41), 34, "car", { sev: "alert", look: 0, plate: "沪A 6K218", zone: "车道入口", ent: "car1", score: 0.91 }),
    mk("driveway", at(14, 23, 30), 40, "person", { sev: "alert", look: 0, zone: "停车位", ent: "p1", score: 0.9 }),
    mk("side_gate", at(14, 25, 2), 21, "person", { look: 0, ent: "p1", score: 0.82 }),
    mk("front_door", at(14, 26, 10), 428, "person", { sev: "alert", look: 0, zone: "门廊", ent: "p1", score: 0.94, desc: "穿深蓝外套的人提着纸箱走上台阶，在门廊停留" }),
    mk("front_door", at(14, 33, 40), 95, "package", { look: 0, zone: "门廊", ent: "box", score: 0.79 }),
    mk("reception", at(14, 38, 16), 47, "person", { look: 0, zone: "接待台", ent: "p1", score: 0.86, sev: "alert" }),
    mk("front_door", at(14, 41, 5), 62, "person", { look: 4, sub: "林晓", zone: "台阶", score: 0.93 }),
    mk("driveway", at(14, 45, 48), 60, "person", { sev: "alert", look: 3, zone: "车道入口", score: 0.88 }),
    mk("reception", at(14, 45, 58), 70, "person", { look: 2, zone: "入口", score: 0.8 }),
    mk("garage", at(13, 52, 12), 26, "car", { sev: "alert", look: 2, plate: "沪B 93F07", zone: "卷帘门", score: 0.9 }),
    mk("living", at(13, 20, 8), 44, "dog", { zone: "沙发区", score: 0.84 }),
    mk("backyard", at(12, 47, 30), 38, "cat", { zone: "围栏", score: 0.71 }),
    mk("side_gate", at(11, 5, 22), 18, "bicycle", { zone: "侧门通道", score: 0.74 }),
    mk("front_door", at(10, 12, 45), 71, "person", { sev: "alert", look: 1, zone: "门廊", score: 0.95, desc: "穿黄色工作服的快递员把纸箱放在门口", ent: "courier" }),
    mk("driveway", at(10, 11, 50), 30, "person", { sev: "alert", look: 1, zone: "车道入口", score: 0.89, ent: "courier" }),
  ];

  const memo = new Map();
  FV.eventsOn = (camId, day) => {
    const key = camId + day;
    if (memo.has(key)) return memo.get(key);
    const c = FV.camById(camId);
    const out = [];
    if (c && FV.hasRec(camId, day)) {
      const r = rng("ev" + key);
      const n = Math.round(c.rate * (12 + r() * 30));
      const pool = c.place === "in" ? ["person", "person", "person", "person", "dog"] : camId === "driveway" || camId === "garage" ? ["car", "person", "car", "person"] : ["person", "person", "cat", "dog", "bicycle", "person"];
      for (let i = 0; i < n; i++) {
        const h = 6.5 + 16 * ((r() + r()) / 2);
        const start = Math.round(day + h * 3600 + r() * 900);
        if (day === today && start > at(13, 45)) continue;
        const label = pool[Math.floor(r() * pool.length)];
        const alert = (label === "person" || label === "car") && r() < (c.place === "in" ? 0.12 : 0.42);
        out.push(mk(camId, start, Math.round(8 + r() * r() * 110), label, {
          sev: alert ? "alert" : "detection",
          sub: label === "person" && r() < 0.18 ? people[Math.floor(r() * 3)] : undefined,
          plate: label === "car" && r() < 0.6 ? ["沪A 6K218", "沪B 93F07", "苏E 2T815"][Math.floor(r() * 3)] : undefined,
          clip: r() > 0.07, seen: day !== today || start < at(9, 30),
        }));
      }
      if (day === today) out.push(...story.filter((e) => e.cam === camId));
      out.sort((a, b) => a.start - b.start);
    }
    const res = out.filter((e) => FV.recordedAt(camId, e.start));
    memo.set(key, res);
    return res;
  };
  FV.eventsIn = (camIds, a, b) => {
    const out = [];
    for (const id of [].concat(camIds))
      for (let d = FV.dayStart(a); d < b; d = FV.addDays(d, 1))
        out.push(...FV.eventsOn(id, d).filter((e) => e.end >= a && e.start <= b));
    return out.filter((e) => !FV.S.deleted.has(e.id)).sort((x, y) => x.start - y.start);
  };
  FV.findEvent = (id) => {
    const i = id.indexOf("-");
    const ts = +id.slice(0, i);
    return FV.eventsOn(id.slice(i + 1), FV.dayStart(ts)).find((e) => e.id === id);
  };
  FV.labelOf = (e) => FV.labels[e.label][0] + (e.sub ? `：${e.sub}` : e.plate ? `：${e.plate}` : "");

  /* Recording coverage: 14 days of continuous recording with a few holes. */
  const holes = { backyard: [3], garage: [5, 6], side_gate: [9], office: [4], corridor: [0, 1, 2] };
  FV.hasRec = (camId, day) => {
    if (camId.startsWith("cam_")) return false; /* Added in this session: no history yet. */
    const n = Math.round((today - day) / 86400);
    return n >= 0 && n < FV.RETAIN && !(holes[camId] || []).includes(n);
  };
  const gapMemo = new Map();
  FV.gapsOn = (camId, day) => {
    const key = camId + day;
    if (gapMemo.has(key)) return gapMemo.get(key);
    const g = [];
    if (day === today && camId === "front_door") g.push([at(14, 17, 30), at(14, 21, 10)]);
    if (day === today && camId === "driveway") g.push([at(14, 30), at(14, 33)]);
    if (day === today && camId === "warehouse") g.push([at(14, 34, 20), today + 86400]);
    if (day === today && camId === "backyard") g.push([at(14, 46, 7), today + 86400]);
    const r = rng("gap" + key);
    if (r() < 0.45) {
      const s = day + 3600 * (1 + r() * 4);
      g.push([s, s + 240 + r() * 1500]);
    }
    gapMemo.set(key, g);
    return g;
  };
  FV.recordedAt = (camId, ts) => {
    const day = FV.dayStart(ts);
    if (ts > FV.now() || !FV.hasRec(camId, day)) return false;
    return !FV.gapsOn(camId, day).some(([a, b]) => ts >= a && ts < b);
  };
  /* Recorded ranges within a window, used by the recording track. */
  FV.ranges = (camId, a, b) => {
    const out = [];
    for (let d = FV.dayStart(a); d < b; d = FV.addDays(d, 1)) {
      if (!FV.hasRec(camId, d)) continue;
      let s = Math.max(a, d);
      const e = Math.min(b, d + 86400, FV.now());
      for (const [x, y] of [...FV.gapsOn(camId, d)].sort((p, q) => p[0] - q[0])) {
        if (y <= s || x >= e) continue;
        if (x > s) out.push([s, x]);
        s = Math.max(s, y);
      }
      if (e > s) out.push([s, e]);
    }
    return out;
  };
  const vnoise = (seed, x) => {
    const i = Math.floor(x);
    const f = x - i;
    const n = (k) => (Math.imul(k ^ seed, 2654435761) >>> 0) / 4294967296;
    return n(i) + (n(i + 1) - n(i)) * f * f * (3 - 2 * f);
  };
  FV.motionAt = (camId, ts, evs) => {
    const s = hash(camId);
    const h = (ts - FV.dayStart(ts)) / 3600;
    const day = h > 7 && h < 21 ? 1 : 0.35;
    let m = 0.05 + day * (0.14 * vnoise(s, ts / 700) + 0.1 * vnoise(s + 7, ts / 90));
    for (const e of evs) {
      const pad = 25;
      if (ts > e.start - pad && ts < e.end + pad) {
        const mid = (e.start + e.end) / 2;
        const half = (e.end - e.start) / 2 + pad;
        m = Math.max(m, (0.45 + 0.5 * e.score * vnoise(s, ts / 11)) * Math.sqrt(1 - Math.abs(ts - mid) / half));
      }
    }
    return Math.min(1, m);
  };
  FV.daySummary = (camId, day) => {
    const evs = FV.eventsOn(camId, day).filter((e) => e.clip).length;
    const hours = FV.ranges(camId, day, day + 86400).reduce((n, [a, b]) => n + b - a, 0) / 3600;
    return { rec: FV.hasRec(camId, day), events: evs, hours };
  };

  /* Exports and cases */
  FV.cases = [{ id: "c1", name: "12 月 11 日门廊包裹" }, { id: "c2", name: "仓库夜间巡查" }];
  FV.exports = [
    { id: "x1", name: "前门 包裹送达", cam: "front_door", start: at(10, 12, 30), end: at(10, 14, 10), caseId: "c1", mb: 49 },
    { id: "x2", name: "车道 银色轿车驶入", cam: "driveway", start: at(14, 22, 30), end: at(14, 23, 30), caseId: "c1", mb: 46 },
    { id: "x3", name: "仓库 装卸口 夜间", cam: "warehouse", start: at(21, 10, 0, 1), end: at(21, 18, 0, 1), caseId: "c2", mb: 246 },
    { id: "x4", name: "后院 猫经过围栏", cam: "backyard", start: at(12, 47, 20), end: at(12, 48, 20), mb: 31 },
    { id: "x5", name: "办公区 周三下午", cam: "office", start: at(15, 0, 0, 2), end: at(15, 20, 0, 2), mb: 461 },
  ];

  /* AI assets */
  FV.faces = [
    { name: "林晓", count: 24, look: 4 }, { name: "周明远", count: 18, look: 5 }, { name: "陈阿姨", count: 11, look: 2 },
  ];
  FV.faceTrain = [
    { id: "t1", cam: "front_door", ts: at(14, 41, 22), guess: "林晓", score: 0.93, look: 4 },
    { id: "t2", cam: "reception", ts: at(13, 8, 4), guess: "周明远", score: 0.81, look: 5 },
    { id: "t3", cam: "front_door", ts: at(10, 13, 1), guess: null, score: 0.42, look: 1 },
    { id: "t4", cam: "office", ts: at(9, 31, 50), guess: "陈阿姨", score: 0.77, look: 2 },
  ];
  FV.plates = [
    { plate: "沪A 6K218", name: "自家轿车", last: at(14, 22, 41), count: 31, look: 0, known: true },
    { plate: "沪B 93F07", name: "", last: at(13, 52, 12), count: 12, look: 2, known: false },
    { plate: "苏E 2T815", name: "送货面包车", last: at(16, 4, 10, 1), count: 8, look: 1, known: true },
  ];
  FV.models = [
    { id: "m1", name: "卷帘门状态", type: "状态分类", cam: "garage", classes: ["打开", "关闭"], samples: 186, pending: 4, trained: at(20, 15, 0, 3) },
    { id: "m2", name: "送货车辆", type: "对象分类", cam: "driveway", classes: ["快递", "生鲜", "其他"], samples: 92, pending: 11, trained: at(18, 2, 0, 8) },
  ];

  /* Notification channels, rules and delivery history */
  FV.chTypes = {
    webhook: { name: "Webhook", icon: "webhook", fields: [["url", "请求地址", "https://", "https://ha.home.lan/api/webhook/…", true], ["secret", "签名密钥", "用于生成请求签名，可留空", "", false, true]] },
    feishu: { name: "飞书", icon: "send", fields: [["url", "机器人 Webhook 地址", "在飞书群设置中添加自定义机器人后复制", "https://open.feishu.cn/open-apis/bot/v2/hook/…", true, true], ["secret", "签名校验密钥", "机器人开启签名校验时填写", "", false, true]] },
    wecom: { name: "企业微信", icon: "message-square", fields: [["url", "群机器人地址", "在企业微信群中添加机器人后复制", "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=…", true, true]] },
    telegram: { name: "Telegram", icon: "bot", fields: [["token", "Bot Token", "由 BotFather 提供", "123456:ABC…", true, true], ["chat", "Chat ID", "个人、群组或频道的编号", "-1001234567890", true]] },
    bark: { name: "Bark", icon: "smartphone", fields: [["url", "服务器地址", "使用官方或自建服务器", "https://api.day.app", true], ["key", "设备 Key", "在 Bark 应用首页复制", "", true, true]] },
    email: { name: "邮件", icon: "mail", fields: [["host", "SMTP 服务器", "包含端口", "smtp.home.lan:465", true], ["user", "发件账户", "", "nvr@home.lan", true], ["pass", "密码", "", "", true, true], ["to", "收件人", "多个地址用逗号分隔", "family@home.lan", true]] },
    webpush: { name: "浏览器推送", icon: "globe", fields: [] },
  };
  FV.channels = [
    { id: "ch1", type: "feishu", name: "飞书 家庭群", on: true, cfg: { url: "…/hook/••••7f2c" }, last: { ok: true, ts: at(14, 38, 18), code: 200 } },
    { id: "ch2", type: "bark", name: "Bark 手机", on: true, cfg: { url: "https://api.day.app", key: "••••a91D" }, last: { ok: true, ts: at(14, 26, 12), code: 200 } },
    { id: "ch3", type: "telegram", name: "Telegram 值班群", on: false, cfg: { token: "••••Qk3", chat: "-1001234567890" }, fail: true, last: { ok: false, ts: at(9, 2, 44), code: 401, err: "Unauthorized：Bot Token 无效或已撤销" } },
    { id: "ch4", type: "webpush", name: "这台设备的浏览器", on: true, cfg: {}, last: { ok: true, ts: at(13, 52, 14), code: 201 } },
  ];
  FV.rules = [
    { id: "r1", name: "门口有人", on: true, cams: ["front_door", "driveway"], zones: ["门廊", "车道入口"], labels: ["person"], sev: "alert", days: [1, 2, 3, 4, 5, 6, 0], from: "00:00", to: "24:00", quiet: ["23:00", "06:30"], quietOn: true, profiles: ["away", "night"], channels: ["ch1", "ch2"], cooldown: 60, media: "snapshot" },
    { id: "r2", name: "仓库下班后活动", on: true, cams: ["warehouse"], zones: [], labels: ["person", "car"], sev: "all", days: [1, 2, 3, 4, 5], from: "19:00", to: "24:00", quiet: ["23:00", "06:30"], quietOn: false, profiles: [], channels: ["ch1"], cooldown: 300, media: "clip" },
    { id: "r3", name: "包裹送达", on: false, cams: ["front_door"], zones: ["门廊"], labels: ["package"], sev: "all", days: [1, 2, 3, 4, 5, 6, 0], from: "08:00", to: "20:00", quiet: ["23:00", "06:30"], quietOn: false, profiles: [], channels: ["ch2", "ch4"], cooldown: 600, media: "snapshot" },
  ];
  FV.history = [
    { id: "h1", ts: at(14, 38, 18), ch: "ch1", rule: "r1", ev: "前台，人", ok: true, ms: 318, code: 200 },
    { id: "h2", ts: at(14, 26, 12), ch: "ch2", rule: "r1", ev: "前门，人", ok: true, ms: 204, code: 200 },
    { id: "h3", ts: at(14, 26, 12), ch: "ch1", rule: "r1", ev: "前门，人", ok: true, ms: 291, code: 200 },
    { id: "h4", ts: at(13, 52, 14), ch: "ch4", rule: "r1", ev: "车库，汽车", ok: true, ms: 176, code: 201 },
    { id: "h5", ts: at(10, 12, 47), ch: "ch1", rule: "r1", ev: "前门，人", ok: false, ms: 5000, code: "超时", err: "连接 open.feishu.cn 超过 5 秒没有响应。请检查这台主机能否访问外网。" },
    { id: "h6", ts: at(9, 2, 44), ch: "ch3", rule: "r2", ev: "仓库，人", ok: false, ms: 412, code: 401, err: "Unauthorized：Bot Token 无效或已撤销。请在渠道中替换 Token。" },
    { id: "h7", ts: at(22, 41, 9, 1), ch: "ch1", rule: "r2", ev: "仓库，人", ok: true, ms: 334, code: 200 },
  ];

  /* Profiles, users and roles */
  FV.profiles = [
    { id: "home", name: "在家", icon: "house", over: [["living", "detect.enabled", "检测", "关"], ["living", "notifications.enabled", "通知", "关"]] },
    { id: "away", name: "离家", icon: "route", over: [["living", "detect.enabled", "检测", "开"], ["front_door", "record.alerts.retain.days", "告警录像保留", "30 天"]] },
    { id: "night", name: "夜间", icon: "moon", over: [["backyard", "motion.threshold", "运动阈值", "38"], ["driveway", "snapshots.enabled", "快照", "开"], ["office", "detect.enabled", "检测", "开"]] },
  ];
  FV.users = [
    { name: "linxiao", role: "admin", last: at(14, 40) },
    { name: "zhoumy", role: "viewer", last: at(8, 12) },
    { name: "front_desk", role: "reception_shift", last: at(13, 2, 0, 1) },
  ];
  FV.roles = [
    { id: "admin", name: "admin", fixed: true, cams: "all", desc: "全部功能，含设置、系统与用户管理" },
    { id: "viewer", name: "viewer", fixed: true, cams: "all", desc: "查看授权摄像头的实时画面、回放、搜索与导出" },
    { id: "reception_shift", name: "reception_shift", label: "前台值班", cams: ["reception", "front_door", "corridor"], desc: "自定义角色" },
  ];

  /* Log lines */
  const L = [
    ["INFO", "frigate.app", "Starting FalconView (based on 0.18.4)"],
    ["INFO", "frigate.object_detection.base", "Detector rknn_0 bound to CPUs 4-7"],
    ["INFO", "frigate.object_detection.base", "Detector rknn_1 bound to CPUs 4-7"],
    ["INFO", "frigate.embeddings", "Text encoder unloaded after 600 s idle"],
    ["DEBUG", "frigate.record.maintainer", "Segment copied for front_door"],
    ["INFO", "frigate.record.cleanup", "Removed expired recordings in pages of 5000"],
    ["WARNING", "frigate.video", "backyard: no frames received in 20 seconds, restarting ffmpeg"],
    ["DEBUG", "frigate.util.memory", "malloc_trim released free heap pages"],
    ["ERROR", "frigate.video", "warehouse: unable to read frames, connection refused 192.168.1.29:554"],
    ["INFO", "frigate.comms.webpush", "Notification config updated without restart"],
    ["DEBUG", "frigate.review.maintainer", "Review segment ended for driveway"],
    ["INFO", "frigate.storage", "Storage maintenance pass completed"],
  ];
  FV.logLines = (svc) => {
    const r = rng("log" + svc);
    const out = [];
    let t = T0 - 5400;
    for (let i = 0; i < 1200; i++) {
      t += r() * 9;
      const l = svc === "frigate" ? L[i < 3 ? i : 3 + Math.floor(r() * 9)] : svc === "go2rtc"
        ? [["INF", "rtsp", "producer connected front_door"], ["DBG", "webrtc", "new consumer driveway"], ["WRN", "rtsp", "dial tcp 192.168.1.29:554 connection refused"]][Math.floor(r() * 3)]
        : [["INFO", "nginx", `GET /api/${["stats", "review", "events"][Math.floor(r() * 3)]} 200`], ["INFO", "nginx", "GET /ws 101"]][Math.floor(r() * 2)];
      out.push({ ts: t, lv: { INF: "INFO", DBG: "DEBUG", WRN: "WARNING" }[l[0]] || l[0], mod: l[1], msg: l[2] });
    }
    return out;
  };

  /* Two cameras repeat a short activity so the wall always shows both states. */
  FV.liveEvents = (camId) => {
    const c = FV.camById(camId);
    if (!c?.active || c.state !== "live") return [];
    const n = FV.now();
    const start = T0 - 12 + Math.floor((n - T0 + 12) / 90) * 90;
    if (n - start > 72) return [];
    return [{ ...mk(camId, start, 72, "person", { look: c.active === "alert" ? 3 : 2, sev: c.active }), score: 0.9 }];
  };

  /* Application state. Demo switches survive a refresh through sessionStorage. */
  let saved = {};
  try {
    saved = JSON.parse(sessionStorage.getItem("fv-demo") || "{}");
  } catch {
    saved = {};
  }
  FV.S = {
    role: "admin", engine: "pg", profile: "home", ingress: false, safe: false, offline: false,
    telemetry: true, fail: "none", noCams: false, pending: [], navMin: false, ...saved,
    deleted: new Set(), seen: new Set(), encoder: "unloaded", mutes: [],
  };
  FV.persist = () => {
    const keep = ["role", "engine", "profile", "ingress", "safe", "telemetry", "pending", "navMin"];
    try {
      sessionStorage.setItem("fv-demo", JSON.stringify(Object.fromEntries(keep.map((k) => [k, FV.S[k]]))));
    } catch {
      /* Private mode: keep state in memory only. */
    }
  };
  const viewerCams = { viewer: ["front_door", "driveway", "living", "garage"], reception_shift: ["reception", "front_door", "corridor"] };
  FV.admin = () => FV.S.role === "admin";
  FV.myCams = () => (FV.S.noCams ? [] : FV.admin() ? FV.cams : FV.cams.filter((c) => viewerCams[FV.S.role].includes(c.id)));
  FV.canSee = (id) => FV.myCams().some((c) => c.id === id);
  FV.at = at;
})();
