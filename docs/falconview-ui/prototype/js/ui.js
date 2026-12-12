/* Shared UI helpers: escaping, icons, delegation, menus, dialogs, toasts, theme. */
(() => {
  const FV = (window.FV = { views: {} });

  FV.$ = (s, r = document) => r.querySelector(s);
  FV.$$ = (s, r = document) => [...r.querySelectorAll(s)];
  FV.esc = (s) =>
    String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
  FV.ic = (name, size = 16) =>
    `<svg class="ic" width="${size}" height="${size}" viewBox="0 0 24 24" aria-hidden="true">${window.FV_ICONS[name] || ""}</svg>`;
  /* Brand mark shared with the FalconView iOS app, in a light and a dark version. */
  const logoSrc = () => `assets/falcon${FV.theme.dark() ? "-dark" : ""}.png`;
  FV.logo = (size = 28) =>
    `<img class="logo" src="${logoSrc()}" width="${size}" height="${size}" alt="">`;
  document.addEventListener("fv-theme", () => FV.$$("img.logo").forEach((n) => (n.src = logoSrc())));

  const { $, $$, esc, ic } = FV;

  /* Formatting. The prototype uses 24-hour time. */
  const p2 = (n) => String(n).padStart(2, "0");
  const D = (ts) => new Date(ts * 1000);
  FV.p2 = p2;
  FV.hms = (ts) => `${p2(D(ts).getHours())}:${p2(D(ts).getMinutes())}:${p2(D(ts).getSeconds())}`;
  FV.hm = (ts) => FV.hms(ts).slice(0, 5);
  FV.md = (ts) => `${p2(D(ts).getMonth() + 1)}-${p2(D(ts).getDate())}`;
  FV.ymd = (ts) => `${D(ts).getFullYear()}-${FV.md(ts)}`;
  FV.cnDate = (ts, week = true) =>
    `${D(ts).getMonth() + 1}月${D(ts).getDate()}日${week ? " 周" + "日一二三四五六"[D(ts).getDay()] : ""}`;
  FV.dur = (s) => {
    s = Math.max(0, Math.round(s));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    return h ? `${h}:${p2(m)}:${p2(s % 60)}` : `${p2(m)}:${p2(s % 60)}`;
  };
  FV.dayStart = (ts) => {
    const d = D(ts);
    return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime() / 1000;
  };
  FV.addDays = (ts, n) => {
    const d = D(ts);
    return new Date(d.getFullYear(), d.getMonth(), d.getDate() + n).getTime() / 1000;
  };
  FV.ago = (ts, now) => {
    const s = now - ts;
    if (s < 60) return "刚刚";
    if (s < 3600) return `${Math.floor(s / 60)} 分钟前`;
    if (s < 86400) return `${Math.floor(s / 3600)} 小时前`;
    return `${FV.md(ts)} ${FV.hm(ts)}`;
  };
  FV.clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  FV.wait = (ms) => new Promise((r) => setTimeout(r, ms));
  FV.num = (v, unit, big) =>
    `<span class="${big ? "big" : "mono"}">${esc(v)}${unit ? `<span class="unit">${esc(unit)}</span>` : ""}</span>`;

  /* Event delegation: data-act (click), data-chg (change), data-inp (input). */
  const acts = {};
  FV.on = (map) => Object.assign(acts, map);
  FV.run = (name, el, ev) => acts[name]?.(el, ev);
  const delegate = (type, attr) =>
    document.addEventListener(type, (ev) => {
      const el = ev.target.closest?.(`[${attr}]`);
      if (!el || el.disabled || el.getAttribute("aria-disabled") === "true") return;
      if (type === "click" && el.tagName === "A") ev.preventDefault();
      acts[el.getAttribute(attr)]?.(el, ev);
    });
  delegate("click", "data-act");
  delegate("change", "data-chg");
  delegate("input", "data-inp");

  /* Controls over a camera picture are hidden until something in the tile has focus. */
  FV.focus = (n) => {
    n.focus({ preventScroll: true });
    if (document.activeElement === n) return true;
    $(".t-open", n.closest(".tile") || n)?.focus({ preventScroll: true });
    n.focus({ preventScroll: true });
    return document.activeElement === n;
  };
  /* Keep keyboard focus while fn redraws a region. When the focused control is gone,
     the one that takes its place gets the focus, so a keyboard user never starts over. */
  const stops = (el) => $$("a[href], button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea", el);
  FV.keepFocus = (el, fn) => {
    const a = document.activeElement;
    if (!a || a === el || !el.contains(a)) return fn();
    const attrs = ["data-act", "data-chg", "data-inp", "data-v", "data-id", "data-cam", "data-key"];
    const sel = a.id
      ? `#${CSS.escape(a.id)}`
      : attrs
          .filter((k) => a.hasAttribute(k))
          .map((k) => `[${k}="${CSS.escape(a.getAttribute(k))}"]`)
          .join("");
    const at = stops(el).indexOf(a);
    let caret = null;
    try {
      caret = a.selectionStart;
    } catch {
      /* Not a text field. */
    }
    fn();
    const now = document.activeElement;
    if (now && now !== document.body) return;
    const n = sel && $(sel, el);
    if (n && FV.focus(n)) {
      if (caret !== null) {
        try {
          n.setSelectionRange(caret, caret);
        } catch {
          /* Not a text field. */
        }
      }
      return;
    }
    const l = stops(el).filter((x) => x.checkVisibility?.() ?? true);
    if (at >= 0 && l.length) FV.focus(l[Math.min(at, l.length - 1)]);
    else $("#view")?.focus({ preventScroll: true });
  };

  /* Replace a region while keeping focus and inner scroll offsets. */
  FV.paint = (el, html) => {
    if (!el) return;
    const scroll = $$("[data-keep]", el).map((n) => [n.dataset.keep, n.scrollLeft, n.scrollTop]);
    FV.keepFocus(el, () => {
      el.innerHTML = html;
      scroll.forEach(([k, x, y]) => {
        const n = $(`[data-keep="${k}"]`, el);
        if (n) {
          n.scrollLeft = x;
          n.scrollTop = y;
        }
      });
    });
    FV.Scene?.mount(el);
  };

  /* Reusable markup */
  let uid = 0;
  FV.uid = () => `f${++uid}`;
  const data = (o) =>
    Object.entries(o || {})
      .filter(([, v]) => v !== undefined && v !== null)
      .map(([k, v]) => ` data-${k}="${esc(v)}"`)
      .join("");
  FV.data = data;
  FV.btn = (label, o = {}) => {
    const only = o.only;
    return `<button type="button" class="btn ${o.cls || ""} ${only ? "icon" : ""}"${data(o.d)}${only ? ` aria-label="${esc(label)}" data-tip="${esc(o.tip || label)}"` : o.tip ? ` data-tip="${esc(o.tip)}"` : ""}${o.pressed !== undefined ? ` aria-pressed="${!!o.pressed}"` : ""}${o.disabled ? " disabled" : ""}${o.wait ? ' aria-disabled="true"' : ""}${o.attr ? " " + o.attr : ""}>${o.icon ? ic(o.icon, only ? 20 : 16) : ""}${only ? "" : esc(label)}${o.more ? ic("chevron-down") : ""}</button>`;
  };
  FV.seg = (label, act, val, opts, d) =>
    `<div class="seg" role="group" aria-label="${esc(label)}">${opts
      .map(([v, t, icon, dis]) => `<button type="button" data-act="${act}" data-v="${esc(v)}"${data(d)} aria-pressed="${String(v) === String(val)}"${dis ? " disabled" : ""}>${icon ? ic(icon) : ""}${esc(t)}</button>`)
      .join("")}</div>`;
  /* Page sections as links in the toolbar, drawn like a segmented control. */
  FV.tabs = (label, base, list, cur) =>
    `<nav class="seg" aria-label="${esc(label)}">${list.map(([k, t]) => `<a href="#/${base}/${k}" ${k === cur ? 'aria-current="page"' : ""}>${esc(t)}</a>`).join("")}</nav><span class="grow"></span>`;
  FV.sw = (label, on, o = {}) =>
    `<button type="button" role="switch" class="switch" aria-checked="${!!on}"${data(o.d)}${o.hide ? ` aria-label="${esc(label)}"` : ""}${o.disabled ? " disabled" : ""}${o.wait ? ' aria-disabled="true"' : ""}><span class="track"></span>${o.hide ? "" : `<span>${esc(label)}</span>`}</button>`;
  FV.check = (label, on, o = {}) =>
    `<label class="check"><input type="${o.type || "checkbox"}"${o.name ? ` name="${esc(o.name)}"` : ""}${o.value !== undefined ? ` value="${esc(o.value)}"` : ""}${on ? " checked" : ""}${o.disabled ? " disabled" : ""}${data(o.d)}><span>${o.html || esc(label)}</span></label>`;
  FV.select = (label, val, opts, o = {}) =>
    `<select class="select ${o.cls || ""}" aria-label="${esc(label)}"${o.id ? ` id="${o.id}"` : ""}${data(o.d)}${o.disabled ? " disabled" : ""}>${opts
      .map(([v, t, dis]) => `<option value="${esc(v)}"${String(v) === String(val) ? " selected" : ""}${dis ? " disabled" : ""}>${esc(t)}</option>`)
      .join("")}</select>`;
  FV.field = (label, control, o = {}) => {
    const id = o.id || FV.uid();
    return `<div class="field"><label for="${id}">${esc(label)}</label>${o.hint ? `<span class="hint">${esc(o.hint)}</span>` : ""}${control(id)}<div class="err" id="${id}-err" role="alert" hidden></div></div>`;
  };
  FV.input = (id, o = {}) =>
    `<input class="input ${o.cls || ""}" id="${id}" type="${o.type || "text"}" value="${esc(o.value)}" placeholder="${esc(o.ph)}"${data(o.d)} ${o.attr || ""}>`;
  FV.setErr = (id, msg) => {
    const i = $(`#${id}`);
    const e = $(`#${id}-err`);
    if (!i || !e) return;
    e.hidden = !msg;
    e.innerHTML = msg ? `${ic("circle-alert")}<span>${esc(msg)}</span>` : "";
    if (msg) {
      i.setAttribute("aria-invalid", "true");
      i.setAttribute("aria-describedby", `${id}-err`);
    } else {
      i.removeAttribute("aria-invalid");
      i.removeAttribute("aria-describedby");
    }
  };
  document.addEventListener("input", (e) => {
    /* Settings fields (data-inp) validate on every keystroke by themselves. */
    if (e.target.getAttribute?.("aria-invalid") && e.target.id && !e.target.dataset.inp) FV.setErr(e.target.id, "");
  });
  FV.empty = (icon, title, text, action = "", level = 3) =>
    `<div class="empty"><div class="pic">${ic(icon, 24)}</div><h${level} class="h3">${esc(title)}</h${level}><p>${esc(text)}</p>${action}</div>`;
  FV.note = (kind, icon, html) => `<div class="note ${kind}">${ic(icon)}<div class="grow">${html}</div></div>`;
  FV.planned = (tip = "依赖尚未实现的后端接口，见 03 号文档第 2 节") =>
    `<span class="tag planned" data-tip="${esc(tip)}" tabindex="0">计划新增</span>`;

  /* Tooltip: supplementary text only. */
  const tip = document.createElement("div");
  tip.className = "tip";
  tip.setAttribute("popover", "manual");
  tip.setAttribute("role", "tooltip");
  tip.id = "fv-tip";
  let tipT;
  const hideTip = () => {
    clearTimeout(tipT);
    if (tip.matches(":popover-open")) tip.hidePopover();
  };
  FV.tipAt = (html, x, y) => {
    tip.innerHTML = html;
    if (!tip.isConnected) document.body.append(tip);
    if (!tip.matches(":popover-open")) tip.showPopover();
    const r = tip.getBoundingClientRect();
    tip.style.left = `${FV.clamp(x - r.width / 2, 8, innerWidth - r.width - 8)}px`;
    tip.style.top = `${y - r.height - 10 < 8 ? y + 18 : y - r.height - 10}px`;
  };
  FV.tipHide = hideTip;
  const showTip = (el) => {
    if (!el.isConnected) return;
    const b = el.getBoundingClientRect();
    FV.tipAt(esc(el.dataset.tip), b.left + b.width / 2, b.top);
    if (b.top < 60) tip.style.top = `${b.bottom + 8}px`;
  };
  document.addEventListener("pointerover", (e) => {
    const el = e.target.closest?.("[data-tip]");
    hideTip();
    if (el && e.pointerType === "mouse") tipT = setTimeout(() => showTip(el), 350);
  });
  document.addEventListener("focusin", (e) => {
    const el = e.target.closest?.("[data-tip]");
    hideTip();
    /* Wait a moment: focus may be coming back from a menu that is still closing. */
    if (el && el.matches(":focus-visible")) tipT = setTimeout(() => showTip(el), 60);
  });
  document.addEventListener("pointerdown", hideTip);
  document.addEventListener("keydown", (e) => e.key === "Escape" && hideTip());

  /* Menu anchored to a button. Items: {label, icon, checked, disabled, hint, run} or {head}. */
  FV.menu = (anchor, items, o = {}) => {
    $$(".menu[data-temp]").forEach((m) => m.remove());
    const m = document.createElement("div");
    m.className = "menu";
    m.dataset.temp = "1";
    m.setAttribute("popover", "auto");
    m.setAttribute("role", "menu");
    m.innerHTML = items
      .map((it, i) =>
        it.head
          ? `<div class="m-h">${esc(it.head)}</div>`
          : `<button type="button" role="${it.checked === undefined ? "menuitem" : it.multi ? "menuitemcheckbox" : "menuitemradio"}" data-i="${i}"${it.checked === undefined ? "" : ` aria-checked="${!!it.checked}"`}${it.disabled ? " disabled" : ""}>${it.icon ? ic(it.icon) : ""}<span class="grow">${esc(it.label)}${it.hint ? `<br><span class="sub cap">${esc(it.hint)}</span>` : ""}</span>${it.checked ? ic("check") : ""}</button>`,
      )
      .join("");
    (anchor.closest("dialog") || FV.$(":fullscreen") || document.body).append(m);
    m.showPopover();
    const b = anchor.getBoundingClientRect();
    const r = m.getBoundingClientRect();
    m.style.left = `${FV.clamp(o.end ? b.right - r.width : b.left, 8, innerWidth - r.width - 8)}px`;
    const below = b.bottom + 6 + r.height < innerHeight - 8;
    m.style.top = `${below ? b.bottom + 6 : Math.max(8, b.top - r.height - 6)}px`;
    anchor.setAttribute("aria-expanded", "true");
    const list = $$("button:not(:disabled)", m);
    ($('[aria-checked="true"]', m) || list[0])?.focus({ preventScroll: true });
    m.addEventListener("keydown", (e) => {
      const i = list.indexOf(document.activeElement);
      const to = { ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: list.length - 1 }[e.key];
      if (to === undefined) return;
      e.preventDefault();
      list[(to + list.length) % list.length]?.focus();
    });
    m.addEventListener("click", (e) => {
      const el = e.target.closest("button[data-i]");
      if (!el) return;
      m.hidePopover();
      items[el.dataset.i].run?.();
    });
    m.addEventListener("toggle", (e) => {
      if (e.newState !== "closed") return;
      anchor.removeAttribute("aria-expanded");
      if (m.contains(document.activeElement) || document.activeElement === document.body) {
        /* The choice may have repainted the toolbar the menu was opened from. */
        const back = anchor.isConnected ? anchor : anchor.dataset.act && $(`[data-act="${anchor.dataset.act}"]`);
        if (back) FV.focus(back);
      }
      setTimeout(() => m.remove(), 0);
    });
    return m;
  };

  /* Native dialog. Options: title, body, foot, size, dirty(), onClose(). */
  FV.dialog = (o) => {
    const d = document.createElement("dialog");
    const id = FV.uid();
    d.className = `dlg ${o.size || ""}`;
    d.setAttribute("aria-labelledby", id);
    d.setAttribute("closedby", o.dirty ? "closerequest" : "any");
    d.innerHTML = `<div class="dlg-h"><h2 id="${id}">${esc(o.title)}</h2>${o.head || ""}<button type="button" class="btn ghost icon" data-x aria-label="关闭">${ic("x", 20)}</button></div><div class="dlg-b" tabindex="-1">${o.body || ""}</div>${o.foot ? `<div class="dlg-f">${o.foot}</div>` : ""}`;
    ($(":fullscreen") || document.body).append(d);
    d.set = (part, html) => FV.paint($(`.dlg-${part}`, d), html);
    d.tryClose = async () => {
      if (!o.dirty?.()) return d.close();
      const drop = await FV.confirm({
        title: "放弃未保存的内容？",
        text: "关闭后，这个窗口里填写的内容会丢失。",
        ok: "放弃",
        cancel: "继续编辑",
        danger: true,
      });
      if (drop) d.close();
    };
    d.addEventListener("cancel", (e) => {
      if (e.target !== d || !o.dirty?.()) return;
      e.preventDefault();
      d.tryClose();
    });
    /* Safari has no closedby, and dirty dialogs need a question first. */
    d.addEventListener("click", (e) => {
      if (e.target.closest("[data-x]")) return d.tryClose();
      if (e.target !== d || (!o.dirty && "closedBy" in HTMLDialogElement.prototype)) return;
      const r = d.getBoundingClientRect();
      const inside = e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom;
      if (!inside) d.tryClose();
    });
    /* Clean up at once: the native close event may arrive a frame later, and a
       leftover form would share element ids with the next dialog. */
    let finished = false;
    const finish = () => {
      if (finished) return;
      finished = true;
      d.remove();
      o.onClose?.(d.returnValue);
    };
    const close = d.close.bind(d);
    d.close = (v) => {
      close(v);
      finish();
    };
    d.addEventListener("close", (e) => e.target === d && finish());
    d.showModal();
    FV.Scene?.mount(d);
    o.onOpen?.(d);
    return d;
  };

  FV.confirm = (o) =>
    new Promise((res) => {
      const d = FV.dialog({
        title: o.title,
        size: "s",
        body: `<p class="sub">${o.html || esc(o.text)}</p>`,
        foot: `<button type="button" class="btn" data-no autofocus>${esc(o.cancel || "取消")}</button><button type="button" class="btn ${o.danger ? "danger" : "primary"}" data-yes>${esc(o.ok)}</button>`,
        onClose: (v) => res(v === "yes"),
      });
      $("[data-no]", d).onclick = () => d.close("");
      $("[data-yes]", d).onclick = () => d.close("yes");
    });

  /* Toasts: three at most, timers pause on hover and focus. */
  let box;
  const say = (msg, alert) => {
    const n = $(alert ? "#live-alert" : "#live-status");
    if (n) {
      n.textContent = "";
      setTimeout(() => (n.textContent = msg), 30);
    }
  };
  FV.say = say;
  FV.toast = (msg, o = {}) => {
    const kind = o.kind || "ok";
    if (!box?.isConnected) {
      box = document.createElement("div");
      box.className = "toasts";
      box.setAttribute("popover", "manual");
    }
    const host = $$("dialog[open]").pop() || $(":fullscreen") || document.body;
    if (box.matches(":popover-open")) box.hidePopover();
    if (box.parentNode !== document.body) document.body.append(box);
    if (host.tagName !== "DIALOG" && host !== document.body) host.append(box);
    const t = document.createElement("div");
    t.className = `toast ${kind}`;
    t.innerHTML = `${ic({ ok: "circle-check", error: "circle-alert", attention: "rotate-cw", info: "info" }[kind])}<div class="t-b">${esc(msg)}</div>${o.action ? `<button type="button" class="btn sm link" data-a>${esc(o.action)}</button>` : ""}<button type="button" class="btn ghost sm icon" data-x aria-label="关闭提示">${ic("x")}</button>`;
    const done = () => {
      clearTimeout(timer);
      t.remove();
      if (!box.children.length && box.matches(":popover-open")) box.hidePopover();
    };
    let timer;
    const arm = () => {
      clearTimeout(timer);
      if (kind !== "error") timer = setTimeout(done, o.action ? 10000 : 4000);
    };
    t.addEventListener("pointerenter", () => clearTimeout(timer));
    t.addEventListener("pointerleave", arm);
    t.addEventListener("focusin", () => clearTimeout(timer));
    t.addEventListener("focusout", arm);
    t.addEventListener("click", (e) => {
      if (e.target.closest("[data-a]")) {
        done();
        o.run?.();
      } else if (e.target.closest("[data-x]")) done();
    });
    box.append(t);
    while (box.children.length > 3) box.firstChild.remove();
    box.showPopover();
    arm();
    say(msg, kind === "error");
    return done;
  };

  /* Busy button: lock the width and swap the label. */
  FV.busy = (btn, label) => {
    const old = btn.innerHTML;
    const held = document.activeElement === btn;
    btn.style.width = `${btn.offsetWidth}px`;
    btn.style.paddingInline = "4px";
    btn.disabled = true;
    btn.setAttribute("aria-busy", "true");
    btn.textContent = label;
    return () => {
      btn.innerHTML = old;
      btn.style.width = btn.style.paddingInline = "";
      btn.disabled = false;
      btn.removeAttribute("aria-busy");
      if (held && document.activeElement === document.body) btn.focus({ preventScroll: true });
    };
  };

  /* Theme: the meta tag drives color-scheme. Following the system stores nothing. */
  const mq = matchMedia("(prefers-color-scheme: dark)");
  const meta = () => $('meta[name="color-scheme"]');
  FV.theme = {
    get: () => {
      const c = meta().content;
      return c === "dark" || c === "light" ? c : "system";
    },
    dark: () => (FV.theme.get() === "system" ? mq.matches : FV.theme.get() === "dark"),
    set: (v) => {
      meta().content = v === "system" ? "light dark" : v;
      try {
        if (v === "system") localStorage.removeItem("fv-theme");
        else localStorage.setItem("fv-theme", v);
      } catch {
        /* Storage can be blocked inside an iframe. */
      }
      FV.theme.changed();
    },
    changed: () => {
      colorCache = {};
      const tc = $('meta[name="theme-color"]');
      if (tc) tc.content = FV.color("--surface-canvas");
      document.dispatchEvent(new Event("fv-theme"));
    },
    label: () => `跟随系统（当前为${mq.matches ? "深色" : "浅色"}）`,
  };
  mq.addEventListener("change", () => FV.theme.changed());

  /* Resolve a token to a concrete colour for canvas drawing. */
  let colorCache = {};
  let probe;
  FV.color = (token) => {
    if (colorCache[token]) return colorCache[token];
    if (!probe) {
      probe = document.createElement("span");
      probe.hidden = true;
      document.documentElement.append(probe);
    }
    probe.style.color = `var(${token})`;
    return (colorCache[token] = getComputedStyle(probe).color);
  };
  FV.touchy = () => matchMedia("(pointer: coarse)").matches;
  /* Drag by pointer, so it also starts on buttons. Options: label, target(element under
     the pointer) returning a drop target or null, drop(target). A click right after a
     drag is part of it: check FV.dragged. */
  FV.dragged = false;
  FV.drag = (e, o) => {
    if (e.button) return;
    const [x0, y0] = [e.clientX, e.clientY];
    let armed = e.pointerType === "mouse";
    let tag;
    let over;
    const hold = setTimeout(() => (armed = true), 350);
    const move = (m) => {
      const far = Math.hypot(m.clientX - x0, m.clientY - y0) > 8;
      if (!tag && far && !armed) return end();
      if (!tag && !far) return;
      if (!tag) {
        FV.dragged = true;
        tag = document.createElement("div");
        tag.className = "drag-tag glass";
        tag.textContent = o.label();
        document.body.append(tag);
        document.body.classList.add("dragging");
      }
      tag.style.transform = `translate(${m.clientX + 12}px, ${m.clientY + 12}px)`;
      const t = o.target(document.elementFromPoint(m.clientX, m.clientY)) || null;
      if (t === over) return;
      over?.classList.remove("drop-on");
      over = t;
      over?.classList.add("drop-on");
    };
    const end = (x) => {
      clearTimeout(hold);
      removeEventListener("pointermove", move);
      removeEventListener("pointerup", end);
      removeEventListener("pointercancel", end);
      document.body.classList.remove("dragging");
      over?.classList.remove("drop-on");
      tag?.remove();
      if (over && x?.type === "pointerup") o.drop(over);
      setTimeout(() => (FV.dragged = false), 0);
    };
    addEventListener("pointermove", move);
    addEventListener("pointerup", end);
    addEventListener("pointercancel", end);
  };

  /* Move shared elements to their new place. Falls back to an instant change. */
  FV.morph = (fn) => {
    if (!document.startViewTransition || FV.calm() || document.hidden) return fn();
    /* A newer change may interrupt this one; that is fine. */
    const v = document.startViewTransition(fn);
    v.ready.catch(() => {});
    v.finished.catch(() => {});
  };
  FV.calm = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
})();
