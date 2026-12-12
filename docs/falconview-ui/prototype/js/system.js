/* System health: overview, database, storage, memory, detectors, cameras, logs, debug. */
(() => {
  const FV = window.FV;
  const { $, esc, ic, btn, S, num } = FV;

  const TABS = [["overview", "总览"], ["database", "数据库"], ["storage", "存储"], ["memory", "内存"], ["detectors", "检测器"], ["cameras", "摄像头"], ["logs", "日志"], ["debug", "调试回放"]];
  let tab = "overview";
  let open = new Set();
  let timer;
  const t0 = FV.now();
  const upd = () => `<span class="foot">更新于 ${FV.ago(FV.now() - ((FV.now() - t0) % 15), FV.now())}</span>`;
  const metric = (label, v, unit, foot = "") => `<div class="metric"><div class="sub">${label}</div>${num(v, unit, true)}<div class="foot">${foot}</div></div>`;
  const NA = () => `<div class="note">${ic("info")}<div class="grow"><span class="strong">当前版本未提供此数据。</span><br>这部分依赖计划新增的遥测接口 <span class="mono">/api/falconview/system/telemetry</span>，接入后会自动显示。</div></div>`;
  const tele = (html) => (S.telemetry ? html : NA());
  const PUB = `<span class="tag" tabindex="0" data-tip="数值取自 README_CN.md 已公开的 RK3588 实测量级，在原型中作为示例">公开实测量级</span>`;

  /* Storage figures derive from each camera's configured bitrate. */
  const DISK = 8000;
  const perDay = (c) => (c.kbps * 86400) / 8 / 1e6;
  const store = () => {
    const l = FV.cams.filter((c) => c.enabled).map((c) => ({ c, gb: perDay(c), days: FV.cfg.get(c.id, "record.continuous.days") })).sort((a, b) => b.gb - a.gb);
    const day = l.reduce((n, x) => n + x.gb, 0);
    const need = l.reduce((n, x) => n + x.gb * x.days, 0);
    return { l, day, need, pct: (need / DISK) * 100 };
  };

  const health = () => {
    const off = FV.cams.filter((c) => c.state === "offline");
    const re = FV.cams.filter((c) => c.state === "reconnecting");
    const st = store();
    const rows = [
      ...off.map((c) => ({ id: "off" + c.id, s: "danger", i: "unplug", t: c.name, d: `离线 ${Math.floor((FV.now() - c.since) / 60)} 分钟，无法连接 ${c.ip}`, act: ["查看诊断", "system/cameras"], more: "常见原因：摄像头断电、网线松动或 IP 地址变化。请先确认能否在局域网访问该地址。" })),
      ...re.map((c) => ({ id: "re" + c.id, s: "attention", i: "refresh-cw", t: c.name, d: `画面中断，正在重连。今天已重连 ${c.reconnects} 次`, act: ["查看诊断", "system/cameras"], more: "重连次数偏多时，建议检查无线信号或改用有线连接。" })),
      { id: "db", s: "ok", i: "database", t: "数据库", d: S.engine === "pg" ? "PostgreSQL 16 运行正常" : "SQLite 运行正常", v: S.telemetry ? (S.engine === "pg" ? ["13", "GiB"] : ["6.91", "GiB"]) : null, act: ["查看", "system/database"] },
      { id: "st", s: st.pct > 90 ? "attention" : "ok", i: "hard-drive", t: "存储", d: `按当前码率，可以满足全部保留天数`, v: [Math.round(st.pct), "%"], act: ["查看", "system/storage"] },
      { id: "dt", s: "ok", i: "cpu", t: "检测器", d: "2 个 RKNN 检测器运行正常", v: ["43", "ms"], act: ["查看", "system/detectors"] },
      { id: "mm", s: "ok", i: "memory-stick", t: "内存", d: S.encoder === "loaded" ? "文本编码器已加载" : "文本编码器已空闲卸载，内存已释放", v: S.telemetry ? [S.engine === "pg" ? "2.22" : "2.60", "GiB"] : null, act: ["查看", "system/memory"] },
      { id: "nt", s: FV.channels.some((c) => c.on && c.last && !c.last.ok) ? "attention" : "ok", i: "bell", t: "通知", d: `${FV.channels.filter((c) => c.on).length} 个渠道已启用`, act: ["查看", "alerts"] },
      { id: "cm", s: "ok", i: "video", t: "其他摄像头", d: `${FV.cams.filter((c) => c.state === "live").length} 路在线`, act: ["查看", "system/cameras"] },
    ];
    return rows.sort((a, b) => (a.s === "ok") - (b.s === "ok"));
  };
  const overview = () => {
    const h = health();
    const n = h.filter((x) => x.s !== "ok").length;
    const li = (x) => `<div class="li" style="flex-wrap:wrap"><span class="h-ic ${x.s}">${ic(x.i)}</span><div class="body" style="flex-basis:180px"><span class="strong">${esc(x.t)}</span> <span class="tag plain">${ic(x.s === "ok" ? "check" : "triangle-alert", 12)}${{ ok: "正常", attention: "需要留意", danger: "异常" }[x.s]}</span><br><span class="sub">${esc(x.d)}</span>${x.more ? `<br><span class="sub">${x.more}</span>` : ""}</div>${x.v ? num(x.v[0], x.v[1]) : ""}<a class="btn sm" href="#/${x.act[1]}">${x.act[0]}</a></div>`;
    const bad = h.filter((x) => x.s !== "ok");
    const good = h.filter((x) => x.s === "ok");
    return `<div class="stack wide"><section class="card"><div class="row wrap"><span class="h-ic ${n ? "attention" : "ok"}" style="width:44px;height:44px">${ic(n ? "triangle-alert" : "check", 24)}</span><div class="grow"><h2>${n ? `${n} 项需要留意` : "一切正常"}</h2><span class="sub">${n ? "其余功能正常运行，录像没有中断。" : "直播、录像、检测与通知都在正常运行。"}</span></div>${upd()}</div></section>
      ${bad.length ? `<section class="card flush list health">${bad.map(li).join("")}</section>` : ""}
      <section class="card flush"><button type="button" class="li" data-act="sy.more" aria-expanded="${open.has("good")}"><span class="h-ic ok">${ic("check")}</span><span class="body"><span class="strong">${good.length} 项正常</span><br><span class="sub">${good.map((g) => g.t).join("、")}</span></span>${ic(open.has("good") ? "chevron-up" : "chevron-down")}</button>${open.has("good") ? `<div class="list health" style="border-top:1px solid var(--border-hairline)">${good.map(li).join("")}</div>` : ""}</section>
      <section class="card"><div class="card-h"><h3>实际提升</h3>${PUB}</div><div class="metrics">${metric("单路最近 1 小时录像查询", S.engine === "pg" ? "1.01" : "1.29", "ms", "热查，1,449 万行录像")}${metric("语义搜索前 20 条", S.engine === "pg" ? "2.39" : "3,102", "ms", S.engine === "pg" ? "HNSW 热查，12.2 万向量" : "全表扫描热查，12.2 万向量")}</div></section></div>`;
  };

  const database = () => {
    const pg = S.engine === "pg";
    const kv = (l) => `<dl class="kv">${l.map(([a, b]) => `<dt>${a}</dt><dd class="mono">${b}</dd>`).join("")}</dl>`;
    return `<div class="stack wide"><div class="row wrap">${FV.seg("演示：切换引擎", "demo.set", S.engine, [["sqlite", "SQLite"], ["pg", "PostgreSQL 16"]], { k: "engine" })}<span class="sub cap">演示切换。实际更换引擎需要离线迁移并重启。</span></div>
    <section class="card"><div class="card-h"><h2>${pg ? "PostgreSQL 16 + pgvector" : "SQLite"}</h2><span class="tag ok">${ic("check", 12)}正常</span>${PUB}${FV.planned()}</div>${tele(`<div class="metrics">${pg ? metric("数据目录", "13", "GiB", "含索引与 WAL") + metric("向量索引", "477", "MB", "HNSW，122,496 条") + metric("数据库内存", "428", "MiB", "上限 1.5 GiB") : metric("数据库文件", "6.91", "GiB", "/config/frigate.db") + metric("每连接页缓存", "128", "MB", "database.sqlite.cache_size_mb") + metric("空闲页比例", "4.2", "%", "示例值，低于 15% 不触发 VACUUM")}</div>`)}</section>
    ${S.telemetry ? `<div class="split"><section class="card"><div class="card-h"><h3>${pg ? "连接池" : "空间回收"}</h3></div>${pg ? `<div class="stack s">${[["主进程", 9, 48], ["向量", 2, 8], ["录像", 1, 4]].map(([n, u, m]) => `<div class="hbar" data-tip="${n}：使用 ${u}，上限 ${m}" tabindex="0"><span>${n}</span><div class="meter"><i style="width:${(u / m) * 100}%"></i></div><span class="mono">${u}<span class="unit">/ ${m}</span></span></div>`).join("")}<p class="sub cap">使用数为示例值，上限为各角色默认值。</p></div>` : kv([["上次 VACUUM", `${FV.md(FV.at(3, 12, 0, 6))} 03:12`], ["最小间隔", "14 天"], ["磁盘空间要求", "2.0 倍"], ["自动 VACUUM", "已开启"]])}</section>
    <section class="card"><div class="card-h"><h3>${pg ? "向量检索" : "语义检索"}</h3></div>${pg ? kv([["引擎", "pgvector HNSW"], ["hnsw_ef_search", "128"], ["m / ef_construction", "16 / 64"], ["空间回收", "autovacuum 在线进行"]]) : kv([["引擎", "sqlite-vec"], ["方式", "全表扫描"], ["向量数量", "122,496"], ["维度", "768"]])}</section></div>
    <section class="card flush twrap"><div class="card-h" style="padding:14px 16px 0;margin:0"><h3>数据规模</h3>${PUB}</div><table class="tbl"><thead><tr><th>数据表</th><th>内容</th><th class="r">行数</th></tr></thead><tbody>${[["recordings", "录像片段", "14,493,835"], ["timeline", "时间线", "487,184"], ["event", "事件", "202,088"], ["reviewsegment", "审核记录", "108,788"], ["previews", "预览", "49,092"]].map(([a, b, c]) => `<tr><td class="main mono">${a}</td><td data-l="内容">${b}</td><td data-l="行数" class="mono r">${c}</td></tr>`).join("")}</tbody></table></section>` : ""}
    <a class="btn" style="justify-self:start" href="#/settings/advanced/database">${ic("settings")}数据库设置</a></div>`;
  };

  const storage = () => {
    const s = store();
    const max = s.l[0].gb;
    const spare = Math.max(0, Math.floor((DISK - s.need) / s.day));
    return `<div class="stack wide"><section class="card"><div class="card-h"><h2>保留预测</h2><span class="sub cap">按各摄像头的码率与保留天数计算</span></div><div class="metrics">${metric("每天写入", Math.round(s.day), "GB", `${s.l.length} 路合计`)}${metric("保留全部录像需要", (s.need / 1000).toFixed(2), "TB", `磁盘 ${DISK / 1000} TB`)}${metric("还可以多保留", spare, "天", "所有摄像头同时延长时")}</div><div style="margin-top:20px"><div class="meter" role="img" aria-label="预计使用 ${Math.round(s.pct)}%"><i style="width:${s.pct}%"></i></div><div class="row" style="margin-top:6px"><span class="sub cap grow">预计稳定后使用 <span class="mono" style="font-size:12px">${Math.round(s.pct)}%</span></span><span class="sub cap">空间不足时会自动清理最早的录像</span></div></div></section>
      <section class="card"><div class="card-h"><h3>每路每天占用</h3><a class="btn sm ghost" href="#/settings/record/record">调整保留天数${ic("chevron-right")}</a></div>${s.l.map((x) => `<div class="hbar" tabindex="0" data-tip="${esc(x.c.name)}：${x.gb.toFixed(1)} GB/天，码率 ${x.c.kbps} kbps，保留 ${x.days} 天"><span class="trunc">${esc(x.c.name)}</span><div><div class="b" style="width:${(x.gb / max) * 100}%"></div></div><span class="mono">${x.gb.toFixed(1)}<span class="unit">GB</span></span></div>`).join("")}</section>
      <section class="card flush twrap"><table class="tbl"><thead><tr><th>摄像头</th><th class="r">码率</th><th class="r">每天</th><th class="r">保留</th><th class="r">合计</th></tr></thead><tbody>${s.l.map((x) => `<tr><td class="main">${esc(x.c.name)}</td><td data-l="码率" class="mono r">${x.c.kbps} kbps</td><td data-l="每天" class="mono r">${x.gb.toFixed(1)} GB</td><td data-l="保留" class="mono r">${x.days} 天</td><td data-l="合计" class="mono r">${Math.round(x.gb * x.days)} GB</td></tr>`).join("")}</tbody></table></section></div>`;
  };

  const memory = () => {
    const on = S.encoder === "loaded";
    const busy = S.encoder === "busy";
    const procs = [["main", "主进程", 646], ["embeddings_manager", "向量与增强", on ? 217 : 102], ["recording_manager", "录像管理", 97]];
    return `<div class="stack wide"><section class="card"><div class="card-h"><h2>文本编码器</h2>${FV.planned("卸载与预热依赖 /falconview/embeddings/text-model 接口")}</div>${tele(`<div class="row wrap"><span class="h-ic ${on ? "ok" : "off"}">${ic("brain")}</span><div class="grow" style="flex-basis:240px"><span class="strong">${busy ? "正在切换" : on ? "已加载" : "已空闲卸载"}</span><br><span class="sub">${on ? "文字检索可以立即响应。空闲 600 秒后会自动卸载。" : "内存已释放。下次文字检索时会自动加载，首次检索稍慢。"}</span></div>${btn(on ? "立即卸载" : "预热", { icon: on ? "power" : "zap", d: { act: "sy.enc" }, wait: busy })}</div>`)}</section>
      <section class="card"><div class="card-h"><h3>进程内存</h3>${PUB}</div>${tele(`${procs.map(([p, n, v]) => `<div class="hbar" tabindex="0" data-tip="${p}：${v} MB"><span>${n}</span><div><div class="b" style="width:${(v / 646) * 100}%"></div></div><span class="mono">${v}<span class="unit">MB</span></span></div>`).join("")}<p class="sub cap" style="margin-top:8px">只列出已公开实测数据的进程。接入遥测接口后会显示全部进程。</p>`)}</section>
      <section class="card"><div class="card-h"><h3>内存治理</h3></div><dl class="kv"><dt>MALLOC_ARENA_MAX</dt><dd class="mono">2</dd><dt>malloc_trim</dt><dd>每小时清理后执行</dd><dt>文本编码器空闲卸载</dt><dd class="mono">600 秒</dd><dt>容器内存</dt><dd class="mono">${S.telemetry ? `${S.engine === "pg" ? "2.22" : "2.60"} / 4 GiB` : "未提供"}</dd></dl></section></div>`;
  };

  /* Bell-shaped placeholder bins, labelled as simulated inside the figure. */
  const bins = [1, 4, 9, 17, 22, 18, 11, 6, 3];
  const detectors = () => `<div class="stack wide"><div class="split">${["rknn_0", "rknn_1"].map((d, i) => `<section class="card"><div class="card-h"><h2 class="h3 mono">${d}</h2><span class="tag ok">${ic("check", 12)}运行中</span></div><div class="metrics">${metric("推理延迟", i ? "43.2" : "42.9", "ms", "稳态，公开实测量级")}</div><dl class="kv" style="margin-top:12px"><dt>类型</dt><dd class="mono">RKNN</dd><dt>模型</dt><dd class="mono">yolov9-s 320x320</dd></dl></section>`).join("")}</div>
    <section class="card"><div class="card-h"><h2 class="h3">推理延迟分布</h2><span class="tag attention">模拟分布，仅示意版式</span>${FV.planned("分位数与分布依赖遥测接口")}</div>${tele(`<div class="hist" role="img" aria-label="延迟分布示意图，范围 41 至 49 毫秒">${bins.map((b, i) => `<i style="height:${(b / 22) * 100}%" data-tip="${41 + i} ms，模拟 ${b}%"></i>`).join("")}</div><div class="dayax"><span>41 ms</span><span>45 ms</span><span>49 ms</span></div><p class="sub cap" style="margin-top:8px">41 至 49 ms 为 README 公开的延迟范围，柱高为模拟值，不是实测数据。</p>`)}</section>
    <section class="card"><div class="card-h"><h2 class="h3">CPU 亲和性</h2><span class="mono sub">FRIGATE_DETECTOR_CPU_AFFINITY=4-7</span></div><div class="cores">${[...Array(8)].map((_, i) => `<div class="${i > 3 ? "on" : ""}"><span class="mono">CPU ${i}</span><span>${i > 3 ? "A76" : "A55"}</span></div>`).join("")}</div><p class="sub" style="margin-top:12px">检测器进程绑定在 4 个性能核心上，减少延迟抖动。在部署文件中修改环境变量后需要重启。</p></section>
    <a class="btn" style="justify-self:start" href="#/settings/advanced/detectors">${ic("settings")}检测器与模型设置</a></div>`;

  const cameras = () => {
    const l = [...FV.cams].sort((a, b) => ({ offline: 0, reconnecting: 1 }[a.state] ?? 2) - ({ offline: 0, reconnecting: 1 }[b.state] ?? 2));
    return `<div class="card flush twrap wide"><table class="tbl"><thead><tr><th>摄像头</th><th>状态</th><th class="r">画面帧率</th><th class="r">检测帧率</th><th class="r">码率</th><th class="r">今日重连</th><th></th></tr></thead><tbody>${l.map((c) => {
      const on = c.state === "live";
      const na = `<span class="sub">无数据</span>`;
      return `<tr><td class="main">${esc(c.name)}</td><td data-l="状态"><span class="tag ${on ? "ok" : ""}">${ic(on ? "check" : { offline: "unplug", disabled: "video-off" }[c.state] || "refresh-cw", 12)}${on ? "在线" : FV.statusText(c)}</span></td><td data-l="画面帧率" class="r">${on ? num(c.fps, "FPS") : na}</td><td data-l="检测帧率" class="r">${on ? num(c.detFps, "FPS") : na}</td><td data-l="码率" class="r">${on ? num(c.kbps, "kbps") : na}</td><td data-l="今日重连" class="mono r">${c.reconnects}</td><td class="r">${btn("诊断", { cls: "sm ghost", d: { act: "sy.diag", cam: c.id } })}</td></tr>`;
    }).join("")}</tbody></table></div>`;
  };

  /* Logs: only visible rows are in the DOM. */
  const G = { svc: "frigate", lv: "all", q: "", follow: true, data: null };
  const ROW = 22;
  const lines = () => {
    G.data ||= FV.logLines(G.svc);
    const rank = { DEBUG: 0, INFO: 1, WARNING: 2, ERROR: 3 };
    return G.data.filter((l) => (G.lv === "all" || rank[l.lv] >= rank[G.lv]) && (!G.q || `${l.mod} ${l.msg}`.toLowerCase().includes(G.q.toLowerCase())));
  };
  const logs = () => `<div class="filters">${FV.seg("服务", "sy.svc", G.svc, [["frigate", "FalconView"], ["go2rtc", "go2rtc"], ["nginx", "nginx"]])}${FV.select("最低级别", G.lv, [["all", "全部级别"], ["INFO", "INFO 及以上"], ["WARNING", "WARNING 及以上"], ["ERROR", "仅 ERROR"]], { cls: "auto", d: { chg: "sy.lv" } })}<div class="with-ic" style="flex:1 1 180px;max-width:320px">${ic("search")}<input class="input" id="lg-q" aria-label="筛选日志" placeholder="筛选日志内容" value="${esc(G.q)}" data-inp="sy.q"></div><span class="grow"></span>${btn("复制可见内容", { icon: "copy", cls: "ghost", d: { act: "sy.copy" } })}</div><div style="position:relative"><div class="card flush log" id="lg" tabindex="0" role="log" aria-live="off" aria-label="日志"><div id="lg-in" style="position:relative"></div></div><button type="button" class="btn sm log-jump" id="lg-j" data-act="sy.end" hidden>${ic("arrow-down")}回到最新</button></div>`;
  const logDraw = () => {
    const el = $("#lg");
    if (!el) return;
    const l = lines();
    const box = $("#lg-in");
    box.style.height = `${l.length * ROW + 16}px`;
    if (G.follow) el.scrollTop = l.length * ROW;
    const a = Math.max(0, Math.floor(el.scrollTop / ROW) - 6);
    const b = Math.min(l.length, a + Math.ceil(el.clientHeight / ROW) + 12);
    box.innerHTML = l.length ? l.slice(a, b).map((x, i) => `<div class="log-l" style="top:${(a + i) * ROW + 8}px"><span class="sub">${FV.md(x.ts)} ${FV.hms(x.ts)}</span><b class="${x.lv}">${x.lv}</b><span class="sub">${esc(x.mod)}</span><span>${esc(x.msg)}</span></div>`).join("") : `<p class="sub" style="padding:16px;font-family:var(--font-ui)">没有符合条件的日志。</p>`;
    $("#lg-j").hidden = G.follow;
  };
  const logBind = () => {
    const el = $("#lg");
    if (!el) return;
    el.onscroll = () => {
      const end = el.scrollTop + el.clientHeight >= el.scrollHeight - 30;
      if (!end) G.follow = false;
      else G.follow = true;
      requestAnimationFrame(logDraw);
    };
    logDraw();
  };
  const logTick = () => {
    if (!$("#lg") || !G.data) return;
    const s = G.data[20 + (Math.floor(FV.now()) % 900)];
    G.data.push({ ...s, ts: FV.now() });
    if (G.follow) logDraw();
  };

  /* Debug replay */
  const R = { cam: "front_door", t: FV.at(14, 26, 0), on: false, box: true, zone: true, motion: false };
  const debug = () => `<div class="two-col"><div class="stack"><div class="thumb" style="border-radius:12px"><canvas class="scene" id="dbg"></canvas><svg id="dbg-z" viewBox="0 0 100 100" preserveAspectRatio="none" style="position:absolute;inset:0;width:100%;height:100%"></svg></div>${R.on ? FV.note("info", "info", `正在用 ${esc(FV.camName(R.cam))} <span class="mono">${FV.hms(R.t)}</span> 起的录像回放检测流程。结果只用于调试，不会产生新的事件。`) : ""}</div>
    <aside class="stack"><section class="card stack"><h2 class="h3">回放来源</h2><div class="field"><span class="lab">摄像头</span>${FV.select("摄像头", R.cam, FV.cams.filter((c) => FV.hasRec(c.id, FV.today)).map((c) => [c.id, c.name]), { d: { chg: "sy.dc" }, disabled: R.on })}</div><div class="field"><label for="dbg-t">开始时间</label><input class="input mono" id="dbg-t" type="time" step="1" value="${FV.hms(R.t)}" data-chg="sy.dt" ${R.on ? "disabled" : ""}></div>${btn(R.on ? "停止回放" : "开始回放", { cls: R.on ? "" : "primary", icon: R.on ? "square" : "play", d: { act: "sy.dbg" } })}</section><section class="card stack s"><h2 class="h3">调试图层</h2>${[["box", "目标边框与得分"], ["zone", "区域轮廓"], ["motion", "运动区域"]].map(([k, t]) => FV.sw(t, R[k], { d: { act: "sy.dl", v: k } })).join("")}</section></aside></div>`;
  let dbgAt = performance.now();
  const dbgDraw = () => {
    const cv = $("#dbg");
    if (!cv) return;
    const ts = R.t + (R.on ? (performance.now() - dbgAt) / 1000 : 30);
    FV.Scene.draw(cv, R.cam, { ts, boxes: R.box });
    const r = FV.rng(R.cam + Math.floor(ts));
    $("#dbg-z").innerHTML = (R.zone ? `<polygon points="28,68 70,68 76,82 20,82" fill="#5E9BEB" fill-opacity=".18" stroke="#5E9BEB" stroke-width="2" vector-effect="non-scaling-stroke"/>` : "") + (R.motion ? [...Array(5)].map(() => `<rect x="${r() * 85}" y="${30 + r() * 55}" width="${3 + r() * 9}" height="${4 + r() * 12}" fill="none" stroke="#fff" stroke-width="2" vector-effect="non-scaling-stroke"/>`).join("") : "");
  };

  const views = { overview, database, storage, memory, detectors, cameras, logs, debug };
  const paint = () => {
    const el = $("#sy-body");
    if (!el) return;
    FV.paint(el, views[tab]());
    if (tab === "logs") logBind();
    if (tab === "debug") dbgDraw();
  };
  FV.views.system = {
    title: "系统",
    tools: () => FV.tabs("系统", "system", TABS, tab),
    render(el, r) {
      tab = views[r.parts[1]] ? r.parts[1] : "overview";
      el.innerHTML = `<div id="sy-body"></div>`;
      FV.paintTools();
      paint();
      clearInterval(timer);
      let n = 0;
      timer = setInterval(() => {
        if (tab === "debug" && (R.on || n === 0)) dbgDraw();
        if (tab === "logs" && ++n % 12 === 0) logTick();
      }, FV.calm() ? 1000 : 200);
    },
    leave: () => clearInterval(timer),
  };

  FV.on({
    "sy.more": () => (open.has("good") ? open.delete("good") : open.add("good"), paint()),
    "sy.enc": async () => {
      const to = S.encoder === "loaded" ? "unloaded" : "loaded";
      S.encoder = "busy";
      paint();
      await FV.wait(1200);
      S.encoder = to;
      paint();
      FV.toast(to === "loaded" ? "文本编码器已加载，已即时生效" : "文本编码器已卸载，内存已释放");
    },
    "sy.diag": (el) => {
      const c = FV.camById(el.dataset.cam);
      const steps = { offline: [["网络可达", false, `${c.ip} 没有响应`], ["RTSP 端口 554", null, "前一步失败，未检查"], ["读取画面", null, "前一步失败，未检查"]], reconnecting: [["网络可达", true, "可以访问"], ["RTSP 端口 554", true, "连接成功"], ["读取画面", false, "20 秒内没有收到新画面，已自动重连"]], disabled: [["摄像头已停用", null, "启用后可以诊断"]] }[c.state] || [["网络可达", true, "可以访问"], ["RTSP 端口 554", true, "连接成功"], ["读取画面", true, "正在持续接收"]];
      const body = () => `<div class="stack"><div class="list">${steps.map(([t, ok, d]) => `<div class="row top" style="padding:10px 0"><span class="h-ic ${ok === null ? "off" : ok ? "ok" : "danger"}">${ic(ok === null ? "minus" : ok ? "check" : "x")}</span><div><span class="strong">${t}</span><br><span class="sub">${d}</span></div></div>`).join("")}</div><details><summary class="strong" style="cursor:pointer;min-height:32px">技术细节</summary><p class="mono sub">rtsp://${c.ip}:554/main<br>${c.width} x ${c.height}，${c.kbps} kbps，${c.proto}</p></details></div>`;
      const d = FV.dialog({ title: `${c.name} 诊断`, body: body(), foot: `${btn("重新检查", { icon: "refresh-cw", d: { re: 1 } })}<a class="btn" href="#/settings/cameras/${c.id}" data-go>摄像头设置</a>` });
      d.addEventListener("click", async (e) => {
        if (e.target.closest("[data-go]")) d.close();
        const b = e.target.closest("[data-re]");
        if (!b) return;
        const done = FV.busy(b, "检查中");
        await FV.wait(1200);
        done();
        FV.say("检查完成，结果没有变化");
        if (d.open) d.set("b", body() + `<p class="sub" style="margin-top:12px">刚刚检查过，结果没有变化。</p>`);
      });
    },
    "sy.svc": (el) => ((G.svc = el.dataset.v), (G.data = null), (G.follow = true), paint()),
    "sy.lv": (el) => ((G.lv = el.value), (G.follow = true), logDraw()),
    "sy.q": (el) => ((G.q = el.value), (G.follow = true), logDraw()),
    "sy.end": () => ((G.follow = true), logDraw(), $("#lg").focus()),
    "sy.copy": async () => {
      const t = FV.$$("#lg .log-l").map((n) => [...n.children].map((x) => x.textContent).join(" ")).join("\n");
      try {
        await navigator.clipboard.writeText(t);
        FV.toast("已复制可见的日志");
      } catch {
        FV.toast("浏览器不允许访问剪贴板，请手动选择文字复制", { kind: "error" });
      }
    },
    "sy.dc": (el) => ((R.cam = el.value), dbgDraw()),
    "sy.dt": (el) => {
      const [h, m, s] = el.value.split(":").map(Number);
      const t = FV.at(h, m, s || 0);
      if (!FV.recordedAt(R.cam, t)) FV.toast("这个时间没有录像，请换一个时间", { kind: "info" });
      else R.t = t;
      paint();
    },
    "sy.dbg": () => ((R.on = !R.on), (dbgAt = performance.now()), paint()),
    "sy.dl": (el) => ((R[el.dataset.v] = !R[el.dataset.v]), paint()),
  });
})();
