/* Alerts: channels, rules, quick mute, delivery history. Planned backend. */
(() => {
  const FV = window.FV;
  const { $, esc, ic, btn, S } = FV;
  const now = () => FV.now();
  const PLAN = "依赖计划新增的 /falconview/notifications 接口";
  const TABS = [["channels", "渠道"], ["rules", "规则"], ["history", "投递历史"]];
  const DAY = "日一二三四五六";
  let tab = "channels";
  let hf = "all";
  let push = true;

  /* A simulated round trip. The time shown is measured, not invented. */
  const deliver = async (c) => {
    const t = performance.now();
    await FV.wait(350 + Math.random() * 450);
    const ms = Math.round(performance.now() - t);
    const ok = !c.fail;
    return { ok, ms, ts: now(), code: ok ? (c.type === "webpush" ? 201 : c.type === "email" ? 250 : 200) : 401, err: ok ? "" : "Unauthorized：Bot Token 无效或已撤销" };
  };
  const result = (r) => (r ? `<div class="row top" style="gap:6px">${ic(r.ok ? "circle-check" : "circle-alert").replace("<svg", `<svg style="margin-top:3px;color:var(${r.ok ? "--status-ok" : "--status-danger"})"`)}<span class="grow">${r.ok ? "送达成功" : `<span style="color:var(--status-danger-text)">发送失败</span>`}，响应码 <span class="mono">${r.code}</span>${r.ms ? `，耗时 <span class="mono">${r.ms} ms</span>` : ""}<span class="sub">，${FV.ago(r.ts, now())}</span>${r.err ? `<br><span class="sub">${esc(r.err)}</span>` : ""}</span></div>` : `<span class="sub">还没有发送过</span>`);

  FV.channelCard = (c, o = {}) => {
    const t = FV.chTypes[c.type];
    return `<article class="card ch"><div class="row"><span class="ch-ic">${ic(t.icon, 20)}</span><div class="grow"><h2 class="h3 trunc">${esc(c.name)}</h2><span class="sub cap">${t.name}</span></div>${FV.sw(`启用 ${c.name}`, c.on, { hide: 1, d: { act: "al.toggle", id: c.id }, wait: o.busy })}</div>
    <div id="ch-r-${c.id}" role="status">${o.busy ? `<span class="sub">正在发送测试消息</span>` : result(c.last)}</div>
    <div class="row wrap">${btn("发送测试", { icon: "send", cls: "sm", d: { act: "al.test", id: c.id }, wait: o.busy })}<span class="grow"></span>${c.type === "webpush" ? "" : btn("编辑", { cls: "sm ghost", d: { act: "al.edit", id: c.id } })}${btn(`删除 ${c.name}`, { icon: "trash-2", only: true, tip: "删除", cls: "sm ghost", d: { act: "al.del", id: c.id } })}</div></article>`;
  };
  /* The muted state stays in view on every tab until it ends. */
  const muted = () => {
    S.mutes = S.mutes.filter((m) => m.until > now());
    return S.mutes.length ? `<div class="note attention wide" style="margin-bottom:16px;align-items:center">${ic("bell-off")}<div class="grow"><span class="strong">部分通知已静音。</span>${S.mutes.map((m) => `${esc(m.cam ? FV.camName(m.cam) : "全部摄像头")}，到 <span class="mono">${FV.hm(m.until)}</span>`).join("；")}</div>${btn("恢复通知", { cls: "sm", d: { act: "al.unmute" } })}</div>` : "";
  };
  const intro = (t) => `<div class="row wrap" style="margin-bottom:16px"><p class="sub">${t}</p>${FV.planned(PLAN)}</div>`;
  const channels = () => `${intro("新增、启用、停用与测试都会立即生效，无需重启。")}
    ${FV.channels.length ? `<div class="chgrid wide">${FV.channels.map((c) => FV.channelCard(c, { busy: c.busy })).join("")}</div>` : FV.empty("bell", "还没有通知渠道", "添加渠道后，告警可以发送到手机或群聊。", btn("添加渠道", { cls: "primary", d: { act: "al.add" } }))}`;

  const chName = (id) => FV.channels.find((c) => c.id === id)?.name || "已删除的渠道";
  const say = (r) => `${r.cams.length ? r.cams.map(FV.camName).join("、") : "任意摄像头"}${r.zones.length ? `的${r.zones.join("、")}` : ""}出现${r.labels.length ? r.labels.map((l) => FV.labels[l][0]).join("或") : "任意目标"}`;
  const daysTxt = (d) => (d.length === 7 ? "每天" : d.length === 5 && !d.includes(0) && !d.includes(6) ? "工作日" : "周" + [1, 2, 3, 4, 5, 6, 0].filter((x) => d.includes(x)).map((x) => DAY[x]).join(""));
  const rules = () => `${intro("规则决定什么事件发送到哪个渠道，修改后立即生效。")}
    <div class="card flush list wide">${FV.rules.map((r) => `<div class="li"><div class="body stack s" style="gap:4px"><div class="strong">${esc(r.name)}</div><div>${esc(say(r))}时，发送到 ${r.channels.map((c) => esc(chName(c))).join("、") || "（未选择渠道）"}</div><div class="sub cap">${daysTxt(r.days)} <span class="mono" style="font-size:12px">${r.from} 至 ${r.to}</span>，冷却 ${r.cooldown} 秒，${{ none: "不附带画面", snapshot: "附带快照", clip: "附带片段" }[r.media]}${r.quietOn ? `，静默 ${r.quiet.join(" 至 ")}` : ""}${r.profiles.length ? `，仅在${r.profiles.map((p) => FV.profiles.find((x) => x.id === p)?.name).join("、")}模式` : ""}</div></div>${btn("编辑", { cls: "sm ghost", d: { act: "al.rule", id: r.id } })}${FV.sw(`启用规则 ${r.name}`, r.on, { hide: 1, d: { act: "al.ruleOn", id: r.id } })}</div>`).join("") || FV.empty("route", "还没有规则", "规则决定什么事件发送到哪个渠道。", btn("新建规则", { cls: "primary", d: { act: "al.rule" } }))}</div>`;

  const history = () => {
    const l = FV.history.filter((h) => hf === "all" || (hf === "fail") === !h.ok);
    return `${intro("每次发送的结果都会记录，失败的可以重试。")}<div class="card flush twrap wide">${l.length ? `<table class="tbl"><thead><tr><th>事件</th><th>时间</th><th>渠道</th><th>状态</th><th class="r">耗时</th><th></th></tr></thead><tbody>${l.map((h) => `<tr><td class="main">${esc(h.ev)}</td><td data-l="时间" class="mono">${FV.md(h.ts)} ${FV.hms(h.ts)}</td><td data-l="渠道">${esc(chName(h.ch))}</td><td data-l="状态"><span class="tag ${h.ok ? "ok" : "danger"}">${ic(h.ok ? "check" : "x", 12)}${h.ok ? "成功" : "失败"} ${h.code}</span></td><td data-l="耗时" class="mono r">${h.ms} ms</td><td class="r"><span class="row" style="justify-content:flex-end">${h.ok ? "" : btn("详情", { cls: "sm ghost", d: { act: "al.detail", id: h.id } }) + btn("重试", { cls: "sm", d: { act: "al.retry", id: h.id } })}</span></td></tr>`).join("")}</tbody></table>` : FV.empty("clock", "没有投递记录", "发送过的通知会出现在这里。", "")}</div>`;
  };

  const viewer = () => `<div class="stack narrow"><section class="card stack"><div class="row"><span class="ch-ic">${ic("globe", 20)}</span><div class="grow"><h2 class="h3">这台设备的浏览器推送</h2><span class="sub">只影响你自己的账户与这台设备</span></div>${FV.sw("浏览器推送", push, { hide: 1, d: { act: "al.push" } })}</div>${push ? `<fieldset class="stack s"><legend class="strong" style="margin-bottom:4px">接收这些摄像头的告警</legend>${FV.myCams().map((c) => FV.check(c.name, true)).join("")}</fieldset>${btn("发送测试", { icon: "send", cls: "sm", d: { act: "al.ptest" } })}` : `<p class="sub">开启后，有新告警时这台设备会收到通知。</p>`}</section>${FV.note("", "info", "其他通知渠道与规则由管理员设置。")}</div>`;

  const paint = () => {
    const el = $("#al-body");
    if (!el) return;
    FV.paintTools();
    FV.paint(el, !FV.admin() ? viewer() : muted() + { channels, rules, history }[tab]());
  };
  const tools = () => {
    if (!FV.admin()) return "";
    const own = {
      channels: btn("添加渠道", { icon: "plus", d: { act: "al.add" } }),
      rules: btn("新建规则", { icon: "plus", d: { act: "al.rule" } }),
      history: FV.select("投递状态", hf, [["all", "全部结果"], ["ok", "成功"], ["fail", "失败"]], { cls: "auto", d: { chg: "al.hf" } }),
    }[tab];
    return `${FV.tabs("通知", "alerts", TABS, tab)}${own}<div class="cap-g glass">${btn("快速静音", { icon: "bell-off", only: true, cls: "ghost", pressed: S.mutes.length ? true : undefined, d: { act: "al.mute" }, attr: 'aria-haspopup="menu"' })}</div>`;
  };
  FV.views.alerts = {
    title: "通知",
    tools,
    render(el, r) {
      tab = TABS.some((t) => t[0] === r.parts[1]) ? r.parts[1] : "channels";
      el.innerHTML = `<div id="al-body"></div>`;
      paint();
    },
  };

  /* Channel form */
  const form = (ch) => {
    let type = ch?.type || "feishu";
    let dirty = false;
    const fields = () => {
      const t = FV.chTypes[type];
      return `${ch ? "" : `<div class="field"><span class="lab">类型</span><div class="pick-type">${Object.entries(FV.chTypes).map(([k, v]) => `<button type="button" data-t="${k}" aria-pressed="${k === type}">${ic(v.icon, 20)}${v.name}</button>`).join("")}</div></div>`}
        ${FV.field("名称", (id) => FV.input(id, { value: ch?.name || "", ph: `例如：${t.name} 家庭群` }), { id: "cf-name" })}
        ${t.fields.map(([k, label, hint, ph, , secret]) => {
          if (secret && ch?.cfg[k]) return `<div class="field"><span class="lab">${label}</span><div class="row"><span class="mono grow">${esc(ch.cfg[k])}</span>${btn("替换", { cls: "sm", d: { rep: k } })}</div><span class="hint">已保存的密钥不会显示原值。</span></div>`;
          return FV.field(label, (id) => FV.input(id, { value: secret ? "" : ch?.cfg[k] || "", ph, type: secret && k !== "url" ? "password" : "text", attr: 'autocomplete="off" spellcheck="false"' }), { id: `cf-${k}`, hint });
        }).join("")}
        ${type === "webpush" ? FV.note("", "info", "保存时浏览器会请求通知权限。原型不会弹出真实的权限请求。") : ""}
        ${FV.note("", "flask-conical", "这是演示表单，请不要填写真实密钥。内容只保存在当前页面的内存中。")}<div id="cf-res" role="status"></div>`;
    };
    const d = FV.dialog({
      title: ch ? `编辑 ${ch.name}` : "添加渠道", dirty: () => dirty, body: `<div class="stack">${fields()}</div>`,
      foot: `${btn("发送测试", { icon: "send", d: { tst: 1 } })}<span class="grow"></span>${btn(ch ? "保存" : "添加渠道", { cls: "primary", d: { ok: 1 } })}`,
    });
    const redraw = () => {
      const name = $("#cf-name", d).value;
      d.set("b", `<div class="stack">${fields()}</div>`);
      if (name) $("#cf-name", d).value = name;
    };
    d.addEventListener("input", () => (dirty = true));
    const valid = (needName) => {
      const bad = [];
      const chk = (id, msg) => {
        const i = $(`#${id}`, d);
        if (i && msg(i.value.trim())) {
          FV.setErr(id, msg(i.value.trim()));
          bad.push(i);
        }
      };
      if (needName) chk("cf-name", (v) => !v && "请填写名称");
      FV.chTypes[type].fields.forEach(([k, label, , , req]) =>
        chk(`cf-${k}`, (v) => (req && !v ? `请填写${label}` : k === "url" && v && !/^https?:\/\/.+/.test(v) ? "地址需要以 https:// 或 http:// 开头" : "")),
      );
      bad[0]?.focus();
      return !bad.length;
    };
    const read = () => {
      const cfg = { ...(ch?.cfg || {}) };
      FV.chTypes[type].fields.forEach(([k, , , , , secret]) => {
        const v = $(`#cf-${k}`, d)?.value.trim();
        if (v) cfg[k] = secret ? `••••${v.slice(-4)}` : v;
      });
      return cfg;
    };
    d.addEventListener("focusout", (e) => {
      const f = FV.chTypes[type].fields.find(([k]) => `cf-${k}` === e.target.id);
      if (f?.[0] === "url" && e.target.value && !/^https?:\/\/.+/.test(e.target.value)) FV.setErr(e.target.id, "地址需要以 https:// 或 http:// 开头");
    });
    d.addEventListener("click", async (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      if (b.dataset.t) {
        type = b.dataset.t;
        redraw();
        $(`[data-t="${type}"]`, d).focus();
      } else if (b.dataset.rep) {
        delete ch.cfg[b.dataset.rep];
        redraw();
        $(`#cf-${b.dataset.rep}`, d)?.focus();
      } else if (b.dataset.tst) {
        if (!valid(false)) return;
        const done = FV.busy(b, "发送中");
        const r = await deliver({ type, fail: ch?.fail });
        done();
        if ($("#cf-res", d)) $("#cf-res", d).innerHTML = `<div class="note ${r.ok ? "ok" : "danger"}">${result(r)}</div>`;
      } else if (b.dataset.ok) {
        if (!valid(true)) return;
        const name = $("#cf-name", d).value.trim();
        if (ch) {
          Object.assign(ch, { name, cfg: read(), fail: ch.fail && !$("#cf-token", d)?.value });
        } else FV.channels.push({ id: `ch${Date.now()}`, type, name, on: true, cfg: read() });
        dirty = false;
        d.close();
        paint();
        FV.toast(ch ? "渠道已保存，已即时生效，无需重启" : "渠道已添加，已即时生效，无需重启");
      }
    });
  };

  /* Rule editor */
  const ruleForm = (src) => {
    const r = src ? structuredClone(src) : { name: "", on: true, cams: [], zones: [], labels: ["person"], sev: "alert", days: [1, 2, 3, 4, 5, 6, 0], from: "00:00", to: "24:00", quiet: ["23:00", "06:30"], quietOn: false, profiles: [], channels: [], cooldown: 60, media: "snapshot" };
    let dirty = false;
    const chip = (k, v, t) => `<button type="button" class="chip" data-k="${k}" data-v="${v}" aria-pressed="${r[k].map(String).includes(String(v))}">${esc(t)}</button>`;
    const pct = (t) => ((+t.slice(0, 2) * 60 + +t.slice(3)) / 1440) * 100;
    const bar = () => {
      const seg = (a, b, c) => (a <= b ? [[a, b]] : [[a, 100], [0, b]]).map(([x, y]) => `<i class="${c}" style="left:${x}%;width:${y - x}%"></i>`).join("");
      return `<div class="daybar" role="img" aria-label="生效 ${r.from} 至 ${r.to}${r.quietOn ? `，静默 ${r.quiet.join(" 至 ")}` : ""}">${seg(pct(r.from), pct(r.to), "")}${r.quietOn ? seg(pct(r.quiet[0]), pct(r.quiet[1]), "q") : ""}</div><div class="dayax"><span>00:00</span><span>06:00</span><span>12:00</span><span>18:00</span><span>24:00</span></div>`;
    };
    const step = (icon, t, html) => `<div class="rule-s"><div class="n"><span>${ic(icon)}</span></div><div><h3>${t}</h3>${html}</div></div>`;
    const times = [...Array(49)].map((_, i) => `${FV.p2(i >> 1)}:${i % 2 ? "30" : "00"}`);
    const tsel = (label, k, v) => FV.select(label, v, times.map((t) => [t, t]), { cls: "auto", d: { tk: k } });
    const body = () => {
      const zs = [...new Set((r.cams.length ? r.cams.map(FV.camById) : []).flatMap((c) => c.zones))];
      return `<div class="stack">${FV.field("规则名称", (id) => FV.input(id, { value: r.name, ph: "例如：门口有人" }), { id: "rf-name" })}
      <div class="rule-flow">
      ${step("video", "在这些摄像头", `<div class="chips">${FV.cams.map((c) => chip("cams", c.id, c.name)).join("")}</div><span class="sub cap">不选择表示任意摄像头。</span>${zs.length ? `<span class="strong">并且在这些区域</span><div class="chips">${zs.map((z) => chip("zones", z, z)).join("")}</div>` : ""}`)}
      ${step("scan-search", "出现这些目标", `<div class="chips">${Object.entries(FV.labels).map(([k, v]) => chip("labels", k, v[0])).join("")}</div>${FV.seg("严重级别", "x", r.sev, [["alert", "仅告警"], ["detection", "仅检测"], ["all", "两者都要"]], { sv: 1 })}`)}
      ${step("calendar-days", "在这些时间", `<div class="chips">${[1, 2, 3, 4, 5, 6, 0].map((d) => chip("days", d, `周${DAY[d]}`)).join("")}</div><div class="times">${tsel("开始时间", "from", r.from)}至${tsel("结束时间", "to", r.to)}</div>${FV.check("设置静默时段", r.quietOn, { d: { q: 1 } })}${r.quietOn ? `<div class="times">${tsel("静默开始", "q0", r.quiet[0])}至${tsel("静默结束", "q1", r.quiet[1])}</div>` : ""}<div>${bar()}</div><span class="strong">仅在这些场景模式</span><div class="chips">${FV.profiles.map((p) => chip("profiles", p.id, p.name)).join("")}</div><span class="sub cap">不选择表示任意场景模式。</span>`)}
      ${step("send", "发送到", `<div class="chips" id="rf-ch">${FV.channels.map((c) => chip("channels", c.id, c.name + (c.on ? "" : "（已停用）"))).join("")}</div><div class="err" id="rf-ch-err" role="alert" hidden></div><div class="split"><div class="field"><label for="rf-cd">冷却时间</label><div class="row"><input id="rf-cd" class="input num" type="number" min="0" max="86400" value="${r.cooldown}"><span class="sub">秒</span></div></div><div class="field"><span class="lab">附带画面</span>${FV.select("附带画面", r.media, [["none", "不附带"], ["snapshot", "快照"], ["clip", "片段"]], { d: { md: 1 } })}</div></div>`)}
      </div></div>`;
    };
    const d = FV.dialog({ title: src ? "编辑规则" : "新建规则", size: "l", dirty: () => dirty, body: body(), foot: `${src ? btn("删除规则", { icon: "trash-2", cls: "ghost", d: { del: 1 } }) : ""}<span class="grow"></span>${btn(src ? "保存规则" : "创建规则", { cls: "primary", d: { ok: 1 } })}` });
    const keep = () => {
      r.name = $("#rf-name", d).value;
      r.cooldown = +$("#rf-cd", d).value;
    };
    const redraw = () => {
      keep();
      dirty = true;
      const y = $(".dlg-b", d).scrollTop;
      const a = document.activeElement;
      const sel = a?.dataset.k && `[data-k="${a.dataset.k}"][data-v="${a.dataset.v}"]`;
      d.set("b", body());
      $(".dlg-b", d).scrollTop = y;
      if (sel) $(sel, d)?.focus({ preventScroll: true });
    };
    d.addEventListener("input", () => (dirty = true));
    d.addEventListener("change", (e) => {
      const x = e.target.dataset;
      if (x.tk) {
        if (x.tk[0] === "q") r.quiet[+x.tk[1]] = e.target.value;
        else r[x.tk] = e.target.value;
        redraw();
      } else if (x.q) {
        r.quietOn = e.target.checked;
        redraw();
      } else if (x.md) r.media = e.target.value;
    });
    d.addEventListener("click", async (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      if (b.dataset.k) {
        const v = b.dataset.k === "days" ? +b.dataset.v : b.dataset.v;
        const a = r[b.dataset.k];
        r[b.dataset.k] = a.includes(v) ? a.filter((x) => x !== v) : [...a, v];
        if (b.dataset.k === "cams") r.zones = r.zones.filter((z) => r.cams.some((c) => FV.camById(c).zones.includes(z)));
        redraw();
      } else if (b.dataset.sv) {
        r.sev = b.dataset.v;
        redraw();
      } else if (b.dataset.del) {
        if (!(await FV.confirm({ title: `删除规则「${src.name}」？`, text: "删除后不再按这条规则发送通知，且无法恢复。", ok: "删除", danger: true }))) return;
        FV.rules = FV.rules.filter((x) => x !== src);
        dirty = false;
        d.close();
        paint();
        FV.toast("规则已删除");
      } else if (b.dataset.ok) {
        keep();
        if (!r.name.trim()) return FV.setErr("rf-name", "请填写规则名称"), $("#rf-name", d).focus();
        if (!r.channels.length) {
          const x = $("#rf-ch-err", d);
          x.hidden = false;
          x.innerHTML = `${ic("circle-alert")}<span>至少选择一个渠道</span>`;
          return $("#rf-ch button", d)?.focus();
        }
        if (src) Object.assign(src, r);
        else FV.rules.push({ ...r, id: `r${Date.now()}` });
        dirty = false;
        d.close();
        paint();
        FV.toast(src ? "规则已保存，已即时生效，无需重启" : "规则已创建，已即时生效，无需重启");
      }
    });
  };

  const ch = (el) => FV.channels.find((c) => c.id === el.dataset.id);
  const mute = (cam, min) => {
    const until = min ? now() + min * 60 : FV.addDays(FV.today, 1) + 7 * 3600;
    S.mutes = [...S.mutes.filter((m) => m.cam !== cam && cam), { cam, until }];
    paint();
    FV.toast(`${cam ? FV.camName(cam) : "全部摄像头"}已静音到 ${FV.hm(until)}，已即时生效`, { action: "撤销", run: () => ((S.mutes = S.mutes.filter((m) => m.cam !== cam)), paint()) });
  };
  FV.on({
    "al.add": () => form(),
    "al.edit": (el) => form(ch(el)),
    "al.toggle": async (el) => {
      const c = ch(el);
      el.setAttribute("aria-checked", !c.on);
      el.setAttribute("aria-disabled", "true");
      $(`#ch-r-${c.id}`).innerHTML = `<span class="sub">正在应用</span>`;
      await FV.wait(500);
      c.on = !c.on;
      paint();
      FV.toast(`${c.name}已${c.on ? "启用" : "停用"}，已即时生效，无需重启`);
    },
    "al.test": async (el) => {
      const c = ch(el);
      c.busy = true;
      paint();
      c.last = await deliver(c);
      c.busy = false;
      FV.history.unshift({ id: `t${Date.now()}`, ch: c.id, rule: null, ev: "测试消息", ...c.last });
      paint();
      if (c.last.ok) FV.toast(`测试消息已送达${c.name}，渠道已即时生效，无需重启`);
      else FV.toast(`${c.name}测试失败：${c.last.err}`, { kind: "error" });
    },
    "al.del": async (el) => {
      const c = ch(el);
      const n = FV.rules.filter((r) => r.channels.includes(c.id)).length;
      if (!(await FV.confirm({ title: `删除渠道「${c.name}」？`, text: `${n ? `${n} 条规则正在使用这个渠道，删除后不再向它发送。` : ""}删除后无法恢复。`, ok: "删除", danger: true }))) return;
      FV.channels = FV.channels.filter((x) => x !== c);
      FV.rules.forEach((r) => (r.channels = r.channels.filter((x) => x !== c.id)));
      paint();
      FV.toast("渠道已删除");
    },
    "al.rule": (el) => ruleForm(FV.rules.find((r) => r.id === el.dataset.id)),
    "al.ruleOn": (el) => {
      const r = FV.rules.find((x) => x.id === el.dataset.id);
      r.on = !r.on;
      paint();
      FV.toast(`规则「${r.name}」已${r.on ? "启用" : "停用"}，已即时生效`);
    },
    "al.hf": (el) => ((hf = el.value), paint()),
    "al.detail": (el) => {
      const h = FV.history.find((x) => x.id === el.dataset.id);
      FV.dialog({ title: "投递详情", size: "s", body: `<div class="stack">${FV.note("danger", "circle-alert", esc(h.err))}<dl class="kv"><dt>事件</dt><dd>${esc(h.ev)}</dd><dt>渠道</dt><dd>${esc(chName(h.ch))}</dd><dt>时间</dt><dd class="mono">${FV.md(h.ts)} ${FV.hms(h.ts)}</dd><dt>响应码</dt><dd class="mono">${h.code}</dd><dt>耗时</dt><dd class="mono">${h.ms} ms</dd></dl></div>` });
    },
    "al.retry": async (el) => {
      const h = FV.history.find((x) => x.id === el.dataset.id);
      const c = FV.channels.find((x) => x.id === h.ch);
      if (!c) return FV.toast("这个渠道已被删除，无法重试", { kind: "error" });
      const done = FV.busy(el, "重试中");
      const r = await deliver(c);
      done();
      Object.assign(h, r);
      paint();
      FV.toast(r.ok ? "重试成功，通知已送达" : `重试失败：${r.err}`, { kind: r.ok ? "ok" : "error" });
    },
    "al.mute": (el) => FV.menu(el, [{ head: "全部摄像头" }, { label: "静音 15 分钟", run: () => mute(null, 15) }, { label: "静音 1 小时", run: () => mute(null, 60) }, { label: "静音到明天早上 7 点", run: () => mute(null, 0) }, { head: "单个摄像头，静音 1 小时" }, ...FV.cams.slice(0, 6).map((c) => ({ label: c.name, icon: "video", run: () => mute(c.id, 60) }))], { end: true }),
    "al.unmute": () => ((S.mutes = []), paint(), FV.toast("通知已恢复，已即时生效")),
    "al.push": () => ((push = !push), paint(), FV.toast(push ? "已开启这台设备的推送" : "已关闭这台设备的推送")),
    "al.ptest": async (el) => {
      const done = FV.busy(el, "发送中");
      await FV.wait(500);
      done();
      FV.toast("测试通知已发送到这台设备（原型不会弹出系统通知）");
    },
  });
})();
