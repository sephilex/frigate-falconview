/* Exports: collections, a grid of clips and a player for the selected one.
   Collections map to the upstream cases endpoints; changing them is for admins. */
(() => {
  const FV = window.FV;
  const { $, $$, esc, ic, btn } = FV;

  const X = { q: "", c: "all", cur: null, t: 0, play: false, pick: false, sel: new Set(), last: null };
  let timer;
  let waiting = 0;
  let raf = 0;
  let prev = 0;
  const ex = (id) => FV.exports.find((x) => x.id === id);
  const mine = () => FV.exports.filter((x) => FV.canSee(x.cam));
  const busy = (x) => x.busy && x.busy > FV.now();
  const inC = (c) => mine().filter((x) => c === "all" || (c === "none" ? !x.caseId : x.caseId === c));
  const list = () => inC(X.c).filter((x) => !X.q || `${x.name} ${FV.camName(x.cam)}`.toLowerCase().includes(X.q.toLowerCase()));
  const size = (mb) => (mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${mb} MB`);
  const noFile = (t) => FV.toast(`原型没有真实视频文件，接入后端后会${t}`, { kind: "info" });

  /* Collections */
  FV.collection = (id, name, icon, n, on, cls = "") => `<button type="button" class="xs ${cls}" data-act="ex.c" data-v="${id}" ${id === "all" ? "" : `data-drop="${id}"`} ${on ? 'aria-current="true"' : ""}>${ic(icon, 18)}<span class="grow trunc">${esc(name)}</span><span class="mono sub">${n}</span></button>`;
  const side = () => {
    const item = (id, name, icon) => FV.collection(id, name, icon, inC(id).length, X.c === id);
    return `${item("all", "全部导出", "film")}${item("none", "未归入合集", "square-dashed")}<div class="row xs-h"><h2 class="grow">合集</h2>${FV.admin() ? btn("新建合集", { icon: "folder-plus", only: true, cls: "ghost sm", d: { act: "ex.case" } }) : ""}</div>${FV.cases.map((c) => item(c.id, c.name, "folder")).join("") || `<p class="sub cap" style="padding:4px 10px">还没有合集。${FV.admin() ? "新建后，把导出拖进来归类。" : ""}</p>`}`;
  };

  /* Grid */
  FV.exportCard = (x, o) => `<button type="button" class="xc" data-act="ex.open" data-id="${x.id}" ${o.pick ? `aria-pressed="${!!o.picked}"` : o.on ? 'aria-current="true"' : ""}>
      <span class="thumb"><canvas class="scene" data-scene="${x.cam}" data-ts="${x.start + (x.end - x.start) / 3}" data-plain data-lazy></canvas>${o.pick ? `<span class="pick">${ic("check")}</span>` : ""}<span class="dur">${busy(x) ? "处理中" : FV.dur(x.end - x.start)}</span></span>
      <span class="strong trunc">${esc(x.name)}</span><span class="sub trunc">${esc(FV.camName(x.cam))}，<span class="mono">${FV.md(x.start)} ${FV.hm(x.start)}</span></span></button>`;
  const card = (x) => FV.exportCard(x, { on: X.cur === x.id, pick: X.pick, picked: X.sel.has(x.id) });
  const main = () => {
    const c = FV.cases.find((k) => k.id === X.c);
    const l = list();
    const all = inC(X.c);
    const head = c
      ? `<header class="row top"><div class="grow"><h2 class="trunc">${esc(c.name)}</h2><p class="sub">${c.desc ? `${esc(c.desc)}，` : ""}${all.length} 段，约 ${size(all.reduce((n, x) => n + x.mb, 0))}</p></div>${btn("打包下载", { icon: "download", disabled: !all.length, d: { act: "ex.zip" } })}${FV.admin() ? btn("合集操作", { icon: "ellipsis", only: true, cls: "ghost", d: { act: "ex.cmenu" }, attr: 'aria-haspopup="menu"' }) : ""}</header>`
      : "";
    const none = X.q
      ? FV.empty("filter", "没有匹配的导出", "换一个关键词试试。", btn("清除搜索", { d: { act: "ex.clear" } }))
      : c
        ? FV.empty("folder", "这个合集还是空的", FV.admin() ? "把导出拖到左侧的合集上，或用多选批量移入。" : "管理员归类后会出现在这里。", "")
        : X.c === "none" && mine().length
          ? FV.empty("check-check", "全部导出都已归类", "新的导出会先出现在这里。", "")
          : FV.empty("film", "还没有导出", "在录像的时间轴上选择区间，或在这里指定时间创建。", btn("新建导出", { cls: "primary", icon: "plus", d: { act: "ex.new" } }), 2);
    return `${head}${l.length ? `<div class="xgrid">${l.map(card).join("")}</div>` : none}
      ${X.pick ? `<div class="batch" role="region" aria-label="批量操作"><span class="strong">已选 ${X.sel.size} 段</span>${btn("全选", { cls: "sm link", d: { act: "ex.all" } })}<span class="grow"></span>${FV.admin() ? btn("移到合集", { icon: "folder", disabled: !X.sel.size, d: { act: "ex.move" } }) : ""}${btn("下载", { icon: "download", disabled: !X.sel.size, d: { act: "ex.dl" } })}${FV.admin() ? btn("删除", { icon: "trash-2", disabled: !X.sel.size, d: { act: "ex.del" } }) : ""}</div>` : ""}`;
  };

  /* Selected clip */
  const info = () => {
    const x = X.cur && ex(X.cur);
    if (!x) return `<p class="sub">选择一段导出，在这里播放并查看详情。</p>`;
    const len = x.end - x.start;
    const c = FV.cases.find((k) => k.id === x.caseId);
    return `<div class="stack s"><div class="thumb xp-v"><canvas class="scene" id="xp-cv" aria-hidden="true"></canvas>${busy(x) ? `<span class="xp-b">${ic("loader")}处理中，完成后可以播放</span>` : `<button type="button" class="t-open" data-act="ex.play" aria-label="播放或暂停 ${esc(x.name)}"></button>`}</div>
      <div class="row">${btn(X.play ? "暂停" : "播放", { icon: X.play ? "pause" : "play", only: true, cls: "primary", disabled: busy(x), d: { act: "ex.play" } })}<input type="range" id="xp-seek" min="0" max="${len}" step="0.1" value="${X.t}" aria-label="播放进度" data-inp="ex.seek" ${busy(x) ? "disabled" : ""}><span class="mono" id="xp-time"></span></div></div>
      <div class="row"><h2 class="grow">${esc(x.name)}</h2>${FV.admin() ? btn("重命名", { icon: "pencil", only: true, cls: "ghost", d: { act: "ex.ren" } }) : ""}</div>
      <div class="stack s">${btn("下载", { icon: "download", cls: "primary block", disabled: busy(x), d: { act: "ex.dl1" } })}${btn("在时间轴中查看", { icon: "history", cls: "block", d: { act: "ex.line" } })}</div>
      <dl class="kv"><dt>摄像头</dt><dd>${esc(FV.camName(x.cam))}</dd><dt>开始时间</dt><dd class="mono">${FV.md(x.start)} ${FV.hms(x.start)}</dd><dt>时长</dt><dd class="mono">${FV.dur(len)}</dd><dt>大小</dt><dd class="mono">约 ${size(x.mb)}</dd><dt>合集</dt><dd>${c ? esc(c.name) : `<span class="sub">未归入</span>`}</dd></dl>
      ${FV.admin() ? `<div class="row">${btn("移到合集", { icon: "folder", cls: "grow", d: { act: "ex.move1" } })}${btn("删除", { icon: "trash-2", cls: "grow", d: { act: "ex.del1" } })}</div>` : ""}`;
  };
  const frame = () => {
    const x = X.cur && ex(X.cur);
    const cv = $("#xp-cv");
    if (!x || !cv) return;
    FV.Scene.draw(cv, x.cam, { ts: x.start + X.t, osd: false });
    const s = $("#xp-seek");
    s.value = X.t;
    $("#xp-time").textContent = FV.dur(X.t);
  };
  const ro = new ResizeObserver(() => frame());
  const loop = (now) => {
    raf = requestAnimationFrame(loop);
    const dt = Math.min(0.5, (now - prev) / 1000);
    if (dt < 1 / 24) return;
    prev = now;
    const x = X.play && ex(X.cur);
    if (!x || document.hidden) return;
    X.t = Math.min(X.t + dt, x.end - x.start);
    if (X.t >= x.end - x.start) {
      X.play = false;
      pInfo();
    } else frame();
  };

  const pSide = () => FV.paint($("#xp-side"), side());
  const pMain = () => FV.paint($("#xp-main"), main());
  const pInfo = () => {
    FV.paint($("#xp-info"), info());
    const cv = $("#xp-cv");
    if (cv) ro.observe(cv);
    frame();
  };
  const paint = () => {
    if (!$("#xp-main")) return;
    if (X.c !== "all" && X.c !== "none" && !FV.cases.some((c) => c.id === X.c)) X.c = "all";
    if (!list().some((x) => x.id === X.cur)) select(list()[0]?.id || null);
    FV.paintTools();
    pSide();
    pMain();
    pInfo();
  };
  const select = (id, play) => {
    X.cur = id;
    X.t = 0;
    X.play = !!(play && id && !busy(ex(id)));
  };

  FV.views.exports = {
    title: "导出",
    tools: () => `<div class="with-ic se-f">${ic("search")}<input class="input" id="ex-q" type="search" data-inp="ex.q" aria-label="搜索导出" placeholder="搜索名称或摄像头" value="${esc(X.q)}"></div><span class="grow"></span>${btn("新建导出", { icon: "plus", d: { act: "ex.new" } })}<div class="cap-g glass">${btn(X.pick ? "退出多选" : "多选", { icon: "square-check-big", only: true, cls: "ghost", pressed: X.pick, d: { act: "ex.pick" } })}</div>`,
    render(el) {
      if (!$("#xp-main")) {
        el.innerHTML = `<div class="xp"><nav id="xp-side" class="xp-side" aria-label="合集"></nav><section id="xp-main" class="xp-main" aria-label="导出列表"></section><aside id="xp-info" class="rv-info" aria-label="导出详情"></aside></div>`;
        $("#xp-main").addEventListener("pointerdown", (e) => {
          const b = e.target.closest(".xc");
          if (!b || !FV.admin()) return;
          const ids = X.pick && X.sel.has(b.dataset.id) ? [...X.sel] : [b.dataset.id];
          FV.drag(e, {
            label: () => (ids.length > 1 ? `${ids.length} 段导出` : ex(ids[0]).name),
            target: (n) => n?.closest("[data-drop]"),
            drop: (t) => moveTo(ids, t.dataset.drop),
          });
        });
      }
      paint();
      clearInterval(timer);
      timer = setInterval(() => {
        const n = FV.exports.filter(busy).length;
        if (n < waiting) paint(); /* A clip finished processing. */
        waiting = n;
      }, 1000);
      cancelAnimationFrame(raf);
      prev = performance.now();
      raf = requestAnimationFrame(loop);
    },
    leave() {
      clearInterval(timer);
      cancelAnimationFrame(raf);
      ro.disconnect();
      X.play = false;
      X.pick = false;
      X.sel.clear();
    },
  };

  /* Changes */
  const moveTo = (ids, to) => {
    const was = ids.map((id) => [id, ex(id).caseId]);
    ids.forEach((id) => (ex(id).caseId = to === "none" ? undefined : to));
    X.pick = false;
    X.sel.clear();
    paint();
    const name = to === "none" ? "未归入合集" : `「${FV.cases.find((c) => c.id === to).name}」`;
    FV.toast(`${ids.length > 1 ? `${ids.length} 段导出` : "导出"}已移到${name}`, { action: "撤销", run: () => (was.forEach(([id, c]) => ex(id) && (ex(id).caseId = c)), paint()) });
  };
  const askMove = (ids) => {
    const d = FV.dialog({ title: ids.length > 1 ? `移动 ${ids.length} 段导出` : "移到合集", size: "s", body: `<div class="list">${[...FV.cases, { id: "none", name: "不归入合集" }].map((c) => `<button type="button" class="li" data-c="${c.id}">${ic(c.id === "none" ? "square-dashed" : "folder")}<span class="body">${esc(c.name)}</span></button>`).join("")}<button type="button" class="li" data-c="new">${ic("folder-plus")}<span class="body">新建合集</span></button></div>` });
    d.addEventListener("click", (e) => {
      const b = e.target.closest("[data-c]");
      if (!b) return;
      d.close();
      if (b.dataset.c === "new") editCase(null, (c) => moveTo(ids, c.id));
      else moveTo(ids, b.dataset.c);
    });
  };
  const askDel = async (ids) => {
    if (!(await FV.confirm({ title: `删除 ${ids.length} 段导出？`, text: "删除后无法恢复。原始录像不受影响。", ok: "删除", danger: true }))) return;
    FV.exports = FV.exports.filter((x) => !ids.includes(x.id));
    X.pick = false;
    X.sel.clear();
    paint();
    FV.toast(`已删除 ${ids.length} 段导出`);
  };
  const editCase = (c, done) => {
    const d = FV.dialog({
      title: c ? "编辑合集" : "新建合集", size: "s",
      body: `<div class="stack">${FV.field("名称", (id) => FV.input(id, { value: c?.name || "", ph: "例如：12 月门廊包裹", attr: 'maxlength="100"' }), { id: "cs-n" })}${FV.field("说明", (id) => FV.input(id, { value: c?.desc || "", ph: "可留空" }), { id: "cs-d" })}</div>`,
      foot: `${btn("取消", { d: { x: 1 } })}${btn(c ? "保存" : "新建合集", { cls: "primary", d: { ok: 1 } })}`,
    });
    const ok = () => {
      const name = $("#cs-n", d).value.trim();
      if (!name) return FV.setErr("cs-n", "请填写名称"), $("#cs-n", d).focus();
      const desc = $("#cs-d", d).value.trim();
      if (c) Object.assign(c, { name, desc });
      else FV.cases.unshift((c = { id: `c${Date.now()}`, name, desc }));
      d.close();
      paint();
      if (done) done(c);
      else FV.toast("合集已保存");
    };
    d.addEventListener("click", (e) => e.target.closest("[data-ok]") && ok());
    d.addEventListener("keydown", (e) => e.key === "Enter" && !e.isComposing && e.target.tagName === "INPUT" && ok());
  };
  const delCase = (c) => {
    const n = FV.exports.filter((x) => x.caseId === c.id).length;
    const d = FV.dialog({
      title: `删除合集「${c.name}」？`, size: "s",
      body: `<p class="sub">${n ? `其中的 ${n} 段导出默认保留，会回到「未归入合集」。` : "这个合集是空的。"}</p>${n ? `<div style="margin-top:8px">${FV.check(`同时删除这 ${n} 段导出，无法恢复`, false, { d: { all: 1 } })}</div>` : ""}`,
      foot: `<button type="button" class="btn" data-x autofocus>取消</button>${btn("删除合集", { cls: "danger", d: { ok: 1 } })}`,
    });
    d.addEventListener("click", (e) => {
      if (!e.target.closest("[data-ok]")) return;
      const both = $("[data-all]", d)?.checked;
      FV.exports = FV.exports.filter((x) => !(both && x.caseId === c.id));
      FV.exports.forEach((x) => x.caseId === c.id && (x.caseId = undefined));
      FV.cases.splice(FV.cases.indexOf(c), 1);
      X.c = "all";
      d.close();
      paint();
      FV.toast("合集已删除");
    });
  };

  /* New export: several cameras over one period. */
  const create = () => {
    let cams = [X.cur ? ex(X.cur).cam : FV.myCams()[0]?.id].filter(Boolean);
    const t = FV.now() - 600;
    const iso = (d) => FV.ymd(d);
    const d = FV.dialog({
      title: "新建导出",
      body: `<div class="stack"><fieldset><legend class="strong">摄像头</legend><div class="split" style="gap:0 16px">${FV.myCams().map((c) => FV.check(c.name, cams.includes(c.id), { d: { cam: c.id } })).join("")}</div></fieldset>
        <div class="x3">${FV.field("日期", (id) => FV.input(id, { type: "date", value: iso(t), attr: `min="${iso(FV.addDays(FV.today, 1 - FV.RETAIN))}" max="${iso(FV.now())}"` }), { id: "xn-d" })}${FV.field("开始", (id) => FV.input(id, { type: "time", value: FV.hms(t), attr: 'step="1"' }), { id: "xn-a" })}${FV.field("结束", (id) => FV.input(id, { type: "time", value: FV.hms(t + 300), attr: 'step="1"' }), { id: "xn-b" })}</div>
        ${FV.admin() && FV.cases.length ? FV.field("放入合集", (id) => FV.select("放入合集", X.c, [["", "不归入"], ...FV.cases.map((c) => [c.id, c.name])], { id }), { id: "xn-c" }) : ""}<p class="sub" id="xn-s" role="status"></p></div>`,
      foot: `${btn("取消", { d: { x: 1 } })}${btn("创建导出", { cls: "primary", d: { ok: 1 } })}`,
    });
    const read = () => {
      const at = (v) => new Date(`${$("#xn-d", d).value}T${v}`).getTime() / 1000;
      return [at($("#xn-a", d).value), at($("#xn-b", d).value)];
    };
    const sum = () => {
      const [a, b] = read();
      const has = b > a ? cams.filter((c) => FV.ranges(c, a, b).length) : [];
      $("#xn-s", d).textContent = !(b > a) ? "" : has.length ? `${has.length} 段，每段 ${FV.dur(b - a)}，约 ${size(Math.max(1, Math.round(has.reduce((n, c) => n + ((b - a) * FV.camById(c).kbps) / 8000, 0))))}${has.length < cams.length ? `。${cams.length - has.length} 路在这段时间没有录像，会跳过` : ""}` : cams.length ? "所选摄像头在这段时间没有录像" : "至少选择一路摄像头";
      return has;
    };
    d.addEventListener("input", (e) => {
      const c = e.target.dataset.cam;
      if (c) cams = e.target.checked ? [...cams, c] : cams.filter((x) => x !== c);
      FV.setErr("xn-b", "");
      sum();
    });
    sum();
    d.addEventListener("click", async (e) => {
      const ok = e.target.closest("[data-ok]");
      if (!ok) return;
      const [a, b] = read();
      if (!(b > a)) return FV.setErr("xn-b", "结束时间必须晚于开始时间"), $("#xn-b", d).focus();
      if (b > FV.now()) return FV.setErr("xn-b", "结束时间还没有到"), $("#xn-b", d).focus();
      const has = sum();
      if (!has.length) return;
      const to = $("#xn-c", d)?.value || undefined;
      FV.busy(ok, "创建中");
      await FV.wait(600);
      has.forEach((cam, i) => FV.exports.unshift({ id: `n${Date.now()}${i}`, name: `${FV.camName(cam)} ${FV.md(a)} ${FV.hm(a)}`, cam, start: a, end: b, caseId: to, mb: Math.max(1, Math.round(((b - a) * FV.camById(cam).kbps) / 8000)), busy: FV.now() + 6 }));
      d.close();
      X.q = "";
      if (X.c !== "all") X.c = to || "all";
      select(FV.exports[0].id);
      paint();
      FV.toast(has.length > 1 ? `${has.length} 段导出已创建` : "导出已创建");
    });
  };

  FV.on({
    "ex.q": (el) => {
      X.q = el.value;
      if (!list().some((x) => x.id === X.cur)) select(list()[0]?.id || null);
      pMain();
      pInfo();
    },
    "ex.clear": () => ((X.q = ""), paint()),
    "ex.c": (el) => ((X.c = el.dataset.v), X.sel.clear(), paint()),
    "ex.open": (el, e) => {
      if (FV.dragged) return;
      const id = el.dataset.id;
      if (!X.pick) {
        select(id, true);
        $$(".xc").forEach((n) => (n.dataset.id === id ? n.setAttribute("aria-current", "true") : n.removeAttribute("aria-current")));
        return pInfo();
      }
      const l = list().map((x) => x.id);
      if (e?.shiftKey && X.last) {
        const [a, b] = [l.indexOf(X.last), l.indexOf(id)].sort((p, q) => p - q);
        l.slice(a, b + 1).forEach((i) => X.sel.add(i));
      } else if (!X.sel.delete(id)) X.sel.add(id);
      X.last = id;
      pMain();
    },
    "ex.pick": () => ((X.pick = !X.pick), X.sel.clear(), (X.last = null), FV.paintTools(), pMain()),
    "ex.all": () => (list().forEach((x) => X.sel.add(x.id)), pMain()),
    "ex.play": () => {
      const x = ex(X.cur);
      X.play = !X.play;
      if (X.play && X.t >= x.end - x.start - 0.2) X.t = 0;
      pInfo();
    },
    "ex.seek": (el) => ((X.t = +el.value), frame()),
    "ex.line": () => FV.go(`live/${ex(X.cur).cam}?t=${Math.round(ex(X.cur).start + X.t)}`),
    "ex.ren": () => FV.nameDlg("重命名导出", "名称", ex(X.cur).name, "重命名", (v) => ((ex(X.cur).name = v), paint(), FV.toast("导出已重命名"))),
    "ex.dl": () => noFile("打包下载"),
    "ex.dl1": () => noFile("开始下载"),
    "ex.zip": () => noFile("把整个合集打包为 ZIP 下载"),
    "ex.move": () => askMove([...X.sel]),
    "ex.move1": () => askMove([X.cur]),
    "ex.del": () => askDel([...X.sel]),
    "ex.del1": () => askDel([X.cur]),
    "ex.case": () => editCase(null, (c) => ((X.c = c.id), paint(), FV.toast("合集已新建"))),
    "ex.cmenu": (el) => {
      const c = FV.cases.find((k) => k.id === X.c);
      FV.menu(el, [{ label: "编辑名称与说明", icon: "pencil", run: () => editCase(c) }, { label: "删除合集", icon: "trash-2", run: () => delCase(c) }], { end: true });
    },
    "ex.new": create,
  });
})();
