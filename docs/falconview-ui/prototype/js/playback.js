/* Recorded state of the wall: one clock for every tile, the dock with its timeline,
   the event panel, calendar heatmap, export and motion search. */
(() => {
  const FV = window.FV;
  const { $, $$, esc, ic, btn, S } = FV;

  const safari = /^((?!chrome|android|crios|fxios).)*safari/i.test(navigator.userAgent);
  const RATES = safari ? [0.5, 1, 2] : [0.5, 1, 2, 4, 8, 16];
  const LEAD = 3; /* Land a little before an event, to show what led up to it. */
  const P = (FV.PB = {
    cams: [], solo: false, anchor: "", t: null, play: false, rate: 1, each: false,
    layers: { alert: true, detection: true, motion: true }, metric: "events", ms: null,
  });
  let tl = null;
  let raf = 0;
  let prev = 0;
  let scrub = false;
  let shownDay;
  let settled = {};

  /* The anchor narrows jumps, the timeline and the event panel to one camera. */
  const scoped = () => (P.anchor && P.cams.includes(P.anchor) ? [P.anchor] : P.cams);
  const one = () => scoped()[0];
  const day = () => FV.dayStart(P.t);
  const rows = () => (scoped().length === 1 ? [one()] : P.each ? scoped() : [scoped()]);

  /* Motion search */
  const msPanel = () => {
    const m = P.ms;
    if (m.run) return `<span class="grow" role="status">正在搜索 ${esc(FV.camName(one()))}，<span class="mono">${m.pct}%</span></span><div class="meter" style="flex:1 1 160px"><i style="width:${m.pct}%"></i></div>${btn("取消", { cls: "sm", d: { act: "pb.msCancel" } })}`;
    if (m.hits)
      return `<span>${m.hits.length ? `找到 ${m.hits.length} 处运动，已标在时间轴上` : "框选区域内没有找到运动，试试扩大区域或时间范围"}</span><span class="grow"></span><div class="chips">${m.hits.slice(0, 8).map((t) => `<button type="button" class="chip" data-act="pb.seekTo" data-v="${t}"><span class="mono">${FV.hms(t)}</span></button>`).join("")}</div>${btn("重新框选", { cls: "sm", d: { act: "pb.msReset" } })}${btn("关闭", { cls: "sm ghost", d: { act: "pb.ms" } })}`;
    return `<span class="grow">${m.rect ? `将搜索当前时间轴范围 <span class="mono">${FV.hm(tl.start)}</span> 至 <span class="mono">${FV.hm(Math.min(tl.start + tl.span, FV.now()))}</span>` : "在画面上拖动框选要搜索的区域"}</span><div class="row wrap">${[["左侧", "0,0.1,0.45,0.9"], ["中央", "0.28,0.2,0.44,0.7"], ["右侧", "0.55,0.1,0.45,0.9"]].map(([t, v]) => `<button type="button" class="chip" data-act="pb.msPreset" data-v="${v}">${t}</button>`).join("")}</div>${btn("取消", { cls: "sm", d: { act: "pb.ms" } })}${btn("开始搜索", { cls: "sm primary", d: { act: "pb.msRun" }, disabled: !m.rect })}`;
  };
  const msRect = () => {
    const d = $("#ms-draw");
    const r = P.ms?.rect;
    if (d) d.innerHTML = r ? `<i style="left:${r[0] * 100}%;top:${r[1] * 100}%;width:${r[2] * 100}%;height:${r[3] * 100}%"></i>` : "";
  };
  const msBind = () => {
    const d = $("#ms-draw");
    if (!d) return;
    d.hidden = !P.ms;
    if (!P.ms) return;
    msRect();
    let s;
    const at = (e) => {
      const r = d.getBoundingClientRect();
      return [FV.clamp((e.clientX - r.left) / r.width, 0, 1), FV.clamp((e.clientY - r.top) / r.height, 0, 1)];
    };
    d.onpointerdown = (e) => {
      if (P.ms.run) return;
      s = at(e);
      d.setPointerCapture(e.pointerId);
      P.ms.hits = null;
    };
    d.onpointermove = (e) => {
      if (!s) return;
      const q = at(e);
      P.ms.rect = [Math.min(s[0], q[0]), Math.min(s[1], q[1]), Math.abs(s[0] - q[0]), Math.abs(s[1] - q[1])];
      msRect();
    };
    d.onpointerup = () => {
      s = null;
      if (P.ms.rect && (P.ms.rect[2] < 0.03 || P.ms.rect[3] < 0.03)) P.ms.rect = null;
      msRect();
      foot();
    };
  };

  /* Frames. A seek shows the low-resolution preview first; recordings take over
     camera by camera once they are ready. */
  const settle = () => {
    const now = performance.now();
    settled = Object.fromEntries(P.cams.map((id, i) => [id, now + 220 + ((i * 137) % 480)]));
    clearTimeout(settle.t);
    settle.t = setTimeout(() => tl && frame(), 260);
    clearTimeout(settle.u);
    settle.u = setTimeout(() => tl && frame(), 760);
  };
  const frame = () => {
    const now = performance.now();
    const evs = FV.eventsIn(P.cams, P.t - 1, P.t + 1).filter((e) => P.t >= e.start && P.t <= e.end);
    $$("#wall [data-pb]").forEach((cv) => {
      const id = cv.dataset.pb;
      const tile = cv.closest(".tile");
      const ok = FV.recordedAt(id, P.t);
      $(".none", tile).hidden = ok;
      cv.hidden = !ok;
      if (ok) FV.Scene.draw(cv, id, { ts: P.t });
      const mine = ok ? evs.filter((e) => e.cam === id) : [];
      const e = mine.find((x) => x.sev === "alert") || mine[0];
      tile.classList.toggle("low", ok && (scrub || now < (settled[id] || 0)));
      tile.classList.toggle("alert", e?.sev === "alert");
      tile.classList.toggle("detection", e?.sev === "detection");
      const l = $("[data-ev-label]", tile);
      if (l.dataset.k !== (e?.id || "")) {
        l.dataset.k = e?.id || "";
        l.className = `t-act ${e?.sev || ""}`;
        l.innerHTML = e ? `${ic(e.sev === "alert" ? "bell-ring" : FV.labels[e.label][1], 14)}<span class="w240">${esc(FV.labels[e.label][0])}</span>` : "";
      }
    });
    if ($("#pb-time")) $("#pb-time").textContent = FV.hms(P.t);
  };
  const ro = new ResizeObserver(() => tl && frame());

  const load = async () => {
    if (!tl) return;
    const me = tl;
    tl.loading = true;
    tl.draw();
    await FV.wait(350);
    if (tl !== me) return;
    tl.loading = false;
    tl.draw();
  };
  const seek = (t, dragging) => {
    P.t = Math.min(t, FV.now() - 1);
    scrub = !!dragging;
    if (!scrub) settle();
    tl?.set(P.t, scrub);
    if (!tl) return;
    frame();
    if (day() !== shownDay) {
      shownDay = day();
      bar();
      insp();
    } else if (!scrub) mark();
  };
  const loop = (now) => {
    raf = requestAnimationFrame(loop);
    const dt = Math.min(2, (now - prev) / 1000);
    if (dt < 1 / (P.cams.length > 4 ? 12 : 24)) return;
    prev = now;
    if (!P.play || scrub || document.hidden) return; /* A drag holds time; playback resumes after it. */
    const t = P.t + dt * P.rate;
    if (t >= FV.now() - 1) {
      P.play = false;
      bar();
      FV.toast("已播放到最新录像", { kind: "info", action: "回到直播", run: () => FV.setMode("live") });
      return;
    }
    P.t = t;
    tl?.set(t);
    frame();
    if (day() !== shownDay) {
      shownDay = day();
      bar();
      insp();
    } else if (Math.floor(now / 1000) !== loop.s) {
      loop.s = Math.floor(now / 1000);
      mark();
    }
  };

  /* Dock */
  const barHtml = () => {
    const group = !P.solo;
    return `
    <div class="cap-g tr-g">
      ${btn("上一事件", { icon: "skip-back", only: true, cls: "ghost", tip: "上一事件（Shift 加左方向键）", d: { act: "pb.jump", v: -1 } })}
      ${btn(P.play ? "暂停" : "播放", { icon: P.play ? "pause" : "play", only: true, cls: "primary", tip: `${P.play ? "暂停" : "播放"}（空格）`, d: { act: "pb.play" } })}
      ${btn("下一事件", { icon: "skip-forward", only: true, cls: "ghost", tip: "下一事件（Shift 加右方向键）", d: { act: "pb.jump", v: 1 } })}
      ${btn(`${P.rate}x`, { cls: "ghost rate", d: { act: "pb.rate" }, tip: "J 减速，L 加速", attr: 'aria-haspopup="menu" aria-label="播放倍速"' })}
    </div>
    <span class="mono time" id="pb-time">${FV.hms(P.t)}</span>
    <div class="row" style="gap:0">${btn("前一天", { icon: "chevron-left", only: true, cls: "ghost", d: { act: "pb.day", v: -1 } })}${btn(FV.cnDate(P.t), { cls: "ghost", d: { act: "pb.calendar" }, attr: 'aria-haspopup="dialog"' })}${btn("后一天", { icon: "chevron-right", only: true, cls: "ghost", d: { act: "pb.day", v: 1 }, disabled: day() >= FV.today })}</div>
    <span class="grow"></span>
    ${group ? btn(P.anchor && P.cams.includes(P.anchor) ? FV.camName(P.anchor) : "全部画面", { icon: "crosshair", cls: "ghost", more: 1, tip: "事件跳转、时间轴与列表跟随的摄像头", pressed: scoped().length === 1, d: { act: "pb.scope" }, attr: 'aria-haspopup="menu"' }) : ""}
    ${btn("图层", { icon: "layers", only: true, cls: "ghost", d: { act: "pb.layers" }, attr: 'aria-haspopup="menu"' })}
    <div class="row" style="gap:0">${btn("缩小时间轴", { icon: "minus", only: true, cls: "ghost", d: { act: "pb.zoom", v: -1 } })}<span class="mono" id="tl-level">${tl?.levelName || "1 小时"}</span>${btn("放大时间轴", { icon: "plus", only: true, cls: "ghost", d: { act: "pb.zoom", v: 1 } })}</div>
    ${P.solo ? btn("运动搜索", { icon: "scan-search", only: true, cls: "ghost", pressed: !!P.ms, d: { act: "pb.ms" } }) : ""}
    ${btn("选择区间", { icon: "scissors", only: true, cls: "ghost", tip: "选择区间并导出（I 与 O 设起止）", pressed: !!tl?.selecting, d: { act: "pb.select" } })}`;
  };
  const bar = () => FV.paint($("#tl-bar"), barHtml());
  const footHtml = () => {
    if (P.ms) return msPanel();
    if (!tl?.selecting) return "";
    const s = tl.sel;
    return s
      ? `<span class="grow">已选 <span class="mono">${FV.hms(s[0])}</span> 至 <span class="mono">${FV.hms(s[1])}</span>，时长 <span class="mono">${FV.dur(s[1] - s[0])}</span></span>${btn("取消", { cls: "sm", d: { act: "pb.select" } })}${btn("创建导出", { cls: "sm primary", icon: "download", d: { act: "pb.export" } })}`
      : `<span class="grow">在时间轴上拖动选择区间。也可以在播放位置按 <span class="kbd">I</span> 与 <span class="kbd">O</span> 设置起止。</span>${btn("选当前前后 1 分钟", { cls: "sm", d: { act: "pb.quick" } })}${btn("取消", { cls: "sm ghost", d: { act: "pb.select" } })}`;
  };
  const foot = () => {
    const f = $("#tl-foot");
    if (!f) return;
    const h = footHtml();
    f.hidden = !h;
    FV.paint(f, h);
  };

  /* Live: the dock rests as a time capsule. Pressing or dragging it goes back in time. */
  const capsule = () => `<div class="time-cap glass">${btn("上一事件", { icon: "skip-back", only: true, cls: "ghost", tip: "回看上一事件", d: { act: "pb.last" } })}<button type="button" class="tc-t" id="tc" data-act="pb.back" aria-label="回看录像，从一分钟前开始"><i class="t-dot"></i><span class="mono" id="tc-now">${FV.hms(FV.now())}</span><span class="cap">向右拖动回看</span></button></div>`;
  Object.assign(P, { capsule, barHtml });
  const bindCapsule = () => {
    $("#tc")?.addEventListener("pointerdown", (e) => {
      if (e.button) return;
      const x0 = e.clientX;
      let on = false;
      const move = (m) => {
        /* Same direction and scale as the timeline: the past is pulled in from the left. */
        const dx = Math.max(0, m.clientX - x0);
        if (!on && dx < 6) return;
        const t = FV.now() - 2 - dx * 4;
        if (!on) {
          on = true;
          FV.setMode("rec", t);
        }
        seek(t, true);
      };
      const up = () => {
        removeEventListener("pointermove", move);
        removeEventListener("pointerup", up);
        removeEventListener("pointercancel", up);
        if (on) seek(P.t);
      };
      addEventListener("pointermove", move);
      addEventListener("pointerup", up);
      addEventListener("pointercancel", up);
    });
  };

  const unmountTl = () => {
    cancelAnimationFrame(raf);
    ro.disconnect();
    tl?.destroy();
    tl = null;
  };
  P.paintDock = (el, mode) => {
    if (mode !== "rec") {
      unmountTl();
      el.className = mode === "none" ? "" : "dock-live";
      FV.paint(el, mode === "none" ? "" : capsule());
      bindCapsule();
      return;
    }
    if (tl && el.contains(tl.host)) {
      bar();
      foot();
      tl.draw();
      return;
    }
    const held = el.contains(document.activeElement);
    el.className = "dock";
    el.innerHTML = `<div class="tl-bar" id="tl-bar"></div><div id="tl-host"></div><div class="tl-foot" id="tl-foot" hidden></div>`;
    shownDay = day();
    tl = new FV.Timeline($("#tl-host"), {
      t: P.t, cams: rows, layers: () => P.layers, marks: () => P.ms?.hits || [],
      onSeek: (t, dragging, ev) => {
        if (ev) goEvent(ev);
        else seek(t, dragging);
      },
      onRange: foot,
      onLevel: () => {
        $("#tl-level").textContent = tl.levelName;
        if (P.ms) foot();
      },
    });
    bar();
    foot();
    load();
    if (held) $('[data-act="pb.play"]', el)?.focus({ preventScroll: true });
    prev = performance.now();
    raf = requestAnimationFrame(loop);
  };
  P.scope = (ids, solo) => {
    const key = ids.join();
    if (key !== P.cams.join()) settled = {};
    P.cams = ids;
    if (solo !== P.solo) P.ms = null;
    P.solo = solo;
  };
  /* Called after the wall has painted its recorded tiles. */
  P.attach = () => {
    ro.disconnect();
    $$("#wall [data-pb]").forEach((cv) => ro.observe(cv));
    msBind();
    frame();
  };
  P.open = (t, play) => {
    P.t = Math.min(t, FV.now() - 1);
    P.play = !!play;
    shownDay = day();
    settle();
    if (tl) {
      tl.set(P.t);
      bar();
    }
  };
  P.stop = () => {
    P.play = false;
    P.ms = null;
  };
  P.seek = seek;
  P.unmount = () => {
    unmountTl();
    P.stop();
  };
  P.retheme = () => {
    tl?.draw();
    calDraw();
  };
  P.setAnchor = (id) => {
    P.anchor = id;
    FV.say(id ? `已锚定${FV.camName(id)}，事件跳转只跟随这一路` : "已取消锚定");
  };
  P.flash = (cam) => {
    const t = $(`#wall .tile[data-cam="${CSS.escape(cam)}"]`);
    t?.scrollIntoView({ block: "nearest" });
    t?.classList.add("flash");
    setTimeout(() => t?.classList.remove("flash"), 1200);
  };
  P.tick = () => {
    if ($("#tc-now")) $("#tc-now").textContent = FV.hms(FV.now());
  };

  /* Event panel: recent events beside the live wall, the chosen day while recorded. */
  const recNow = () => FV.L.mode === "rec";
  const inspEvents = () => {
    const a = recNow() ? day() : FV.today;
    return FV.eventsIn(scoped(), a, Math.min(a + 86400, FV.now())).filter((e) => P.layers[e.sev]).reverse();
  };
  P.eventRow = (e, solo, cur) => `<button type="button" class="ie" data-act="pb.event" data-id="${e.id}" aria-label="${esc([e.sev === "alert" ? "告警" : "检测", FV.labelOf(e), solo ? e.zone : FV.camName(e.cam), FV.hms(e.start)].join("，"))}" ${cur ? 'aria-current="true"' : ""}><span class="thumb"><canvas class="scene" data-scene="${e.cam}" data-ev="${e.id}" data-plain data-lazy></canvas></span><span class="ie-b"><span class="row" style="gap:6px">${ic(e.sev === "alert" ? "bell" : "scan-search", 14).replace("<svg", `<svg data-sev="${e.sev}"`)}<span class="strong trunc">${esc(FV.labelOf(e))}</span></span><span class="sub trunc">${solo ? esc(e.zone) : esc(FV.camName(e.cam))}</span><span class="mono">${FV.hms(e.start)}</span></span></button>`;
  const inspHtml = () => {
    const solo = FV.L.solo;
    const ctl = solo && FV.L.tab === "ctl" && !recNow();
    const evs = ctl ? [] : inspEvents();
    const shown = recNow() ? evs : evs.slice(0, 40);
    return `<header class="insp-h">${solo && !recNow() ? FV.seg("面板内容", "pb.tab", FV.L.tab, [["events", "事件"], ["ctl", "控制"]]) : `<h2>${recNow() ? FV.cnDate(P.t) : "近期事件"}</h2>`}<span class="grow"></span>${btn("收起事件面板", { icon: "x", only: true, cls: "ghost", d: { act: "live.insp" } })}</header>
      ${ctl ? FV.soloControls(solo) : `<div class="insp-f">${[["alert", "告警", "bell"], ["detection", "检测", "scan-search"]].map(([k, t, i]) => `<button type="button" class="chip" data-act="pb.layer" data-v="${k}" aria-pressed="${P.layers[k]}">${ic(i, 14)}${t}</button>`).join("")}<span class="grow"></span><span class="mono sub" aria-label="${evs.length} 条">${evs.length}</span></div>
      ${shown.length ? `<div class="insp-l" data-keep="insp">${shown.map((e) => P.eventRow(e, solo)).join("")}</div>` : FV.empty("list-video", "没有符合条件的事件", "当前日期、范围与筛选下没有告警或检测。", "")}`}`;
  };
  const insp = () => {
    const el = $("#insp");
    if (!el) return;
    el.hidden = !FV.L.insp || !FV.myCams().length;
    FV.paint(el, el.hidden ? "" : inspHtml());
    mark();
  };
  P.paintInsp = insp;
  /* Follow the clock without rebuilding the list. */
  const mark = () => {
    const l = $("#insp .insp-l");
    if (!l) return;
    const e = recNow() && inspEvents().find((x) => P.t >= x.start - LEAD - 1 && P.t <= x.end);
    const was = $('[aria-current="true"]', l);
    if ((was?.dataset.id || "") === (e ? e.id : "")) return;
    was?.removeAttribute("aria-current");
    const n = e && $(`[data-id="${CSS.escape(e.id)}"]`, l);
    n?.setAttribute("aria-current", "true");
    if (n && !l.matches(":hover")) {
      const d = n.offsetTop - l.offsetTop;
      if (d < l.scrollTop || d + n.offsetHeight > l.scrollTop + l.clientHeight) l.scrollTop = d - l.clientHeight / 3;
    }
  };
  /* Hovering an event plays its preview, one at a time. */
  let pv;
  document.addEventListener("pointerover", (ev) => {
    const b = ev.target.closest?.(".ie");
    if (b === pv?.b) return;
    clearInterval(pv?.iv);
    if (pv?.b.isConnected) FV.Scene.redraw($("canvas", pv.b));
    pv = null;
    if (!b || ev.pointerType !== "mouse" || FV.calm()) return;
    const e = FV.findEvent(b.dataset.id);
    const len = e.end - e.start;
    let t = e.start;
    pv = { b, iv: setInterval(() => {
      if (!b.isConnected) return clearInterval(pv?.iv);
      t += Math.max(0.15, len / 40);
      if (t > e.end) t = e.start;
      FV.Scene.draw($("canvas", b), e.cam, { ts: t, events: [e], osd: false });
    }, 120) };
  });

  const goEvent = (e) => FV.setMode("rec", e.start - LEAD, { cam: e.cam, play: true });

  /* Calendar */
  const quart = (v) => {
    const s = v.filter((n) => n > 0).sort((a, b) => a - b);
    const q = (p) => s[Math.min(s.length - 1, Math.floor(p * s.length))];
    return s.length ? [q(0.25), q(0.5), q(0.75)] : [1, 2, 3];
  };
  const calHtml = (ms, ready) => {
    const single = scoped().length === 1;
    const first = new Date(ms * 1000);
    const y = first.getFullYear();
    const m = first.getMonth();
    const n = new Date(y, m + 1, 0).getDate();
    const pad = (first.getDay() + 6) % 7;
    const days = Array.from({ length: n }, (_, i) => {
      const d = new Date(y, m, i + 1).getTime() / 1000;
      const s = single ? FV.daySummary(one(), d) : { rec: scoped().some((c) => FV.hasRec(c, d)) };
      return { d, i: i + 1, ...s };
    });
    const ev = P.metric === "events";
    const cut = ev ? quart(days.map((d) => d.events || 0)) : [6, 12, 18];
    const lvl = (v) => (v <= 0 ? 0 : v <= cut[0] ? 1 : v <= cut[1] ? 2 : v <= cut[2] ? 3 : 4);
    const fail = single && S.fail === "heat";
    const heat = single && ready && !fail;
    const dark = FV.theme.dark();
    const ink = (l) => (l === 0 ? "var(--text-primary)" : dark ? (l >= 4 ? "#0b0d10" : "#ffffff") : l >= 4 ? "#ffffff" : "#14181f");
    const cells = days.map((d) => {
      const v = ev ? d.events : d.hours;
      const l = heat && d.rec ? lvl(v) : -1;
      const tip = !d.rec ? `${FV.cnDate(d.d, false)}，${d.d > FV.today ? "尚未到来" : "无录像"}` : heat ? `${FV.cnDate(d.d, false)}，${ev ? `${d.events} 个有片段的事件` : `录像 ${d.hours.toFixed(1)} 小时`}` : `${FV.cnDate(d.d, false)}，有录像`;
      const on = d.d === day();
      return `<button type="button" class="cal-d ${d.rec ? "has" : ""} ${l >= 0 ? "heat" : ""} ${d.d === FV.today ? "today" : ""} ${on ? "on" : ""}" ${d.rec ? `data-act="pb.pick" data-v="${d.d}"` : 'aria-disabled="true"'} aria-label="${tip}${on ? "，已选中" : ""}" data-tip="${tip}" style="${l >= 0 ? `background:var(${l ? `--heat-${l}` : "--surface-2"});color:${ink(l)}` : ""}">${d.i}${on ? ic("check", 12) : ""}</button>`;
    });
    const cur = FV.dayStart(FV.now());
    const legend = ev
      ? [`1 至 ${cut[0]}`, `${cut[0] + 1} 至 ${cut[1]}`, `${cut[1] + 1} 至 ${cut[2]}`, `${cut[2] + 1} 及以上`]
      : ["0 至 6 小时", "6 至 12", "12 至 18", "18 至 24"];
    return `<div class="cal">
      <div class="row">${btn("上个月", { icon: "chevron-left", only: true, cls: "ghost", d: { act: "pb.month", v: -1 } })}<h3 class="grow" style="text-align:center">${y} 年 ${m + 1} 月</h3>${btn("下个月", { icon: "chevron-right", only: true, cls: "ghost", d: { act: "pb.month", v: 1 }, disabled: new Date(y, m + 1, 1).getTime() / 1000 > cur })}</div>
      ${single ? `<div class="row wrap"><span class="grow sub">${esc(FV.camName(one()))}</span>${FV.seg("热力指标", "pb.metric", P.metric, [["events", "事件活跃度"], ["duration", "录像时长"]])}</div>` : `<p class="sub">多路画面只显示有无录像。锚定或打开一路摄像头后可查看活跃度。</p>`}
      <div class="cal-g">${[..."一二三四五六日"].map((w) => `<span class="wd">${w}</span>`).join("")}${"<span></span>".repeat(pad)}${cells.join("")}</div>
      ${fail ? `<div class="note danger" role="alert">${ic("circle-alert")}<span class="grow">活跃度加载失败</span>${btn("重试", { cls: "sm", d: { act: "pb.retryHeat" } })}</div>` : ""}
      ${heat ? `<div class="legend"><span>${ev ? "有片段的事件数" : "录像时长"}</span>${legend.map((t, i) => `<span><i style="background:var(--heat-${i + 1})"></i>${t}</span>`).join("")}<span><i style="background:var(--surface-2)"></i>有录像，数值为零</span></div>` : `<div class="legend"><span><i style="width:6px;height:6px;border-radius:50%;background:var(--tl-recorded)"></i>有录像</span></div>`}</div>`;
  };
  let cal;
  let calM;
  const calDraw = (ready = true) => cal?.open && cal.set("b", calHtml(calM, ready));

  const jump = (dir, quiet) => {
    const evs = FV.eventsIn(scoped(), FV.addDays(P.t, -1), FV.addDays(P.t, 2)).filter((e) => P.layers[e.sev]);
    const e = dir > 0 ? evs.find((x) => x.start - LEAD > P.t + 1) : evs.filter((x) => x.start - LEAD < P.t - 2).pop();
    if (e) {
      const play = P.play;
      seek(e.start - LEAD);
      P.play = play;
      P.flash(e.cam);
      FV.say(`${FV.camName(e.cam)}，${FV.labelOf(e)}，${FV.hms(e.start)}`);
    } else if (!quiet) FV.toast(dir > 0 ? "后面没有更多事件" : "前面没有更多事件", { kind: "info" });
  };
  const setSel = (on) => {
    tl.selecting = on;
    if (on) P.play = false; /* Tracks must hold still while a range is drawn. */
    tl.wrap.classList.toggle("sel", on);
    if (!on) tl.sel = null;
    if (on) P.ms = null;
    tl.draw();
    msBind();
    bar();
    foot();
  };
  const setRate = (d) => {
    P.rate = RATES[FV.clamp(RATES.indexOf(P.rate) + d, 0, RATES.length - 1)];
    bar();
    FV.say(`${P.rate} 倍速`);
  };

  /* Returns true when the key was used. */
  P.key = (e) => {
    const onBtn = e.target.tagName === "BUTTON" || e.target.tagName === "A";
    const k = e.key.toLowerCase();
    if (k === " " && onBtn) return false;
    if (k === " " || k === "k") FV.run("pb.play");
    else if (k === "j") setRate(-1);
    else if (k === "l") setRate(1);
    else if (k === "arrowleft" || k === "arrowright") {
      const d = k === "arrowright" ? 1 : -1;
      if (e.shiftKey) jump(d);
      else seek(P.t + 10 * d);
    } else if (k === "+" || k === "=") tl.zoom(1);
    else if (k === "-") tl.zoom(-1);
    else if (k === "i" || k === "o") {
      if (!tl.selecting) setSel(true);
      const s = tl.sel || [P.t, Math.min(P.t + 30, FV.now())];
      tl.sel = k === "i" ? [P.t, Math.max(s[1], P.t + 1)] : [Math.min(s[0], P.t - 1), P.t];
      tl.draw();
      foot();
    } else return false;
    return true;
  };

  let msT;
  FV.on({
    "pb.back": () => FV.setMode("rec", FV.now() - 60),
    "pb.last": () => {
      const e = FV.eventsIn(scoped(), FV.today, FV.now()).filter((x) => P.layers[x.sev]).pop();
      if (e) goEvent(e);
      else FV.toast("今天还没有事件", { kind: "info" });
    },
    "pb.event": (el) => goEvent(FV.findEvent(el.dataset.id)),
    "pb.tab": (el) => ((FV.L.tab = el.dataset.v), insp()),
    "pb.scope": (el) => FV.menu(el, [
      { head: "事件跳转、时间轴与列表跟随" },
      { label: "全部画面", checked: scoped().length > 1, run: () => (P.setAnchor(""), FV.redrawWall()) },
      ...P.cams.map((id) => ({ label: FV.camName(id), checked: scoped().length === 1 && one() === id, run: () => (P.setAnchor(id), FV.redrawWall()) })),
    ]),
    "pb.layers": (el) => {
      const t = (k, label, hint) => ({ label, hint, multi: true, checked: P.layers[k], run: () => FV.run("pb.layer", { dataset: { v: k } }) });
      FV.menu(el, [
        { head: "时间轴图层" }, t("alert", "告警", "满高条带"), t("detection", "检测", "半高条带"), t("motion", "运动", "柱高表示强度"),
        ...(scoped().length > 1 ? [{ head: "轨道" }, { label: "合并为一组", checked: !P.each, run: () => ((P.each = false), tl.draw(), FV.redrawTiles()) }, { label: "每路单独显示", checked: P.each, run: () => ((P.each = true), tl.draw(), FV.redrawTiles()) }] : []),
      ], { end: true });
    },
    "pb.layer": (el) => {
      P.layers[el.dataset.v] = !P.layers[el.dataset.v];
      tl?.draw();
      insp();
    },
    "pb.day": (el) => {
      const t = FV.addDays(P.t, +el.dataset.v) + (P.t - day());
      seek(Math.min(t, FV.now() - 5));
      load();
    },
    "pb.calendar": async () => {
      const d = new Date(P.t * 1000);
      calM = new Date(d.getFullYear(), d.getMonth(), 1).getTime() / 1000;
      cal = FV.dialog({ title: "选择日期", size: "s", body: calHtml(calM, false) });
      await FV.wait(350);
      calDraw();
    },
    "pb.month": (el) => {
      const d = new Date(calM * 1000);
      calM = new Date(d.getFullYear(), d.getMonth() + +el.dataset.v, 1).getTime() / 1000;
      calDraw();
    },
    "pb.metric": (el) => ((P.metric = el.dataset.v), calDraw()),
    "pb.retryHeat": () => ((S.fail = "none"), calDraw()),
    "pb.pick": (el) => {
      const d = +el.dataset.v;
      cal.close();
      const t = d === FV.today ? FV.now() - 420 : d + 12 * 3600;
      seek(t);
      load();
    },
    "pb.play": () => {
      P.play = !P.play;
      if (P.play && P.t > FV.now() - 3) seek(P.t - 60);
      prev = performance.now();
      bar();
    },
    "pb.jump": (el) => jump(+el.dataset.v),
    "pb.rate": (el) => FV.menu(el, [{ head: safari ? "当前浏览器支持的倍速" : "播放倍速" }, ...RATES.map((r) => ({ label: `${r}x`, checked: P.rate === r, run: () => ((P.rate = r), bar()) }))]),
    "pb.zoom": (el) => tl.zoom(+el.dataset.v),
    "pb.seekTo": (el) => seek(+el.dataset.v),
    "pb.retryMotion": () => ((S.fail = "none"), load()),
    "pb.select": () => setSel(!tl.selecting),
    "pb.quick": () => {
      tl.sel = [P.t - 60, Math.min(P.t + 60, FV.now())];
      tl.draw();
      foot();
    },
    "pb.export": () => {
      const [a, b] = tl.sel;
      const has = P.cams.filter((id) => FV.ranges(id, a, b).length);
      if (!has.length) return FV.toast("所选区间没有录像，换一段再试", { kind: "info" });
      const busy = new Set(FV.eventsIn(has, a, b).map((e) => e.cam));
      /* Suggest the anchored camera, else the ones where something happened. */
      let pick = scoped().length === 1 ? has.filter((id) => id === one()) : has.filter((id) => busy.has(id));
      if (!pick.length) pick = [...has];
      const mb = () => Math.max(1, Math.round(pick.reduce((n, id) => n + ((b - a) * FV.camById(id).kbps) / 8000, 0)));
      const body = () => `<p>${FV.cnDate(a, false)} <span class="mono">${FV.hms(a)}</span> 至 <span class="mono">${FV.hms(b)}</span>，时长 <span class="mono">${FV.dur(b - a)}</span></p>${P.cams.length > 1 ? `<fieldset class="split" style="gap:0 16px;margin-top:12px"><legend class="strong">导出这些摄像头</legend>${P.cams.map((id) => FV.check(`${FV.camName(id)}${!has.includes(id) ? "（无录像）" : busy.has(id) ? "（有事件）" : ""}`, pick.includes(id), { disabled: !has.includes(id), d: { v: id } })).join("")}</fieldset>` : ""}<p class="sub" style="margin-top:12px">${pick.length} 段，约 ${mb()} MB</p>`;
      const d = FV.dialog({ title: "创建导出", size: "s", body: body(), foot: `${btn("取消", { d: { x: 1 } })}${btn("创建导出", { cls: "primary", d: { ok: 1 } })}` });
      d.addEventListener("change", (e) => {
        const v = e.target.dataset.v;
        pick = e.target.checked ? [...pick, v] : pick.filter((x) => x !== v);
        d.set("b", body());
      });
      d.addEventListener("click", async (e) => {
        const ok = e.target.closest("[data-ok]");
        if (!ok) return;
        if (!pick.length) return FV.toast("至少选择一路摄像头", { kind: "info" });
        FV.busy(ok, "创建中");
        await FV.wait(600);
        pick.forEach((cam, i) =>
          FV.exports.unshift({ id: `x${Date.now()}${i}`, name: `${FV.camName(cam)} ${FV.md(a)} ${FV.hm(a)}`, cam, start: Math.round(a), end: Math.round(b), mb: Math.max(1, Math.round(((b - a) * FV.camById(cam).kbps) / 8000)), busy: FV.now() + 6 }),
        );
        d.close();
        if (tl) setSel(false);
        FV.toast(pick.length > 1 ? `${pick.length} 段导出已创建` : "导出已创建", { action: "查看导出", run: () => FV.go("exports") });
      });
    },
    "pb.ms": () => {
      if (!tl || !P.solo) return;
      clearInterval(msT);
      P.ms = P.ms ? null : { rect: null };
      if (P.ms) {
        tl.selecting = false;
        tl.sel = null;
        P.play = false;
      }
      tl.draw();
      msBind();
      bar();
      foot();
    },
    "pb.msPreset": (el) => {
      P.ms.rect = el.dataset.v.split(",").map(Number);
      msRect();
      foot();
    },
    "pb.msReset": () => {
      P.ms = { rect: null };
      msRect();
      tl.draw();
      foot();
    },
    "pb.msRun": () => {
      Object.assign(P.ms, { run: true, pct: 0 });
      foot();
      msT = setInterval(() => {
        P.ms.pct = Math.min(100, P.ms.pct + 7);
        if (P.ms.pct === 100) {
          clearInterval(msT);
          const r = P.ms.rect;
          const evs = FV.eventsIn(one(), tl.start, tl.start + tl.span).filter((e) => (e.start * 7919) % 100 < 45 + r[2] * r[3] * 90);
          Object.assign(P.ms, { run: false, hits: evs.map((e) => e.start) });
          tl.draw();
        }
        foot();
      }, 130);
    },
    "pb.msCancel": () => {
      clearInterval(msT);
      P.ms.run = false;
      foot();
      FV.toast("已取消运动搜索", { kind: "info" });
    },
  });
})();
