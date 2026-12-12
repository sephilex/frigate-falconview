/* Live: one wall of cameras with two states, live and recorded. A single camera
   is the same wall with one tile. js/playback.js owns the shared clock and dock. */
(() => {
  const FV = window.FV;
  const { $, $$, esc, ic, btn, S } = FV;
  const PB = () => FV.PB;

  const CAP = { auto: 99, 1: 1, "2x2": 4, "1+5": 6, "3x3": 9, "4x4": 16 };
  const LAYOUTS = [["auto", "全部画面", "自动排满屏幕"], ["1", "1 路"], ["2x2", "2x2"], ["1+5", "1+5", "一张主图加五张小图"], ["3x3", "3x3"], ["4x4", "4x4"]];
  const L = (FV.L = {
    mode: "live", solo: null, group: "all", layout: "auto", big: new Set(["front_door"]), bird: false,
    every: 0, left: 0, page: 0, insp: innerWidth >= 1280, tab: "events", order: FV.cams.map((c) => c.id),
    presets: [{ name: "门口与车道", group: "outdoor", layout: "auto", big: ["driveway"] }, { name: "工作时间", group: "work", layout: "auto", big: ["reception"] }],
  });
  let timer;
  let idleT;

  const groupOf = (id) => FV.groups.find((x) => x.id === id) || FV.groups[0];
  const myGroups = () => FV.groups.filter((g) => !g.cams || g.cams.some(FV.canSee));
  const cams = () => {
    const g = groupOf(L.group);
    const mine = FV.myCams();
    return L.order.map((id) => mine.find((c) => c.id === id)).filter((c) => c && (!g.cams || g.cams.includes(c.id)));
  };
  const pages = () => (L.solo || L.bird ? 1 : Math.max(1, Math.ceil(cams().length / CAP[L.layout])));
  const onWall = () => {
    if (L.solo) return [FV.camById(L.solo)];
    L.page = FV.clamp(L.page, 0, pages() - 1);
    return cams().slice(L.page * CAP[L.layout], (L.page + 1) * CAP[L.layout]);
  };
  /* Saved sizes may name cameras outside this page; only shown ones count. */
  const isBig = (id, list) => list.length > 1 && L.big.has(id);
  const rec = () => L.mode === "rec";
  const mins = (c) => Math.max(1, Math.floor((FV.now() - c.since) / 60));
  const activity = (c) => FV.liveEvents(c.id)[0];
  const streamName = (c) => (c.quality === "main" ? "主码流" : c.quality === "sub" ? "子码流" : c.auto || "子码流");

  FV.statusText = (c) => {
    if (S.offline) return "画面已停住，与服务器断开";
    return { live: "实时", connecting: "连接中", reconnecting: "重连中", offline: `离线 ${c.since ? mins(c) : 0} 分钟`, disabled: "已停用" }[c.state];
  };

  const ctl = (act, label, icon, q, o = {}) =>
    `<button type="button" class="ctl ${o.cls || ""}" data-act="${act}" ${q} aria-label="${esc(o.aria || label)}" ${o.txt ? "" : `data-tip="${esc(label)}"`} ${o.attr || ""}>${icon ? ic(icon, o.txt ? 14 : 18) : ""}${o.txt ? esc(label) : ""}</button>`;
  const wallCtl = (c, q, big) =>
    `${ctl("live.big", big ? "还原大小" : "放大到 2x2", big ? "minimize" : "expand", q, { attr: `aria-pressed="${!!big}"` })}${ctl("live.more", "更多操作", "ellipsis", q, { aria: `${c.name}的更多操作`, attr: 'aria-haspopup="menu"' })}`;
  const vt = (id) => `style="view-transition-name:cam-${id.replace(/\W/g, "_")}"`;

  /* One live tile. The open button covers the picture, controls sit above it. */
  FV.tile = (c, o = {}) => {
    const st = S.offline && c.state === "live" ? "stale" : c.state;
    const act = st === "live" ? (o.act !== undefined ? o.act : activity(c)) : null;
    const live = st === "live";
    const old = c.state === "live" ? FV.now() : c.since;
    const canvas = {
      live: `<canvas class="scene" data-scene="${c.id}" data-live="1"></canvas>`,
      stale: `<canvas class="scene" data-scene="${c.id}" data-ts="${old}"></canvas>`,
      connecting: o.noSnap ? `<div class="skel" style="position:absolute;inset:0;border-radius:0"></div>` : `<canvas class="scene" data-scene="${c.id}" data-ts="${FV.now() - 40}"></canvas>`,
      reconnecting: `<canvas class="scene" data-scene="${c.id}" data-ts="${old}"></canvas>`,
      offline: `<canvas class="scene" data-scene="${c.id}" data-ts="${old}"></canvas>`,
      disabled: "",
    }[st];
    const q = `data-cam="${c.id}"`;
    const mid = {
      stale: `${ic("wifi-off", 20)}<span class="strong">连接已断开</span><span class="mono">画面停留于 ${FV.hms(old)}</span>`,
      reconnecting: `${ic("refresh-cw", 20)}<span class="strong">重连中</span><span class="mono wide-t">画面停留于 ${FV.hms(old || 0)}</span>`,
      offline: `${ic("unplug", 20)}<span class="strong">离线 ${c.since ? mins(c) : 0} 分钟</span><span class="mono wide-t">画面停留于 ${FV.hms(old || 0)}</span>${FV.admin() ? `<button type="button" class="ctl txt" data-act="live.diag" ${q}>查看诊断</button>` : ""}`,
      disabled: `${ic("video-off", 20)}<span class="strong">摄像头已停用</span>${FV.admin() ? `<button type="button" class="btn sm" data-act="live.enable" ${q}>启用</button>` : ""}`,
    }[st];
    const warn = live && c.reason ? `<span class="t-ic" data-tip="${esc(c.reason)}" tabindex="0" role="img" aria-label="${esc(c.reason)}">${ic("triangle-alert")}</span>` : "";
    const label = act ? `，${act.sev === "alert" ? "告警" : "检测"}：${FV.labels[act.label][0]}` : "";
    const wall = !o.demo && !o.solo;
    return `<div class="tile ${st} ${act ? act.sev : ""} ${o.big ? "big" : ""} ${o.cls || ""}" ${q} ${o.demo ? "" : vt(c.id)}>
      ${canvas}
      ${mid ? `<div class="t-mid">${mid}</div>` : ""}
      <button type="button" class="t-open" data-act="live.open" ${q} aria-label="${esc(c.name)}，${esc(FV.statusText(c))}${label}"></button>
      ${live || wall ? `<div class="t-ctl">
        ${live ? `${ctl("live.mute", c.sound ? "静音" : "打开声音", c.sound ? "volume-2" : "volume-x", q)}${ctl("live.snap", "保存快照", "camera", q, { cls: "w480" })}${o.solo ? ctl("live.pip", "画中画", "picture-in-picture-2", q) : ""}${ctl("live.proto", c.proto, c.protoMode === "auto" ? "" : "lock", q, { txt: 1, cls: "txt w480", aria: `直播协议：${c.proto}`, attr: 'aria-haspopup="menu"' })}${ctl("live.quality", streamName(c), c.quality === "auto" ? "" : "lock", q, { txt: 1, cls: "txt w480", aria: `清晰度：${streamName(c)}`, attr: 'aria-haspopup="menu"' })}<span class="grow"></span>` : ""}
        ${wall ? wallCtl(c, q, o.big) : ctl("live.full", "全屏", "maximize", q)}
      </div>` : ""}
      <div class="t-pill">${live ? `<i class="t-dot"></i>` : ""}<span class="t-name trunc">${esc(c.name)}</span>${live && !act ? `<span class="w480">实时</span>` : ""}${act ? `<span class="t-act ${act.sev}">${ic(act.sev === "alert" ? "bell-ring" : FV.labels[act.label][1], 14)}<span class="w240">${act.sev === "alert" ? "有" : ""}${FV.labels[act.label][0]}</span></span>` : ""}${st === "connecting" ? "<span>连接中</span>" : ""}${warn}</div>
      ${o.solo && live && c.sw.recordings ? `<div class="rec"><i class="t-dot"></i>录制中</div>` : ""}
    </div>`;
  };

  /* One recorded tile. Its picture, outline and labels follow the shared clock. */
  const recTile = (c, o) => {
    const q = `data-cam="${c.id}"`;
    const anchor = o.demo ? o.anchor : !o.solo && PB().anchor === c.id;
    return `<div class="tile rec-t ${o.big ? "big" : ""} ${anchor ? "anchor" : ""} ${o.solo ? "solo" : ""} ${o.cls || ""}" ${q} ${o.demo ? "" : vt(c.id)}>
      <canvas class="scene" ${o.demo ? `data-scene="${c.id}" data-ts="${o.ts}"` : `data-pb="${c.id}"`} aria-hidden="true" ${o.gap ? "hidden" : ""}></canvas>
      <div class="none" ${o.gap ? "" : "hidden"}>${ic("film", 20)}<span>此时段无录像</span></div>
      <button type="button" class="t-open" data-act="live.open" ${q} aria-label="${esc(c.name)}，录像${anchor ? "，已锚定" : ""}${o.solo ? "，点按播放或暂停" : ""}"></button>
      ${o.solo ? `<div class="ms-draw" id="ms-draw" hidden aria-label="在画面上拖动框选区域"></div>` : ""}
      <div class="t-ctl">${o.solo ? "" : ctl("live.anchor", anchor ? "取消锚定" : "锚定，事件跳转只跟随这一路", "crosshair", q, { attr: `aria-pressed="${anchor}"` })}${ctl("live.snap", "保存快照", "camera", q, { cls: o.solo ? "" : "w480" })}${o.solo ? ctl("live.pip", "画中画", "picture-in-picture-2", q) : ""}<span class="grow"></span>${o.solo ? ctl("live.full", "全屏", "maximize", q) : wallCtl(c, q, o.big)}</div>
      <div class="t-pill">${anchor ? ic("crosshair", 14) : ""}<span class="t-name trunc">${esc(c.name)}</span><span data-ev-label class="t-act"></span><span class="low-t">预览</span></div>
    </div>`;
  };

  FV.recTile = recTile;

  const birdseye = (list) => {
    const on = list.filter((c) => c.state === "live").slice(0, 6);
    return `<div class="bird" role="img" aria-label="Birdseye 总览，自动拼接有活动的画面">${on.map((c) => `<div><canvas class="scene" data-scene="${c.id}" data-live="1" data-plain></canvas></div>`).join("")}<div class="t-pill"><i class="t-dot"></i><span class="t-name">Birdseye</span><span>实时</span></div></div>`;
  };

  /* Wall packing: the same first-free-spot rule as CSS "row dense", so the row
     count is known before layout and the tiles can be as large as possible. */
  const rowsFor = (spans, cols) => {
    const used = new Set();
    let rows = 0;
    for (const want of spans) {
      const s = Math.min(want, cols);
      for (let i = 0; ; i++) {
        const x = i % cols;
        const y = Math.floor(i / cols);
        if (x + s > cols) continue;
        const cells = Array.from({ length: s * s }, (_, k) => `${x + (k % s)},${y + Math.floor(k / s)}`);
        if (cells.some((k) => used.has(k))) continue;
        cells.forEach((k) => used.add(k));
        rows = Math.max(rows, y + s);
        break;
      }
    }
    return rows;
  };
  const isFull = () => !!document.fullscreenElement || !!$("#wallbox.fs");
  const MIN = 200;
  const fit = () => {
    const box = $("#wall");
    const w = box && $(".wall", box);
    if (!w) return;
    const gap = isFull() ? 2 : 6;
    const W = box.clientWidth;
    const H = box.clientHeight;
    const spans = $$(".tile", w).map((t) => (t.classList.contains("big") ? 2 : 1));
    let best = { tw: 0, cols: 1 };
    const widest = Math.max(...spans);
    for (let cols = widest; cols <= 8; cols++) {
      const rows = rowsFor(spans, cols);
      const tw = Math.min((W - gap * (cols - 1)) / cols, (((H - gap * (rows - 1)) / rows) * 16) / 9);
      if (tw > best.tw) best = { tw, cols };
    }
    /* Too small to read: keep a usable size and let the wall scroll. */
    if (spans.length > 1 && best.tw < MIN) {
      const cols = Math.max(1, Math.floor((W + gap) / (MIN + gap)));
      best = { cols, tw: (W - gap * (cols - 1)) / cols };
    }
    w.style.setProperty("--cols", best.cols);
    w.style.setProperty("--tw", `${Math.floor(best.tw * 100) / 100}px`);
    w.style.setProperty("--gap", `${gap}px`);
    w.classList.toggle("one-col", best.cols < 2);
    pickStreams();
  };

  /* Pick main or sub stream from the pixels each tile really uses. */
  const pickStreams = () =>
    $$(".wall .tile").forEach((t) => {
      const c = FV.camById(t.dataset.cam);
      c.auto = t.clientWidth * Math.min(2, devicePixelRatio) > 1000 ? "主码流" : "子码流";
      const b = $('[data-act="live.quality"]', t);
      if (b && c.quality === "auto") b.textContent = c.auto;
    });

  /* Toolbar: rendered into the page header, and again inside fullscreen. */
  const modeSeg = () => FV.seg("画面状态", "live.mode", L.mode, [["live", "直播", "radio"], ["rec", "录像", "history"]]);
  const tools = () => {
    if (!FV.myCams().length) return `<span class="grow"></span>`;
    const n = pages();
    return `
    ${L.solo ? "" : FV.select("摄像头分组", L.group, myGroups().map((g) => [g.id, g.name]), { cls: "auto", d: { chg: "live.group" } })}
    ${modeSeg()}
    ${L.solo && cams().length > 1 ? `<div class="cap-g glass">${btn("上一路摄像头", { icon: "chevron-left", only: true, cls: "ghost", tip: "上一路摄像头（[）", d: { act: "live.other", v: -1 } })}${btn("下一路摄像头", { icon: "chevron-right", only: true, cls: "ghost", tip: "下一路摄像头（]）", d: { act: "live.other", v: 1 } })}</div>` : ""}
    ${n > 1 ? `<div class="cap-g glass pager">${btn("上一页", { icon: "chevron-left", only: true, cls: "ghost", d: { act: "live.page", v: -1 } })}<span class="mono">${L.page + 1} / ${n}</span>${btn("下一页", { icon: "chevron-right", only: true, cls: "ghost", d: { act: "live.page", v: 1 } })}</div>` : ""}
    ${L.every && !L.solo ? `<span class="mono" id="rot-left" aria-hidden="true"></span>` : ""}
    <span class="grow"></span>
    <div class="cap-g glass">
      ${L.solo ? "" : btn("布局", { icon: "layout-grid", only: true, cls: "ghost", d: { act: "live.layout" }, attr: 'aria-haspopup="menu"' })}
      ${L.solo ? "" : btn("整理摄像头", { icon: "sliders-horizontal", only: true, cls: "ghost", d: { act: "live.arrange" } })}
      ${btn("全屏墙", { icon: "maximize", only: true, cls: "ghost", tip: L.solo ? "全屏（F）" : "全屏墙（F）", d: { act: "live.wall" } })}
      ${btn("事件面板", { icon: "list-video", only: true, cls: "ghost", tip: "事件面板（E）", pressed: L.insp, d: { act: "live.insp" } })}
    </div>`;
  };

  /* Controls tab beside a single camera */
  const presets = { driveway: ["车道入口", "停车位", "大门"], backyard: ["草坪", "围栏", "露台"] };
  const ctlNames = { detect: "检测", recordings: "录像", snapshots: "快照", notifications: "通知" };
  FV.soloControls = (id) => {
    const c = FV.camById(id);
    const live = c.state === "live" && !S.offline;
    const d = { cam: id };
    return `<div class="insp-c">
      ${c.reason ? FV.note("", "triangle-alert", esc(c.reason)) : ""}
      ${c.talk ? `<section class="stack s"><h3>双向语音</h3><button type="button" class="btn lg block ${c.talking ? "primary" : ""}" data-act="live.talk" data-cam="${id}" aria-pressed="${!!c.talking}" ${live ? "" : "disabled"}>${ic(c.talking ? "mic" : "mic-off")}${c.talking ? "正在讲话，点按结束" : "点按开始讲话"}</button><p class="sub cap">需要 WebRTC 与 HTTPS。原型不会请求麦克风权限。</p></section>` : ""}
      ${c.ptz ? `<section class="stack s"><h3>云台控制</h3>
        <div class="ptz" role="group" aria-label="云台方向">
          ${[["up", "arrow-up", "向上"], ["left", "arrow-left", "向左"], ["stop", "house", "回到原位"], ["right", "arrow-right", "向右"], ["down", "arrow-down", "向下"]].map(([k, i, t]) => `<button type="button" class="btn icon p-${k}" data-act="live.ptz" data-v="${k}" data-cam="${id}" aria-label="${t}" ${live ? "" : "disabled"}>${ic(i, 20)}</button>`).join("")}
        </div>
        <div class="row" style="justify-content:center">${btn("缩小", { icon: "zoom-out", d: { act: "live.ptz", v: "out", ...d }, disabled: !live })}${btn("放大", { icon: "zoom-in", d: { act: "live.ptz", v: "in", ...d }, disabled: !live })}</div>
        <div class="row wrap">${(presets[id] || []).map((p, i) => `<button type="button" class="chip" data-act="live.preset" data-v="${i}" data-cam="${id}" ${live ? "" : "disabled"}>${p}</button>`).join("")}</div></section>` : ""}
      ${FV.admin() ? `<section class="stack s"><h3>即时开关</h3><p class="sub cap">点按后立即提交，不需要保存。</p>${Object.entries(ctlNames).map(([k, t]) => `<div class="row"><span class="grow">${FV.sw(t, c.sw[k], { d: { act: "live.switch", v: k, ...d }, disabled: c.state === "disabled" })}</span><span class="cap sub" id="sw-${k}" role="status"></span></div>`).join("")}</section>` : ""}
      ${!c.talk && !c.ptz && !FV.admin() ? `<p class="sub">这路摄像头没有可用的控制。</p>` : ""}
    </div>`;
  };

  const paintWall = () => {
    const box = $("#wall");
    if (!box) return;
    if (!FV.myCams().length) {
      FV.paint(box, FV.empty("cctv", "还没有摄像头", "添加后即可在这里查看实时画面。", FV.admin() ? btn("添加摄像头", { cls: "primary", icon: "plus", d: { act: "wizard.open" } }) : "", 2));
      return;
    }
    const list = onWall();
    if (L.bird && !rec() && !L.solo) FV.paint(box, birdseye(cams()));
    else if (!list.length) FV.paint(box, FV.empty("cctv", "这个分组没有摄像头", "换一个分组，或在「整理摄像头」中加入。", "", 2));
    else
      FV.paint(box, `<div class="wall">${list.map((c) => {
        const o = { solo: !!L.solo, big: isBig(c.id, list), cls: L.solo ? "solo" : "" };
        return rec() ? recTile(c, o) : FV.tile(c, o);
      }).join("")}</div>`);
    fit();
    const cv = L.solo && !rec() && $(".tile canvas", box);
    if (cv) {
      const c = FV.camById(L.solo);
      cv.view = c.view ||= { x: 0, y: 0, z: 1 };
      FV.Scene.redraw(cv);
    }
    if (rec()) PB().attach();
  };
  const paint = () => {
    const b = $("#wallbox");
    if (!b) return;
    const any = !!FV.myCams().length;
    b.classList.toggle("insp-on", L.insp && any);
    b.classList.toggle("is-rec", rec());
    b.classList.toggle("is-solo", !!L.solo);
    FV.paintTools();
    FV.paint($("#fs-bar"), `${modeSeg()}<div class="cap-g glass">${btn("事件面板", { icon: "list-video", only: true, cls: "ghost", pressed: L.insp, d: { act: "live.insp" } })}${btn("退出全屏", { icon: "minimize", only: true, cls: "ghost", d: { act: "live.wall" } })}</div>`);
    PB().scope(onWall().map((c) => c.id), !!L.solo);
    PB().paintDock($("#dock"), any ? L.mode : "none");
    PB().paintInsp($("#insp"));
    paintWall();
  };
  const draw = (morph) => (morph ? FV.morph(paint) : paint());
  FV.redrawWall = () => $("#wallbox") && paint();
  FV.redrawTiles = paintWall;

  /* Switch between live and recorded. Without a time, recording opens a little before now. */
  FV.setMode = (mode, t, o = {}) => {
    if (o.cam && !L.solo && !onWall().some((c) => c.id === o.cam)) {
      /* Show a group and page that hold the camera. */
      if (!cams().some((c) => c.id === o.cam)) L.group = "all";
      L.page = Math.floor(cams().findIndex((c) => c.id === o.cam) / CAP[L.layout]);
      L.mode = null;
    }
    const same = L.mode === mode;
    L.mode = mode;
    if (mode === "rec") {
      L.bird = false;
      PB().open(t ?? FV.now() - 60, o.play);
    } else PB().stop();
    if (!same) draw();
    else if (mode === "rec") PB().seek(PB().t);
    if (o.cam) PB().flash(o.cam);
  };

  /* Pointer drag swaps two tiles. Nothing moves until the drop, so the wall stays calm. */
  const swap = (a, b) => {
    const o = L.order;
    const i = o.indexOf(a);
    const j = o.indexOf(b);
    if (i < 0 || j < 0 || i === j) return;
    [o[i], o[j]] = [o[j], o[i]];
    draw(true);
    FV.say(`${FV.camName(a)}已与${FV.camName(b)}交换位置`);
  };
  let dragged = false;
  const bindDrag = (box) =>
    box.addEventListener("pointerdown", (e) => {
      const from = e.target.closest(".t-open")?.closest(".tile");
      dragged = false;
      if (!from || L.solo || e.button) return;
      const [x0, y0] = [e.clientX, e.clientY];
      let tag;
      let over;
      let armed = e.pointerType === "mouse";
      const hold = setTimeout(() => (armed = true), 350);
      const move = (m) => {
        const far = Math.hypot(m.clientX - x0, m.clientY - y0) > 8;
        if (!tag && far && !armed) return end();
        if (!tag && !far) return;
        if (!tag) {
          dragged = true;
          from.classList.add("drag");
          tag = document.createElement("div");
          tag.className = "drag-tag glass";
          tag.textContent = FV.camName(from.dataset.cam);
          $("#wallbox").append(tag);
        }
        tag.style.transform = `translate(${m.clientX + 12}px, ${m.clientY + 12}px)`;
        const t = document.elementFromPoint(m.clientX, m.clientY)?.closest("#wall .tile");
        if (t !== over) {
          over?.classList.remove("over");
          over = t !== from ? t : null;
          over?.classList.add("over");
        }
      };
      const end = (u) => {
        clearTimeout(hold);
        removeEventListener("pointermove", move);
        removeEventListener("pointerup", end);
        removeEventListener("pointercancel", end);
        from.classList.remove("drag");
        over?.classList.remove("over");
        tag?.remove();
        if (over && u?.type === "pointerup") swap(from.dataset.cam, over.dataset.cam);
        /* Outlive the click that follows a drag, then allow opening tiles again. */
        setTimeout(() => (dragged = false), 0);
      };
      addEventListener("pointermove", move);
      addEventListener("pointerup", end);
      addEventListener("pointercancel", end);
    });

  const tick = () => {
    PB().tick();
    /* Live tiles repaint only when a camera changes state or activity. */
    const sig = rec() ? "rec" : onWall().map((c) => c.id + c.state + (activity(c)?.sev || "") + (c.state === "offline" ? mins(c) : "")).join();
    if (sig !== tick.sig) {
      const first = !tick.sig;
      tick.sig = sig;
      if (!first && !rec() && !dragged && !$("#wall").contains(document.activeElement)) paintWall();
    }
    if (!L.every || L.solo || L.bird) return;
    const n = $("#rot-left");
    if (document.hidden || PB().play || $("dialog[open]") || $("#wall:hover") || $(".menu:popover-open")) {
      if (n) n.textContent = "轮巡已暂停";
      return;
    }
    if (--L.left <= 0) {
      L.left = L.every;
      if (pages() > 1) L.page = (L.page + 1) % pages();
      else {
        const gs = myGroups();
        L.group = gs[(gs.findIndex((g) => g.id === L.group) + 1) % gs.length].id;
      }
      draw();
    }
    if ($("#rot-left")) $("#rot-left").textContent = `${L.left} 秒后切换`;
  };

  const wallRo = new ResizeObserver(() => fit());
  FV.views.live = {
    title: () => (L.solo ? FV.camName(L.solo) : "实时"),
    back: () => L.solo && "#/live",
    tools,
    render(el, r, again) {
      const id = r.parts[1] && FV.camById(r.parts[1]) ? r.parts[1] : null;
      const q = r.q;
      const was = L.solo;
      L.solo = id;
      tick.sig = "";
      if (q.get("group")) L.group = groupOf(q.get("group")).id;
      if (CAP[q.get("layout")]) L.layout = q.get("layout");
      if (q.has("big")) L.big = new Set(q.get("big").split(",").filter(Boolean));
      if (q.get("anchor") && FV.canSee(q.get("anchor"))) {
        PB().anchor = q.get("anchor");
        if (!cams().some((c) => c.id === PB().anchor)) L.group = "all";
        L.page = Math.floor(Math.max(0, cams().findIndex((c) => c.id === PB().anchor)) / CAP[L.layout]);
      }
      if (q.get("t")) {
        L.mode = "rec";
        PB().open(+q.get("t"), q.has("play"));
      }
      if ([...q].length) {
        history.replaceState(null, "", `#/live${id ? `/${id}` : ""}`);
        FV.route.q = new URLSearchParams();
      }
      FV.chrome();
      const fresh = !$("#wallbox");
      if (fresh) {
        el.innerHTML = `<div id="wallbox" tabindex="-1" class="lv"><div id="fs-bar"></div><div id="wall"></div><aside id="insp" class="insp" aria-label="事件面板"></aside><div id="dock"></div></div>`;
        bindDrag($("#wall"));
        wallRo.observe($("#wall"));
      }
      draw(!fresh && !again && was !== id);
      if (fresh) $(".wall")?.classList.add("enter");
      clearInterval(timer);
      timer = setInterval(tick, 1000);
    },
    leave: () => {
      clearInterval(timer);
      wallRo.disconnect();
      PB().unmount();
    },
    retheme: () => PB().retheme(),
  };

  /* Touch: the first tap on a 240px or wider tile shows its controls. */
  let shown;
  const reveal = (t) => {
    shown?.classList.remove("show");
    shown = t;
    t?.classList.add("show");
    clearTimeout(reveal.t);
    if (t) reveal.t = setTimeout(() => reveal(null), 3000);
  };
  let lastPointer = "mouse";
  addEventListener("pointerdown", (e) => (lastPointer = e.pointerType), true);
  document.addEventListener("fullscreenchange", () => {
    clearTimeout(idleT);
    if (document.fullscreenElement) $("#wallbox")?.classList.remove("fs");
    $("#wallbox")?.classList.remove("idle");
    $("#wallbox")?.wake?.();
    if ([null, $("#wallbox")].includes(document.fullscreenElement)) fullPanel(!!document.fullscreenElement);
    fit();
  });

  FV.snap = (cv, name) => {
    cv?.toBlob((b) => {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(b);
      a.download = `${name}_示例.png`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 5000);
      FV.toast("快照已保存到这台设备");
    });
  };
  FV.full = (el) => {
    if (document.fullscreenElement) return document.exitFullscreen();
    if (!el.requestFullscreen) return FV.toast("这个浏览器不支持网页全屏", { kind: "info" });
    const opener = document.activeElement;
    el.requestFullscreen().then(
      () => {
        if (!el.contains(document.activeElement)) $(".t-open", el)?.focus({ preventScroll: true });
        el.addEventListener("fullscreenchange", () => document.fullscreenElement || FV.focus(opener), { once: true });
      },
      () => FV.toast("当前环境不允许进入全屏", { kind: "info" }),
    );
  };

  /* Immediate switches roll back when the backend rejects the change. */
  const applySwitch = async (el) => {
    const c = FV.camById(el.dataset.cam);
    const k = el.dataset.v;
    const want = !c.sw[k];
    const st = () => $(`#sw-${k}`);
    el.setAttribute("aria-checked", want);
    el.disabled = true;
    st().textContent = "正在应用";
    await FV.wait(650);
    const bad = c.state === "offline";
    if (!bad) c.sw[k] = want;
    if (!st()) return;
    FV.redrawWall();
    if (bad) {
      st().textContent = "未更改";
      FV.toast(`${ctlNames[k]}未更改：${c.name}处于离线状态，没有响应`, { kind: "error" });
    } else {
      st().textContent = "已即时生效";
      setTimeout(() => st() && (st().textContent = ""), 4000);
    }
  };

  const PROTO = { WebRTC: "延迟最低，支持双向语音", MSE: "兼容性好，画质稳定", JSMpeg: "用于网络受限时，画质较低且无声音" };
  const tap = (c) => {
    clearInterval(c.pt);
    const from = { ...c.view };
    const t0 = performance.now();
    c.pt = setInterval(() => {
      const k = FV.calm() ? 1 : Math.min(1, (performance.now() - t0) / 420);
      const e = 1 - Math.pow(1 - k, 3);
      for (const a of ["x", "y", "z"]) c.view[a] = from[a] + (c.to[a] - from[a]) * e;
      const cv = $("#wall .tile canvas");
      if (cv) FV.Scene.redraw(cv);
      if (k === 1) clearInterval(c.pt);
    }, 40);
  };
  const leaveFs = () => {
    $("#wallbox")?.classList.remove("fs", "idle");
    fullPanel(false);
  };
  /* The wall gets the whole screen: the panel closes on the way in and returns on the way out. */
  let panelWas = null;
  const fullPanel = (on) => {
    if (on && panelWas === null) [panelWas, L.insp] = [L.insp, false];
    else if (!on && panelWas !== null) [L.insp, panelWas] = [panelWas, null];
    paint();
    /* The toolbar is out of reach in fullscreen: keep the focus inside the wall, and
       hand it back afterwards. The wall itself takes it, so Space still plays. */
    const at = document.activeElement;
    if (on) $("#wallbox").focus({ preventScroll: true });
    else if (at === document.body || at === $("#wallbox") || at.closest("#fs-bar")) $('#tools [data-act="live.wall"]')?.focus({ preventScroll: true });
  };
  const wakeBind = (b) => {
    if (b.wake) return;
    b.wake = () => {
      b.classList.remove("idle");
      clearTimeout(idleT);
      idleT = setTimeout(() => isFull() && !$(".menu:popover-open") && !document.activeElement?.matches("#fs-bar :focus-visible, #dock :focus-visible") && b.classList.add("idle"), 3000);
    };
    ["pointermove", "pointerdown", "keydown"].forEach((t) => b.addEventListener(t, b.wake));
  };
  const applyPreset = (p) => {
    Object.assign(L, { group: p.group, layout: p.layout, big: new Set(p.big), bird: false, page: 0 });
    draw(true);
  };
  const shareLink = () => {
    const q = new URLSearchParams({ group: L.group, layout: L.layout, big: [...L.big].join(",") });
    if (rec()) {
      q.set("t", Math.floor(PB().t));
      if (PB().anchor) q.set("anchor", PB().anchor);
    }
    return `${location.href.split("#")[0]}#/live?${q}`;
  };

  /* Order and names in one place. Writing the order to the server affects everyone. */
  const arrange = () => {
    let order = [...L.order].filter(FV.canSee);
    const names = Object.fromEntries(order.map((id) => [id, FV.camName(id)]));
    const before = JSON.stringify([order, names]);
    let sync = false;
    const body = () => `<p class="sub">调整顺序${FV.admin() ? "与名称" : ""}。顺序默认只保存在这台设备。</p><ol class="list arr">${order.map((id, i) => `<li class="li"><span class="mono sub">${i + 1}</span>${FV.admin() ? `<input class="input" data-name="${id}" id="arr-${id}" aria-label="${esc(FV.camName(id))}的显示名称" value="${esc(names[id])}">` : `<span class="grow">${esc(names[id])}</span>`}${btn(`${names[id]}上移`, { icon: "arrow-up", only: true, tip: "上移", cls: "ghost", disabled: !i, d: { mv: -1, cam: id } })}${btn(`${names[id]}下移`, { icon: "arrow-down", only: true, tip: "下移", cls: "ghost", disabled: i === order.length - 1, d: { mv: 1, cam: id } })}</li>`).join("")}</ol>${FV.admin() ? FV.check("同时写回服务器，所有人都会看到这个顺序", sync, { d: { sync: 1 } }) : ""}`;
    const d = FV.dialog({
      title: "整理摄像头", body: body(), dirty: () => JSON.stringify([order, names]) !== before,
      foot: `${btn("取消", { d: { x: 1 } })}${btn("保存", { cls: "primary", d: { ok: 1 } })}`,
    });
    d.addEventListener("input", (e) => {
      if (e.target.dataset.name) names[e.target.dataset.name] = e.target.value;
      if (e.target.dataset.sync) sync = e.target.checked;
    });
    d.addEventListener("click", (e) => {
      const b = e.target.closest("[data-mv]");
      if (b) {
        const i = order.indexOf(b.dataset.cam);
        const j = i + +b.dataset.mv;
        [order[i], order[j]] = [order[j], order[i]];
        d.set("b", body());
        $(`[data-cam="${b.dataset.cam}"][data-mv="${b.dataset.mv}"]:not(:disabled), [data-cam="${b.dataset.cam}"]:not(:disabled)`, d)?.focus();
      }
      if (!e.target.closest("[data-ok]")) return;
      const empty = order.find((id) => !names[id].trim());
      if (empty) return FV.toast("摄像头名称不能为空", { kind: "error" });
      order.forEach((id) => (FV.camById(id).name = names[id].trim()));
      L.order = [...order, ...L.order.filter((id) => !order.includes(id))];
      d.close();
      FV.refresh();
      FV.toast(sync ? "已保存，并写回服务器" : "已保存到这台设备");
    });
  };

  const toggleBig = (id) => {
    if (L.big.has(id)) L.big.delete(id);
    else L.big.add(id);
    draw(true);
  };
  const anchorTo = (id) => {
    PB().setAnchor(PB().anchor === id ? "" : id);
    paint();
  };
  FV.on({
    "live.open": (el) => {
      if (dragged) return (dragged = false);
      const t = el.closest(".tile");
      if (t.classList.contains("demo")) return reveal(t);
      if (L.solo) return rec() ? FV.run("pb.play") : reveal(t);
      if (lastPointer !== "mouse" && t.clientWidth >= 240 && shown !== t) return reveal(t);
      FV.go(`live/${el.dataset.cam}`);
    },
    "live.mode": (el) => FV.setMode(el.dataset.v),
    "live.insp": () => ((L.insp = !L.insp), paint()),
    "live.group": (el) => ((L.group = el.value), (L.page = 0), draw(true)),
    "live.layout": (el) => FV.menu(el, [
      { head: "每页画面" },
      ...LAYOUTS.map(([v, t, hint]) => ({ label: t, hint, checked: !L.bird && L.layout === v, run: () => {
        Object.assign(L, { layout: v, bird: false, page: 0 });
        if (v === "1+5") L.big = new Set([cams()[0]?.id]);
        else if (v !== "auto") L.big.clear();
        draw(true);
      } })),
      { label: "Birdseye", hint: "自动拼接有活动的画面", checked: L.bird, run: () => {
        L.bird = true;
        if (rec()) FV.setMode("live");
        else draw();
      } },
      { head: "轮巡" },
      ...[[0, "关闭"], [10, "每 10 秒"], [30, "每 30 秒"], [60, "每 1 分钟"]].map(([v, t]) => ({ label: t, checked: L.every === v, run: () => ((L.every = L.left = v), draw()) })),
      { head: "预设" },
      ...L.presets.map((p) => ({ label: p.name, icon: "layers", run: () => applyPreset(p) })),
      { label: "存为预设", icon: "save", run: () => FV.nameDlg("存为预设", "预设名称", "", "保存", (v) => (L.presets.push({ name: v, group: L.group, layout: L.layout, big: [...L.big] }), FV.toast("预设已保存到这台设备"))) },
      { label: "复制这面墙的链接", icon: "link", hint: "包含分组、布局与录像时刻", run: async () => {
        try {
          await navigator.clipboard.writeText(shareLink());
          FV.toast("链接已复制");
        } catch {
          FV.dialog({ title: "这面墙的链接", body: `<input class="input mono" readonly aria-label="链接" value="${esc(shareLink())}">` });
        }
      } },
    ], { end: true }),
    "live.arrange": arrange,
    /* Same state and moment, next camera in the wall's order. */
    "live.other": (el) => {
      const l = cams().map((c) => c.id);
      if (L.solo) FV.go(`live/${l[(l.indexOf(L.solo) + +el.dataset.v + l.length) % l.length]}`);
    },
    "live.page": (el) => ((L.page = (L.page + +el.dataset.v + pages()) % pages()), (L.left = L.every), draw()),
    "live.big": (el) => toggleBig(el.dataset.cam),
    "live.anchor": (el) => anchorTo(el.dataset.cam),
    "live.more": (el) => {
      const id = el.dataset.cam;
      const list = cams().map((c) => c.id);
      const i = list.indexOf(id);
      FV.menu(el, [
        { label: "打开单路", icon: "video", run: () => FV.go(`live/${id}`) },
        { label: L.big.has(id) ? "还原大小" : "放大到 2x2", icon: L.big.has(id) ? "minimize" : "expand", run: () => toggleBig(id) },
        ...(rec() ? [{ label: PB().anchor === id ? "取消锚定" : "锚定这一路", icon: "crosshair", run: () => anchorTo(id) }] : []),
        { label: "在画面中搜索运动", icon: "scan-search", run: () => (FV.go(`live/${id}?t=${Math.floor(rec() ? PB().t : FV.now() - 60)}`), setTimeout(() => FV.run("pb.ms"), 350)) },
        { head: "位置" },
        { label: "移到前面", icon: "arrow-left", disabled: !i, run: () => swap(id, list[i - 1]) },
        { label: "移到后面", icon: "arrow-right", disabled: i === list.length - 1, run: () => swap(id, list[i + 1]) },
      ], { end: true });
    },
    "live.wall": async () => {
      const b = $("#wallbox");
      if (document.fullscreenElement) return document.exitFullscreen();
      if (b.classList.contains("fs")) return leaveFs();
      wakeBind(b);
      /* Embedded pages may not be allowed real fullscreen: fill the window instead. */
      await Promise.race([b.requestFullscreen?.().catch(() => {}), FV.wait(400)]);
      if (document.fullscreenElement) return;
      b.classList.add("fs");
      fullPanel(true);
      b.wake();
    },
    "live.mute": (el) => {
      const c = FV.camById(el.dataset.cam);
      if (c.proto === "JSMpeg" && !c.sound) return FV.toast("JSMpeg 没有声音。切换到 WebRTC 或 MSE 后可以收听。", { kind: "info" });
      c.sound = !c.sound;
      paintWall();
    },
    "live.snap": (el) => FV.snap($("canvas", el.closest(".tile")), FV.camName(el.dataset.cam)),
    "live.full": (el) => FV.full(el.closest(".tile")),
    "live.proto": (el) => {
      const c = FV.camById(el.dataset.cam);
      const set = (p, mode) => () => {
        c.proto = p;
        c.protoMode = mode;
        c.reason = mode === "auto" && c.id === "side_gate" ? "网络受限，已切换到 JSMpeg" : "";
        if (mode === "auto") c.proto = c.id === "side_gate" ? "JSMpeg" : "WebRTC";
        FV.redrawWall();
      };
      FV.menu(el, [{ head: "直播协议" }, { label: "自动", hint: "根据网络情况选择", checked: c.protoMode === "auto", run: set("WebRTC", "auto") }, ...Object.entries(PROTO).map(([p, h]) => ({ label: p, hint: h, checked: c.protoMode !== "auto" && c.proto === p, run: set(p, "fixed") }))]);
    },
    "live.quality": (el) => {
      const c = FV.camById(el.dataset.cam);
      FV.menu(el, [{ head: "清晰度" }, ...[["auto", "自动", "根据画面大小选择"], ["main", "主码流", `${c.width} x ${c.height}`], ["sub", "子码流", c.det.replace("x", " x ")]].map(([v, t, h]) => ({ label: t, hint: h, checked: c.quality === v, run: () => ((c.quality = v), FV.redrawWall()) }))]);
    },
    "live.diag": () => FV.go("system/cameras"),
    "live.enable": async (el) => {
      const c = FV.camById(el.dataset.cam);
      c.state = "connecting";
      c.enabled = true;
      FV.redrawWall();
      await FV.wait(1600);
      c.state = "live";
      FV.redrawWall();
      FV.toast(`${c.name}已启用，已即时生效`);
    },
    "live.talk": (el) => {
      const c = FV.camById(el.dataset.cam);
      c.talking = !c.talking;
      FV.redrawWall();
    },
    "live.switch": applySwitch,
    "live.ptz": (el) => {
      const c = FV.camById(el.dataset.cam);
      const v = { ...(c.to || { x: 0, y: 0, z: 1.25 }) };
      const k = el.dataset.v;
      if (k === "stop") Object.assign(v, { x: 0, y: 0, z: 1 });
      else if (k === "in" || k === "out") v.z = FV.clamp(v.z * (k === "in" ? 1.25 : 0.8), 1, 3);
      else {
        v.z = Math.max(v.z, 1.25);
        v.x = FV.clamp(v.x + ({ left: -0.35, right: 0.35 }[k] || 0), -1, 1);
        v.y = FV.clamp(v.y + ({ up: -0.35, down: 0.35 }[k] || 0), -1, 1);
      }
      c.to = v;
      tap(c);
    },
    "live.preset": (el) => {
      const c = FV.camById(el.dataset.cam);
      c.to = [{ x: 0.6, y: -0.7, z: 2 }, { x: -0.2, y: 0.8, z: 1.7 }, { x: 0.3, y: -0.4, z: 1.4 }][el.dataset.v];
      tap(c);
      FV.say(`正在转到预置位 ${el.textContent}`);
    },
    "live.pip": (el) => FV.pip($("canvas", el.closest(".tile"))),
  });
  FV.pip = async (cv) => {
    try {
      const v = document.createElement("video");
      v.muted = true;
      v.srcObject = cv.captureStream(8);
      await v.play();
      await v.requestPictureInPicture();
    } catch {
      FV.toast("当前环境不支持画中画，可以改用全屏", { kind: "info" });
    }
  };

  /* Single-key shortcuts while the wall is shown. */
  addEventListener("keydown", (e) => {
    if (!$("#wallbox") || S.noKeys || e.ctrlKey || e.metaKey || e.altKey || $("dialog[open]") || $(".menu:popover-open")) return;
    if (/^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName) && e.target.type !== "checkbox") return;
    const k = e.key.toLowerCase();
    if (k === "escape" && $("#wallbox.fs")) leaveFs();
    else if (L.solo && (k === "[" || k === "]")) FV.run("live.other", { dataset: { v: k === "]" ? 1 : -1 } });
    else if (k === "e") FV.run("live.insp");
    else if (k === "f") FV.run("live.wall");
    else if (k === "v") FV.setMode(rec() ? "live" : "rec");
    else if (!rec() || !PB().key(e)) return;
    e.preventDefault();
  });
})();
