/* Visual canvas workbench (zones, masks, motion tuner, triggers) and the camera wizard. */
(() => {
  const FV = window.FV;
  const { $, $$, esc, ic, btn } = FV;

  const KIND = {
    zone: ["区域", "#5E9BEB", "pentagon"], motion: ["运动遮罩", "#F5A524", "activity"], object: ["对象遮罩", "#E9EAEC", "square-dashed"],
  };
  const shapes = {
    front_door: [
      { id: "porch", kind: "zone", name: "门廊", pts: [[0.28, 0.68], [0.7, 0.68], [0.76, 0.82], [0.2, 0.82]] },
      { id: "steps", kind: "zone", name: "台阶", pts: [[0.2, 0.83], [0.76, 0.83], [0.85, 0.96], [0.1, 0.96]] },
      { id: "plant", kind: "motion", name: "盆栽", pts: [[0.78, 0.38], [0.94, 0.38], [0.94, 0.7], [0.78, 0.7]] },
    ],
    driveway: [
      { id: "entry", kind: "zone", name: "车道入口", pts: [[0.55, 0.4], [0.72, 0.4], [0.78, 0.56], [0.46, 0.56]] },
      { id: "parking", kind: "zone", name: "停车位", pts: [[0.45, 0.58], [0.79, 0.58], [0.92, 0.95], [0.18, 0.95]] },
      { id: "trees", kind: "motion", name: "树木", pts: [[0, 0.02], [0.42, 0.05], [0.4, 0.36], [0, 0.38]] },
    ],
  };
  const trig = [
    { id: "g1", cam: "front_door", name: "有人放下包裹", type: "文字", text: "有人在门口放下纸箱", th: 0.75, on: true },
    { id: "g2", cam: "driveway", name: "银色轿车", type: "图片", text: "参考图：12-11 14:22:41", th: 0.8, on: true },
  ];
  const W = { cam: "front_door", tab: "shapes", sel: null, draw: null };
  const of = (c) => (shapes[c] ||= [{ id: "z1", kind: "zone", name: FV.camById(c)?.zones[0] || "区域 1", pts: [[0.25, 0.5], [0.75, 0.5], [0.8, 0.92], [0.2, 0.92]] }]);
  let host;

  /* Every geometry change becomes one unsaved item with its original value. */
  const orig = new Map();
  const coords = (p) => p.map(([x, y]) => `${x.toFixed(3)},${y.toFixed(3)}`).join(",");
  const touch = (s, o = {}) => {
    const cam = W.cam;
    const id = `shape|${cam}|${s.id}`;
    if (!orig.has(id)) orig.set(id, o.added ? null : structuredClone(o.before || s));
    const was = orig.get(id);
    const list = of(cam);
    const restore = (v, arr = of(cam)) => {
      const i = arr.findIndex((x) => x.id === s.id);
      if (!v) i >= 0 && arr.splice(i, 1);
      else if (i >= 0) arr[i] = structuredClone(v);
      else arr.push(structuredClone(v));
    };
    const gone = !list.includes(s);
    if (gone && !was) {
      orig.delete(id);
      return FV.stage(id, null);
    }
    if (!gone && was && was.name === s.name && coords(was.pts) === coords(s.pts)) {
      orig.delete(id);
      return FV.stage(id, null);
    }
    FV.stage(id, {
      label: `${KIND[s.kind][0]}：${s.name}`, path: `cameras.${cam}.${s.kind === "zone" ? `zones.${s.id}.coordinates` : s.kind === "motion" ? `motion.mask.${s.id}` : `objects.mask.${s.id}`}`,
      from: was ? `${was.name} ${coords(was.pts)}` : "（无）", to: gone ? "（删除）" : `${s.name} ${coords(s.pts)}`, eff: "now", cam,
      apply: () => orig.delete(id), undo: () => restore(was), discard: () => (restore(was), orig.delete(id)),
    });
  };
  /* Dropping a draft must also restore the shape on the canvas. */
  const stage0 = FV.stage;
  FV.stage = (id, d) => {
    if (!d && id.startsWith("shape|")) FV.drafts.get(id)?.discard?.();
    stage0(id, d);
  };
  const clear0 = FV.drafts.clear.bind(FV.drafts);
  FV.drafts.clear = () => {
    [...FV.drafts.values()].forEach((d) => d.discard?.());
    clear0();
  };

  const svg = () => {
    const list = of(W.cam);
    const poly = (s) => `<polygon class="shape" data-s="${s.id}" points="${s.pts.map(([x, y]) => `${x * 100},${y * 100}`).join(" ")}" fill="${KIND[s.kind][1]}" fill-opacity="${s.id === W.sel ? 0.38 : 0.2}" stroke="${KIND[s.kind][1]}" ${s.kind === "zone" ? "" : 'stroke-dasharray="6 5"'}/>`;
    const d = W.draw?.pts || [];
    return `<svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">${list.map(poly).join("")}${d.length ? `<polyline class="shape" points="${d.map(([x, y]) => `${x * 100},${y * 100}`).join(" ")}" fill="none" stroke="#fff"/>` : ""}</svg>`;
  };
  const overlay = () => {
    const s = of(W.cam).find((x) => x.id === W.sel);
    const pt = (p, i, t) => `<button type="button" class="pt" data-p="${i}" style="left:${p[0] * 100}%;top:${p[1] * 100}%" aria-label="${t}顶点 ${i + 1}，横 ${Math.round(p[0] * 100)}%，纵 ${Math.round(p[1] * 100)}%。方向键移动，Delete 删除"></button>`;
    const mid = (a) => [a.reduce((n, p) => n + p[0], 0) / a.length, a.reduce((n, p) => n + p[1], 0) / a.length];
    return svg() + (W.draw ? W.draw.pts.map((p, i) => pt(p, i, "新")).join("") : of(W.cam).map((x) => { const m = mid(x.pts); return `<span class="lbl" style="left:${m[0] * 100}%;top:${m[1] * 100}%">${esc(x.name)}</span>`; }).join("") + (s ? s.pts.map((p, i) => pt(p, i, s.name)).join("") : ""));
  };

  const shapePanel = () => {
    const s = of(W.cam).find((x) => x.id === W.sel);
    if (W.draw)
      return `<section class="card stack"><h2 class="h3">绘制${KIND[W.draw.kind][0]}</h2><p class="sub">在画面上依次点按添加顶点，至少 3 个。已添加 <span class="mono">${W.draw.pts.length}</span> 个。</p><div class="row wrap">${btn("完成", { cls: "primary", icon: "check", disabled: W.draw.pts.length < 3, d: { act: "wb.done" } })}${btn("撤回一点", { icon: "undo-2", disabled: !W.draw.pts.length, d: { act: "wb.back" } })}${btn("取消", { cls: "ghost", d: { act: "wb.cancel" } })}</div>${btn("从画面中央的矩形开始", { cls: "sm", icon: "square", d: { act: "wb.rect" } })}</section>`;
    return `<section class="card stack s"><div class="row wrap" style="gap:8px">${Object.entries(KIND).map(([k, v]) => btn(v[0], { cls: "sm", icon: "plus", d: { act: "wb.new", v: k } })).join("")}</div><span>${FV.effTag("now")}</span></section>
      <section class="card flush list">${of(W.cam).map((x) => `<button type="button" class="li" data-act="wb.sel" data-id="${x.id}" aria-pressed="${x.id === W.sel}" style="${x.id === W.sel ? "background:var(--accent-soft)" : ""}">${ic(KIND[x.kind][2])}<span class="body">${esc(x.name)}<br><span class="sub cap">${KIND[x.kind][0]}</span></span>${FV.drafts.has(`shape|${W.cam}|${x.id}`) ? `<span class="mod">已修改</span>` : ""}</button>`).join("") || `<p class="sub" style="padding:16px">还没有区域或遮罩。</p>`}</section>
      ${s ? `<section class="card stack"><div class="field"><label for="wb-n">名称</label><input class="input" id="wb-n" value="${esc(s.name)}" data-chg="wb.name"></div><div class="field"><label for="wb-c">坐标</label><span class="hint">相对坐标，依次为每个顶点的横、纵位置</span><textarea class="input mono" id="wb-c" data-chg="wb.coords" spellcheck="false">${coords(s.pts)}</textarea><div class="err" id="wb-c-err" role="alert" hidden></div></div><div class="row wrap">${btn("添加顶点", { cls: "sm", icon: "plus", d: { act: "wb.addPt" } })}${btn("删除", { cls: "sm", icon: "trash-2", d: { act: "wb.del" } })}</div></section>` : `<p class="sub cap">选择一个形状后，可以拖动顶点，或用方向键微调。</p>`}`;
  };
  const tune = (k) => FV.val(W.cam, k);
  const tunePanel = () => {
    const row = (key, label, min, max) => `<div class="field"><label for="tn-${key}">${label}</label><div class="row"><input type="range" min="${min}" max="${max}" value="${tune(key)}" aria-label="${label}滑块" data-inp="wb.tune" data-key="${key}"><input class="input num" id="tn-${key}" type="number" min="${min}" max="${max}" value="${tune(key)}" data-inp="wb.tune" data-key="${key}"></div></div>`;
    return `<section class="card stack"><div class="row wrap"><h2 class="h3 grow">运动调参</h2>${FV.effTag("now")}</div><p class="sub">白框为当前参数下会被视为运动的区域，拖动滑块立即预览，保存后才应用。</p>${row("motion.threshold", "运动阈值", 1, 100)}${row("motion.contour_area", "最小变化面积", 1, 100)}${FV.sw("增强对比度", tune("motion.improve_contrast"), { d: { act: "wb.contrast" } })}<div role="status" class="sub">当前有 <span class="mono" id="tn-n">0</span> 处运动</div></section>`;
  };
  const trigPanel = () => `<section class="card stack s"><div class="row wrap"><h2 class="h3 grow">触发器</h2>${FV.effTag("now")}</div><p class="sub">画面与描述或参考图足够相似时触发通知。</p>${btn("添加触发器", { cls: "sm", icon: "plus", d: { act: "wb.tAdd" } })}</section><section class="card flush list">${trig.filter((t) => t.cam === W.cam).map((t) => `<div class="li"><div class="body"><div class="strong">${esc(t.name)}</div><div class="sub cap">${t.type}：${esc(t.text)}，阈值 ${t.th}</div></div>${FV.sw(`启用 ${t.name}`, t.on, { hide: 1, d: { act: "wb.tOn", id: t.id } })}</div>`).join("") || `<p class="sub" style="padding:16px">这路摄像头还没有触发器。</p>`}</section>`;

  const motionBoxes = () => {
    const th = +tune("motion.threshold");
    const ar = +tune("motion.contour_area");
    const r = FV.rng(W.cam + Math.floor(FV.now() / 2));
    return [...Array(26)].map(() => [r(), 0.25 + r() * 0.65, 0.02 + r() * 0.09, r() * 100, r() * 100]).filter((b) => b[3] > th && b[4] > ar);
  };
  let tmr;
  const drawTune = () => {
    const st = $("#wb-ov");
    if (!st || W.tab !== "motion") return clearInterval(tmr);
    const b = motionBoxes();
    st.innerHTML = `<svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">${b.map(([x, y, s]) => `<rect class="shape" x="${x * 90}" y="${y * 90}" width="${s * 100}" height="${s * 150}" fill="none" stroke="#fff"/>`).join("")}</svg>`;
    $("#tn-n").textContent = b.length;
  };

  const paint = () => {
    if (!host?.isConnected) return;
    FV.paint(host, `<div class="toolbar">${FV.select("摄像头", W.cam, FV.cams.map((c) => [c.id, c.name]), { cls: "auto", d: { chg: "wb.cam" } })}${FV.seg("工具", "wb.tab", W.tab, [["shapes", "区域与遮罩"], ["motion", "运动调参"], ["trig", "触发器"]])}</div><div class="wb"><div class="wb-stage" id="wb-st"><canvas class="scene" data-scene="${W.cam}" data-ts="${FV.at(14, 10)}" data-plain></canvas><div id="wb-ov" style="position:absolute;inset:0">${W.tab === "shapes" ? overlay() : ""}</div></div><aside class="stack">${{ shapes: shapePanel, motion: tunePanel, trig: trigPanel }[W.tab]()}</aside></div>`);
    bind();
    clearInterval(tmr);
    if (W.tab === "motion") {
      drawTune();
      tmr = setInterval(drawTune, 2000);
    }
  };
  const ov = () => ($("#wb-ov").innerHTML = overlay());
  const bind = () => {
    const st = $("#wb-st");
    const at = (e) => {
      const r = st.getBoundingClientRect();
      return [FV.clamp((e.clientX - r.left) / r.width, 0, 1), FV.clamp((e.clientY - r.top) / r.height, 0, 1)];
    };
    const cur = () => W.draw || of(W.cam).find((x) => x.id === W.sel);
    let drag = null;
    let before;
    st.onpointerdown = (e) => {
      if (W.tab !== "shapes") return;
      const p = e.target.closest(".pt");
      if (p) {
        drag = +p.dataset.p;
        before = structuredClone(cur());
        st.setPointerCapture(e.pointerId);
      } else if (W.draw) {
        W.draw.pts.push(at(e));
        paint();
      } else {
        const s = e.target.closest(".shape")?.dataset.s || null;
        if (s !== W.sel) {
          W.sel = s;
          paint();
        }
      }
    };
    st.onpointermove = (e) => {
      if (drag === null) return;
      cur().pts[drag] = at(e);
      ov();
    };
    st.onpointerup = st.onpointercancel = () => {
      if (drag === null) return;
      const i = drag;
      drag = null;
      if (!W.draw) touch(cur(), { before });
      paint();
      $(`.pt[data-p="${i}"]`)?.focus();
    };
    st.onkeydown = (e) => {
      const p = e.target.closest(".pt");
      if (!p) return;
      const i = +p.dataset.p;
      const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
      const s = cur();
      const was = structuredClone(s);
      if (d) {
        const k = e.shiftKey ? 0.05 : 0.005;
        s.pts[i] = [FV.clamp(s.pts[i][0] + d[0] * k, 0, 1), FV.clamp(s.pts[i][1] + d[1] * k, 0, 1)];
      } else if ((e.key === "Delete" || e.key === "Backspace") && (W.draw || s.pts.length > 3)) s.pts.splice(i, 1);
      else return;
      e.preventDefault();
      if (!W.draw) touch(s, { before: was });
      paint();
      $(`.pt[data-p="${Math.min(i, s.pts.length - 1)}"]`)?.focus();
    };
  };
  FV.workbench = (el) => {
    host = el;
    const c = FV.route.q.get("cam");
    if (c && FV.camById(c) && W.from !== location.hash) W.cam = c;
    W.from = location.hash;
    if (!FV.camById(W.cam)) W.cam = FV.cams[0].id;
    paint();
  };
  const sel = () => of(W.cam).find((x) => x.id === W.sel);
  FV.on({
    "wb.cam": (el) => ((W.cam = el.value), (W.sel = W.draw = null), paint()),
    "wb.tab": (el) => ((W.tab = el.dataset.v), (W.draw = null), paint()),
    "wb.sel": (el) => ((W.sel = W.sel === el.dataset.id ? null : el.dataset.id), paint()),
    "wb.new": (el) => ((W.draw = { kind: el.dataset.v, pts: [] }), (W.sel = null), paint()),
    "wb.cancel": () => ((W.draw = null), paint()),
    "wb.back": () => (W.draw.pts.pop(), paint()),
    "wb.rect": () => ((W.draw.pts = [[0.3, 0.35], [0.7, 0.35], [0.7, 0.75], [0.3, 0.75]]), paint()),
    "wb.done": () => {
      const l = of(W.cam);
      const n = l.filter((x) => x.kind === W.draw.kind).length + 1;
      const s = { id: `${W.draw.kind}_${Date.now().toString(36)}`, kind: W.draw.kind, name: `${KIND[W.draw.kind][0]} ${n}`, pts: W.draw.pts };
      l.push(s);
      W.draw = null;
      W.sel = s.id;
      touch(s, { added: true });
      paint();
      $("#wb-n")?.select();
    },
    "wb.name": (el) => {
      const s = sel();
      const before = structuredClone(s);
      if (el.value.trim()) s.name = el.value.trim();
      touch(s, { before });
      paint();
    },
    "wb.coords": (el) => {
      const n = el.value.split(",").map((x) => parseFloat(x));
      if (n.length < 6 || n.length % 2 || n.some((x) => Number.isNaN(x) || x < 0 || x > 1)) return FV.setErr("wb-c", "需要至少 3 组 0 到 1 之间的坐标，用逗号分隔");
      const s = sel();
      const before = structuredClone(s);
      s.pts = Array.from({ length: n.length / 2 }, (_, i) => [n[i * 2], n[i * 2 + 1]]);
      touch(s, { before });
      paint();
    },
    "wb.addPt": () => {
      const s = sel();
      const before = structuredClone(s);
      const [a, b] = [s.pts.at(-1), s.pts[0]];
      s.pts.push([(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]);
      touch(s, { before });
      paint();
    },
    "wb.del": () => {
      const s = sel();
      const l = of(W.cam);
      l.splice(l.indexOf(s), 1);
      W.sel = null;
      touch(s, { before: s });
      paint();
    },
    "wb.tune": (el) => {
      const k = el.dataset.key;
      const v = +el.value;
      if (!v) return;
      $$(`[data-key="${k}"]`, host).forEach((n) => n !== el && (n.value = v));
      FV.tune(W.cam, k, v);
      drawTune();
    },
    "wb.contrast": () => (FV.tune(W.cam, "motion.improve_contrast", !tune("motion.improve_contrast")), paint()),
    "wb.tOn": (el) => {
      const t = trig.find((x) => x.id === el.dataset.id);
      const to = !t.on;
      FV.stage(`trig|${t.id}`, { label: `触发器：${t.name}`, path: `cameras.${t.cam}.semantic_search.triggers.${t.id}.enabled`, from: t.on ? "开" : "关", to: to ? "开" : "关", eff: "now", cam: t.cam, apply: () => ((t.on = to), paint()), undo: () => (t.on = !to) });
      el.setAttribute("aria-checked", to);
    },
    "wb.tAdd": () => {
      const d = FV.dialog({ title: "添加触发器", size: "s", body: `<div class="stack">${FV.field("名称", (id) => FV.input(id, { ph: "例如：有人放下包裹" }), { id: "tg-n" })}${FV.field("描述", (id) => `<textarea class="input" id="${id}" placeholder="用一句话描述画面内容"></textarea>`, { id: "tg-t" })}${FV.field("相似度阈值", (id) => FV.input(id, { type: "number", value: 0.75, cls: "num", attr: 'min="0" max="1" step="0.05"' }), { id: "tg-v", hint: "0 到 1，越高越严格" })}</div>`, foot: btn("添加触发器", { cls: "primary", d: { ok: 1 } }) });
      d.addEventListener("click", (e) => {
        if (!e.target.closest("[data-ok]")) return;
        const [n, t, v] = ["#tg-n", "#tg-t", "#tg-v"].map((s) => $(s, d).value.trim());
        if (!t) FV.setErr("tg-t", "请填写描述");
        if (!n) FV.setErr("tg-n", "请填写名称");
        if (!n || !t) return;
        const x = { id: `g${Date.now()}`, cam: W.cam, name: n, type: "文字", text: t, th: v, on: true };
        FV.stage(`trig|${x.id}`, { label: `触发器：${n}`, path: `cameras.${x.cam}.semantic_search.triggers.${x.id}`, from: "（无）", to: t, eff: "now", cam: x.cam, apply: () => trig.push(x), undo: () => trig.splice(trig.indexOf(x), 1) });
        d.close();
      });
    },
  });

  /* Camera wizard */
  const FOUND = [
    { ip: "192.168.1.41", name: "Reolink RLC-810A", kind: "Reolink", auth: true },
    { ip: "192.168.1.42", name: "海康威视 DS-2CD2143", kind: "ONVIF", auth: true },
    { ip: "192.168.1.43", name: "大华 IPC-HFW2431", kind: "ONVIF", auth: true },
  ];
  const wizard = () => {
    const w = { step: 0, found: null, scan: false, pick: null, manual: "", user: "admin", test: null, name: "", roles: { 0: ["record"], 1: ["detect"] }, talk: false };
    let dirty = false;
    const steps = ["发现", "连接与测流", "码流角色", "确认"];
    const body = () => `<ol class="steps">${steps.map((s, i) => `<li ${i === w.step ? 'aria-current="step"' : i < w.step ? 'class="done"' : ""}><span>${i < w.step ? ic("check", 12) : i + 1}</span>${s}</li>`).join("")}</ol>${[s0, s1, s2, s3][w.step]()}`;
    const s0 = () => `<div class="stack"><div class="row wrap"><p class="sub grow">在局域网中查找支持 ONVIF 的摄像头。</p>${FV.planned("依赖 POST /falconview/cameras/discover")}${btn(w.scan ? "查找中" : w.found ? "重新查找" : "查找摄像头", { icon: "radio", d: { w: "scan" }, disabled: w.scan })}</div>
      ${w.scan ? `<div class="card flush list" aria-busy="true">${`<div class="li"><div class="skel" style="width:40px;height:40px"></div><div class="body"><div class="skel" style="width:50%"></div><div class="skel" style="width:30%;margin-top:8px"></div></div></div>`.repeat(3)}</div>` : w.found ? `<div class="card flush list" role="radiogroup" aria-label="发现的设备">${w.found.map((f, i) => `<button type="button" role="radio" class="li" data-w="pick" data-i="${i}" aria-checked="${w.pick === i}" style="${w.pick === i ? "background:var(--accent-soft)" : ""}"><span class="ch-ic">${ic("cctv", 20)}</span><span class="body"><span class="strong">${f.name}</span><br><span class="mono sub">${f.ip}</span></span><span class="tag">${f.kind}</span>${w.pick === i ? ic("check") : ""}</button>`).join("")}</div>` : ""}
      ${FV.field("或手动填写地址", (id) => FV.input(id, { value: w.manual, ph: "192.168.1.50 或 rtsp://…", attr: 'spellcheck="false" autocapitalize="off"' }), { id: "wz-m" })}</div>`;
    const ip = () => (w.pick !== null ? w.found[w.pick].ip : w.manual.replace(/^\w+:\/\//, "").split(/[/:]/)[0]);
    const s1 = () => `<div class="stack"><div class="split">${FV.field("用户名", (id) => FV.input(id, { value: w.user, attr: 'autocomplete="off"' }), { id: "wz-u" })}${FV.field("密码", (id) => FV.input(id, { type: "password", attr: 'autocomplete="new-password"' }), { id: "wz-p" })}</div>${FV.note("", "flask-conical", "演示中请勿输入真实密码。留空并点「测试连接」可以看到成功结果，填写 wrong 可以看到失败结果。")}${btn("测试连接", { icon: "activity", d: { w: "test" } })}<div role="status">${w.test === "fail" ? FV.note("danger", "circle-alert", `<span class="strong">无法登录 <span class="mono">${esc(ip())}</span>。</span><br>用户名或密码不正确（401）。修改后再次测试，其他内容已保留。`) : w.test ? `${FV.note("ok", "circle-check", "连接成功，找到 2 路码流。")}<div class="card flush twrap" style="margin-top:12px"><table class="tbl"><thead><tr><th>码流</th><th>分辨率</th><th>编码</th><th class="r">帧率</th><th>音频</th></tr></thead><tbody>${streams.map((s) => `<tr><td class="main">${s.name}</td><td data-l="分辨率" class="mono">${s.res}</td><td data-l="编码" class="mono">${s.codec}</td><td data-l="帧率" class="mono r">${s.fps} FPS</td><td data-l="音频" class="mono">${s.audio}</td></tr>`).join("")}</tbody></table></div>` : ""}</div></div>`;
    const streams = [{ name: "主码流", res: "2560 x 1440", codec: "H.265", fps: 15, audio: "AAC" }, { name: "子码流", res: "640 x 360", codec: "H.264", fps: 10, audio: "AAC" }];
    const s2 = () => `<div class="stack"><p class="sub">已按分辨率推荐分配。录像使用主码流，检测使用子码流，可以降低 CPU 占用。</p><div class="roleg"><span></span><span class="strong">录像</span><span class="strong">检测</span><span class="strong">音频</span>${streams.map((s, i) => `<span><span class="strong">${s.name}</span><br><span class="mono sub">${s.res}</span></span>${["record", "detect", "audio"].map((r) => `<label class="check"><input type="checkbox" data-role="${r}" data-i="${i}" aria-label="${s.name}用于${{ record: "录像", detect: "检测", audio: "音频" }[r]}" ${w.roles[i].includes(r) ? "checked" : ""}></label>`).join("")}`).join("")}</div>${w.roles[0].includes("detect") ? FV.note("attention", "triangle-alert", "用主码流做检测会明显增加 CPU 占用，建议改用子码流。") : ""}<div class="err" id="wz-re" role="alert" ${w.roleErr ? "" : "hidden"}>${ic("circle-alert")}${esc(w.roleErr)}</div>${FV.sw("启用双向语音", w.talk, { d: { w: "talk" } })}</div>`;
    const s3 = () => `<div class="stack">${FV.field("摄像头名称", (id) => FV.input(id, { value: w.name, ph: "例如：东侧围栏" }), { id: "wz-n" })}<div class="thumb"><canvas class="scene" data-scene="corridor" data-ts="${FV.now()}"></canvas></div><dl class="kv"><dt>地址</dt><dd class="mono">${esc(ip())}</dd><dt>录像</dt><dd>${role("record")}</dd><dt>检测</dt><dd>${role("detect")}</dd></dl><div class="row wrap">${FV.effTag("now")}<span class="sub">添加后立即开始工作，其他摄像头不会中断。</span></div></div>`;
    const role = (r) => [0, 1].filter((i) => w.roles[i].includes(r)).map((i) => streams[i].name).join("、") || "未分配";
    const foot = () => `${w.step ? btn("上一步", { d: { w: "prev" } }) : ""}<span class="grow"></span>${btn(w.step === 3 ? "添加摄像头" : "下一步", { cls: "primary", d: { w: "next" } })}`;
    const d = FV.dialog({ title: "添加摄像头", size: "l", dirty: () => dirty, body: body(), foot: foot() });
    const draw = () => {
      d.set("b", body());
      d.set("f", foot());
    };
    const keep = () => {
      if ($("#wz-m", d)) w.manual = $("#wz-m", d).value.trim();
      if ($("#wz-u", d)) w.user = $("#wz-u", d).value;
      if ($("#wz-n", d)) w.name = $("#wz-n", d).value.trim();
    };
    d.addEventListener("input", (e) => {
      dirty = true;
      if (e.target.id === "wz-m" && w.pick !== null) {
        w.pick = null;
        keep();
        draw();
      }
    });
    d.addEventListener("change", (e) => {
      const { role: r, i } = e.target.dataset;
      if (!r) return;
      w.roles[i] = e.target.checked ? [...w.roles[i], r] : w.roles[i].filter((x) => x !== r);
      w.roleErr = "";
      draw();
    });
    d.addEventListener("click", async (e) => {
      const b = e.target.closest("[data-w]");
      if (!b) return;
      keep();
      const k = b.dataset.w;
      if (k === "scan") {
        w.scan = true;
        w.pick = null;
        draw();
        await FV.wait(1400);
        if (!d.open) return;
        keep();
        w.scan = false;
        w.found = FOUND;
        draw();
        FV.say(`找到 ${FOUND.length} 台设备`);
      } else if (k === "pick") {
        w.pick = +b.dataset.i;
        w.manual = "";
        w.test = null;
        dirty = true;
        draw();
      } else if (k === "talk") {
        w.talk = !w.talk;
        draw();
      } else if (k === "test") {
        const pw = $("#wz-p", d).value;
        const done = FV.busy(b, "测试中");
        await FV.wait(900);
        done();
        if (!d.open) return;
        w.test = pw === "wrong" ? "fail" : "ok";
        draw();
      } else if (k === "prev") {
        w.step--;
        draw();
      } else if (k === "next") {
        if (w.step === 0 && w.pick === null && !w.manual) return FV.setErr("wz-m", "选择一台设备，或填写地址"), $("#wz-m", d).focus();
        if (w.step === 1 && w.test !== "ok") return FV.toast("先测试连接，确认能读取到码流", { kind: "info" });
        if (w.step === 2) {
          const all = [...w.roles[0], ...w.roles[1]];
          w.roleErr = !all.includes("detect") ? "至少为一路码流分配检测" : all.filter((x) => x === "detect").length > 1 ? "检测只能使用一路码流" : "";
          if (w.roleErr) return draw();
        }
        if (w.step === 3) {
          if (!w.name) return FV.setErr("wz-n", "请填写摄像头名称"), $("#wz-n", d).focus();
          dirty = false;
          d.close();
          const id = `cam_${Date.now().toString(36)}`;
          FV.addCam({ ...FV.camById("front_door"), ...{ id, name: w.name, ip: ip(), state: "connecting", talk: w.talk, zones: [], place: "in", sw: { detect: true, recordings: true, snapshots: true, notifications: true }, reconnects: 0, view: undefined, sound: false, kbps: 3072 } });
          FV.S.noCams = false;
          FV.refresh();
          FV.toast(`${w.name}已添加，已即时生效，无需重启`, { action: "查看画面", run: () => FV.go(`live/${id}`) });
          return;
        }
        w.step++;
        draw();
        $(".dlg-b", d).scrollTop = 0;
      }
    });
  };
  FV.on({ "wizard.open": wizard });
})();
