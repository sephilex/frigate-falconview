/* Event desk: a list, a player and the details of one event side by side, so a batch
   of events can be handled from the keyboard. Review shows the stream of alerts and
   detections in it; search results and cross-camera traces reuse it with their own list. */
(() => {
  const FV = window.FV;
  const { $, $$, esc, ic, btn, S } = FV;

  const PAGE = 60;
  const PAD = 3; /* Seconds shown before and after the event. */
  const READ_AFTER = 2; /* Seconds of playback before an event counts as seen. */
  const RATES = [0.5, 1, 2, 4];
  const TIMES = { today: "今天", y: "昨天", d3: "最近 3 天", d7: "最近 7 天" };
  const R = {
    sev: "alert", cam: "", zone: "", label: "", time: "today", seen: "new", old: false,
    ids: [], top: [], pins: [], n: PAGE, cur: null, t: 0, play: false, rate: 1, boxes: true, next: true,
    watched: 0, keep: null, pick: false, sel: new Set(), last: null,
  };
  S.unseen ||= new Set();
  const seen = (FV.seen = (e) => !S.unseen.has(e.id) && (e.seen || S.seen.has(e.id)));
  FV.setSeen = (ids, on) =>
    ids.forEach((id) => {
      S[on ? "seen" : "unseen"].add(id);
      S[on ? "unseen" : "seen"].delete(id);
    });

  /* Another page's list, or null for review itself:
     ids(), head(), empty(), meta(id), sep(previous, id). */
  let src = null;
  let kept = null;

  const ev = () => R.cur && FV.findEvent(R.cur);
  const from = (e) => e.start - PAD;
  const to = (e) => Math.min(e.end + PAD, FV.now());
  const running = (e) => e.end > FV.now();
  const order = () => [...R.top, ...R.ids];

  /* Filters. The list is a snapshot: reading or pinning an event never makes
     rows jump while someone works through them. */
  const range = () => {
    const n = FV.now();
    return { today: [FV.today, n], y: [FV.addDays(FV.today, -1), FV.today], d3: [FV.addDays(FV.today, -2), n], d7: [FV.addDays(FV.today, -6), n] }[R.time];
  };
  const matching = (sev) => {
    const [a, b] = range();
    return FV.eventsIn(R.cam ? [R.cam] : FV.myCams().map((c) => c.id), a, b).filter(
      (e) => e.sev === sev && (!R.label || e.label === R.label) && (!R.zone || e.zone === R.zone) && (R.seen === "all" || (R.seen === "new") === !seen(e)),
    );
  };
  const snapshot = () => {
    if (src) {
      R.top = [];
      R.ids = src.ids().filter((id) => FV.findEvent(id) && !S.deleted.has(id));
      return settle();
    }
    R.pins = R.pins.filter((id) => FV.findEvent(id) && !S.deleted.has(id));
    R.top = R.pins.filter((id) => FV.canSee(FV.findEvent(id).cam));
    const l = matching(R.sev).filter((e) => !R.top.includes(e.id));
    R.ids = (R.old ? l : l.reverse()).map((e) => e.id);
    settle();
  };
  const settle = () => {
    R.sel.clear();
    if (!order().includes(R.cur)) load(R.ids[0] || R.top[0] || null);
    const i = R.ids.indexOf(R.cur);
    R.n = i < PAGE ? PAGE : i + PAGE; /* The current event is always among the rendered rows. */
  };
  const extra = () => [R.cam, R.zone, R.label].filter(Boolean).length + (R.old ? 1 : 0);

  /* Steps of the object's life, from the timeline endpoint in the real product. */
  const steps = (e) => {
    const len = e.end - e.start;
    const name = FV.labels[e.label][0];
    const l = [[0, "eye", `检测到${name}`], [Math.min(0.15, 9 / len), "map-pin", `进入${e.zone}`]];
    if (e.sub) l.push([Math.min(0.3, 14 / len), "scan-face", `识别为${e.sub}`]);
    if (e.plate) l.push([Math.min(0.3, 12 / len), "captions", `识别到车牌 ${e.plate}`]);
    if (len > 40 || e.label === "package") l.push([0.45, "pause", `${name}静止`]);
    if (len > 40 && e.label !== "package") l.push([0.7, "activity", `${name}重新移动`]);
    if (!running(e)) l.push([1, "log-out", `${name}离开画面`]);
    return l.map(([k, icon, text]) => ({ ts: e.start + len * k, icon, text })).filter((s) => s.ts <= FV.now());
  };

  const load = (id, play) => {
    R.cur = id;
    const e = ev();
    R.t = e ? (play ? from(e) : e.start + Math.min(2, (e.end - e.start) / 2)) : 0;
    R.play = !!(play && e);
    R.watched = 0;
    R.keep = null;
  };
  const select = (id, play = true) => {
    const was = document.activeElement?.closest?.(".rv-i");
    const i = order().indexOf(id);
    if (i - R.top.length >= R.n) R.n = i - R.top.length + PAGE;
    const grown = !$(`.rv-i[data-id="${CSS.escape(id)}"]`);
    load(id, play);
    if (grown) list();
    else mark();
    player();
    info();
    const n = $(`.rv-i[data-id="${CSS.escape(id)}"]`);
    n?.scrollIntoView({ block: "nearest" });
    if (was) n?.focus({ preventScroll: true });
    const e = ev();
    FV.say(`${FV.labelOf(e)}，${FV.camName(e.cam)}，${FV.hms(e.start)}${seen(e) ? "，已读" : "，未读"}`);
  };
  const go = (d) => {
    const l = order();
    const id = l[l.indexOf(R.cur) + d];
    if (id) return select(id), true;
    FV.toast(d > 0 ? "已经是最后一条" : "已经是第一条", { kind: "info" });
  };

  /* List */
  const rowName = (e, o) => [FV.labelOf(e), FV.camName(e.cam), e.zone, `${FV.dayStart(e.start) === FV.today ? "" : `${FV.cnDate(e.start, false)} `}${FV.hms(e.start)}`, running(e) ? "进行中" : `时长 ${FV.dur(e.end - e.start)}`, o.found ? "" : o.un ? "未读" : "已读", o.pin ? "已置顶" : "", o.note || ""].filter(Boolean).join("，");
  FV.evRow = (e, o) => `<button type="button" class="ie rv-i ${o.un || o.found ? "new" : ""}" data-act="rv.row" data-id="${e.id}" aria-label="${esc(rowName(e, o))}" ${o.on ? 'aria-current="true"' : ""} ${o.pick ? `aria-pressed="${!!o.picked}"` : ""} tabindex="${o.on || o.pick ? 0 : -1}">
      ${o.pick ? `<span class="rv-ck">${ic("check", 14)}</span>` : ""}<span class="thumb"><canvas class="scene" data-scene="${e.cam}" data-ev="${e.id}" data-plain data-lazy></canvas><span class="dur">${running(e) ? "进行中" : FV.dur(e.end - e.start)}</span></span>
      <span class="ie-b"><span class="row" style="gap:6px">${o.found ? "" : `<i class="dot" aria-hidden="true"></i>`}<span class="ttl trunc">${esc(FV.labelOf(e))}</span>${o.pin ? ic("pin", 14) : ""}</span><span class="sub trunc">${esc(FV.camName(e.cam))}，${esc(e.zone)}</span><span class="row" style="gap:8px"><span class="mono">${o.found && FV.dayStart(e.start) !== FV.today ? `${FV.md(e.start)} ` : ""}${FV.hms(e.start)}</span>${o.meta || ""}</span></span></button>`;
  const row = (id) => {
    const e = FV.findEvent(id);
    return FV.evRow(e, { on: R.cur === id, un: !src && !seen(e), found: !!src, pick: R.pick, picked: R.sel.has(id), pin: R.pins.includes(id), meta: src?.meta?.(id), note: src?.note?.(id) });
  };
  const listHtml = () => {
    let d = null;
    const rows = R.ids.slice(0, R.n).map((id) => {
      const ds = FV.dayStart(FV.findEvent(id).start);
      if (src) return (src.sep?.(R.ids[R.ids.indexOf(id) - 1], id) || "") + row(id);
      const sep = ds !== d ? `<h2 class="rv-day">${ds === FV.today ? "今天" : FV.cnDate(ds)}</h2>` : "";
      d = ds;
      return sep + row(id);
    });
    const empty = R.ids.length ? "" : src ? src.empty() : extra() - (R.old ? 1 : 0) || R.seen === "old"
      ? FV.empty("filter", "没有符合条件的事件", `${TIMES[R.time]}内没有匹配当前筛选的${R.sev === "alert" ? "告警" : "检测"}。`, btn("清除筛选", { d: { act: "rv.clear" } }), 2)
      : FV.empty("check-check", "没有待查看的事件", "新的告警与检测会出现在这里。", R.seen === "new" ? btn("查看全部", { d: { act: "rv.showAll" } }) : "", 2);
    return `${src?.head ? `<header class="rv-head">${src.head()}</header>` : ""}<div class="rv-l" data-keep="rv">${R.top.length ? `<h2 class="rv-day">置顶</h2>${R.top.map(row).join("")}` : ""}${rows.join("")}${empty}${R.ids.length > R.n ? `<div class="row" style="justify-content:center;padding:12px">${btn(`显示更多（还有 ${R.ids.length - R.n} 个）`, { cls: "sm", d: { act: "rv.more" } })}</div>` : ""}</div>
    ${R.pick ? `<div class="rv-batch" role="region" aria-label="批量操作"><span class="grow strong">已选 ${R.sel.size} 个</span>${btn("全选", { cls: "sm link", d: { act: "rv.selAll" } })}${btn("标为已读", { icon: "check-check", only: true, cls: "ghost", disabled: !R.sel.size, d: { act: "rv.seen" } })}${btn("导出", { icon: "download", only: true, cls: "ghost", disabled: !R.sel.size, d: { act: "rv.export" } })}${FV.admin() ? btn("删除", { icon: "trash-2", only: true, cls: "ghost", disabled: !R.sel.size, d: { act: "rv.del" } }) : ""}</div>` : ""}`;
  };
  const list = () => FV.paint($("#rv-list"), listHtml());
  /* Update the rows in place: selection and read state change often. */
  const mark = () =>
    $$(".rv-i").forEach((n) => {
      const on = n.dataset.id === R.cur;
      on ? n.setAttribute("aria-current", "true") : n.removeAttribute("aria-current");
      if (!R.pick) n.tabIndex = on ? 0 : -1;
      n.classList.toggle("new", !!src || !seen(FV.findEvent(n.dataset.id)));
    });

  /* Player */
  const ctl = (act, label, icon, o = {}) => btn(label, { icon, only: true, cls: `ghost ${o.cls || ""}`, pressed: o.pressed, tip: o.tip, d: { act, v: o.v } });
  const playerHtml = () => {
    const e = ev();
    if (!e) return `<div class="rv-none">${FV.empty("history", "没有选中的事件", "从左侧选择一条，即可在这里播放。", "", 2)}</div>`;
    const a = from(e);
    const len = to(e) - a;
    const pc = (t) => `${FV.clamp(((t - a) / len) * 100, 0, 100)}%`;
    return `<div class="rv-stage" id="rv-stage"><div class="frame"><canvas class="scene" id="rv-cv" aria-hidden="true"></canvas><div class="none" hidden>${ic("film", 24)}<span>此时段无录像</span></div><button type="button" class="t-open" data-act="rv.play" aria-label="${esc(FV.camName(e.cam))}的录像，点按播放或暂停"></button><div class="t-pill"><span class="t-name">${esc(FV.camName(e.cam))}</span><span class="mono" id="rv-clock"></span></div></div></div>
    <div class="rv-bar">
      <div class="rv-track" style="--a:${pc(e.start)};--b:${pc(Math.min(e.end, to(e)))}"><i class="span"></i>${steps(e).map((s) => `<i class="st" style="left:${pc(s.ts)}"></i>`).join("")}<input type="range" id="rv-seek" min="${a}" max="${to(e)}" step="0.1" value="${R.t}" aria-label="播放进度" data-inp="rv.seek"></div>
      <div class="row wrap" style="gap:4px 8px">
        <div class="cap-g tr-g">${ctl("rv.step", "上一条", "chevron-up", { v: -1, tip: "上一条（上方向键）" })}${btn(R.play ? "暂停" : "播放", { icon: R.play ? "pause" : "play", only: true, cls: "primary", tip: `${R.play ? "暂停" : "播放"}（空格）`, d: { act: "rv.play" } })}${ctl("rv.step", "下一条", "chevron-down", { v: 1, tip: "下一条（下方向键）" })}${btn(`${R.rate}x`, { cls: "ghost rate", d: { act: "rv.rate" }, attr: 'aria-haspopup="menu" aria-label="播放倍速"' })}</div>
        <span class="mono" id="rv-time"></span><span class="grow"></span>
        ${FV.sw("连播", R.next, { d: { act: "rv.next" } })}
        ${ctl("rv.boxes", "显示检测框", "scan-search", { pressed: R.boxes })}${ctl("rv.snap", "保存快照", "camera")}${ctl("rv.full", "全屏", "maximize", { tip: "全屏（F）" })}
      </div>
    </div>`;
  };
  const player = () => {
    FV.paint($("#rv-play"), playerHtml());
    const cv = $("#rv-cv");
    if (cv) ro.observe(cv);
    frame();
  };
  const frame = () => {
    const e = ev();
    const cv = $("#rv-cv");
    if (!e || !cv) return;
    const ok = FV.recordedAt(e.cam, Math.min(R.t, FV.now() - 0.5));
    $(".none", cv.parentNode).hidden = ok;
    cv.hidden = !ok;
    if (ok) FV.Scene.draw(cv, e.cam, { ts: R.t, boxes: R.boxes });
    const seek = $("#rv-seek");
    seek.value = R.t;
    seek.style.setProperty("--p", `${((R.t - from(e)) / (to(e) - from(e))) * 100}%`);
    seek.setAttribute("aria-valuetext", `${FV.hms(R.t)}，共 ${FV.dur(to(e) - from(e))}`);
    $("#rv-clock").textContent = FV.hms(R.t);
    $("#rv-time").textContent = `${FV.dur(R.t - from(e))} / ${FV.dur(to(e) - from(e))}`;
    const now = steps(e).filter((s) => s.ts <= R.t + 0.05).length - 1;
    $$(".rv-step").forEach((n, i) => (i === now ? n.setAttribute("aria-current", "step") : n.removeAttribute("aria-current")));
  };
  const ro = new ResizeObserver(() => frame());

  /* Details */
  const infoHtml = () => {
    const e = ev();
    if (!e) return "";
    const pin = R.pins.includes(e.id);
    const un = !src && !seen(e);
    return `<header class="stack s">
        <div class="row"><h2 class="grow trunc">${esc(FV.labelOf(e))}</h2>${src ? "" : ctl("rv.read", un ? "标为已读" : "标为未读", un ? "circle" : "circle-check", { tip: `${un ? "标为已读" : "标为未读"}（R）` })}${ctl("rv.pin", pin ? "取消置顶" : "置顶", "pin", { pressed: pin, tip: `${pin ? "取消置顶" : "置顶"}（P）` })}${btn("更多操作", { icon: "ellipsis", only: true, cls: "ghost", d: { act: "rv.menu" }, attr: 'aria-haspopup="menu"' })}</div>
        <div class="chips"><span class="tag ${e.sev === "alert" ? "alert" : "info"}">${e.sev === "alert" ? ic("bell", 12) + "告警" : ic("scan-search", 12) + "检测"}</span>${src ? "" : un ? `<span class="tag accent">未读</span>` : `<span class="tag">已读</span>`}${running(e) ? `<span class="tag">进行中</span>` : ""}</div>
        <p>${esc(e.desc)}。</p></header>
      <div class="stack s">${btn("在时间轴中查看", { icon: "history", cls: "primary block", d: { act: "rv.line" } })}${btn("查看其他机位", { icon: "layout-grid", cls: "block", tip: "在实时墙上同步查看同一时刻", d: { act: "rv.wall" } })}
        <div class="row">${btn("查找相似", { icon: "image", cls: "grow", d: { act: "rv.like" } })}${btn("跨镜追踪", { icon: "route", cls: "grow", d: { act: "rv.trace" } })}</div></div>
      <dl class="kv"><dt>摄像头</dt><dd>${esc(FV.camName(e.cam))}</dd><dt>区域</dt><dd>${esc(e.zone)}</dd><dt>开始时间</dt><dd class="mono">${FV.md(e.start)} ${FV.hms(e.start)}</dd><dt>时长</dt><dd class="mono">${running(e) ? "进行中" : FV.dur(e.end - e.start)}</dd><dt>置信度</dt><dd class="mono">${Math.round(e.score * 100)}%</dd></dl>
      <section class="stack s"><h3>生命周期</h3><ol class="rv-steps">${steps(e).map((s) => `<li><button type="button" class="rv-step" data-act="rv.at" data-v="${s.ts}">${ic(s.icon)}<span class="grow">${esc(s.text)}</span><span class="mono">${FV.hms(s.ts)}</span></button></li>`).join("")}</ol></section>`;
  };
  const info = () => {
    FV.paint($("#rv-info"), infoHtml());
    frame();
  };

  const tools = () => {
    const cnt = (s) => matching(s).length;
    return `${FV.seg("严重级别", "rv.sev", R.sev, [["alert", `告警 ${cnt("alert")}`, "bell"], ["detection", `检测 ${cnt("detection")}`, "scan-search"]])}
      ${FV.select("时间", R.time, Object.entries(TIMES), { cls: "auto", d: { chg: "rv.f", v: "time" } })}
      ${FV.select("已读状态", R.seen, [["new", "未读"], ["old", "已读"], ["all", "全部"]], { cls: "auto", d: { chg: "rv.f", v: "seen" } })}
      ${btn(extra() ? `筛选 ${extra()}` : "筛选", { icon: "filter", cls: "ghost", pressed: extra() ? true : undefined, d: { act: "rv.filter" }, attr: 'aria-haspopup="dialog"' })}
      <span class="grow"></span>
      <div class="cap-g glass">${btn(R.pick ? "退出多选" : "多选", { icon: "square-check-big", only: true, cls: "ghost", pressed: R.pick, d: { act: "rv.mode" } })}${btn("全部标为已读", { icon: "check-check", only: true, cls: "ghost", disabled: !R.ids.some((id) => !seen(FV.findEvent(id))), d: { act: "rv.all" } })}</div>`;
  };
  const all = () => {
    if (!$("#rv-list")) return;
    FV.chrome();
    list();
    player();
    info();
    $(".rv-i[aria-current]")?.scrollIntoView({ block: "nearest" });
  };
  const refilter = () => (snapshot(), all());

  const setRead = (id, on) => {
    FV.setSeen([id], on);
    mark();
    info();
    FV.chrome();
  };

  /* Playback clock */
  let raf = 0;
  let prev = 0;
  const loop = (now) => {
    raf = requestAnimationFrame(loop);
    const dt = Math.min(0.5, (now - prev) / 1000);
    if (dt < 1 / 24) return;
    prev = now;
    const e = ev();
    if (!R.play || !e || document.hidden || $("dialog[open]")) return;
    R.t = Math.min(R.t + dt * R.rate, to(e));
    R.watched += dt;
    if (!src && R.watched >= READ_AFTER && !seen(e) && R.keep !== e.id) setRead(e.id, true);
    if (R.t >= to(e)) {
      const l = order();
      if (R.next && l[l.indexOf(R.cur) + 1]) return go(1);
      R.play = false;
      player();
    } else frame();
  };

  FV.views.review = {
    title: "回放",
    tools,
    render(el, r, again) {
      const id = r.q.get("id");
      const e = id && FV.findEvent(id);
      if (id) {
        history.replaceState(null, "", "#/review");
        FV.route.q = new URLSearchParams();
      }
      if (e && FV.canSee(e.cam) && !S.deleted.has(id)) {
        /* A link must always find its event, whatever was filtered before. */
        const n = Math.round((FV.today - FV.dayStart(e.start)) / 86400);
        Object.assign(R, { sev: e.sev, cam: "", zone: "", label: "", seen: "all", time: n < 1 ? "today" : n === 1 ? "y" : n < 3 ? "d3" : "d7", cur: id });
      } else if (id) FV.toast("这个事件已不存在，可能已按保留策略清理", { kind: "info" });
      src = null;
      if (kept && !e) load(kept);
      kept = null;
      if (e) load(id);
      mount(el);
      if (e && !again) select(id, true);
    },
    leave() {
      kept = R.cur;
      leave();
    },
  };
  const mount = (el) => {
    if (!$("#rv-list", el)) {
      el.innerHTML = `<div class="rv"><section id="rv-list" class="rv-list" aria-label="事件列表"></section><section id="rv-play" class="rv-play" aria-label="播放器"></section><aside id="rv-info" class="rv-info" aria-label="事件详情"></aside></div>`;
      $("#rv-play").addEventListener("pointerup", (x) => x.target.id === "rv-seek" && x.target.blur());
    }
    snapshot();
    all();
    cancelAnimationFrame(raf);
    prev = performance.now();
    raf = requestAnimationFrame(loop);
  };
  function leave() {
    cancelAnimationFrame(raf);
    ro.disconnect();
    src = null;
    R.play = false;
    R.pick = false;
    R.sel.clear();
  }
  /* For search and trace. Without a wanted event the first one is selected, paused. */
  FV.desk = {
    open(el, o, want) {
      src = o;
      R.play = false;
      load(want || null);
      mount(el);
      if (want && R.cur === want) select(want, true);
    },
    refresh: () => (snapshot(), all()),
    leave,
    pickBtn: () => btn(R.pick ? "退出多选" : "多选", { icon: "square-check-big", only: true, cls: "ghost", pressed: R.pick, d: { act: "rv.mode" } }),
  };

  FV.exportEvents = (ids) => {
    ids.forEach((id, i) => {
      const e = FV.findEvent(id);
      FV.exports.unshift({ id: `b${Date.now()}${i}`, name: `${FV.camName(e.cam)} ${FV.labels[e.label][0]} ${FV.hm(e.start)}`, cam: e.cam, start: e.start - 5, end: e.end + 5, mb: Math.max(1, Math.round(((e.end - e.start + 10) * FV.camById(e.cam).kbps) / 8000)), busy: FV.now() + 6 });
    });
    FV.toast(ids.length > 1 ? `${ids.length} 段导出已创建` : "导出已创建", { action: "查看导出", run: () => FV.go("exports") });
  };
  const remove = async (ids) => {
    if (!(await FV.confirm({ title: `删除 ${ids.length} 个事件？`, text: "对应的审核记录会被删除，删除后无法恢复。", ok: "删除", danger: true }))) return;
    const l = order();
    const after = l.slice(l.indexOf(R.cur)).find((id) => !ids.includes(id));
    ids.forEach((id) => S.deleted.add(id));
    R.pick = false;
    if (after) load(after);
    refilter();
    FV.toast(ids.length > 1 ? `已删除 ${ids.length} 个事件` : "事件已删除");
  };

  const filterBody = () => {
    const zones = [...new Set(FV.myCams().filter((c) => !R.cam || c.id === R.cam).flatMap((c) => c.zones))];
    const f = (label, k, opts) => FV.field(label, (id) => `<select class="select" id="${id}" data-chg="rv.f" data-v="${k}">${opts.map(([v, t]) => `<option value="${esc(v)}" ${String(R[k]) === String(v) ? "selected" : ""}>${esc(t)}</option>`).join("")}</select>`, { id: `rvf-${k}` });
    return `<div class="stack">${f("摄像头", "cam", [["", "全部摄像头"], ...FV.myCams().map((c) => [c.id, c.name])])}${f("区域", "zone", [["", "全部区域"], ...zones.map((z) => [z, z])])}${f("对象", "label", [["", "全部对象"], ...Object.entries(FV.labels).map(([k, v]) => [k, v[0]])])}${f("排序", "old", [["", "最新优先"], ["1", "最早优先"]].map(([v, t]) => [v === "1", t]))}</div>`;
  };
  let dlg;
  const seekBy = (d) => {
    const e = ev();
    if (!e) return;
    R.t = FV.clamp(R.t + d, from(e), to(e));
    frame();
  };
  FV.on({
    "rv.row": (el, x) => {
      const id = el.dataset.id;
      if (!R.pick) return select(id);
      const l = order();
      if (x?.shiftKey && R.last) {
        const [a, b] = [l.indexOf(R.last), l.indexOf(id)].sort((p, q) => p - q);
        l.slice(a, b + 1).forEach((i) => R.sel.add(i));
      } else if (!R.sel.delete(id)) R.sel.add(id);
      R.last = id;
      list();
    },
    "rv.step": (el) => go(+el.dataset.v),
    "rv.play": () => {
      const e = ev();
      if (!e) return;
      R.play = !R.play;
      if (R.play && R.t >= to(e) - 0.2) R.t = from(e);
      player();
    },
    "rv.seek": (el) => ((R.t = +el.value), frame()),
    "rv.at": (el) => ((R.t = +el.dataset.v), (R.play = true), player()),
    "rv.rate": (el) => FV.menu(el, [{ head: "播放倍速" }, ...RATES.map((r) => ({ label: `${r}x`, checked: R.rate === r, run: () => ((R.rate = r), player()) }))]),
    "rv.next": () => ((R.next = !R.next), player()),
    "rv.boxes": () => ((R.boxes = !R.boxes), player()),
    "rv.snap": () => FV.snap($("#rv-cv"), FV.camName(ev().cam)),
    "rv.full": () => FV.full($("#rv-stage")),
    "rv.read": () => {
      const e = ev();
      if (!e || src) return;
      const on = !seen(e);
      R.keep = on ? null : e.id; /* Playback must not undo a deliberate "unread". */
      setRead(e.id, on);
      FV.say(on ? "已标为已读" : "已标为未读");
    },
    "rv.pin": () => {
      if (!R.cur) return;
      const on = !R.pins.includes(R.cur);
      R.pins = on ? [R.cur, ...R.pins] : R.pins.filter((id) => id !== R.cur);
      if (!on && R.top.includes(R.cur)) {
        const id = R.cur;
        snapshot();
        if (!order().includes(id)) R.cur = order()[0] || null;
        all();
      } else {
        list();
        info();
      }
      FV.toast(on ? "已置顶，下次打开列表时排在最前" : "已取消置顶", { kind: "ok" });
    },
    "rv.menu": (el) => FV.menu(el, [
      { label: "导出片段", icon: "download", run: () => FV.exportEvents([R.cur]) },
      { label: "复制事件链接", icon: "link", run: async () => {
        const u = `${location.href.split("#")[0]}#/review?id=${R.cur}`;
        try {
          await navigator.clipboard.writeText(u);
          FV.toast("链接已复制");
        } catch {
          FV.dialog({ title: "事件链接", body: `<input class="input mono" readonly aria-label="链接" value="${esc(u)}">` });
        }
      } },
      ...(FV.admin() ? [{ label: "删除事件", icon: "trash-2", run: () => remove([R.cur]) }] : []),
    ], { end: true }),
    "rv.line": () => FV.go(`live/${ev().cam}?t=${Math.round(R.t)}`),
    "rv.wall": () => FV.go(`live?t=${Math.round(R.t)}&anchor=${ev().cam}`),
    "rv.like": () => FV.findSimilar(ev()),
    "rv.trace": () => FV.go(`search/trace?id=${R.cur}`),
    "rv.sev": (el) => ((R.sev = el.dataset.v), refilter()),
    "rv.f": (el) => {
      const k = el.dataset.v;
      R[k] = k === "old" ? el.value === "true" : el.value;
      if (k === "cam") R.zone = "";
      refilter();
      if (dlg?.open) dlg.set("b", filterBody());
    },
    "rv.filter": () => {
      dlg = FV.dialog({ title: "筛选回放", size: "s", body: filterBody(), foot: `${btn("清除筛选", { d: { act: "rv.clear" } })}${btn("完成", { cls: "primary", d: { x: 1 } })}` });
    },
    "rv.clear": () => {
      Object.assign(R, { cam: "", zone: "", label: "", old: false, seen: R.seen === "old" ? "all" : R.seen });
      refilter();
      if (dlg?.open) dlg.set("b", filterBody());
    },
    "rv.showAll": () => ((R.seen = "all"), refilter()),
    "rv.more": () => ((R.n += PAGE), list()),
    "rv.mode": () => ((R.pick = !R.pick), R.sel.clear(), (R.last = null), FV.chrome(), list()),
    "rv.selAll": () => (order().forEach((id) => R.sel.add(id)), list()),
    "rv.seen": () => {
      const ids = [...R.sel];
      FV.setSeen(ids, true);
      R.pick = false;
      R.sel.clear();
      all();
      FV.toast(`已将 ${ids.length} 个事件标为已读`);
    },
    "rv.all": () => {
      const ids = R.ids.filter((id) => !seen(FV.findEvent(id)));
      const was = { cur: R.cur, ids: [...R.ids] };
      FV.setSeen(ids, true);
      refilter();
      FV.toast(`已将 ${ids.length} 个事件标为已读`, { action: "撤销", run: () => {
        FV.setSeen(ids, false);
        refilter();
        if (order().includes(was.cur)) select(was.cur, false);
      } });
    },
    "rv.export": () => {
      const ids = [...R.sel];
      R.pick = false;
      R.sel.clear();
      FV.chrome();
      list();
      FV.exportEvents(ids);
    },
    "rv.del": () => remove([...R.sel]),
  });

  addEventListener("keydown", (e) => {
    if (!$("#rv-list") || S.noKeys || e.ctrlKey || e.metaKey || e.altKey || $("dialog[open]") || $(".menu:popover-open")) return;
    if (/^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
    /* Where the desk is only one part of the page, its keys need focus inside it. */
    const part = $("#rv-list").closest("[data-keys]");
    if (part && !part.contains(e.target)) return;
    const k = e.key.toLowerCase();
    const inRow = e.target.closest?.(".rv-i");
    if (k === "arrowdown" || k === "arrowup") go(k === "arrowdown" ? 1 : -1);
    else if (k === " " && (R.pick || (!inRow && /^(BUTTON|A)$/.test(e.target.tagName)))) return;
    else if (k === " ") FV.run("rv.play");
    else if (k === "arrowleft" || k === "arrowright") seekBy(k === "arrowright" ? 5 : -5);
    else if (k === "r") FV.run("rv.read");
    else if (k === "p") FV.run("rv.pin");
    else if (k === "f") FV.run("rv.full");
    else return;
    e.preventDefault();
  });
})();
