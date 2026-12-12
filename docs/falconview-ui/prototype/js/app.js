/* Shell: router, navigation, banners, command palette, demo controls. */
(() => {
  const FV = window.FV;
  const { $, $$, esc, ic, btn, S } = FV;

  /* id, label, icon, admin only. Labels match the FalconView iOS app where both have the page. */
  const NAV = [
    ["查看", [["live", "实时", "video"], ["review", "回放", "history"], ["search", "搜索", "search"], ["exports", "导出", "download"]]],
    ["管理", [["alerts", "通知", "bell", 1], ["library", "资料库", "scan-face", 1], ["system", "系统", "activity", 1], ["settings", "设置", "settings", 1]]],
  ];
  const PAGES = () => NAV.flatMap((g) => g[1]).filter((n) => !n[3] || FV.admin());
  const ADMIN_ONLY = /^(system|settings|library)/;

  /* Earlier prototype addresses and upstream links keep working. */
  const ALIAS = {
    "events/review": "review", "events/search": "search", "events/trace": "search/trace", "events/exports": "exports",
    "events/faces": "library/faces", "events/plates": "library/plates", "events/classify": "library/classify", "events/chat": "library/chat",
    events: "review", explore: "search", export: "exports", faces: "library/faces", classification: "library/classify", chat: "library/chat",
    logs: "system/logs", replay: "system/debug", config: "settings",
  };

  let current = null;
  FV.route = { parts: ["live"], q: new URLSearchParams() };
  FV.go = (h, replace) => {
    if (replace) {
      history.replaceState(null, "", "#/" + h);
      route();
    } else if (location.hash === "#/" + h) route();
    else location.hash = "#/" + h;
  };
  const parse = () => {
    const [p, qs] = location.hash.replace(/^#\/?/, "").split("?");
    const q = new URLSearchParams(qs);
    let path = ALIAS[p] || p || "live";
    /* Upstream push links: "/#camera" opens that camera. */
    if (FV.camById(path)) path = `live/${path}`;
    if (path === "playback") {
      path = q.get("cam") ? `live/${q.get("cam")}` : "live";
      if (!q.get("t")) q.set("t", Math.floor(FV.now() - 60));
    }
    /* Upstream: /explore?event_id= opens one tracked object. */
    if (path === "search" && q.get("event_id")) {
      q.set("event", q.get("event_id"));
      q.delete("event_id");
    }
    return { parts: path.split("/").filter(Boolean).map(decodeURIComponent), q };
  };

  const unread = () =>
    FV.eventsIn(FV.myCams().map((c) => c.id), FV.today, FV.now()).filter((e) => e.sev === "alert" && !FV.seen(e)).length;

  const navHtml = (cur) => `
    <div class="brand">${FV.logo()}<span class="lbl">FalconView</span></div>
    ${NAV.map(([g, l]) => {
      const on = l.filter((n) => !n[3] || FV.admin());
      return on.length
        ? `<div class="nav-g">${g}</div>${on
            .map(([id, t, icon]) => `<a class="nav-i" href="#/${id}" ${cur === id ? 'aria-current="page"' : ""} data-tip="${t}" aria-label="${t}">${ic(icon, 20)}<span class="lbl">${t}</span>${id === "review" && unread() ? `<span class="count" aria-label="${unread()} 条未读告警">${unread()}</span>` : ""}</a>`)
            .join("")}`
        : "";
    }).join("")}
    <div class="side-end">
      <button type="button" class="nav-i collapse" data-act="app.collapse" aria-label="${S.navMin ? "展开导航" : "收起导航"}">${ic(S.navMin ? "panel-left-open" : "panel-left-close", 20)}<span class="lbl">收起导航</span></button>
      <button type="button" class="sample" data-act="app.demo" data-tip="打开演示控制">${ic("flask-conical")}示例数据</button>
    </div>`;

  const engineName = () => (S.engine === "pg" ? "PG16" : "SQLite");
  const profileName = () => FV.profiles.find((p) => p.id === S.profile)?.name || "无场景";
  const topHtml = (v) => `
    ${v.back?.() ? `<a class="btn ghost icon" href="${v.back()}" aria-label="返回">${ic("chevron-left", 20)}</a>` : ""}
    <h1 class="trunc">${esc(typeof v.title === "function" ? v.title() : v.title)}</h1>
    <div id="tools" class="tools">${v.tools?.() || '<span class="grow"></span>'}</div>
    <div class="cap-g glass">
    ${btn("搜索", { icon: "search", only: true, tip: "搜索摄像头、页面与设置（Ctrl 或 Cmd + K）", cls: "ghost", d: { act: "app.search" } })}
    ${FV.admin() ? `<a class="chip hide-s" href="#/system/database" style="text-decoration:none" data-tip="数据库引擎：${S.engine === "pg" ? "PostgreSQL 16 + pgvector" : "SQLite"}">${ic("database")}${engineName()}</a>` : ""}
    ${FV.admin() ? `<button type="button" class="chip" data-act="app.profile" aria-haspopup="menu" aria-label="场景模式：${profileName()}" data-tip="场景模式">${ic(FV.profiles.find((p) => p.id === S.profile)?.icon || "layers")}<span class="hide-s">${profileName()}</span>${ic("chevron-down")}</button>` : ""}
    ${btn("账户", { icon: "user", only: true, cls: "ghost", d: { act: "app.user" }, attr: 'aria-haspopup="menu"' })}
    </div>`;
  FV.paintTools = () => {
    if (!current?.tools) return;
    FV.paint($("#tools"), current.tools());
    showTab();
  };
  /* Long section lists scroll inside their capsule; keep the current one in view. */
  const showTab = () => {
    const a = $('#tools .seg [aria-current="page"]');
    if (a) a.parentNode.scrollLeft = a.offsetLeft - (a.parentNode.clientWidth - a.offsetWidth) / 2;
  };

  /* Phones get the desktop page, zoomed out. Only safe mode keeps a phone width. */
  const phone = Math.max(screen.width, screen.height) < 1024;
  const viewport = () => ($('meta[name="viewport"]').content = phone && !S.safe ? "width=1024" : "width=device-width, initial-scale=1");
  let phoneNote = phone;
  try {
    phoneNote &&= !localStorage.getItem("fv-phone-note");
  } catch {
    /* Storage can be blocked inside an iframe. */
  }

  const bannerHtml = () => {
    if (S.offline)
      return `<div class="banner danger" role="alert">${ic("wifi-off")}<div class="grow"><span class="strong">与服务器的连接已断开。</span>画面停留在最后一帧，正在自动重连。</div>${btn("立即重连", { cls: "sm", d: { act: "app.reconnect" } })}</div>`;
    if (FV.admin() && S.pending.length)
      return `<div class="banner attention" role="status">${ic("rotate-cw")}<div class="grow"><span class="strong">${S.pending.length} 项修改等待重启：</span>${esc([...new Set(S.pending.map((p) => p.label))].slice(0, 3).join("、"))}${S.pending.length > 3 ? " 等" : ""}</div>${btn("查看修改", { cls: "sm", d: { act: "app.pending" } })}${btn("立即重启", { cls: "sm", d: { act: "app.restart" } })}</div>`;
    if (phoneNote) return `<div class="banner attention phone-note">${ic("smartphone")}<div class="grow">此界面为桌面设计，可以双指放大查看。</div>${btn("不再提示", { cls: "sm", d: { act: "app.phoneNote" } })}</div>`;
    return "";
  };

  FV.chrome = () => {
    const cur = FV.route.parts[0];
    const shell = $(".shell");
    if (!shell || !current) return;
    shell.classList.toggle("nav-min", S.navMin);
    FV.paint($("#side"), navHtml(cur));
    FV.paint($("#top"), topHtml(current));
    FV.paint($("#banner"), bannerHtml());
    showTab();
  };
  FV.refresh = () => {
    FV.chrome();
    const el = $("#view");
    if (current && el) FV.keepFocus(el, () => current.render(el, FV.route, true));
  };

  function route() {
    FV.route = parse();
    const path = FV.route.parts.join("/");
    let name = FV.route.parts[0];
    viewport();
    if (S.safe) name = "safe";
    else if (name === "playground") name = "components";
    else if (!FV.views[name]) name = "live";
    else if (!FV.admin() && ADMIN_ONLY.test(path)) name = "unauthorized";
    else if (name === "live" && FV.route.parts[1] && !FV.canSee(FV.route.parts[1])) name = "unauthorized";
    const v = FV.views[name];
    const same = current === v;
    if (!same) current?.leave?.();
    FV.tipHide();
    current = v;
    const bare = !!v.bare;
    if (!$(".shell") || $(".shell").classList.contains("bare") !== bare) {
      $("#app").innerHTML = bare
        ? `<div class="shell bare"><div class="col"><main id="view" class="view" tabindex="-1"></main></div></div><button type="button" class="sample corner" data-act="app.demo">${ic("flask-conical")}示例数据</button>`
        : `<a class="skip" href="#view" data-act="app.skip">跳到内容</a><div class="shell"><nav id="side" class="side glass" aria-label="主导航"></nav><div class="col"><div id="banner"></div><header id="top" class="topbar"></header><main id="view" class="view" tabindex="-1"></main><div id="savebar"></div></div></div>`;
    }
    FV.chrome();
    const el = $("#view");
    el.className = `view v-${name}`;
    el.scrollTop = 0;
    v.render(el, FV.route, false);
    FV.renderSave?.();
    document.title = `${typeof v.title === "function" ? v.title() : v.title} | FalconView 原型（示例数据）`;
  }
  addEventListener("hashchange", () => {
    route();
    $("#view")?.focus({ preventScroll: true });
  });

  /* Pages owned by the shell */
  FV.views.unauthorized = {
    title: "没有权限", bare: true,
    render: (el) => {
      el.innerHTML = `<div class="center-page">${FV.empty("lock", "你没有权限查看这个页面", "这个页面只对管理员或获得授权的角色开放。如果需要访问，请联系管理员调整你的角色。", `<a class="btn primary" href="#/live">返回实时</a>`, 1)}</div>`;
    },
  };
  FV.userName = () => ({ admin: "linxiao", viewer: "zhoumy", reception_shift: "front_desk" })[S.role];

  /* safe_mode: banner and YAML editor only */
  FV.views.safe = {
    title: "安全模式", bare: true,
    render: (el) => {
      el.innerHTML = `<div class="safe-page stack">
        <header class="row wrap">${FV.logo(36)}<h1 class="grow">安全模式</h1>${FV.admin() ? `<div class="cap-g glass">${btn("校验", { cls: "ghost", icon: "check", d: { act: "safe.check" } })}${btn("保存并重启", { cls: "primary", d: { act: "safe.save" } })}</div>` : ""}</header>
        ${FV.note("danger", "shield-alert", `<span class="strong">配置文件有错误，FalconView 以安全模式启动。</span><br>直播、录像与检测已停止。${FV.admin() ? "修正下面标出的内容并保存，FalconView 会重启并恢复运行。" : "请联系管理员修复配置，你的账户没有编辑权限。"}`)}
        ${FV.admin() ? `<div id="safe-msg" role="alert">${FV.note("danger", "circle-alert", `<span class="mono">第 14 行</span>：<span class="mono">cameras.front_door.detect.fps</span> 应为整数，当前为 <span class="mono">five</span>。`)}</div><section class="panel"><div class="yaml-h"><h2 class="mono">/config/config.yml</h2></div>${FV.yamlEditor(FV.brokenYaml, "safe-yaml")}</section>` : ""}
      </div>`;
      FV.bindYaml($("#safe-yaml"));
    },
  };
  FV.brokenYaml = `mqtt:
  host: 192.168.1.10
database:
  engine: postgresql
  url: "{FRIGATE_DB_URL}"
cameras:
  front_door:
    ffmpeg:
      inputs:
        - path: rtsp://127.0.0.1:8554/front_door
          roles:
            - record
    detect:
      fps: five
      width: 640
      height: 360
    record:
      enabled: true
`;
  FV.yamlEditor = (text, id) =>
    `<div class="yaml"><pre class="yaml-n" aria-hidden="true"></pre><textarea id="${id}" spellcheck="false" autocapitalize="off" wrap="off" aria-label="YAML 配置">${esc(text)}</textarea></div>`;
  FV.bindYaml = (ta) => {
    if (!ta) return;
    const n = ta.previousElementSibling;
    const num = () => {
      const bad = /fps:\s*[^\d\s]/.test(ta.value) ? ta.value.slice(0, ta.value.search(/fps:\s*[^\d\s]/)).split("\n").length : 0;
      n.innerHTML = ta.value.split("\n").map((_, i) => (i + 1 === bad ? `<mark>${i + 1}</mark>` : i + 1)).join("\n");
    };
    ta.addEventListener("input", num);
    ta.addEventListener("scroll", () => (n.scrollTop = ta.scrollTop));
    ta.addEventListener("keydown", (e) => {
      if (e.key !== "Tab" || e.shiftKey || ta.dataset.esc) return;
      e.preventDefault();
      ta.setRangeText("  ", ta.selectionStart, ta.selectionEnd, "end");
      num();
    });
    ta.addEventListener("keyup", (e) => (ta.dataset.esc = e.key === "Escape" ? "1" : ""));
    num();
  };
  const yamlOk = () => !/fps:\s*[^\d\s]/.test($("#safe-yaml").value);
  const safeMsg = () =>
    ($("#safe-msg").innerHTML = yamlOk()
      ? FV.note("ok", "circle-check", "校验通过，可以保存并重启。")
      : FV.note("danger", "circle-alert", `<span class="mono">cameras.front_door.detect.fps</span> 应为整数，例如 <span class="mono">5</span>。`));

  /* Restart flow */
  const restarting = async () => {
    const o = document.createElement("dialog");
    o.className = "restart";
    o.setAttribute("aria-label", "正在重启");
    o.innerHTML = `<div class="empty"><div class="pic">${ic("rotate-cw", 24)}</div><h2>正在重启</h2><p>直播、录像与检测已暂停。恢复后会自动重新连接，不需要刷新页面。</p><p class="mono" id="rs-step" role="status">正在停止服务</p></div>`;
    o.addEventListener("cancel", (e) => e.preventDefault());
    document.body.append(o);
    o.showModal();
    for (const s of ["正在停止服务", "正在启动", "正在连接摄像头"]) {
      $("#rs-step").textContent = s;
      await FV.wait(1100);
    }
    o.close();
    o.remove();
  };

  const setProfile = (id) => {
    S.profile = id;
    FV.persist();
    FV.refresh();
    FV.toast(id === "none" ? "已停用场景模式，已即时生效" : `已切换到「${profileName()}」，已即时生效`);
  };
  const demoBody = () => {
    const r = (t, s, c) => `<div class="demo-r"><div class="grow"><span class="strong">${t}</span><br><span class="sub cap">${s}</span></div>${c}</div>`;
    return `${FV.note("info", "flask-conical", "整个原型使用内存中的示例数据，画面为程序绘制的示意图，不会连接任何摄像头或服务器。这个面板只用于演示，不属于产品界面。")}
      ${r("登录角色", "查看不同权限下的导航与内容", FV.seg("登录角色", "demo.set", S.role, [["admin", "admin"], ["viewer", "viewer"], ["reception_shift", "前台值班"]], { k: "role" }))}
      ${r("数据库引擎", "影响状态胶囊、系统与检索说明", FV.seg("数据库引擎", "demo.set", S.engine, [["sqlite", "SQLite"], ["pg", "PG16"]], { k: "engine" }))}
      ${r("Home Assistant Ingress", "隐藏退出入口，主题由外层同步", FV.sw("Ingress", S.ingress, { hide: 1, d: { act: "demo.flip", k: "ingress" } }))}
      ${r("与服务器断开", "画面停留并显示断线横幅", FV.sw("断开", S.offline, { hide: 1, d: { act: "demo.flip", k: "offline" } }))}
      ${r("遥测接口已就绪", "关闭后查看「当前版本未提供此数据」", FV.sw("遥测接口", S.telemetry, { hide: 1, d: { act: "demo.flip", k: "telemetry" } }))}
      ${r("没有摄像头", "查看首次使用时的空状态", FV.sw("没有摄像头", S.noCams, { hide: 1, d: { act: "demo.flip", k: "noCams" } }))}
      ${r("模拟故障", "在对应操作中触发错误状态", FV.select("模拟故障", S.fail, [["none", "无"], ["motion", "运动轨加载失败"], ["heat", "日历活跃度加载失败"], ["partial", "设置部分保存失败"], ["busy", "配置被占用（503）"]], { cls: "auto", d: { chg: "demo.fail" } }))}
      ${r("安全模式", "只显示 YAML 恢复视图", FV.sw("安全模式", S.safe, { hide: 1, d: { act: "demo.flip", k: "safe" } }))}
      <div class="row wrap" style="margin-top:16px"><a class="btn" href="login.html">${ic("user")}登录页</a><a class="btn" href="#/unauthorized" data-act="demo.go" data-h="unauthorized">${ic("lock")}无权限页</a><a class="btn" href="#/components" data-act="demo.go" data-h="components">${ic("layers")}组件展示页</a></div>`;
  };
  let demo;

  /* Command palette */
  const palette = () => {
    const items = [
      ...FV.myCams().map((c) => ({ t: c.name, s: "摄像头，直播", icon: "video", h: `live/${c.id}`, k: c.id })),
      ...FV.myCams().map((c) => ({ t: `${c.name} 录像`, s: "摄像头，录像", icon: "history", h: `live/${c.id}?t=${Math.floor(FV.now() - 60)}`, k: c.id })),
      ...PAGES().map(([id, t, icon]) => ({ t, s: "页面", icon, h: id, k: id })),
      ...[["search/trace", "跨镜追踪"]].map(([h, t]) => ({ t, s: "页面", icon: "scan-search", h, k: h })),
      ...(FV.admin() ? [...[["library/faces", "人脸库"], ["library/plates", "车牌"], ["library/classify", "分类模型"], ["library/chat", "对话助手"], ["system/logs", "日志"], ["system/storage", "存储"]].map(([h, t]) => ({ t, s: "页面", icon: "scan-search", h, k: h })), ...FV.settingsIndex()] : []),
    ];
    let sel = 0;
    let hits = [];
    const d = FV.dialog({
      title: "搜索", body: `<div class="with-ic">${ic("search")}<input class="input" id="cmd-q" role="combobox" aria-expanded="true" aria-controls="cmd-l" aria-label="搜索摄像头、页面与设置" autocomplete="off" placeholder="例如：前门、保留天数"></div><ul id="cmd-l" role="listbox" aria-label="搜索结果" class="cmd"></ul>`,
      onOpen: (dd) => {
        const q = $("#cmd-q", dd);
        const l = $("#cmd-l", dd);
        const open = (i) => {
          if (!hits[i]) return;
          dd.close();
          FV.go(hits[i].h);
        };
        const draw = () => {
          const v = q.value.trim().toLowerCase();
          hits = items.filter((i) => !v || `${i.t} ${i.s} ${i.k || ""}`.toLowerCase().includes(v)).slice(0, 40);
          sel = FV.clamp(sel, 0, Math.max(0, hits.length - 1));
          l.innerHTML = hits.length
            ? hits.map((h, i) => `<li id="cmd-${i}" role="option" aria-selected="${i === sel}" data-i="${i}">${ic(h.icon)}<span class="grow trunc">${esc(h.t)}</span><span class="sub cap trunc">${esc(h.s)}</span></li>`).join("")
            : `<li class="sub" role="option" aria-disabled="true">没有匹配的结果，换个关键词试试。</li>`;
          q.setAttribute("aria-activedescendant", hits.length ? `cmd-${sel}` : "");
          $(`#cmd-${sel}`, l)?.scrollIntoView({ block: "nearest" });
        };
        q.oninput = () => {
          sel = 0;
          draw();
        };
        q.onkeydown = (e) => {
          if (e.key === "ArrowDown" || e.key === "ArrowUp") {
            e.preventDefault();
            sel = (sel + (e.key === "ArrowDown" ? 1 : -1) + hits.length) % (hits.length || 1);
            draw();
          } else if (e.key === "Enter" && !e.isComposing) open(sel);
        };
        l.onclick = (e) => open(+e.target.closest("li")?.dataset.i);
        draw();
        q.focus();
      },
    });
    return d;
  };
  addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      if (!S.safe && !$("#cmd-q") && !$("dialog[open]")) palette();
    }
  });

  const lookBody = () => `<p class="sub" style="margin-bottom:12px">选择后立即应用到这台设备。</p>${FV.themePicker()}`;
  FV.themePicker = () =>
    `<div class="theme-pick" role="radiogroup" aria-label="主题">${[["system", FV.theme.label(), "monitor"], ["light", "浅色", "sun"], ["dark", "深色", "moon"]]
      .map(([v, t, i]) => `<button type="button" role="radio" aria-checked="${FV.theme.get() === v}" data-act="app.theme" data-v="${v}"><span class="tp-prev ${v}"><i></i><i></i><i></i></span><span class="row">${ic(i)}<span class="grow">${t}</span>${FV.theme.get() === v ? ic("check") : ""}</span></button>`)
      .join("")}</div>`;

  FV.on({
    "app.skip": () => $("#view").focus(),
    "app.collapse": () => {
      S.navMin = !S.navMin;
      FV.persist();
      FV.chrome();
      dispatchEvent(new Event("resize"));
    },
    "app.search": palette,
    "app.phoneNote": () => {
      phoneNote = false;
      try {
        localStorage.setItem("fv-phone-note", "1");
      } catch {
        /* Dismissed for this visit only. */
      }
      FV.chrome();
    },
    "app.profile": (el) => FV.menu(el, [{ head: "场景模式，切换后即时生效" }, ...FV.profiles.map((p) => ({ label: p.name, icon: p.icon, checked: S.profile === p.id, run: () => setProfile(p.id) })), { label: "不使用场景模式", icon: "circle", checked: S.profile === "none", run: () => setProfile("none") }], { end: true }),
    "app.user": (el) => FV.menu(el, [
      { head: `${FV.userName()}，${S.role}` },
      ...(FV.admin() ? [{ label: "界面偏好与主题", icon: "sun-moon", run: () => FV.go("settings/network/ui") }] : [{ label: "通知订阅", icon: "bell", run: () => FV.go("alerts") }, { label: "外观", icon: "sun-moon", run: () => FV.run("app.look") }]),
      { label: "账户", icon: "user", run: () => FV.run("app.account") },
      ...(S.ingress ? [{ label: "由 Home Assistant 管理登录", icon: "house", disabled: true }] : [{ label: "退出登录", icon: "log-out", run: () => FV.run("app.logout") }]),
    ], { end: true }),
    "app.look": () => FV.dialog({ title: "外观", body: lookBody() }),
    "app.theme": (el) => {
      FV.theme.set(el.dataset.v);
      const p = el.closest(".theme-pick");
      p.outerHTML = FV.themePicker();
      $(`.theme-pick [data-v="${el.dataset.v}"]`)?.focus();
    },
    "app.account": () => FV.dialog({
      title: "账户", size: "s",
      body: `<dl class="kv"><dt>用户名</dt><dd class="mono">${esc(FV.userName())}</dd><dt>角色</dt><dd class="mono">${esc(S.role)}</dd><dt>可查看的摄像头</dt><dd>${FV.myCams().length} 路</dd></dl><p class="sub" style="margin-top:16px">${S.ingress ? "账户由 Home Assistant 管理。" : "如需修改密码或角色，请联系管理员。"}</p>`,
    }),
    "app.logout": () => (location.href = "login.html"),
    "app.reconnect": async (el) => {
      const done = FV.busy(el, "重连中");
      await FV.wait(1200);
      done();
      S.offline = false;
      FV.refresh();
      FV.toast("已重新连接");
    },
    "app.pending": () => {
      const body = () => `<p class="sub">这些修改已写入配置，重启后才会生效。撤销会恢复原值。</p><div class="list" style="margin-top:12px">${S.pending.map((p, i) => `<div class="li" style="padding-inline:0"><div class="body"><span class="strong">${esc(p.label)}</span>${p.cam ? ` <span class="tag">${esc(FV.camName(p.cam))}</span>` : ""}<br><span class="mono sub">${esc(p.path)}</span><br><span class="mono">${esc(p.from)} ${ic("arrow-right", 12).replace("<svg", '<svg style="display:inline"')} ${esc(p.to)}</span></div>${btn("撤销", { cls: "sm", d: { i, rev: 1 } })}</div>`).join("")}</div>${FV.note("", "info", `待重启状态由后端持久提供，刷新页面或更换管理员后仍可见。${FV.planned("restart_required 为计划新增的附加字段")}`)}`;
      const d = FV.dialog({ title: "等待重启的修改", body: body(), foot: btn("立即重启", { cls: "primary", icon: "rotate-cw", d: { act: "app.restart" } }) });
      d.addEventListener("click", (e) => {
        const b = e.target.closest("[data-rev]");
        if (!b) return;
        FV.revertPending(+b.dataset.i);
        if (S.pending.length) d.set("b", body());
        else d.close();
      });
    },
    "app.restart": async () => {
      const ok = await FV.confirm({ title: "现在重启 FalconView？", text: `重启期间，全部 ${FV.cams.length} 路摄像头的直播、录像与检测都会中断，恢复后自动重新连接。`, ok: "重启", danger: true });
      if (!ok) return;
      $$("dialog[open]").forEach((d) => d.close());
      const n = S.pending.length;
      await restarting();
      S.pending = [];
      FV.persist();
      FV.refresh();
      FV.toast(n ? `重启完成，${n} 项修改已生效` : "重启完成");
    },
    "app.demo": () => {
      if (demo?.open) return demo.close();
      demo = FV.dialog({ title: "演示控制", body: demoBody() });
    },
    "demo.set": (el) => {
      S[el.dataset.k] = el.dataset.v;
      FV.persist();
      route();
      demo?.open && demo.set("b", demoBody());
    },
    "demo.flip": (el) => {
      const k = el.dataset.k;
      S[k] = !S[k];
      FV.persist();
      if (k === "safe") demo?.close();
      route();
      demo?.open && demo.set("b", demoBody());
    },
    "demo.fail": (el) => {
      S.fail = el.value;
      FV.refresh();
    },
    "demo.go": (el) => {
      demo?.close();
      FV.go(el.dataset.h);
    },
    "safe.check": () => safeMsg(),
    "safe.save": async () => {
      safeMsg();
      if (!yamlOk()) return $("#safe-yaml").focus();
      await restarting();
      S.safe = false;
      FV.persist();
      route();
      FV.toast("配置已修复，FalconView 已恢复运行");
    },
  });

  /* Home Assistant Ingress: Safari does not pass color-scheme into frames,
     so the embedding page may send the theme explicitly. */
  addEventListener("message", (e) => {
    if (e.source !== parent || e.source === window || e.data?.type !== "fv-theme") return;
    if (["system", "light", "dark"].includes(e.data.value)) FV.theme.set(e.data.value);
  });
  document.addEventListener("fv-theme", () => current?.retheme?.());
  /* Canvas text does not update by itself once a web font arrives. */
  Promise.all(['500 12px "Geist"', '500 12px "Geist Mono"'].map((f) => document.fonts.load(f))).then(
    () => current?.retheme?.(),
    () => {},
  );
  FV.theme.changed();
  route();
})();
