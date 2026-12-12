/* Search: browse by kind of object, find by words or picture, follow across cameras.
   Every result list opens in the event desk shared with review. The address holds the
   whole query, so results can be shared and the back button works. */
(() => {
  const FV = window.FV;
  const { $, esc, ic, btn, S } = FV;

  const TIMES = { d1: "今天", d7: "最近 7 天", d14: "最近 14 天" };
  const LIMIT = 500;
  const KEYS = ["q", "label", "cam", "time", "like", "sub", "plate", "event", "img"];
  const Q = { q: "", label: "", cam: "", time: "d7", like: "", sub: "", plate: "", event: "", img: "", file: null, sort: "score", res: [], busy: false, key: "" };
  const TR = { id: null, win: 60, cams: null, res: [], busy: false, key: "" };
  let recent = [];
  let page = "home"; /* home, results, pick or trace */
  let run = 0;

  const allCams = () => FV.myCams().map((c) => c.id);
  const count = (n) => n.toLocaleString("en-US");
  const go = (over) => {
    const p = new URLSearchParams();
    const n = { ...Object.fromEntries(KEYS.map((k) => [k, Q[k]])), event: "", ...over };
    for (const k of KEYS) if (n[k] && !(k === "time" && n[k] === "d7")) p.set(k, n[k]);
    FV.go(`search${[...p].length ? `?${p}` : ""}`);
  };
  const fresh = { q: "", like: "", sub: "", plate: "", img: "", label: "" };
  FV.findSimilar = (e) => FV.go(`search?like=${e.id}`);

  const pool = () => {
    const days = { d1: 0, d7: 6, d14: 13 }[Q.time];
    return FV.eventsIn(Q.cam ? [Q.cam] : allCams(), FV.addDays(FV.today, -days), FV.now());
  };
  const semantic = () => !!(Q.q || Q.like || Q.img);

  /* Keyword overlap stands in for embeddings. */
  const syn = { 快递: "快递员 纸箱 黄色", 包裹: "纸箱 包裹", 车: "轿车 面包车 SUV 车道", 狗: "狗", 猫: "猫", 人: "的人", 背包: "双肩包", 门口: "门廊 台阶" };
  const scored = (list) => {
    const src = Q.like && FV.findEvent(Q.like);
    const terms = Object.entries(syn).filter(([k]) => Q.q.includes(k)).flatMap(([k, v]) => [k, ...v.split(" ")]);
    const bi = [...Q.q.replace(/[\s，。、的]/g, "")].map((c, i, a) => c + (a[i + 1] || "")).filter((x) => x.length === 2);
    const score = (e) => {
      const r = FV.rng(e.id + Q.q)();
      if (src) return e.id === src.id ? 0 : e.label === src.label ? (e.look === src.look ? 0.84 : 0.55) + r * 0.1 : 0.2;
      if (Q.img) return 0.5 + r * 0.35;
      const t = e.desc + e.zone + FV.camName(e.cam) + FV.labelOf(e);
      const n = [...new Set([...terms, ...bi])].filter((x) => t.includes(x)).length;
      return n ? Math.min(0.94, 0.5 + n * 0.11 + r * 0.06) : 0;
    };
    return list.map((e) => ({ id: e.id, start: e.start, s: score(e) })).filter((x) => x.s > 0.5).sort((a, b) => b.s - a.s).slice(0, 20);
  };
  const find = async () => {
    const me = ++run;
    const want = Q.event;
    const list = pool().filter((e) => (!Q.label || e.label === Q.label) && (!Q.sub || e.sub === Q.sub) && (!Q.plate || e.plate === Q.plate));
    if (semantic()) {
      Q.busy = true;
      Q.res = [];
      open();
      await FV.wait(600);
      if (me !== run || page !== "results") return;
      Q.busy = false;
      Q.res = scored(list);
    } else {
      Q.total = list.length;
      Q.res = list.reverse().slice(0, LIMIT).map((e) => ({ id: e.id, start: e.start }));
      /* A linked event always shows, even outside the chosen period. */
      if (want && FV.findEvent(want) && !Q.res.some((x) => x.id === want)) Q.res.unshift({ id: want, start: FV.findEvent(want).start });
    }
    open(want);
  };
  const skel = `<div class="rv-skel" aria-busy="true" aria-label="正在搜索">${`<div class="row"><div class="skel" style="width:104px;aspect-ratio:16/9"></div><div class="grow stack s"><div class="skel" style="width:70%"></div><div class="skel" style="width:45%"></div></div></div>`.repeat(6)}</div>`;
  const what = () => {
    if (Q.like) return `与所选画面相似`;
    if (Q.img) return `与图片相似`;
    if (Q.q) return `“${Q.q}”`;
    return [Q.sub, Q.plate, Q.label && FV.labels[Q.label][0]].filter(Boolean).join("，") || "全部对象";
  };
  const open = (want) =>
    FV.desk.open($("#se"), {
      ids: () => [...Q.res].sort((a, b) => (semantic() && Q.sort === "score" ? b.s - a.s : b.start - a.start)).map((x) => x.id),
      head: () => {
        const l = Q.like && FV.findEvent(Q.like);
        return `${l ? `<div class="row"><span class="thumb" style="width:72px"><canvas class="scene" data-scene="${l.cam}" data-ev="${l.id}" data-plain></canvas></span><span class="grow sub cap">查找相似：${esc(FV.camName(l.cam))} <span class="mono">${FV.hms(l.start)}</span></span></div>` : Q.img && Q.file ? `<div class="row"><img class="rv-q" src="${Q.file.url}" alt="用于检索的图片"><span class="grow sub cap trunc">${esc(Q.file.name)}</span></div>` : ""}
        <div class="row"><h2 class="grow trunc">${esc(what())}</h2><span class="mono sub">${Q.busy ? "" : count(Q.res.length)}</span></div>
        ${Q.busy ? "" : semantic() ? `<div class="row wrap">${FV.seg("排序", "se.sort", Q.sort, [["score", "相似度"], ["new", "最新"]])}<span class="grow"></span><span class="tag" tabindex="0" data-tip="${S.engine === "pg" ? "README 公开的实测量级：12.2 万向量热查约 2.39 毫秒。真实耗时在接入后端后显示。" : "README 公开的实测量级：12.2 万向量热查约 3,102 毫秒。真实耗时在接入后端后显示。"}">${ic("database", 12)}${S.engine === "pg" ? "pgvector" : "sqlite-vec"}</span></div>` : Q.total > LIMIT ? `<p class="sub cap">共 ${count(Q.total)} 个，显示最近 ${LIMIT} 个</p>` : ""}`;
      },
      meta: (id) => {
        const s = Q.res.find((x) => x.id === id)?.s;
        return s ? `<span class="mono sub" data-tip="相似度">${Math.round(s * 100)}%</span>` : "";
      },
      empty: () => (Q.busy ? skel : FV.empty("scan-search", "没有找到匹配的画面", "换一种描述，或放宽摄像头、对象与时间。", btn("清除条件", { d: { act: "se.home" } }))),
    }, want);

  /* Landing page: newest objects of each kind, most frequent kind first. */
  FV.foundCard = (e, k) => `<button type="button" class="se-c" data-act="se.pick" data-v="${k}" data-id="${e.id}"><span class="thumb"><canvas class="scene" data-scene="${e.cam}" data-ev="${e.id}" data-plain data-lazy></canvas><span class="se-s">${ic(FV.labels[k][1], 12)}${Math.round(e.score * 100)}%</span></span><span class="strong trunc">${esc(e.sub || e.plate || FV.camName(e.cam))}</span><span class="sub trunc">${e.sub || e.plate ? `${esc(FV.camName(e.cam))}，` : ""}<span class="mono">${FV.dayStart(e.start) === FV.today ? "" : `${FV.md(e.start)} `}${FV.hm(e.start)}</span></span></button>`;
  const home = () => {
    const list = pool();
    if (!list.length) return FV.empty("scan-search", "这段时间没有识别到对象", "换一个时间范围或摄像头试试。", "", 2);
    const by = Object.groupBy ? Object.groupBy(list, (e) => e.label) : list.reduce((m, e) => ((m[e.label] ||= []).push(e), m), {});
    const ask = ["穿深蓝外套的人提着纸箱", "快递员在门口", "银色轿车驶入车道", "后院的猫"];
    const chips = (l) => l.map((t) => `<button type="button" class="chip" data-act="se.ask" data-v="${esc(t)}">${esc(t)}</button>`).join("");
    return `<div class="stack l">
      <div class="se-ask"><span class="sub">${recent.length ? "最近搜索" : "试试这样描述"}</span><div class="chips">${chips(recent.length ? recent : ask)}</div></div>
      ${Object.entries(by).sort((a, b) => b[1].length - a[1].length).map(([k, l]) => `<section class="stack s"><div class="row"><h2>${FV.labels[k][0]}</h2><span class="mono sub">${count(l.length)}</span><span class="grow"></span>${btn("查看全部", { cls: "link sm", d: { act: "se.label", v: k }, attr: `aria-label="查看全部${FV.labels[k][0]}"` })}</div>
        <div class="se-row" data-keep="se-${k}" tabindex="-1">${l.slice(-12).reverse().map((e) => FV.foundCard(e, k)).join("")}</div></section>`).join("")}</div>`;
  };

  /* Cross-camera trace: possible sightings in time order, played one after another. */
  const PLAN = "依赖 POST /falconview/search/trajectory";
  const trace = async () => {
    const me = ++run;
    const src = FV.findEvent(TR.id);
    if (!src) return FV.go("search/trace", true);
    TR.busy = true;
    TR.res = [];
    openTrace();
    await FV.wait(600);
    if (me !== run || page !== "trace") return;
    const w = TR.win * 60;
    TR.res = FV.eventsIn(TR.cams || allCams(), src.start - w, src.start + w)
      .map((e) => ({ id: e.id, e, s: e.id === src.id ? 1 : src.ent && e.ent === src.ent ? 0.78 + FV.rng(e.id)() * 0.14 : e.label === src.label && e.look === src.look ? 0.6 + FV.rng(e.id)() * 0.12 : 0 }))
      .filter((x) => x.s > 0.6);
    TR.busy = false;
    openTrace(TR.id);
  };
  const openTrace = (want) =>
    FV.desk.open($("#se"), {
      ids: () => TR.res.map((x) => x.id),
      head: () => {
        const n = TR.res.length - 1;
        return `<div class="row"><h2 class="grow trunc">${esc(FV.labelOf(FV.findEvent(TR.id)))}</h2>${FV.planned(PLAN)}</div><p class="sub cap">${TR.busy ? "正在比对其他摄像头" : n > 0 ? `${n} 个可能匹配，经过 ${new Set(TR.res.map((x) => x.e.cam)).size} 路摄像头。按外观推断，不代表确认为同一对象。` : "这段时间内没有可能匹配。放宽时间窗口或摄像头再试。"}</p>`;
      },
      sep: (a, b) => {
        if (!a) return "";
        const gap = FV.findEvent(b).start - FV.findEvent(a).end;
        return `<div class="rv-gap">${gap > 0 ? `<span class="mono">${FV.dur(gap)}</span> 后` : "同时出现"}</div>`;
      },
      meta: (id) => (id === TR.id ? `<span class="tag accent">追踪目标</span>` : `<span class="mono sub" data-tip="相似度">${Math.round(TR.res.find((x) => x.id === id).s * 100)}%</span>`),
      empty: () => (TR.busy ? skel : ""),
    }, want);
  const pick = () => {
    const l = FV.eventsIn(allCams(), FV.today, FV.now()).filter((e) => e.ent || e.sub || e.plate).reverse().slice(0, 12);
    return `<div class="stack"><div class="row"><p class="sub grow">选择一个人物或车辆，查看它在其他摄像头中的可能匹配。也可以在任意事件的详情中点「跨镜追踪」。</p>${FV.planned(PLAN)}</div><div class="cards">${l.map((e) => FV.card(e, { act: "tr.src", plain: true })).join("")}</div></div>`;
  };

  const tools = () => {
    if (page === "pick") return `<span class="grow"></span>`;
    if (page === "trace")
      return `${FV.seg("时间窗口", "tr.win", TR.win, [[30, "前后 30 分钟"], [60, "1 小时"], [180, "3 小时"]])}${btn(TR.cams ? `${TR.cams.length} 路摄像头` : "全部摄像头", { icon: "video", more: 1, cls: "ghost", d: { act: "tr.cams" } })}<span class="grow"></span><div class="cap-g glass">${FV.desk.pickBtn()}${btn("导出全部片段", { icon: "download", only: true, cls: "ghost", disabled: TR.res.length < 2, d: { act: "tr.export" } })}${btn("更换目标", { icon: "undo-2", only: true, cls: "ghost", d: { act: "tr.reset" } })}</div>`;
    return `<form class="se-f" data-form="search" role="search"><div class="with-ic">${ic("search")}<input class="input" id="q-text" type="search" aria-label="用文字描述要找的画面" placeholder="描述要找的画面" autocomplete="off" data-inp="se.type" value="${esc(Q.draft ?? Q.q)}"></div>${btn("以图搜图", { icon: "image-up", only: true, cls: "ghost", tip: "以图搜图，也可以把图片拖到页面上", d: { act: "se.file" } })}</form>
      ${FV.select("摄像头", Q.cam, [["", "全部摄像头"], ...FV.myCams().map((c) => [c.id, c.name])], { cls: "auto", d: { chg: "se.f", v: "cam" } })}
      ${page === "results" ? FV.select("对象", Q.label, [["", "全部对象"], ...Object.entries(FV.labels).map(([k, v]) => [k, v[0]])], { cls: "auto", d: { chg: "se.f", v: "label" } }) : ""}
      ${FV.select("时间", Q.time, Object.entries(TIMES), { cls: "auto", d: { chg: "se.f", v: "time" } })}
      ${page === "results" ? FV.desk.pickBtn() : btn("跨镜追踪", { icon: "route", only: true, cls: "ghost", d: { act: "tr.reset" } })}`;
  };

  FV.views.search = {
    title: () => (page === "trace" || page === "pick" ? "跨镜追踪" : "搜索"),
    back: () => page !== "home" && "#/search",
    tools,
    render(el, r, again) {
      const was = page;
      if (r.parts[1] === "trace") {
        const id = r.q.get("id");
        page = id && FV.findEvent(id) && FV.canSee(FV.findEvent(id).cam) ? "trace" : "pick";
        if (page === "trace" && id !== TR.id) Object.assign(TR, { id, win: 60, cams: null, res: [] });
      } else {
        for (const k of KEYS) Q[k] = r.q.get(k) || (k === "time" ? "d7" : "");
        if (!TIMES[Q.time]) Q.time = "d7";
        if (Q.img && !Q.file) Q.img = ""; /* A picture is not part of the address. */
        if (Q.cam && !FV.canSee(Q.cam)) Q.cam = "";
        const e = Q.event && FV.findEvent(Q.event);
        if (Q.event && !(e && FV.canSee(e.cam))) {
          FV.toast("这个对象已不存在，可能已按保留策略清理", { kind: "info" });
          Q.event = "";
        } else if (e && !Q.label && !semantic()) Q.label = e.label;
        Q.draft = null;
        page = ["q", "label", "like", "img", "sub", "plate"].some((k) => Q[k]) ? "results" : "home";
      }
      const desk = page === "results" || page === "trace";
      el.classList.toggle("v-review", desk);
      if (!$("#se") || was !== page) {
        FV.desk.leave();
        el.innerHTML = `<div id="se"></div>`;
      }
      FV.chrome();
      if (page === "results") again ? FV.desk.refresh() : find();
      else if (page === "trace") again ? FV.desk.refresh() : trace();
      else FV.paint($("#se"), page === "pick" ? pick() : home());
      if (page === "home" && !again) $("#q-text")?.focus({ preventScroll: true });
    },
    leave: () => {
      run++;
      FV.desk.leave();
    },
  };

  const setImg = (f) => {
    if (!f) return;
    if (!f.type.startsWith("image/")) return FV.toast("请选择图片文件", { kind: "error" });
    if (Q.file) URL.revokeObjectURL(Q.file.url);
    Q.file = { url: URL.createObjectURL(f), name: f.name };
    go({ ...fresh, img: String(Date.now()) });
  };
  const onPage = () => (page === "home" || page === "results") && $("#q-text");
  addEventListener("dragover", (e) => onPage() && e.preventDefault());
  addEventListener("drop", (e) => {
    if (!onPage()) return;
    e.preventDefault();
    setImg(e.dataTransfer.files[0]);
  });
  const ask = (t) => {
    t = t.trim();
    if (!t) return go({ ...fresh });
    recent = [t, ...recent.filter((x) => x !== t)].slice(0, 5);
    go({ ...fresh, label: page === "results" ? Q.label : "", q: t });
  };
  document.addEventListener("submit", (e) => {
    if (e.target.dataset.form !== "search") return;
    e.preventDefault();
    $("#q-text").blur();
    ask($("#q-text").value);
  });

  FV.on({
    "se.type": (el) => (Q.draft = el.value),
    "se.file": () => {
      const i = document.createElement("input");
      i.type = "file";
      i.accept = "image/*";
      i.onchange = () => setImg(i.files[0]);
      i.click();
    },
    "se.ask": (el) => ask(el.dataset.v),
    "se.home": () => FV.go("search"),
    "se.label": (el) => go({ ...fresh, label: el.dataset.v }),
    "se.pick": (el) => go({ ...fresh, label: el.dataset.v, event: el.dataset.id }),
    "se.f": (el) => go({ [el.dataset.v]: el.value }),
    "se.sort": (el) => ((Q.sort = el.dataset.v), FV.desk.refresh()),
    "tr.src": (el) => FV.go(`search/trace?id=${el.dataset.id}`),
    "tr.reset": () => FV.go("search/trace"),
    "tr.win": (el) => ((TR.win = +el.dataset.v), trace()),
    "tr.export": () => FV.exportEvents(TR.res.map((x) => x.id)),
    "tr.cams": () => {
      let l = TR.cams || allCams();
      const d = FV.dialog({ title: "摄像头范围", size: "s", body: `<div class="split" style="gap:0 16px">${FV.myCams().map((c) => FV.check(c.name, l.includes(c.id), { d: { v: c.id } })).join("")}</div>`, foot: btn("应用", { cls: "primary", d: { ok: 1 } }) });
      d.addEventListener("change", (e) => (l = e.target.checked ? [...l, e.target.dataset.v] : l.filter((x) => x !== e.target.dataset.v)));
      d.addEventListener("click", (e) => {
        if (!e.target.closest("[data-ok]")) return;
        if (!l.length) return FV.toast("至少选择一路摄像头", { kind: "info" });
        TR.cams = l.length === allCams().length ? null : l;
        d.close();
        trace();
      });
    },
  });
})();
