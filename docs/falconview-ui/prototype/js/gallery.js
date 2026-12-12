/* Component gallery: every shared component in each of its states. New parts come from the
   functions the pages use. They are inert here, except for the event desk and the dialogs. */
(() => {
  const FV = window.FV;
  const { $, esc, ic, btn } = FV;
  const fig = (cap, html, full) => `<figure>${full ? `<div class="full">${html}</div>` : html}<figcaption>${cap}</figcaption></figure>`;
  const sec = (t, d, html, w) => `<section><h2>${t}</h2>${d ? `<p class="sub">${d}</p>` : ""}<div class="states ${w ? "w" : ""}">${html}</div></section>`;
  const base = { width: 1920, height: 1080, proto: "WebRTC", protoMode: "auto", quality: "auto", since: FV.at(14, 34, 20) };
  const tile = (o, t = {}) => FV.tile({ ...FV.camById(o.id), ...base, reason: "", ...o }, { act: null, demo: true, cls: "demo", ...t });
  const ev = () => FV.eventsOn("front_door", FV.today).find((e) => e.ent === "p1");
  const act = (sev) => ({ sev, label: "person" });
  const skelCard = `<div class="skel" style="aspect-ratio:16/9;border-radius:12px"></div><div class="skel" style="width:60%;margin-top:10px"></div><div class="skel" style="width:40%;margin-top:8px"></div>`;
  const inp = (o, after = "") => `<div class="field"><label>${o.l || "名称"}</label><input class="input ${o.cls || ""}" value="${esc(o.v || "")}" placeholder="例如：前门" aria-label="${o.l || "名称"}" ${o.a || ""}>${after}</div>`;
  const save = (msg, b) => `<div class="savebar" style="border:1px solid var(--border-hairline);border-radius:12px;padding:12px 16px"><div class="msg">${msg}</div>${b}</div>`;
  const still = (cap, html, full = 1) => fig(cap, `<div inert>${html}</div>`, full);
  const rec = (id, o) => `<div class="g-tile">${FV.recTile(FV.camById(id), { demo: true, ts: FV.at(14, 27, 40), ...o })}</div>`;
  let tl = [];
  let held = null;

  /* Glass over a busy picture is the case it has to survive. */
  const glass = () => {
    const over = (html) => `<div class="g-over" inert><canvas class="scene" data-scene="front_door" data-ts="${FV.at(13, 0)}" data-plain></canvas><div>${html}</div></div>`;
    return fig("工具胶囊", over(`<div class="cap-g glass">${btn("布局", { icon: "layout-grid", only: true, cls: "ghost" })}${btn("全屏", { icon: "maximize", only: true, cls: "ghost" })}${btn("事件面板", { icon: "list-video", only: true, cls: "ghost", pressed: true })}</div>`), 1)
      + fig("时间胶囊，直播时代替时间轴", over(FV.PB.capsule().replace(/ id="[^"]*"/g, "")), 1)
      + fig("拖动标签", over(`<div class="drag-tag glass" style="position:static">前门</div>`), 1)
      + fig("批量操作条", over(`<div class="batch" style="position:static;width:100%"><span class="strong">已选 2 段</span><span class="grow"></span>${btn("移到合集", { icon: "folder" })}</div>`), 1)
      + fig("分段链接，用于同一页面的各个分区", `<div inert>${FV.tabs("示例", "components", [["a", "渠道"], ["b", "规则"], ["c", "投递历史"]], "a")}</div>`);
  };
  const wall = () => still("放大到 2x2，其余补齐空位", `<div class="wall g-wall">${["driveway", "front_door", "backyard", "garage", "office", "reception"].map((id, i) => FV.tile({ ...FV.camById(id), ...base, reason: "", state: "live" }, { act: null, demo: true, big: !i })).join("")}</div>`)
    + still("录像", rec("driveway", { cls: "show" }))
    + still("已锚定", rec("front_door", { anchor: true }))
    + still("预览画质，等待原片", rec("reception", { cls: "low" }))
    + still("此时段无录像", rec("garage", { gap: true }));
  const review = (e) => {
    const l = FV.eventsOn("front_door", FV.today);
    const rows = (a) => `<div class="g-list">${a.map(([o, x = e]) => FV.evRow(x, o)).join("")}</div>`;
    return still("未读、当前、置顶、已读", rows([[{ un: true }], [{ un: true, on: true }, l[0]], [{ un: true, pin: true }, l[1]], [{}, l[2]]]))
      + still("多选", rows([[{ un: true, pick: true, picked: true }], [{ pick: true }, l[0]]]))
      + still("跨镜追踪，写明间隔", `<div class="g-list">${FV.evRow(l[0], { found: true, meta: `<span class="mono sub">86%</span>` })}<div class="rv-gap"><span class="mono">00:52</span> 后</div>${FV.evRow(e, { found: true, meta: `<span class="mono sub">81%</span>` })}</div>`)
      + still("事件面板：默认与当前", `<div class="g-list">${FV.PB.eventRow(e, "")}${FV.PB.eventRow(l[0], "", true)}</div>`);
  };
  const found = (e) => {
    const x = FV.exports.filter((y) => !y.busy);
    return still("搜索结果", `<div style="width:188px">${FV.foundCard(e, "person")}</div>`)
      + still("导出：默认", FV.exportCard(x[0], {})) + still("导出：当前", FV.exportCard(x[0], { on: true }))
      + still("导出：已选中", FV.exportCard(x[0], { pick: true, picked: true })) + still("导出：处理中", FV.exportCard({ ...x[0], busy: FV.now() + 1e6 }, {}))
      + still("合集：默认、当前、可放入、放入目标", `<div class="g-list">${[["", false], ["", true], ["can-drop", false], ["drop-on", false]].map(([c, on], i) => FV.collection("g", ["全部导出", "门廊包裹", "仓库巡查", "车道"][i], i ? "folder" : "film", 3 + i, on, c)).join("")}</div>`);
  };

  const html = () => {
    const e = ev();
    const b = (cls) => [["默认", ""], ["悬停", "f-hover"], ["聚焦", "f-focus"], ["按下", "f-active"]].map(([c, f]) => fig(c, btn("创建导出", { cls: `${cls} ${f}` }))).join("") + fig("禁用，原因写在旁边", btn("创建导出", { cls, disabled: true })) + fig("加载", `<button type="button" class="btn ${cls}" disabled aria-busy="true">创建中</button>`);
    const sw = ["surface-canvas", "surface-1", "surface-2", "surface-3", "surface-overlay", "accent", "accent-soft", "status-live", "status-alert", "status-ok", "status-info", "status-danger", "status-attention-soft", "tl-recorded", "tl-motion", "heat-1", "heat-2", "heat-3", "heat-4"];
    return `<div class="gal">
      <header class="row wrap"><div class="row grow">${FV.logo(40)}<div><h1>组件展示页</h1><p class="sub">对应 DESIGN.md 第 6 节。替代上游的 UIPlayground，不进入产品导航。</p></div></div><div class="row wrap">${FV.seg("主题", "gal.theme", FV.theme.get(), [["system", "跟随系统"], ["light", "浅色"], ["dark", "深色"]])}<a class="btn" href="#/live">返回原型</a></div></header>
      ${sec("色彩令牌", "", sw.map((n) => `<div class="sw-c"><i style="background:var(--${n})"></i><span class="mono" style="font-size:12px">--${n}</span></div>`).join(""))}
      ${sec("按钮：主要", "每个视图或对话框最多一个。", b("primary"))}
      ${sec("按钮：次要", "", b(""))}
      ${sec("按钮：幽灵", "", b("ghost"))}
      ${sec("按钮：危险", "只用于确认对话框中的最终动作。", b("danger"))}
      ${sec("仅图标与分段", "", fig("仅图标", btn("搜索", { icon: "search", only: true })) + fig("选中", btn("运动搜索", { icon: "scan-search", pressed: true })) + fig("分段控件", FV.seg("示例", "gal.noop", 1, [[1, "时间轴"], [2, "事件列表"]])) + fig("筛选胶囊", `<div class="chips"><button type="button" class="chip" aria-pressed="true">人</button><button type="button" class="chip" aria-pressed="false">汽车</button></div>`))}
      ${sec("输入框", "标签在上，错误在下。", fig("默认", inp({}), 1) + fig("已填写", inp({ v: "前门" }), 1) + fig("聚焦", inp({ v: "前门", cls: "f-focus" }), 1) + fig("错误", inp({ l: "流地址", v: "192.168.1.21", a: 'aria-invalid="true"' }, `<div class="err">${ic("circle-alert")}地址需要以 rtsp:// 开头</div>`), 1) + fig("禁用", inp({ v: "admin", a: "disabled" }), 1) + fig("加载", `<div class="skel" style="width:60px;margin-bottom:6px"></div><div class="skel" style="height:36px"></div>`, 1) + fig("密钥，只显示脱敏值", `<div class="row"><span class="mono">••••7f2c</span>${btn("替换", { cls: "sm" })}</div>`) + fig("选择框", FV.select("示例", "a", [["a", "全部摄像头"], ["b", "室外"]]), 1))}
      ${sec("开关与选择", "开关表示状态，标签写名称。", fig("关", FV.sw("录像", false)) + fig("开", FV.sw("录像", true)) + fig("正在应用", `<div class="row">${FV.sw("录像", true, { disabled: true })}<span class="sub cap">正在应用</span></div>`) + fig("禁用", FV.sw("录像", false, { disabled: true })) + fig("失败后回退", `<div>${FV.sw("录像", false)}<div class="err">${ic("circle-alert")}摄像头离线，没有响应</div></div>`) + fig("复选", FV.check("告警", true)) + fig("未选", FV.check("检测", false)) + fig("滑块配数值框", `<div class="row"><input type="range" aria-label="运动阈值滑块" value="30"><input class="input num" type="number" aria-label="运动阈值" value="30"></div>`, 1))}
      ${sec("生效方式标签", "静止的「即时生效」保持中性，保存成功后才变绿。", fig("即时生效", FV.effTag("now")) + fig("保存成功，4 秒", FV.effTag("now", true)) + fig("单路中断", FV.effTag("recon")) + fig("全部中断", FV.effTag("restart")))}
      ${sec("继承状态", "", fig("继承全局", `<span class="tag plain">${ic("link", 12)}继承全局</span>`) + fig("已覆盖", `<span class="row wrap"><span class="tag accent">已覆盖</span><span class="sub">全局：14 天</span></span>`) + fig("未保存", `<span class="mod">已修改</span>`) + fig("场景模式覆盖", `<span class="sub">由 夜间 模式覆盖</span>`))}
      ${sec("摄像头格子", "悬停、聚焦或点按后浮现控件。", fig("实时", tile({ id: "front_door", state: "live" }), 1) + fig("控件展开", tile({ id: "living", state: "live" }, { cls: "demo show" }), 1) + fig("检测到活动", tile({ id: "reception", state: "live" }, { act: act("detection") }), 1) + fig("告警活动", tile({ id: "driveway", state: "live" }, { act: act("alert") }), 1) + fig("自动降级，附原因", tile({ id: "side_gate", state: "live", proto: "JSMpeg", reason: "网络受限，已切换到 JSMpeg" }), 1) + fig("连接中，有快照", tile({ id: "garage", state: "connecting" }), 1) + fig("连接中，没有快照", tile({ id: "garage", state: "connecting" }, { noSnap: true }), 1) + fig("重连中", tile({ id: "backyard", state: "reconnecting" }), 1) + fig("离线", tile({ id: "warehouse", state: "offline" }), 1) + fig("已停用", tile({ id: "corridor", state: "disabled" }), 1) + fig("窄于 240px", `<div style="width:200px">${tile({ id: "office", state: "live" })}</div>`), 1)}
      ${sec("监看墙与录像格子", "直播与录像共用一面墙，录像格子跟随同一个时钟。", wall(), 1)}
      ${sec("玻璃", "只用于导航、控件与浮层。开启「降低透明度」后改为不透明。", glass(), 1)}
      ${sec("事件列表", "回放、搜索、跨镜追踪与事件面板共用。", review(e), 1)}
      <section><h2>事件台</h2><p class="sub">列表、播放器与详情。这里可以操作，点按一条后用上下方向键切换，空格播放。</p><div id="g-desk" data-keys></div></section>
      ${sec("搜索结果、导出与合集", "", found(e))}
      ${sec("资料库卡片", "", still("待确认的人脸", FV.lib.face(FV.faceTrain[0] || { look: 0, cam: "front_door", ts: FV.now(), score: 0.8, guess: "" })) + still("已登记的人", FV.lib.person(FV.faces[0])) + still("车牌", FV.lib.plate(FV.plates[0])) + still("分类模型", FV.lib.model(FV.models[0])), 1)}
      ${sec("事件卡片", "用于对话助手的回答。", fig("未读", FV.card({ ...e, seen: false }), 1) + fig("已读", FV.card(e, { plain: true }), 1) + fig("多选", FV.card(e, { pick: true, picked: true, plain: true }), 1) + fig("缩略图失败", FV.card(e, { broken: true, plain: true }), 1) + fig("加载", skelCard, 1))}
      <section><h2>录像底座与时间轴</h2><p class="sub">播放头固定在中央，拖动时轨道移动。轨道先出，事件后到，无录像为斜纹。底座不透明，保证轨道颜色的对比度。</p><div class="stack"><figure class="stack s"><div class="dock"><div class="tl-bar" inert>${FV.PB.barHtml().replace(/ id="[^"]*"/g, "")}</div><div id="g-tl0"></div></div><figcaption class="sub cap">底座：播放、日期、跟随范围、图层与缩放</figcaption></figure><figure class="stack s"><div class="tl-card" id="g-tl2"></div><figcaption class="sub cap">事件与运动加载中</figcaption></figure><figure class="stack s"><div class="tl-card" id="g-tl3"></div><figcaption class="sub cap">选择区间</figcaption></figure></div></section>
      ${sec("通知渠道卡片", "启用开关与发送测试立即生效。", FV.channels.slice(0, 3).map((c) => fig(c.last?.ok ? "送达成功" : "发送失败", FV.channelCard({ ...c, id: "g" + c.id }), 1)).join("") + fig("测试中", FV.channelCard({ ...FV.channels[0], id: "gbusy" }, { busy: true }), 1), 1)}
      ${sec("保存条", "", fig("有未保存修改", save(`<span class="strong">2 项未保存</span>，「前门」将短暂重连`, btn("放弃", { cls: "ghost" }) + btn("保存", { cls: "primary" })), 1) + fig("保存中", save(`<span class="strong">保存中</span>`, btn("保存中", { cls: "primary", disabled: true })), 1) + fig("部分失败", save(`<span class="strong">1 项未保存</span><div class="err">${ic("circle-alert")}检测宽度保存失败：需要是 4 的倍数</div>`, btn("保存", { cls: "primary" })), 1), 1)}
      ${sec("横幅与提示", "", fig("待重启", `<div class="banner attention" style="padding:8px 16px;border-radius:8px">${ic("rotate-cw")}<div class="grow"><span class="strong">1 项修改等待重启：</span>监听端口</div>${btn("立即重启", { cls: "sm" })}</div>`, 1) + fig("手机浏览器提示，可永久关闭", `<div class="banner attention" style="margin:0">${ic("smartphone")}<div class="grow">此界面为桌面设计，可以双指放大查看。</div>${btn("不再提示", { cls: "sm", disabled: true })}</div>`, 1) + fig("通知已静音", `<div class="note attention">${ic("bell-off")}<div class="grow"><span class="strong">部分通知已静音。</span>前门，到 <span class="mono">15:40</span></div></div>`, 1) + fig("与服务器断开", `<div class="banner danger" style="padding:8px 16px;border-radius:8px">${ic("wifi-off")}<div class="grow"><span class="strong">与服务器的连接已断开。</span></div></div>`, 1) + fig("成功", `<div class="toast ok">${ic("circle-check")}<div class="t-b">已保存，已即时生效</div></div>`, 1) + fig("错误，不自动消失", `<div class="toast error">${ic("circle-alert")}<div class="t-b">另一个进程正在更新配置，请稍后重试</div></div>`, 1) + fig("触发真实 toast", `<div class="row wrap">${btn("成功", { d: { act: "gal.toast", v: "ok" } })}${btn("错误", { d: { act: "gal.toast", v: "error" } })}</div>`) + fig("对话框与菜单", `<div class="row wrap">${btn("确认对话框", { d: { act: "gal.dlg" } })}${btn("菜单", { more: 1, d: { act: "gal.menu" } })}${btn("日历热力图", { d: { act: "pb.calendar" } })}</div>`), 1)}
      ${sec("空、加载与错误", "", fig("空状态", `<div class="card">${FV.empty("bell", "还没有通知渠道", "添加渠道后，告警可以发送到手机或群聊。", btn("添加渠道"))}</div>`, 1) + fig("没有数据就不画数值", `<div class="note">${ic("info")}<div><span class="strong">当前版本未提供此数据。</span></div></div>`, 1) + fig("局部错误，附重试", `<div class="note danger">${ic("circle-alert")}<span class="grow">运动数据加载失败</span>${btn("重试", { cls: "sm" })}</div>`, 1) + fig("列表骨架", `<div class="stack s"><div class="skel" style="height:40px"></div><div class="skel" style="height:40px"></div><div class="skel" style="height:40px"></div></div>`, 1), 1)}
    </div>`;
  };
  FV.views.components = {
    title: "组件展示页", bare: true,
    render(el) {
      this.leave();
      /* The dock shows one recorded moment; the wall gets its own time back on leaving. */
      const P = FV.PB;
      held = { t: P.t, cams: P.cams, solo: P.solo, play: P.play, anchor: P.anchor };
      Object.assign(P, { t: FV.at(14, 39, 12), cams: ["front_door", "driveway"], solo: false, play: false, anchor: "" });
      el.innerHTML = html();
      FV.Scene.mount(el);
      const found = FV.eventsOn("front_door", FV.today).slice(-8).map((e) => e.id);
      FV.desk.open($("#g-desk"), { ids: () => found, empty: () => "" });
      const mk = (id, f) => {
        const t = new FV.Timeline($(id), { t: FV.at(14, 39, 12), cams: () => ["front_door"], layers: () => ({ alert: true, detection: true, motion: true }), onSeek: (v) => t.set(v), onRange: () => {} });
        f?.(t);
        t.draw();
        tl.push(t);
      };
      mk("#g-tl0");
      mk("#g-tl2", (t) => (t.loading = true));
      mk("#g-tl3", (t) => ((t.sel = [FV.at(14, 24), FV.at(14, 37)]), (t.selecting = true)));
    },
    retheme: () => tl.forEach((t) => t.draw()),
    leave: () => {
      tl.forEach((t) => t.destroy());
      tl = [];
      if (!held) return;
      FV.desk.leave();
      Object.assign(FV.PB, held);
      held = null;
    },
  };
  FV.on({
    "gal.noop": () => {},
    "gal.theme": (el) => {
      FV.theme.set(el.dataset.v);
      FV.$$('[data-act="gal.theme"]').forEach((b) => b.setAttribute("aria-pressed", b === el));
    },
    "gal.toast": (el) => FV.toast(el.dataset.v === "ok" ? "导出已创建" : "导出创建失败：磁盘空间不足", { kind: el.dataset.v }),
    "gal.dlg": () => FV.confirm({ title: "删除 3 段导出？", text: "删除后无法恢复。原始录像不受影响。", ok: "删除", danger: true }),
    "gal.menu": (el) => FV.menu(el, [{ head: "直播协议" }, { label: "自动", checked: true }, { label: "WebRTC", checked: false }, { label: "MSE", checked: false }, { label: "JSMpeg", checked: false }]),
  });
})();
