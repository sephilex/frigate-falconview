/* Settings: schema-driven forms, drafts, save bar, restart banner data, custom pages. */
(() => {
  const FV = window.FV;
  const { $, esc, ic, btn, S, cfg } = FV;

  const drafts = (FV.drafts = new Map());
  const green = new Set();
  let scope = "global";
  let camScope = "driveway";
  /* Some pages exist per camera only. They keep their own choice, so leaving one never
     turns an edit of the global defaults into an edit of one camera. */
  const scopeOf = (x) => (x.scope === "global" ? "global" : x.scope === "cam" && scope === "global" ? camScope : scope);
  let saving = false;
  let cur = null;

  const EFF = { now: ["即时生效", "zap", ""], recon: ["摄像头将短暂重连", "unplug", "info"], restart: ["需重启", "rotate-cw", "attention"] };
  FV.effTag = (eff, saved) =>
    saved ? `<span class="tag ok">${ic("check", 12)}已即时生效</span>` : `<span class="tag ${EFF[eff][2] || "plain"}">${ic(EFF[eff][1], 12)}${EFF[eff][0]}</span>`;
  const show = (q, v) => {
    if (v === undefined) return "（继承全局）";
    if (q.type === "bool") return v ? "开" : "关";
    if (q.type === "sel") return q.opts.find((o) => String(o[0]) === String(v))?.[1] ?? v;
    if (q.type === "tags") return v.map((x) => q.opts.find((o) => o[0] === x)?.[1] || x).join("、") || "无";
    if (q.type === "secret") return v || "未设置";
    return `${v === "" ? "（空）" : v}${q.unit ? " " + q.unit : ""}`;
  };
  const did = (sc, key) => `${sc}|${key}`;
  const val = (sc, key) => {
    const d = drafts.get(did(sc, key));
    if (d && !d.reset) return d.val;
    if (d?.reset) return valG(key);
    return cfg.own(sc, key) || sc === "global" ? cfg.get(sc, key) : valG(key);
  };
  const valG = (key) => drafts.get(did("global", key))?.val ?? cfg.get("global", key);
  FV.val = val;

  /* Stage a change. Custom pages pass apply and undo functions. */
  FV.stage = (id, d) => {
    if (d) drafts.set(id, d);
    else drafts.delete(id);
    FV.renderSave();
  };
  const setField = (sc, key, v) => {
    const q = FV.fieldByKey[key];
    const old = cfg.get(sc, key);
    const same = JSON.stringify(v) === JSON.stringify(old);
    FV.stage(did(sc, key), same ? null : {
      sc, key, val: v, label: q.label, path: sc === "global" ? key : `cameras.${sc}.${key}`,
      from: show(q, old), to: show(q, v), eff: FV.effOf(q, sc), cam: sc === "global" ? null : sc,
    });
  };
  FV.tune = setField;
  const resetField = (sc, key) => {
    const q = FV.fieldByKey[key];
    if (!cfg.own(sc, key)) return FV.stage(did(sc, key), null);
    FV.stage(did(sc, key), { sc, key, reset: true, label: q.label, path: `cameras.${sc}.${key}`, from: show(q, cfg.get(sc, key)), to: `继承全局（${show(q, cfg.get("global", key))}）`, eff: FV.effOf(q, sc), cam: sc });
  };

  const bad = (q, v) => {
    if (q.type === "num") {
      if (v === "" || Number.isNaN(+v)) return "请填写数字";
      if (q.min !== undefined && (+v < q.min || +v > q.max)) return `请填写 ${q.min} 到 ${q.max} 之间的数字`;
      if (q.step === 4 && +v % 4) return "需要是 4 的倍数";
    }
    if (q.type === "url" && !/^(rtsp|rtsps|rtmp|http|https):\/\/\S+$/.test(v)) return "地址格式不正确，例如 rtsp://192.168.1.21:554/main";
    return "";
  };

  const fid = (key) => `s-${key.replace(/[^\w]/g, "_")}`;
  const control = (q, sc) => {
    const v = val(sc, q.key);
    const id = fid(q.key);
    const d = { key: q.key, sc };
    const raw = drafts.get(did(sc, q.key))?.raw;
    if (q.type === "bool") return FV.sw(q.label, v, { hide: 1, d: { act: "set.flip", ...d } });
    if (q.type === "sel") return FV.select(q.label, v, q.opts, { id, d: { chg: "set.sel", ...d } });
    if (q.type === "tags") return `<div class="chips">${q.opts.map(([k, t]) => `<button type="button" class="chip" data-act="set.tag" data-v="${k}" data-key="${q.key}" data-sc="${sc}" aria-pressed="${v.includes(k)}">${esc(t)}</button>`).join("")}</div>`;
    if (q.type === "ro") return `<span class="mono">${esc(v)}</span>`;
    if (q.type === "secret") return `<span class="mono">${esc(v || "未设置")}</span>${btn(v ? "替换" : "设置", { cls: "sm", d: { act: "set.secret", ...d } })}`;
    const num = q.type === "num";
    const shown = raw ?? v;
    return `${q.slider ? `<input type="range" min="${q.min}" max="${q.max}" value="${esc(v)}" aria-label="${esc(q.label)}滑块" data-inp="set.slide" data-key="${q.key}" data-sc="${sc}">` : ""}${FV.input(id, { value: shown, type: num ? "number" : "text", cls: num ? "num" : "", ph: q.ph || "", d: { inp: "set.inp", ...d }, attr: num ? `min="${q.min ?? ""}" max="${q.max ?? ""}" step="${q.step || 1}" inputmode="decimal"` : 'spellcheck="false" autocomplete="off"' })}${q.unit ? `<span class="sub unit">${q.unit}</span>` : ""}`;
  };
  const profOver = (sc, key) => {
    const p = FV.profiles.find((x) => x.id === S.profile);
    return p?.over.some((o) => o[0] === sc && o[1] === key) ? p.name : "";
  };
  const head = (q, sc) => {
    const id = did(sc, q.key);
    const l = ["bool", "tags", "ro", "secret"].includes(q.type) ? `<span class="lab">${esc(q.label)}</span>` : `<label for="${fid(q.key)}">${esc(q.label)}</label>`;
    return `${l}${q.type === "ro" ? `<span class="tag plain">只读</span>` : FV.effTag(FV.effOf(q, sc), green.has(id))}${drafts.has(id) ? `<span class="mod">已修改</span>` : ""}`;
  };
  const descr = (q, sc) => {
    const id = did(sc, q.key);
    const d = drafts.get(id);
    const own = sc !== "global" && !q.cam && (d ? !d.reset : cfg.own(sc, q.key));
    const e = FV.effOf(q, sc);
    const why = d && e === "recon" ? `保存后${sc === "global" ? "全部摄像头" : `只有「${FV.camName(sc)}」`}会中断几秒。` : d && e === "restart" ? "重启后生效，期间所有摄像头都会中断。" : "";
    const inh = sc === "global" || q.cam || q.type === "ro" || curSec?.scope === "cam" ? "" : own
      ? `<span class="row"><span class="tag accent">已覆盖</span><span>全局：${esc(show(q, valG(q.key)))}</span><button type="button" class="linkb" data-act="set.reset" data-key="${q.key}" data-sc="${sc}">还原为全局</button></span>`
      : `<span class="row"><span class="tag plain">${ic("link", 12)}继承全局</span></span>`;
    const po = profOver(sc, q.key);
    return `${esc(q.desc || "")}${why ? ` ${why}` : ""}${inh}${po ? `<span class="row">由 ${esc(po)} 模式覆盖</span>` : ""}<span class="err" id="${fid(q.key)}-err" ${d?.err ? "" : "hidden"}>${d?.err ? `${ic("circle-alert")}${esc(d.err)}` : ""}</span>`;
  };
  let curSec = null;
  const field = (q, sc) => `<div class="fld ${["text", "url", "tags"].includes(q.type) || (q.type === "ro" && String(q.def).length > 12) ? "txt" : ""} ${q.type === "tags" ? "rows" : ""}" data-f="${q.key}"><div class="n">${head(q, sc)}</div><div class="d">${descr(q, sc)}</div><div class="c">${control(q, sc)}</div></div>`;
  const visible = (x, sc) => x.fields.filter((q) => (!q.if || q.if === S.engine) && !(sc === "global" && q.cam && x.scope === "both") && !(sc !== "global" && q.glob));
  const section = (x, sc) => {
    curSec = x;
    const fs = visible(x, sc);
    const n = (e) => fs.filter((q) => q.type !== "ro" && FV.effOf(q, sc) === e).length;
    const sum = n("restart") ? `<span class="tag attention">${ic("rotate-cw", 12)}含 ${n("restart")} 项需重启</span>` : n("recon") ? `<span class="tag info">${ic("unplug", 12)}含 ${n("recon")} 项会短暂重连</span>` : "";
    const h = `<section class="card flush sect" data-sec="${x.id}"><header><h2>${esc(x.title)}</h2>${sum}${x.action ? btn(x.action[0], { icon: x.action[1], cls: "sm", d: { act: x.action[2] } }) : ""}${x.link ? `<a class="btn sm ghost" href="#/${x.link[1]}">${x.link[0]}${ic("chevron-right")}</a>` : ""}</header>${fs.map((q) => field(q, sc)).join("")}</section>`;
    curSec = null;
    return h;
  };
  const before = {
    theme: () => `<section class="card stack" style="margin-bottom:16px"><div class="card-h" style="margin:0"><h2 style="font-size:15px;line-height:22px">主题</h2><span class="sub cap">只影响这台设备，选择后立即应用</span></div>${FV.themePicker()}${S.ingress ? FV.note("", "house", "正通过 Home Assistant 访问。主题由 Home Assistant 通过显式同步传入，也可以在这里单独指定。") : ""}<div class="row">${FV.sw("单键快捷键", !S.noKeys, { d: { act: "set.keys" } })}</div></section>`,
    env: () => FV.note("", "info", "环境变量在容器启动时读取，需要在 docker-compose 等部署文件中修改。") + `<div style="height:16px"></div>`,
  };

  /* Save bar */
  FV.renderSave = () => {
    const bar = $("#savebar");
    if (!bar) return;
    const on = drafts.size && FV.route.parts[0] === "settings";
    document.body.classList.toggle("has-save", !!on);
    if (!on) return (bar.innerHTML = "");
    const list = [...drafts.values()];
    const re = list.filter((d) => d.eff === "recon");
    const cams = re.some((d) => !d.cam) ? "全部摄像头" : [...new Set(re.map((d) => FV.camName(d.cam)))].map((c) => `「${c}」`).join("、");
    const rs = list.filter((d) => d.eff === "restart").length;
    const err = list.filter((d) => d.err || d.fail);
    FV.paint(bar, `<div class="savebar" role="region" aria-label="未保存的修改"><div class="msg" role="status"><span class="strong">${saving ? "保存中" : `${list.length} 项未保存`}</span>${re.length ? `，${cams}将短暂重连` : ""}${rs ? `，${rs} 项重启后生效` : ""}${err.length ? `<div class="err">${ic("circle-alert")}<span>${esc(err[0].fail ? `${err.length} 项保存失败：${err[0].label}，${err[0].fail}` : `${err.length} 项填写有误，请先修正`)}</span></div>` : ""}</div>${btn("放弃", { cls: "ghost", d: { act: "set.discard" }, disabled: saving })}${btn("查看差异", { icon: "git-compare", d: { act: "set.diff" }, disabled: saving })}${btn(saving ? "保存中" : "保存", { cls: "primary", d: { act: "set.save" }, disabled: saving })}</div>`);
  };
  const diffHtml = () => `<div class="list">${[...drafts].map(([id, d]) => `<div style="padding:12px 0"><div class="row wrap"><span class="strong grow">${esc(d.label)}${d.cam ? `，${esc(FV.camName(d.cam))}` : ""}</span>${FV.effTag(d.eff)}${btn("撤销这项", { cls: "sm ghost", d: { one: id } })}</div><div class="diff" style="margin-top:6px"><span class="sub">${esc(d.path)}</span><del>- ${esc(d.from)}</del><ins>+ ${esc(d.to)}</ins></div></div>`).join("")}</div>`;

  const commit = (d) => {
    if (d.apply) return d.apply();
    d.prev = cfg.own(d.sc, d.key) || d.sc === "global" ? { v: cfg.get(d.sc, d.key) } : { none: true };
    cfg.put(d.sc, d.key, d.reset ? undefined : d.val);
  };
  const revert = (d) => (d.undo ? d.undo() : cfg.put(d.sc, d.key, d.prev.none ? undefined : d.prev.v));
  const history = [];
  const save = async () => {
    const invalid = [...drafts.values()].find((d) => d.err);
    if (invalid) {
      FV.renderSave();
      const i = $(`#${fid(invalid.key)}`);
      if (i) i.focus();
      else FV.toast(`${invalid.label}填写有误：${invalid.err}`, { kind: "error" });
      return;
    }
    saving = true;
    FV.renderSave();
    await FV.wait(800);
    saving = false;
    if (S.fail === "busy") {
      FV.renderSave();
      return FV.toast("另一个进程正在更新配置，请稍后重试。你的修改已全部保留。", { kind: "error", action: "重试", run: () => ((S.fail = "none"), save()) });
    }
    const all = [...drafts];
    const ok = [];
    all.forEach(([id, d], i) => {
      if (S.fail === "partial" && i === 0) {
        d.fail = "服务器拒绝了这个值，其余修改已保存";
        return;
      }
      commit(d);
      ok.push([id, d]);
      drafts.delete(id);
      if (d.eff === "now") green.add(id);
      if (d.eff === "restart") {
        const path = d.path;
        S.pending = S.pending.filter((p) => p.path !== path);
        S.pending.push({ path, label: d.label, from: d.from, to: d.to, cam: d.cam, id });
        history.push([path, d]);
      }
    });
    S.fail = "none";
    FV.persist();
    FV.refresh();
    FV.renderSave();
    setTimeout(() => {
      ok.forEach(([id]) => green.delete(id));
      if (FV.route.parts[0] === "settings" && !$("#view").contains(document.activeElement)) paint();
      else FV.$$(".fld .tag.ok").forEach((t) => (t.outerHTML = FV.effTag("now")));
    }, 4000);
    if (!ok.length) return FV.toast("保存失败，修改已保留", { kind: "error" });
    const undo = () => {
      ok.forEach(([, d]) => revert(d));
      S.pending = S.pending.filter((p) => !ok.some(([, d]) => d.path === p.path));
      FV.persist();
      FV.refresh();
      FV.toast("已撤销上一次保存");
    };
    const rs = ok.some(([, d]) => d.eff === "restart");
    const re = ok.filter(([, d]) => d.eff === "recon").map(([, d]) => d.cam);
    FV.toast(rs ? "已保存，重启后生效" : re.length ? "已保存，摄像头正在重连" : "已保存，已即时生效", { kind: rs ? "attention" : "ok", action: "撤销", run: undo });
    if (re.length) reconnect(re.includes(null) ? FV.cams.filter((c) => c.state === "live").map((c) => c.id) : [...new Set(re)]);
  };
  const reconnect = async (ids) => {
    const list = ids.map(FV.camById).filter((c) => c.state === "live");
    list.forEach((c) => Object.assign(c, { state: "reconnecting", since: FV.now() }));
    await FV.wait(5000);
    list.forEach((c) => (c.state = "live"));
    if (list.length) FV.toast(list.length > 2 ? `${list.length} 路摄像头已恢复` : `${list.map((c) => c.name).join("、")}已恢复`);
  };
  FV.revertPending = (i) => {
    const p = S.pending[i];
    const h = history.findLast((x) => x[0] === p.path);
    if (h) revert(h[1]);
    S.pending.splice(i, 1);
    FV.persist();
    FV.refresh();
    FV.toast(`已撤销：${p.label}`);
  };

  /* Custom pages */
  const stTag = (c) => (c.state === "live" ? `<span class="tag ok">${ic("check", 12)}在线</span>` : `<span class="tag">${ic({ offline: "unplug", disabled: "video-off" }[c.state] || "refresh-cw", 12)}${FV.statusText(c)}</span>`);
  const go2 = () => FV.cams.filter((c) => c.enabled);
  let gridCam = "driveway";
  let sync = null;
  const pages = {
    manage: () => `<div class="row wrap" style="margin-bottom:16px"><p class="sub grow">新增、启停与删除只影响对应的摄像头，其他摄像头不会中断。</p>${btn("添加摄像头", { icon: "plus", cls: "primary", d: { act: "wizard.open" } })}</div>
      <div class="card flush list">${FV.cams.map((c) => `<div class="li"><a class="thumb" style="width:104px" href="#/settings/cameras/${c.id}" aria-label="${esc(c.name)} 设置">${c.state === "disabled" ? `<span style="position:absolute;inset:0;display:grid;place-items:center">${ic("video-off", 20)}</span>` : `<canvas class="scene" data-scene="${c.id}" data-ts="${c.since || FV.now()}" data-plain></canvas>`}</a><div class="body"><a class="strong" style="color:inherit;text-decoration:none" href="#/settings/cameras/${c.id}">${esc(c.name)}</a><div class="mono sub trunc">${c.ip}</div>${stTag(c)}</div>${FV.sw(`启用 ${c.name}`, c.enabled, { hide: 1, d: { act: "cam.enable", cam: c.id } })}${btn(`${c.name} 的更多操作`, { icon: "ellipsis", only: true, tip: "更多操作", cls: "ghost", d: { act: "cam.menu", cam: c.id } })}</div>`).join("")}</div>`,
    profiles: () => `<p class="sub" style="margin-bottom:16px">场景模式可以一次切换多项设置，切换后即时生效。</p><div class="stack">${FV.profiles.map((p) => `<section class="card stack s"><div class="row wrap"><span class="ch-ic">${ic(p.icon, 20)}</span><div class="grow"><h2 class="h3">${esc(p.name)}</h2><span class="sub cap">${p.over.length} 项覆盖</span></div>${S.profile === p.id ? `<span class="tag accent">${ic("check", 12)}使用中</span>` : btn("切换到此模式", { cls: "sm", d: { act: "pf.use", id: p.id } })}</div><div class="list">${p.over.map((o, i) => `<div class="row" style="padding-block:8px"><span class="grow">${esc(FV.camName(o[0]))}，${esc(o[2])}</span><span class="mono">${esc(o[3])}</span>${btn(`移除 ${FV.camName(o[0])} ${o[2]} 的覆盖`, { icon: "x", only: true, tip: "移除覆盖", cls: "sm ghost", d: { act: "pf.rm", id: p.id, v: i } })}</div>`).join("") || `<p class="sub" style="padding-block:8px">还没有覆盖项。</p>`}</div>${btn("添加覆盖", { cls: "sm", icon: "plus", d: { act: "pf.add", id: p.id } })}</section>`).join("")}${btn("新建场景模式", { icon: "plus", d: { act: "pf.new" } })}</div>`,
    users: () => `<div class="row" style="margin-bottom:16px"><span class="grow"></span>${btn("添加用户", { icon: "plus", cls: "primary", d: { act: "us.add" } })}</div><div class="card flush list">${FV.users.map((u) => `<div class="li"><span class="ch-ic">${ic("user", 20)}</span><div class="body"><div class="mono strong">${esc(u.name)}</div><div class="sub cap">上次登录 ${u.last ? FV.ago(u.last, FV.now()) : "从未"}</div></div>${FV.select(`${u.name} 的角色`, u.role, FV.roles.map((r) => [r.id, r.label || r.name]), { cls: "auto", d: { chg: "us.role", id: u.name }, disabled: u.name === "linxiao" })}${btn(`${u.name} 的更多操作`, { icon: "ellipsis", only: true, tip: "更多操作", cls: "ghost", d: { act: "us.menu", id: u.name } })}</div>`).join("")}</div><p class="sub" style="margin-top:12px">不能修改自己的角色，避免失去管理权限。</p>`,
    roles: () => `<div class="row wrap" style="margin-bottom:16px"><p class="sub grow">自定义角色保存在配置的 <span class="mono">auth.roles</span> 中，只能查看被授权的摄像头。</p>${btn("新建角色", { icon: "plus", cls: "primary", d: { act: "ro.edit" } })}</div><div class="card flush list">${FV.roles.map((r) => `<div class="li"><span class="ch-ic">${ic(r.id === "admin" ? "shield-check" : "shield", 20)}</span><div class="body"><div class="strong">${esc(r.label || r.name)} ${r.label ? `<span class="mono sub">${esc(r.name)}</span>` : ""}</div><div class="sub">${r.cams === "all" ? r.desc : `可查看：${r.cams.map(FV.camName).map(esc).join("、") || "无"}`}</div></div>${r.fixed ? `<span class="tag">内置</span>` : btn("编辑", { cls: "sm ghost", d: { act: "ro.edit", id: r.id } })}</div>`).join("")}</div>`,
    go2rtc: () => `<div class="row wrap" style="margin-bottom:16px"><p class="sub grow">修改后同步到正在运行的 go2rtc，使用该流的画面会短暂重连。</p>${btn("添加流", { icon: "plus", d: { act: "g2.add" } })}</div><div class="card flush list">${go2().map((c) => `<div class="li"><div class="body"><div class="row wrap"><span class="mono strong">${c.id}</span>${FV.effTag("recon")}</div><div class="mono sub trunc">${esc(val(c.id, "ffmpeg.inputs.0.path"))}</div></div><span class="sub cap">${c.state === "live" ? "已连接" : "未连接"}</span>${btn("编辑", { cls: "sm ghost", d: { act: "g2.edit", cam: c.id } })}</div>`).join("")}</div>`,
    plus: () => `<section class="card">${FV.empty("plug", "尚未配置 Frigate+", "Frigate+ 是上游提供的第三方模型服务。设置环境变量 PLUS_API_KEY 并重启后，可以在这里选择模型与提交样本。", "", 2)}<div style="text-align:center">${FV.effTag("restart")}</div></section>`,
    media: () => `<section class="card stack"><h2 style="font-size:15px">检查数据库与磁盘是否一致</h2><p class="sub">找出没有数据库记录的文件，以及文件已丢失的记录。试运行只统计，不删除任何内容。</p>${sync?.run ? `<div role="status">正在检查，<span class="mono">${sync.pct}%</span></div><div class="meter"><i style="width:${sync.pct}%"></i></div>` : sync ? `${FV.note(sync.done ? "ok" : "info", sync.done ? "circle-check" : "info", sync.done ? "清理完成。" : `发现 <span class="mono">12</span> 个孤立文件。试运行没有删除任何内容。`)}${sync.done ? "" : btn("删除孤立文件", { icon: "trash-2", d: { act: "ms.clean" } })}` : btn("开始试运行", { cls: "primary", d: { act: "ms.run" } })}</section>`,
    region: () => `<section class="card stack"><div class="row wrap"><div class="grow"><h2 style="font-size:15px">检测区域网格</h2><p class="sub">记录目标通常出现的位置与大小，用于选择检测区域。摄像头移动位置后建议重置。</p></div>${FV.select("摄像头", gridCam, FV.cams.map((c) => [c.id, c.name]), { cls: "auto", d: { chg: "rg.cam" } })}</div><div class="thumb"><canvas class="scene" data-scene="${gridCam}" data-ts="${FV.at(13, 0)}" data-plain></canvas><svg viewBox="0 0 8 8" preserveAspectRatio="none" style="position:absolute;inset:0;width:100%;height:100%">${[...Array(64)].map((_, i) => `<rect x="${i % 8}" y="${i >> 3}" width="1" height="1" fill="#5E9BEB" fill-opacity="${(FV.rng(gridCam + i)() * ((i >> 3) > 3 ? 0.55 : 0.12)).toFixed(2)}" stroke="#ffffff" stroke-opacity=".35" stroke-width=".02"/>`).join("")}</svg></div>${btn("重置网格", { icon: "refresh-cw", d: { act: "rg.reset" } })}</section>`,
    yaml: () => `${FV.note("attention", "triangle-alert", `<span class="strong">高级功能。</span>日常设置不需要修改 YAML。错误的内容可能让 FalconView 以安全模式启动。`)}<div class="card stack" style="margin-top:16px"><p>原始配置文件 <span class="mono">/config/config.yml</span>。直接保存 YAML 后 ${FV.effTag("restart")}</p>${btn("打开 YAML 编辑器", { icon: "file-code", d: { act: "ym.open" } })}</div>`,
    workbench: () => `<div id="wb"></div>`,
  };

  const find = (r) => {
    const g = FV.settings.find((x) => x.id === r.parts[1]);
    if (!g) return null;
    if (g.id === "cameras" && FV.camById(r.parts[2])) return { g, cam: r.parts[2], x: { id: r.parts[2], title: FV.camName(r.parts[2]) } };
    return { g, x: g.sections.find((s) => s.id === r.parts[2]) || g.sections[0] };
  };
  const body = () => {
    const { x, cam } = cur;
    if (cam) {
      const all = FV.settings.flatMap((g) => g.sections);
      const c = FV.camById(cam);
      return `<p class="mono sub" style="margin-bottom:12px">${c.ip}，${c.width} x ${c.height}</p><div class="stack">${["record", "ffmpeg", "detect", "snapshots", "live", "onvif"].filter((s) => s !== "onvif" || c.ptz).map((s) => section(all.find((y) => y.id === s), cam)).join("")}</div>`;
    }
    if (x.custom) return pages[x.custom]();
    const pick = x.scope === "global" ? "" : `<div class="row wrap" style="margin-bottom:16px">${FV.select("设置范围", scopeOf(x), [...(x.scope === "both" ? [["global", "全局默认"]] : []), ...FV.cams.map((c) => [c.id, c.name])], { cls: "auto", d: { chg: "set.scope" } })}<span class="sub">${scopeOf(x) === "global" ? "应用到所有没有单独覆盖的摄像头。" : `只影响「${esc(FV.camName(scopeOf(x)))}」。`}</span></div>`;
    return `${pick}${x.before ? before[x.before]() : ""}${section(x, scopeOf(x))}`;
  };
  const paint = () => {
    const el = $("#set-body");
    if (!el || !cur) return;
    FV.paint(el, body());
    if (cur.x.custom === "workbench") FV.workbench($("#wb"));
  };
  FV.repaintSettings = paint;

  FV.views.settings = {
    title: () => {
      const c = find(FV.route);
      return c?.cam ? c.x.title : c && innerWidth < 1024 ? c.g.name : "设置";
    },
    back: () => (find(FV.route)?.cam ? "#/settings/cameras/manage" : innerWidth < 1024 && FV.route.parts[1] && "#/settings"),
    /* Groups stay on the left, the sections of a group are tabs like on every other page. */
    tools: () => {
      const c = find(FV.route);
      if (c?.cam) return `${stTag(FV.camById(c.cam))}<span class="grow"></span><a class="btn" href="#/settings/canvas/workbench?cam=${c.cam}">${ic("pentagon")}区域与遮罩</a>`;
      const g = c?.g || (innerWidth < 1024 ? null : FV.settings[0]);
      return g?.sections.length > 1 ? FV.tabs(g.name, `settings/${g.id}`, g.sections.map((x) => [x.id, x.title]), c?.x.id || g.sections[0].id) : "";
    },
    render(el, r, again) {
      const deep = !!r.parts[1];
      cur = find(r) || { g: FV.settings[0], x: FV.settings[0].sections[0] };
      if (r.q.get("scope")) scope = r.q.get("scope");
      el.innerHTML = `<div class="set ${deep ? "deep" : ""}"><nav class="set-nav" aria-label="设置分组" data-keep="setnav">${btn("搜索设置项", { icon: "search", cls: "block", d: { act: "app.search" } })}${FV.settings.map((g) => `<a class="nav-i" href="#/settings/${g.id}/${g.sections[0].id}" ${cur.g === g && (deep || innerWidth >= 1024) ? 'aria-current="page"' : ""}>${ic(g.icon, 18)}<span class="grow">${g.name}</span></a>`).join("")}</nav><div class="set-body ${cur.x.custom === "workbench" ? "" : "narrow"}" id="set-body"></div></div>`;
      FV.paintTools();
      paint();
      const f = r.q.get("f");
      if (f && !again) {
        const n = $(`[data-f="${CSS.escape(f)}"]`);
        n?.scrollIntoView({ block: "center" });
        ($("input,select,button", n || undefined) || n)?.focus({ preventScroll: true });
      }
    },
    leave: () => {
      if (drafts.size) FV.toast(`${drafts.size} 项修改尚未保存，已为你保留`, { kind: "info", action: "返回设置", run: () => FV.go(last) });
    },
  };
  let last = "settings";
  addEventListener("hashchange", () => FV.route.parts[0] === "settings" && (last = location.hash.slice(2)));
  addEventListener("hashchange", () => FV.renderSave());

  const row = (el) => {
    /* Update labels around a field without touching the control being edited. */
    const q = FV.fieldByKey[el.dataset.key];
    const fl = el.closest(".fld");
    curSec = cur.cam ? { scope: "both" } : cur.x;
    $(".n", fl).innerHTML = head(q, el.dataset.sc);
    $(".d", fl).innerHTML = descr(q, el.dataset.sc);
    curSec = null;
  };
  const typed = (el, raw) => {
    const { key, sc } = el.dataset;
    const q = FV.fieldByKey[key];
    const err = bad(q, raw);
    const v = q.type === "num" && !err ? +raw : raw;
    setField(sc, key, v);
    const d = drafts.get(did(sc, key));
    if (d) {
      d.raw = raw;
      d.err = err;
    }
    el.toggleAttribute("aria-invalid", false);
    if (err && d) {
      el.setAttribute("aria-invalid", "true");
      el.setAttribute("aria-describedby", `${fid(key)}-err`);
    }
    row(el);
    FV.renderSave();
  };
  addEventListener("beforeunload", (e) => drafts.size && e.preventDefault());

  const userForm = (title, o) => {
    const d = FV.dialog({
      title, size: "s", body: `<div class="stack">${o.name ? "" : FV.field("用户名", (id) => FV.input(id, { attr: 'autocomplete="off" autocapitalize="off"' }), { id: "uf-n", hint: "使用小写字母、数字与下划线" })}${FV.field("新密码", (id) => FV.input(id, { type: "password", attr: 'autocomplete="new-password"' }), { id: "uf-p", hint: "至少 12 个字符。演示中请勿输入真实密码。" })}${o.name ? "" : `<div class="field"><span class="lab">角色</span>${FV.select("角色", "viewer", FV.roles.map((r) => [r.id, r.label || r.name]), { id: "uf-r" })}</div>`}</div>`,
      foot: btn(o.ok, { cls: "primary", d: { ok: 1 } }),
    });
    d.addEventListener("click", (e) => {
      if (!e.target.closest("[data-ok]")) return;
      const n = $("#uf-n", d)?.value.trim();
      const bad1 = !o.name && (!/^[a-z0-9_]+$/.test(n) ? "用户名只能包含小写字母、数字与下划线" : FV.users.some((u) => u.name === n) ? "这个用户名已存在" : "");
      const bad2 = $("#uf-p", d).value.length < 12 && "密码至少需要 12 个字符";
      if (bad2) FV.setErr("uf-p", bad2);
      if (bad1) FV.setErr("uf-n", bad1);
      if (bad1 || bad2) return $(bad1 ? "#uf-n" : "#uf-p", d).focus();
      const r = $("#uf-r", d)?.value;
      d.close();
      o.run(n, r);
    });
  };

  FV.on({
    "set.scope": (el) => {
      if (cur.x.scope === "cam" && scope === "global") camScope = el.value;
      else scope = el.value;
      paint();
    },
    "set.flip": (el) => {
      const { key, sc } = el.dataset;
      setField(sc, key, !val(sc, key));
      paint();
    },
    "set.sel": (el) => {
      setField(el.dataset.sc, el.dataset.key, el.value);
      paint();
    },
    "set.tag": (el) => {
      const { key, sc, v } = el.dataset;
      const a = val(sc, key);
      setField(sc, key, a.includes(v) ? a.filter((x) => x !== v) : [...a, v]);
      paint();
    },
    "set.inp": (el) => typed(el, el.value.trim()),
    "set.slide": (el) => {
      const n = $(".input", el.parentNode);
      n.value = el.value;
      typed(n, el.value);
    },
    "set.secret": (el) => {
      const { key, sc } = el.dataset;
      const q = FV.fieldByKey[key];
      const d = FV.dialog({ title: `替换${q.label}`, size: "s", body: FV.field(q.label, (id) => FV.input(id, { type: "password", attr: 'autocomplete="off"' }), { id: "sec", hint: "保存后只显示脱敏值。演示中请勿输入真实密钥。" }), foot: btn("替换", { cls: "primary", d: { ok: 1 } }) });
      d.addEventListener("click", (e) => {
        if (!e.target.closest("[data-ok]")) return;
        const v = $("#sec", d).value;
        if (!v) return FV.setErr("sec", `请填写${q.label}`);
        setField(sc, key, `••••${v.slice(-2)}（新）`);
        d.close();
        paint();
      });
    },
    "set.reset": (el) => (resetField(el.dataset.sc, el.dataset.key), paint()),
    "set.keys": () => ((S.noKeys = !S.noKeys), paint()),
    "set.discard": async () => {
      if (!(await FV.confirm({ title: `放弃 ${drafts.size} 项修改？`, text: "未保存的修改会恢复为已保存的值。", ok: "放弃修改", danger: true }))) return;
      drafts.clear();
      FV.renderSave();
      paint();
    },
    "set.diff": () => {
      const d = FV.dialog({ title: `${drafts.size} 项未保存的修改`, body: diffHtml(), foot: btn("保存", { cls: "primary", d: { ok: 1 } }) });
      d.addEventListener("click", (e) => {
        const one = e.target.closest("[data-one]");
        if (one) {
          FV.stage(one.dataset.one, null);
          paint();
          if (drafts.size) d.set("b", diffHtml());
          else d.close();
        } else if (e.target.closest("[data-ok]")) {
          d.close();
          save();
        }
      });
    },
    "set.save": save,
    "set.reindex": async () => {
      if (await FV.confirm({ title: "重建语义搜索索引？", text: "会重新计算所有事件的向量。期间搜索结果可能不完整，其他功能不受影响。", ok: "重建索引" })) FV.toast("已开始重建索引，可在系统中查看进度");
    },
    "cam.enable": async (el) => {
      const c = FV.camById(el.dataset.cam);
      if (c.enabled && !(await FV.confirm({ title: `停用「${c.name}」？`, text: "直播、录像与检测会停止，已有录像不受影响。其他摄像头不会中断。", ok: "停用" }))) return;
      const was = { enabled: c.enabled, state: c.state };
      c.enabled = !c.enabled;
      c.state = c.enabled ? "live" : "disabled";
      paint();
      FV.toast(`${c.name}已${c.enabled ? "启用" : "停用"}，已即时生效`, { action: "撤销", run: () => (Object.assign(c, was), FV.refresh()) });
    },
    "cam.menu": (el) => {
      const c = FV.camById(el.dataset.cam);
      FV.menu(el, [
        { label: "摄像头设置", icon: "settings", run: () => FV.go(`settings/cameras/${c.id}`) },
        { label: "区域与遮罩", icon: "pentagon", run: () => FV.go(`settings/canvas/workbench?cam=${c.id}`) },
        { label: "克隆摄像头", icon: "copy", run: () => FV.nameDlg("克隆摄像头", "新摄像头名称", `${c.name} 副本`, "克隆", (v) => {
          const id = `cam_${Date.now().toString(36)}`;
          FV.addCam({ ...c, id, name: v, state: "connecting", since: undefined, active: undefined, scene: c.id });
          FV.cfg.clone(c.id, id);
          FV.refresh();
          FV.toast(`${v}已添加，其他摄像头没有中断`, { action: "填写流地址", run: () => FV.go(`settings/cameras/${id}`) });
        }) },
        { label: "删除摄像头", icon: "trash-2", run: async () => {
          if (!(await FV.confirm({ title: `删除「${c.name}」？`, text: "它的设置、区域与遮罩会被删除，且无法恢复。已有录像按保留策略到期后清理。", ok: "删除", danger: true }))) return;
          FV.cams.splice(FV.cams.indexOf(c), 1);
          FV.L.order = FV.L.order.filter((x) => x !== c.id);
          FV.refresh();
          FV.toast(`${c.name}已删除，已即时生效`);
        } },
      ], { end: true });
    },
    "pf.use": (el) => {
      S.profile = el.dataset.id;
      FV.persist();
      FV.refresh();
      FV.toast(`已切换到「${FV.profiles.find((p) => p.id === S.profile).name}」，已即时生效`);
    },
    "pf.rm": (el) => {
      const p = FV.profiles.find((x) => x.id === el.dataset.id);
      const i = +el.dataset.v;
      const o = p.over[i];
      FV.stage(`pf|${p.id}|${o[0]}|${o[1]}`, { label: `${p.name}：${o[2]}`, path: `cameras.${o[0]}.profiles.${p.id}.${o[1]}`, from: o[3], to: "（移除覆盖）", eff: "now", cam: o[0], apply: () => (p.over = p.over.filter((x) => x !== o)), undo: () => p.over.splice(i, 0, o) });
      FV.toast("已加入未保存的修改", { kind: "info" });
    },
    "pf.add": (el) => {
      const p = FV.profiles.find((x) => x.id === el.dataset.id);
      const keys = ["detect.enabled", "record.enabled", "snapshots.enabled", "notifications.enabled"];
      const d = FV.dialog({ title: `为「${p.name}」添加覆盖`, size: "s", body: `<div class="stack"><div class="field"><span class="lab">摄像头</span>${FV.select("摄像头", "front_door", FV.cams.map((c) => [c.id, c.name]), { id: "pa-c" })}</div><div class="field"><span class="lab">设置项</span>${FV.select("设置项", keys[0], keys.map((k) => [k, FV.fieldByKey[k].label]), { id: "pa-k" })}</div><div class="field"><span class="lab">值</span>${FV.select("值", "开", [["开", "开"], ["关", "关"]], { id: "pa-v" })}</div></div>`, foot: btn("添加覆盖", { cls: "primary", d: { ok: 1 } }) });
      d.addEventListener("click", (e) => {
        if (!e.target.closest("[data-ok]")) return;
        const [c, k, v] = ["#pa-c", "#pa-k", "#pa-v"].map((s) => $(s, d).value);
        const o = [c, k, FV.fieldByKey[k].label, v];
        FV.stage(`pf|${p.id}|${c}|${k}`, { label: `${p.name}：${o[2]}`, path: `cameras.${c}.profiles.${p.id}.${k}`, from: "（无覆盖）", to: v, eff: "now", cam: c, apply: () => p.over.push(o), undo: () => (p.over = p.over.filter((x) => x !== o)) });
        d.close();
      });
    },
    "pf.new": () => FV.nameDlg("新建场景模式", "名称", "", "新建", (v) => (FV.profiles.push({ id: `p${Date.now()}`, name: v, icon: "layers", over: [] }), FV.refresh(), FV.toast(`「${v}」已新建，已即时生效`))),
    "us.add": () => userForm("添加用户", { ok: "添加用户", run: (n, r) => (FV.users.push({ name: n, role: r }), paint(), FV.toast(`用户 ${n} 已添加，已即时生效`)) }),
    "us.role": (el) => {
      FV.users.find((u) => u.name === el.dataset.id).role = el.value;
      FV.toast(`${el.dataset.id} 的角色已更新，已即时生效`);
    },
    "us.menu": (el) => {
      const n = el.dataset.id;
      FV.menu(el, [
        { label: "重设密码", icon: "key-round", run: () => userForm(`重设 ${n} 的密码`, { name: n, ok: "重设密码", run: () => FV.toast(`${n} 的密码已重设`) }) },
        { label: "删除用户", icon: "trash-2", disabled: n === "linxiao", hint: n === "linxiao" ? "不能删除当前登录的用户" : "", run: async () => {
          if (!(await FV.confirm({ title: `删除用户 ${n}？`, text: "这个用户会立即退出登录，且无法恢复。", ok: "删除", danger: true }))) return;
          FV.users = FV.users.filter((u) => u.name !== n);
          paint();
          FV.toast(`用户 ${n} 已删除`);
        } },
      ], { end: true });
    },
    "ro.edit": (el) => {
      const r = FV.roles.find((x) => x.id === el.dataset.id);
      let dirty = false;
      const d = FV.dialog({
        title: r ? `编辑角色 ${r.label || r.name}` : "新建角色", dirty: () => dirty,
        body: `<div class="stack">${r ? "" : FV.field("角色标识", (id) => FV.input(id, { ph: "garden_helper", attr: 'autocapitalize="off" spellcheck="false"' }), { id: "rr-n", hint: "写入 auth.roles，使用小写字母、数字与下划线" })}<fieldset><legend class="strong" style="margin-bottom:8px">可以查看的摄像头</legend><div class="split" style="gap:8px 16px">${FV.cams.map((c) => FV.check(c.name, r?.cams.includes(c.id), { value: c.id })).join("")}</div><div class="err" id="rr-e" role="alert" hidden></div></fieldset>${FV.note("", "info", "这个角色可以使用授权摄像头的监看、回放、事件与自己的浏览器推送，看不到设置与系统。")}</div>`,
        foot: `${r ? btn("删除角色", { icon: "trash-2", cls: "ghost", d: { del: 1 } }) : ""}<span class="grow"></span>${btn(r ? "保存角色" : "新建角色", { cls: "primary", d: { ok: 1 } })}`,
      });
      d.addEventListener("input", () => (dirty = true));
      d.addEventListener("click", async (e) => {
        if (e.target.closest("[data-del]")) {
          const n = FV.users.filter((u) => u.role === r.id).length;
          if (!(await FV.confirm({ title: `删除角色 ${r.name}？`, text: `${n ? `${n} 个用户会改为 viewer。` : ""}删除后无法恢复。`, ok: "删除", danger: true }))) return;
          FV.users.forEach((u) => u.role === r.id && (u.role = "viewer"));
          FV.roles = FV.roles.filter((x) => x !== r);
        } else if (e.target.closest("[data-ok]")) {
          const n = r?.id || $("#rr-n", d).value.trim();
          const cams = FV.$$("input[type=checkbox]:checked", d).map((i) => i.value);
          if (!r && !/^[a-z0-9_]+$/.test(n)) return FV.setErr("rr-n", "角色标识只能包含小写字母、数字与下划线"), $("#rr-n", d).focus();
          if (!cams.length) {
            $("#rr-e", d).hidden = false;
            $("#rr-e", d).innerHTML = `${ic("circle-alert")}至少选择一路摄像头`;
            return;
          }
          if (r) r.cams = cams;
          else FV.roles.push({ id: n, name: n, cams, desc: "自定义角色" });
        } else return;
        dirty = false;
        d.close();
        paint();
        FV.toast("角色已更新，已即时生效");
      });
    },
    "g2.edit": (el) => {
      const c = el.dataset.cam;
      FV.nameDlg(`编辑流 ${c}`, "流地址", val(c, "ffmpeg.inputs.0.path"), "应用", (v) => {
        if (bad({ type: "url" }, v)) return FV.toast(bad({ type: "url" }, v), { kind: "error" });
        setField(c, "ffmpeg.inputs.0.path", v);
        paint();
      });
    },
    "g2.add": () => FV.toast("通过「添加摄像头」向导新增时会自动创建 go2rtc 流", { kind: "info", action: "打开向导", run: () => FV.run("wizard.open") }),
    "rg.cam": (el) => ((gridCam = el.value), paint()),
    "rg.reset": async () => {
      if (await FV.confirm({ title: `重置「${FV.camName(gridCam)}」的网格？`, text: "会清除已学习的位置数据，之后重新积累，且无法恢复。", ok: "重置", danger: true })) FV.toast("网格已重置，已即时生效");
    },
    "ms.run": async () => {
      sync = { run: true, pct: 0 };
      while (sync.pct < 100) {
        sync.pct = Math.min(100, sync.pct + 10);
        if (cur?.x.custom === "media") paint();
        await FV.wait(160);
      }
      sync.run = false;
      paint();
    },
    "ms.clean": async () => {
      if (!(await FV.confirm({ title: "删除 12 个孤立文件？", text: "删除后无法恢复。", ok: "删除", danger: true }))) return;
      sync.done = true;
      paint();
      FV.toast("已删除 12 个孤立文件");
    },
    "ym.open": () => {
      const src = yaml();
      let ta;
      const d = FV.dialog({ title: "原始 YAML", size: "l", dirty: () => ta && ta.value !== src, body: `<div class="stack">${FV.note("attention", "triangle-alert", "保存 YAML 后需要重启，期间所有摄像头会中断。")}<div class="card flush">${FV.yamlEditor(src, "ym")}</div><div id="ym-m" role="alert"></div></div>`, foot: `${btn("只保存", { d: { sv: 0 } })}${btn("保存并重启", { cls: "primary", d: { sv: 1 } })}`, onOpen: (dd) => FV.bindYaml((ta = $("#ym", dd))) });
      d.addEventListener("click", (e) => {
        const b = e.target.closest("[data-sv]");
        if (!b) return;
        const line = ta.value.split("\n").findIndex((l) => /\t/.test(l) || (l.trim() && !/^\s*(#|- |[\w"{}.]+\s*:)/.test(l)));
        if (line >= 0) return ($("#ym-m", d).innerHTML = FV.note("danger", "circle-alert", `<span class="mono">第 ${line + 1} 行</span> 不是有效的 YAML，请检查冒号与缩进。`));
        if (ta.value === src) return d.close();
        S.pending.push({ path: "config.yml", label: "原始 YAML", from: "上一次保存的内容", to: "新的内容" });
        FV.persist();
        const go = b.dataset.sv === "1";
        ta = null;
        d.close();
        FV.refresh();
        if (go) FV.run("app.restart");
        else FV.toast("已保存，重启后生效", { kind: "attention" });
      });
    },
  });
  const yaml = () => `mqtt:
  host: 192.168.1.10
  user: falconview
  password: "{FRIGATE_MQTT_PASSWORD}"
database:
  engine: ${S.engine === "pg" ? 'postgresql\n  url: "{FRIGATE_DB_URL}"\n  pool:\n    hnsw_ef_search: 128' : "sqlite\n  sqlite:\n    cache_size_mb: 128"}
detectors:
  rknn:
    type: rknn
record:
  enabled: true
  continuous:
    days: ${cfg.get("global", "record.continuous.days")}
cameras:
${FV.cams.slice(0, 4).map((c) => `  ${c.id}:\n    ffmpeg:\n      inputs:\n        - path: ${cfg.get(c.id, "ffmpeg.inputs.0.path")}\n          roles:\n            - record\n        - path: ${cfg.get(c.id, "ffmpeg.inputs.1.path")}\n          roles:\n            - detect`).join("\n")}
`;

  FV.addCam = (c) => {
    FV.cams.push(c);
    FV.L.order.push(c.id);
    FV.initCam(c);
    setTimeout(() => {
      c.state = "live";
      FV.refresh();
    }, 4000);
  };
})();
