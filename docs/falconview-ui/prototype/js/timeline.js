/* Layered timeline: ruler, events, motion and recordings, drawn on one canvas.
   The playhead and range handles are real slider elements for keyboard use. */
(() => {
  const FV = window.FV;
  const { $, btn, S } = FV;

  const LEVELS = [86400, 43200, 21600, 3600, 900, 300, 60];
  const NAMES = ["24 小时", "12 小时", "6 小时", "1 小时", "15 分钟", "5 分钟", "1 分钟"];
  const STEPS = [5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600];
  const RULER = 24;
  const EV = 16;
  const MO = 28;
  const RE = 8;
  const GAP = 5;

  /* Options: cams(), layers(), onSeek(t, scrubbing, hit), onRange(sel), marks().
     A row is a camera id, or a list of ids drawn as one merged row. */
  const union = (ids, a, b) => {
    const out = [];
    for (const r of ids.flatMap((id) => FV.ranges(id, a, b)).sort((p, q) => p[0] - q[0])) {
      const last = out.at(-1);
      if (last && r[0] <= last[1]) last[1] = Math.max(last[1], r[1]);
      else out.push([...r]);
    }
    return out;
  };
  FV.Timeline = class {
    constructor(host, o) {
      this.o = o;
      this.host = host;
      this.level = 3;
      this.t = o.t;
      this.off = 0;
      this.start = this.t - this.span / 2;
      this.sel = null;
      this.selecting = false;
      this.loading = false;
      host.innerHTML = `<div class="tl-scroll"><div class="tl-wrap"><canvas role="img" aria-label="时间轴，可切换到事件列表获得等价内容"></canvas>
        <button type="button" class="tl-h" data-h="0" role="slider" aria-label="区间开始" hidden></button><button type="button" class="tl-h" data-h="1" role="slider" aria-label="区间结束" hidden></button>
        <div class="tl-head" role="slider" tabindex="0" aria-label="播放位置"><span></span></div><div class="tl-retry" hidden><span>运动数据加载失败</span>${btn("重试", { cls: "sm", d: { act: "pb.retryMotion" } })}</div></div></div>`;
      this.wrap = $(".tl-wrap", host);
      this.cv = $("canvas", host);
      this.head = $(".tl-head", host);
      this.handles = FV.$$(".tl-h", host);
      this.pop = document.createElement("div");
      this.pop.className = "tl-pop";
      this.pop.setAttribute("popover", "manual");
      this.pop.innerHTML = `<div class="thumb"><canvas class="scene" data-plain></canvas></div><div class="mono"><span data-a></span><span data-b class="sub"></span></div>`;
      host.append(this.pop);
      this.ro = new ResizeObserver(() => this.draw());
      this.ro.observe(this.wrap);
      this.bind();
    }
    get span() {
      return LEVELS[this.level];
    }
    get levelName() {
      return NAMES[this.level];
    }
    get gutter() {
      return 52;
    }
    get w() {
      return this.wrap.clientWidth;
    }
    x(t) {
      return this.gutter + ((t - this.start) / this.span) * (this.w - this.gutter);
    }
    time(x) {
      return this.start + ((x - this.gutter) / (this.w - this.gutter)) * this.span;
    }
    /* The playhead never moves: tracks slide underneath it. */
    get cx() {
      return this.gutter + (this.w - this.gutter) / 2;
    }
    emit(t, dragging, ev) {
      this.own = true;
      this.o.onSeek(Math.min(t, FV.now() - 1), dragging, ev);
      this.own = false;
    }
    /* A flick keeps going and slows down like a list, then settles on a time. */
    glide(v) {
      v = FV.clamp(v, -1.6, 1.6); /* At most about one screen of tracks. */
      let last = performance.now();
      const step = (now) => {
        const dt = Math.min(64, now - last);
        last = now;
        const t = this.t - ((v * dt) / (this.w - this.gutter)) * this.span;
        v *= Math.pow(0.998, dt);
        const end = Math.abs(v) < 0.03 || t >= FV.now() - 1;
        this.raf = end ? 0 : requestAnimationFrame(step);
        this.emit(t, !end);
      };
      this.raf = requestAnimationFrame(step);
    }
    stop() {
      cancelAnimationFrame(this.raf);
      this.raf = 0;
    }
    destroy() {
      this.stop();
      cancelAnimationFrame(this.slide);
      clearTimeout(this.wheelT);
      this.ro.disconnect();
      this.pop.remove();
    }
    zoom(dir) {
      const n = FV.clamp(this.level + dir, 0, LEVELS.length - 1);
      if (n === this.level) return;
      this.level = n;
      this.off = 0;
      this.place();
      this.draw();
      this.o.onLevel?.();
    }
    place() {
      this.start = this.t + this.off - this.span / 2;
    }
    set(t, dragging) {
      if (!this.own) this.stop();
      const next = Math.min(t, FV.now());
      const jump = this.t - next;
      this.t = next;
      cancelAnimationFrame(this.slide);
      /* A jump slides the tracks into place, so the direction in time is visible. */
      if (!dragging && !FV.calm() && Math.abs(jump) > this.span * 0.03 && Math.abs(jump) < this.span) {
        const from = this.off + jump;
        const t0 = performance.now();
        const step = (now) => {
          const k = Math.min(1, Math.max(0, (now - t0) / 200));
          this.off = from * Math.pow(1 - k, 3);
          this.place();
          this.draw();
          if (k < 1) this.slide = requestAnimationFrame(step);
        };
        this.off = from;
        this.slide = requestAnimationFrame(step);
      } else this.off = 0;
      this.place();
      this.draw();
    }
    groupTop(i) {
      const label = this.o.cams().length > 1 ? 20 : 0;
      return RULER + 6 + i * (label + EV + MO + RE + GAP * 2 + 12) + label;
    }

    draw() {
      const cams = this.o.cams();
      const w = this.w;
      if (!w || !cams.length) return;
      const label = cams.length > 1;
      const h = this.groupTop(cams.length) - (label ? 20 : 0);
      const dpr = devicePixelRatio || 1;
      const cv = this.cv;
      if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
        cv.width = Math.round(w * dpr);
        cv.height = Math.round(h * dpr);
        cv.style.height = `${h}px`;
      }
      const c = cv.getContext("2d");
      const col = (n) => FV.color(n);
      c.setTransform(dpr, 0, 0, dpr, 0, 0);
      c.clearRect(0, 0, w, h);
      const a = this.start;
      const b = a + this.span;
      const now = FV.now();
      const L = this.o.layers();
      const mono = '500 12px "Geist Mono", "JetBrains Mono", ui-monospace, monospace';
      const ui = `500 12px ${getComputedStyle(document.body).fontFamily}`;

      /* Ruler */
      const step = STEPS.find((s) => (s / this.span) * (w - this.gutter) >= 72) || 21600;
      c.textAlign = "center";
      c.textBaseline = "middle";
      c.font = mono;
      const d0 = FV.dayStart(a);
      for (let t = d0 + Math.ceil((a - d0) / step) * step; t <= b; t += step) {
        const x = Math.round(this.x(t)) + 0.5;
        if (x < this.gutter) continue;
        c.strokeStyle = col("--border-hairline");
        c.beginPath();
        c.moveTo(x, RULER - 3);
        c.lineTo(x, h);
        c.stroke();
        const txt = step < 60 ? FV.hms(t) : FV.hm(t);
        const under = Math.abs(x - this.cx) < (step < 60 ? 72 : 58);
        if (x > this.gutter + 20 && x < w - 20 && !under) {
          c.fillStyle = col("--text-secondary");
          c.fillText(t === FV.dayStart(t) ? FV.md(t) : txt, x, 10);
        }
      }

      cams.forEach((row, i) => {
        const ids = [].concat(row);
        const y0 = this.groupTop(i);
        const yM = y0 + EV + GAP;
        const yR = yM + MO + GAP;
        const g = this.gutter;
        c.textAlign = "start";
        c.font = ui;
        if (label) {
          c.fillStyle = col("--text-primary");
          c.fillText(FV.camName(row), g ? 12 : 8, y0 - 10);
        }
        if (g) {
          c.fillStyle = col("--text-secondary");
          c.fillText("事件", 12, y0 + EV / 2);
          c.fillText("运动", 12, yM + MO / 2);
          c.fillText("录像", 12, yR + RE / 2);
        }
        c.save();
        c.beginPath();
        c.rect(g, 0, w - g, h);
        c.clip();

        /* Recordings: solid where present, hatched where missing. */
        const end = Math.min(b, now);
        const xe = this.x(end);
        if (xe > g) {
          c.save();
          c.beginPath();
          c.rect(g, yR, xe - g, RE);
          c.clip();
          c.strokeStyle = col("--tl-recorded");
          c.lineWidth = 1;
          c.beginPath();
          for (let x = g - RE; x < xe + RE; x += 5) {
            c.moveTo(x, yR + RE);
            c.lineTo(x + RE, yR);
          }
          c.stroke();
          c.restore();
        }
        const ranges = union(ids, a, b);
        for (const [s, e] of ranges) {
          const xs = Math.max(g, this.x(s));
          c.clearRect(xs, yR - 1, this.x(e) - xs, RE + 2);
          c.fillStyle = col("--tl-recorded");
          c.beginPath();
          c.roundRect(xs, yR, Math.max(1, this.x(e) - xs), RE, 2);
          c.fill();
        }

        if (this.loading) {
          c.fillStyle = col("--surface-2");
          for (const [s, e] of ranges) {
            const xs = Math.max(g, this.x(s));
            c.fillRect(xs, y0, this.x(e) - xs, EV);
            c.fillRect(xs, yM, this.x(e) - xs, MO);
          }
          c.restore();
          return;
        }
        const evs = FV.eventsIn(ids, a - 60, b + 60);

        /* Motion intensity: height carries the value, colour stays constant. */
        if (L.motion && S.fail !== "motion") {
          c.fillStyle = col("--tl-motion");
          const sec = (4 / (w - g)) * this.span;
          for (let k = Math.floor(a / sec); k * sec < Math.min(b, now); k++) {
            const t = k * sec;
            if (!ranges.some(([s, e]) => t >= s && t < e)) continue;
            const near = evs.filter((e) => e.end + 30 > t && e.start - 30 < t + sec);
            const m = Math.max(...ids.flatMap((id) => {
              const own = near.filter((e) => e.cam === id);
              return [0.1, 0.5, 0.9].map((f) => FV.motionAt(id, t + sec * f, own));
            }));
            const bh = Math.max(1, m * MO);
            c.fillRect(this.x(t), yM + MO - bh, 3, bh);
          }
        }

        /* Events: crowded items merge into one counted bar. */
        const show = evs.filter((e) => (e.sev === "alert" ? L.alert : L.detection));
        const groups = [];
        for (const e of show) {
          const xs = this.x(e.start);
          const xw = Math.max(3, this.x(e.end) - xs);
          const last = groups.at(-1);
          if (last && xs - last.x2 < 3 && (this.level < 4 || last.sev === e.sev)) {
            last.n++;
            last.x2 = Math.max(last.x2, xs + xw);
            last.end = Math.max(last.end, e.end);
            if (e.sev === "alert") last.sev = "alert";
          } else groups.push({ x: xs, x2: xs + xw, n: 1, sev: e.sev, start: e.start, end: e.end, e });
        }
        this.hits = i ? this.hits : [];
        for (const q of groups) {
          const al = q.sev === "alert";
          c.fillStyle = col(al ? "--tl-alert" : "--tl-detection");
          c.beginPath();
          c.roundRect(q.x, al ? y0 : y0 + EV / 2, q.x2 - q.x, al ? EV : EV / 2, 2);
          c.fill();
          if (q.n > 1 && q.x2 - q.x > 22 && al) {
            c.fillStyle = col("--surface-canvas");
            c.textAlign = "center";
            c.font = mono;
            c.fillText(q.n, (q.x + q.x2) / 2, y0 + EV / 2 + 1);
          }
          this.hits.push({ ...q, y: y0 });
        }
        c.restore();
      });

      /* Motion search hits */
      const marks = this.o.marks?.() || [];
      c.fillStyle = col("--accent");
      for (const m of marks) {
        const x = this.x(m);
        if (x < this.gutter || x > w) continue;
        c.beginPath();
        c.moveTo(x - 5, RULER - 4);
        c.lineTo(x + 5, RULER - 4);
        c.lineTo(x, RULER + 4);
        c.fill();
      }

      /* Selected range */
      if (this.sel) {
        const [s, e] = this.sel;
        const xs = Math.max(this.gutter, this.x(s));
        const xe = Math.max(this.gutter, this.x(e));
        c.fillStyle = col("--tl-selection");
        c.fillRect(xs, RULER, xe - xs, h - RULER);
        c.fillStyle = col("--accent");
        if (this.x(s) >= this.gutter) c.fillRect(xs, RULER, 2, h - RULER);
        c.fillRect(xe - 2, RULER, 2, h - RULER);
      }
      this.handles.forEach((hd, i) => {
        const x = this.sel ? this.x(this.sel[i]) : -1;
        hd.hidden = !this.sel || x < this.gutter - 1 || x > w + 1;
        hd.style.transform = `translateX(${x}px)`;
        if (this.sel) {
          hd.setAttribute("aria-valuenow", Math.round(this.sel[i]));
          hd.setAttribute("aria-valuetext", `${FV.cnDate(this.sel[i])} ${FV.hms(this.sel[i])}`);
        }
      });

      this.head.style.transform = `translateX(${this.cx}px)`;
      this.head.firstElementChild.textContent = FV.hms(this.t);
      this.head.setAttribute("aria-valuenow", Math.round(this.t));
      this.head.setAttribute("aria-valuemin", Math.round(a));
      this.head.setAttribute("aria-valuemax", Math.round(b));
      this.head.setAttribute("aria-valuetext", `${FV.cnDate(this.t)} ${FV.hms(this.t)}`);
      const rt = $(".tl-retry", this.host);
      rt.hidden = !(L.motion && S.fail === "motion");
      rt.style.top = `${this.groupTop(0) + EV + GAP - 2}px`;
    }

    preview(x, y, t = this.time(x)) {
      const r = this.wrap.getBoundingClientRect();
      const cams = this.o.cams();
      const rowH = this.groupTop(1) - this.groupTop(0);
      const ids = [].concat(cams[FV.clamp(Math.floor((y - RULER) / rowH), 0, cams.length - 1)]);
      /* A merged row previews the camera with an event at that time, else the first recorded one. */
      const ev = ids.length > 1 && FV.eventsIn(ids, t - 5, t + 5)[0];
      const cam = ev ? ev.cam : ids.find((id) => FV.recordedAt(id, t)) || ids[0];
      const has = FV.recordedAt(cam, t);
      const p = this.pop;
      $(".thumb", p).hidden = !has;
      $("[data-a]", p).textContent = FV.hms(t);
      $("[data-b]", p).textContent = has ? FV.camName(cam) : t > FV.now() ? "尚未到达" : "无录像，无预览";
      if (!p.matches(":popover-open")) p.showPopover();
      if (has) FV.Scene.draw($("canvas", p), cam, { ts: t, osd: false });
      p.style.left = `${FV.clamp(r.left + x - 104, 8, innerWidth - 216)}px`;
      p.style.top = `${r.top - p.offsetHeight - 8}px`;
    }
    hidePreview() {
      if (this.pop.matches(":popover-open")) this.pop.hidePopover();
    }

    bind() {
      const W = this.wrap;
      const pts = new Map();
      let mode = null;
      let x0 = 0;
      let s0 = 0;
      let t0 = 0;
      let trail = [];
      let moved = false;
      let pinch = 0;
      const local = (e) => {
        const r = W.getBoundingClientRect();
        return [e.clientX - r.left, e.clientY - r.top];
      };
      W.addEventListener("pointerdown", (e) => {
        if (e.target.closest(".tl-retry") || e.button > 0) return;
        const [x] = local(e);
        pts.set(e.pointerId, x);
        try {
          W.setPointerCapture(e.pointerId);
        } catch {
          /* The pointer may already be gone. */
        }
        this.stop();
        this.hidePreview();
        moved = false;
        x0 = x;
        t0 = this.t;
        trail = [[e.timeStamp, x]];
        const hd = e.target.closest(".tl-h");
        if (pts.size === 2) {
          mode = "pinch";
          const [p, q] = [...pts.values()];
          pinch = Math.abs(p - q);
        } else if (hd) mode = `h${hd.dataset.h}`;
        else if (this.selecting) {
          mode = "select";
          s0 = this.time(x);
        } else mode = "pan";
        (hd || this.head).focus({ preventScroll: true });
      });
      W.addEventListener("pointermove", (e) => {
        const [x, y] = local(e);
        if (!pts.has(e.pointerId)) {
          if (e.pointerType === "mouse" && x > this.gutter && !e.target.closest(".tl-retry")) this.preview(x, y);
          return;
        }
        pts.set(e.pointerId, x);
        if (Math.abs(x - x0) > 4) moved = true;
        if (!moved) return;
        const dt = ((x - x0) / (this.w - this.gutter)) * this.span;
        const lim = (t) => Math.min(t, FV.now());
        if (mode === "pinch") {
          const [p, q] = [...pts.values()];
          const d = Math.abs(p - q);
          if (d > pinch * 1.45 || d < pinch / 1.45) {
            this.zoom(d > pinch ? 1 : -1);
            pinch = d;
          }
        } else if (mode === "pan") {
          W.classList.add("panning");
          trail.push([e.timeStamp, x]);
          trail = trail.filter(([at]) => e.timeStamp - at < 90);
          this.emit(t0 - dt, true);
        } else if (mode === "select") {
          const t = lim(this.time(FV.clamp(x, this.gutter, this.w)));
          this.sel = [Math.min(s0, t), Math.max(s0, t)];
          this.o.onRange(this.sel);
          this.draw();
        } else if (mode?.[0] === "h") this.moveHandle(+mode[1], lim(this.time(x)));
      });
      const up = (e) => {
        if (!pts.delete(e.pointerId)) return;
        W.classList.remove("panning");
        if (!moved && e.type === "pointerup" && mode === "pan") {
          const [x, y] = local(e);
          const hit = (this.hits || []).find((q) => x >= q.x - 4 && x <= q.x2 + 4 && y >= q.y - 4 && y <= q.y + EV + 4);
          if (hit && hit.n > 1) {
            this.emit((hit.start + hit.end) / 2);
            this.zoom(1);
          } else if (!e.target.closest(".tl-head")) this.emit(hit ? hit.start : this.time(x), false, hit?.e);
        } else if (moved && mode === "pan") {
          const [a, b] = [trail[0], trail.at(-1)];
          const v = b[0] > a[0] && e.timeStamp - b[0] < 60 ? (b[1] - a[1]) / (b[0] - a[0]) : 0;
          if (e.type === "pointerup" && Math.abs(v) > 0.2 && !FV.calm()) this.glide(v);
          else this.emit(this.t);
        }
        if (!pts.size) mode = null;
      };
      W.addEventListener("pointerup", up);
      W.addEventListener("pointercancel", up);
      W.addEventListener("pointerleave", () => !pts.size && this.hidePreview());
      let acc = 0;
      W.addEventListener("wheel", (e) => {
        e.preventDefault();
        this.hidePreview();
        if (Math.abs(e.deltaX) > Math.abs(e.deltaY) || e.shiftKey) {
          const d = ((e.deltaX || e.deltaY) / this.w) * this.span;
          this.stop();
          this.emit(this.t + d, true);
          clearTimeout(this.wheelT);
          this.wheelT = setTimeout(() => this.emit(this.t), 160);
          return;
        }
        acc += e.deltaY;
        if (Math.abs(acc) < 50) return;
        this.zoom(acc < 0 ? 1 : -1);
        acc = 0;
      }, { passive: false });
      this.handles.forEach((hd, i) =>
        hd.addEventListener("keydown", (e) => {
          const d = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
          if (!d || !this.sel) return;
          e.preventDefault();
          e.stopPropagation();
          this.moveHandle(i, this.sel[i] + d * (e.shiftKey ? 10 : 1));
        }),
      );
    }
    moveHandle(i, t) {
      const s = [...this.sel];
      s[i] = i ? Math.max(t, s[0] + 1) : Math.min(t, s[1] - 1);
      s[1] = Math.min(s[1], FV.now());
      this.sel = s;
      this.o.onRange(s);
      this.draw();
    }
  };


})();
