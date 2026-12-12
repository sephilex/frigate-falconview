/* Library: faces, plates, classification models and the chat assistant.
   Also home of the event card and the quick look used by chat answers. */
(() => {
  const FV = window.FV;
  const { $, esc, ic, btn } = FV;
  const allCams = () => FV.myCams().map((c) => c.id);
  const seen = (e) => FV.seen(e);

  const sevTag = (e) => `<span class="sevtag ${e.sev}">${ic(e.sev === "alert" ? "bell" : "scan-search", 12)}${e.sev === "alert" ? "告警" : "检测"}</span>`;

  FV.card = (e, o = {}) => `<article class="ev ${!seen(e) && !o.plain ? "new" : ""} ${o.picked ? "picked" : ""}">
    <button type="button" class="ev-in" data-act="${o.act || "ev.open"}" data-id="${e.id}" ${o.pick ? `aria-pressed="${!!o.picked}"` : ""}>
      <span class="thumb">${o.broken ? `<span style="position:absolute;inset:0;display:grid;place-items:center;color:var(--text-secondary)">${ic("image-off", 24)}</span>` : `<canvas class="scene" data-scene="${e.cam}" data-ev="${e.id}" data-plain></canvas>`}<span class="dur">${FV.dur(e.end - e.start)}</span></span>
      <span class="meta"><span class="ttl">${!seen(e) && !o.plain ? `<i class="dot" role="img" aria-label="未读"></i>` : ""}<span class="trunc">${esc(FV.labelOf(e))}</span>${o.score !== undefined ? `<span class="grow"></span><span class="mono sub">相似度 ${Math.round(o.score * 100)}%</span>` : ""}</span>
      <span class="sub trunc">${esc(FV.camName(e.cam))}，${esc(e.zone)}</span><span class="mono sub">${FV.dayStart(e.start) === FV.today ? "" : FV.md(e.start) + " "}${FV.hms(e.start)}</span>${o.desc ? `<span class="sub cap">${esc(e.desc)}</span>` : ""}</span>
      ${sevTag(e)}${o.pick ? `<span class="pick">${ic("check")}</span>` : ""}
    </button></article>`;

  /* Event detail dialog with a looping clip */
  const openEvent = (id) => {
    const e = FV.findEvent(id);
    if (!e) return;
    FV.setSeen([id], true);
    let t = e.start;
    let iv;
    const d = FV.dialog({
      title: `${FV.labelOf(e)}，${FV.camName(e.cam)}`, size: "l",
      body: `<div class="thumb" style="border-radius:12px"><canvas class="scene" id="ev-clip" aria-label="事件片段示意画面"></canvas></div>
        <div class="split" style="margin-top:16px"><div class="stack s"><p>${esc(e.desc)}。</p><div class="chips"><span class="tag ${e.sev === "alert" ? "alert" : "info"}">${e.sev === "alert" ? ic("bell", 12) + "告警" : "检测"}</span><span class="tag">${esc(e.zone)}</span>${e.plate ? `<span class="tag">${esc(e.plate)}</span>` : ""}</div></div>
        <dl class="kv"><dt>时间</dt><dd class="mono">${FV.md(e.start)} ${FV.hms(e.start)} 至 ${FV.hms(e.end)}</dd><dt>时长</dt><dd class="mono">${FV.dur(e.end - e.start)}</dd><dt>置信度</dt><dd class="mono">${Math.round(e.score * 100)}%</dd></dl></div>`,
      foot: `${btn("查找相似", { icon: "image", d: { like: 1 } })}${btn("跨镜追踪", { icon: "route", d: { tr: 1 } })}${btn("查看其他机位", { icon: "layout-grid", d: { wall: 1 } })}${btn("在时间轴中查看", { icon: "history", cls: "primary", d: { pb: 1 } })}`,
      onClose: () => {
        clearInterval(iv);
        FV.chrome();
        if ($("#lib-body")) paint();
      },
    });
    const cv = $("#ev-clip", d);
    const len = Math.max(6, e.end - e.start);
    const draw = () => FV.Scene.draw(cv, e.cam, { ts: t, events: [e], boxes: true });
    draw();
    iv = setInterval(() => {
      t += 0.125 * Math.max(1, len / 14);
      if (t > e.end) t = e.start;
      draw();
    }, FV.calm() ? 1000 : 125);
    d.addEventListener("click", (ev) => {
      const go = (h) => {
        d.close();
        FV.go(h);
      };
      if (ev.target.closest("[data-pb]")) go(`live/${e.cam}?t=${e.start}`);
      if (ev.target.closest("[data-wall]")) go(`live?t=${e.start}&anchor=${e.cam}`);
      if (ev.target.closest("[data-tr]")) go(`search/trace?id=${e.id}`);
      if (ev.target.closest("[data-like]")) {
        d.close();
        FV.findSimilar(e);
      }
    });
  };

  const TABS = [["faces", "人脸库"], ["plates", "车牌"], ["classify", "分类模型"], ["chat", "对话助手"]];
  const faceCv = (look) => `<span class="face"><canvas data-face="${look}"></canvas></span>`;
  FV.lib = {
    face: (f) => `<article class="card stack s"><div class="row">${faceCv(f.look)}<div class="grow"><div>${f.guess ? `可能是 <span class="strong">${esc(f.guess)}</span>` : `<span class="strong">未识别</span>`}</div><div class="sub">${esc(FV.camName(f.cam))}，<span class="mono">${FV.hms(f.ts)}</span></div></div><span class="mono sub" data-tip="识别置信度" tabindex="0">${Math.round(f.score * 100)}%</span></div><div class="row">${f.guess ? btn("确认", { cls: "grow", icon: "check", d: { act: "fa.ok", id: f.id } }) : ""}${btn(f.guess ? "其他人" : "选择是谁", { cls: "grow", more: 1, d: { act: "fa.pick", id: f.id }, attr: 'aria-haspopup="menu"' })}</div></article>`,
    person: (f) => `<article class="card row">${faceCv(f.look)}<div class="grow"><div class="strong trunc">${esc(f.name)}</div><div class="sub"><span class="mono">${f.count}</span> 张样本</div></div>${btn("查看事件", { cls: "ghost", d: { act: "fa.ev", id: f.name } })}</article>`,
    plate: (p) => `<article class="card stack s"><div class="row"><span class="plate">${esc(p.plate)}</span><span class="grow"></span><span class="sub"><span class="mono">${p.count}</span> 次</span></div><div>${p.name ? `<span class="strong">${esc(p.name)}</span>` : `<span class="sub">未命名</span>`}<div class="sub">最近 <span class="mono">${FV.md(p.last)} ${FV.hms(p.last)}</span></div></div><div class="row">${btn("查看事件", { cls: "grow", d: { act: "pl.ev", id: p.plate } })}${btn(p.name ? "重命名" : "命名", { cls: "grow ghost", d: { act: "pl.name", id: p.plate } })}</div></article>`,
    model: (m) => `<article class="card stack"><div class="card-h" style="margin:0"><h2 class="h3">${esc(m.name)}</h2><span class="tag">${m.type}</span></div><div class="thumb"><canvas class="scene" data-scene="${m.cam}" data-ts="${FV.at(13, 10)}" data-plain></canvas></div><div class="chips">${m.classes.map((c) => `<span class="tag">${esc(c)}</span>`).join("")}</div><dl class="kv"><dt>摄像头</dt><dd>${esc(FV.camName(m.cam))}</dd><dt>样本</dt><dd class="mono">${m.samples}</dd><dt>待标注</dt><dd class="mono">${m.pending}</dd><dt>上次训练</dt><dd class="mono">${FV.md(m.trained)} ${FV.hm(m.trained)}</dd></dl><div class="row wrap">${btn(`标注 ${m.pending} 张`, { disabled: !m.pending, d: { act: "cl.label", id: m.id } })}${btn("重新训练", { icon: "brain", d: { act: "cl.train", id: m.id } })}</div></article>`,
  };
  const faces = () => `<div class="stack l">
    <section class="stack"><div class="row"><h2>待确认</h2><span class="sub">确认后用于提高识别效果</span></div>${FV.faceTrain.length ? `<div class="lgrid">${FV.faceTrain.map(FV.lib.face).join("")}</div>` : `<p class="sub">没有待确认的人脸。新的识别结果会出现在这里。</p>`}</section>
    <section class="stack"><div class="row"><h2 class="grow">已登记的人</h2>${btn("登记新的人", { icon: "plus", d: { act: "fa.new" } })}</div><div class="lgrid">${FV.faces.map(FV.lib.person).join("")}</div></section></div>`;
  const plates = () => `<div class="lgrid">${FV.plates.map(FV.lib.plate).join("")}</div>`;
  const classify = () => `<div class="stack"><div class="row"><p class="sub grow">为特定场景训练小型分类模型，例如判断车库门是否打开。</p>${btn("新建模型", { icon: "plus", d: { act: "cl.new" } })}</div><div class="mgrid">${FV.models.map(FV.lib.model).join("")}</div></div>`;

  const chatLog = [{ me: false, t: "可以问我摄像头今天发生了什么，我会查询事件与审核记录，并附上对应片段。" }];
  const chat = () => `<div class="chat"><div class="chat-log" id="chat-log" role="log" aria-label="对话">${chatLog.map((m) => `<div class="msg ${m.me ? "me" : ""}">${m.busy ? `<span class="sub">正在查询事件</span>` : esc(m.t)}${m.tool ? `<div class="sub cap" style="margin-top:4px">${ic("wrench", 12).replace("<svg", '<svg style="display:inline;vertical-align:-2px"')} 已查询：${esc(m.tool)}</div>` : ""}${m.evs?.length ? `<div class="cards" style="margin-top:12px;grid-template-columns:repeat(auto-fill,minmax(180px,1fr))">${m.evs.map((e) => FV.card(e, { plain: true })).join("")}</div>` : ""}</div>`).join("")}</div><div class="chips">${["今天有谁来过前门", "包裹什么时候送到的", "车道今天有几辆车"].map((t) => `<button type="button" class="chip" data-act="ch.ask" data-v="${t}">${t}</button>`).join("")}</div><form data-form="chat"><input class="input" id="chat-q" aria-label="输入问题" placeholder="例如：今天有谁来过前门" autocomplete="off"><button type="submit" class="btn primary">${ic("send")}发送</button></form><p class="sub cap" style="margin-top:6px">示例回答由固定规则生成，没有调用语言模型。</p></div>`;
  const ask = async (t) => {
    if (!t.trim()) return;
    chatLog.push({ me: true, t }, { busy: true });
    paint();
    await FV.wait(900);
    chatLog.pop();
    const ev = (f, cams = allCams()) => FV.eventsIn(cams, FV.today, FV.now()).filter(f);
    if (/包裹|快递/.test(t)) {
      const e = ev((x) => x.ent === "courier" && x.cam === "front_door");
      chatLog.push({ t: `今天 ${FV.hm(e[0].start)} 有一位穿黄色工作服的快递员把纸箱放在前门门廊。`, tool: "事件，标签为人或包裹，摄像头为前门", evs: e });
    } else if (/车/.test(t)) {
      const e = ev((x) => x.label === "car", ["driveway"]);
      chatLog.push({ t: `车道今天共有 ${e.length} 次车辆事件，最近一次在 ${FV.hm(e.at(-1).start)}。`, tool: "事件，标签为汽车，摄像头为车道", evs: e.slice(-3) });
    } else if (/前门|谁|人/.test(t)) {
      const e = ev((x) => x.label === "person", ["front_door"]);
      chatLog.push({ t: `前门今天有 ${e.length} 次人物事件。识别出姓名的有：${[...new Set(e.map((x) => x.sub).filter(Boolean))].join("、") || "无"}。`, tool: "事件，标签为人，摄像头为前门", evs: e.slice(-3) });
    } else chatLog.push({ t: "原型只准备了关于前门访客、包裹与车道车辆的示例回答。可以试试下面的建议问题。" });
    paint();
  };

  const views = { faces, plates, classify, chat };
  let tab = "faces";
  const paint = () => {
    const el = $("#lib-body");
    if (!el) return;
    FV.paint(el, views[tab]());
    if (tab === "chat") $("#chat-log").scrollTop = 1e6;
  };
  FV.views.library = {
    title: "资料库",
    tools: () => FV.tabs("资料库", "library", TABS, tab),
    render(el, r) {
      tab = views[r.parts[1]] ? r.parts[1] : "faces";
      FV.paintTools();
      el.innerHTML = `<div id="lib-body"></div>`;
      paint();
    },
  };
  document.addEventListener("submit", (e) => {
    if (e.target.dataset.form !== "chat") return;
    e.preventDefault();
    ask($("#chat-q").value);
  });

  const nameDlg = (title, label, val, ok, run) => {
    const d = FV.dialog({ title, size: "s", body: FV.field(label, (id) => FV.input(id, { value: val }), { id: "nm" }), foot: `${btn("取消", { d: { no: 1 } })}${btn(ok, { cls: "primary", d: { ok: 1 } })}` });
    const go = () => {
      const v = $("#nm", d).value.trim();
      if (!v) return FV.setErr("nm", `请填写${label}`), $("#nm", d).focus();
      d.close();
      run(v);
    };
    d.addEventListener("click", (e) => (e.target.closest("[data-ok]") ? go() : e.target.closest("[data-no]") && d.close()));
    $("#nm", d).addEventListener("keydown", (e) => e.key === "Enter" && !e.isComposing && go());
    $("#nm", d).select();
  };
  FV.nameDlg = nameDlg;
  FV.on({
    "ev.open": (el) => openEvent(el.dataset.id),
    "fa.ok": (el) => {
      const f = FV.faceTrain.find((x) => x.id === el.dataset.id);
      assignFace(f, f.guess);
    },
    "fa.pick": (el) => {
      const f = FV.faceTrain.find((x) => x.id === el.dataset.id);
      FV.menu(el, [{ head: "这是谁" }, ...FV.faces.map((p) => ({ label: p.name, icon: "user", run: () => assignFace(f, p.name) })), { label: "不是任何人，移除", icon: "trash-2", run: () => ((FV.faceTrain = FV.faceTrain.filter((x) => x !== f)), paint(), FV.toast("已移除")) }], { end: true });
    },
    "fa.new": () => nameDlg("登记新的人", "姓名", "", "登记", (v) => (FV.faces.push({ name: v, count: 0, look: 3 }), paint(), FV.toast(`已登记${v}，可从待确认列表添加样本`))),
    "pl.name": (el) => {
      const p = FV.plates.find((x) => x.plate === el.dataset.id);
      nameDlg(`为 ${p.plate} 命名`, "名称", p.name, "保存", (v) => ((p.name = v), paint(), FV.toast("车牌名称已保存")));
    },
    "pl.ev": (el) => FV.go(`search?plate=${encodeURIComponent(el.dataset.id)}`),
    "fa.ev": (el) => FV.go(`search?sub=${encodeURIComponent(el.dataset.id)}`),
    "cl.new": () => nameDlg("新建分类模型", "模型名称", "", "新建模型", (v) => (FV.models.push({ id: `m${Date.now()}`, name: v, type: "状态分类", cam: "garage", classes: ["类别 1", "类别 2"], samples: 0, pending: 0, trained: FV.now() }), paint(), FV.toast("模型已新建，添加样本后可以训练"))),
    "cl.label": (el) => {
      const m = FV.models.find((x) => x.id === el.dataset.id);
      const body = () => `<div class="thumb"><canvas class="scene" data-scene="${m.cam}" data-ts="${FV.at(8 + m.pending, 10)}"></canvas></div><p style="margin:12px 0">这张画面属于哪一类？还剩 <span class="mono">${m.pending}</span> 张。</p><div class="row wrap">${m.classes.map((c) => btn(c, { d: { c } })).join("")}${btn("跳过", { cls: "ghost", d: { c: "" } })}</div>`;
      const d = FV.dialog({ title: `标注：${m.name}`, body: body(), onClose: paint });
      d.addEventListener("click", (e) => {
        const b = e.target.closest("[data-c]");
        if (!b) return;
        m.pending--;
        if (b.dataset.c) m.samples++;
        if (m.pending > 0) d.set("b", body());
        else d.close();
      });
    },
    "cl.train": async (el) => {
      const m = FV.models.find((x) => x.id === el.dataset.id);
      const done = FV.busy(el, "训练中");
      await FV.wait(1800);
      done();
      m.trained = FV.now();
      paint();
      FV.toast(`${m.name}训练完成，已即时生效`);
    },
    "ch.ask": (el) => ask(el.dataset.v),
  });
  const assignFace = (f, name) => {
    FV.faces.find((p) => p.name === name).count++;
    FV.faceTrain = FV.faceTrain.filter((x) => x !== f);
    paint();
    FV.toast(`已添加到${name}的样本`);
  };

})();
