/* Illustrated camera pictures drawn on canvas. They stand in for real video,
   so the prototype ships no photographs of real places or people. */
(() => {
  const FV = window.FV;
  const W = 1280;
  const H = 720;

  const lin = (c, x0, y0, x1, y1, ...st) => {
    const g = c.createLinearGradient(x0, y0, x1, y1);
    st.forEach((s, i) => g.addColorStop(Array.isArray(s) ? s[0] : i / (st.length - 1), Array.isArray(s) ? s[1] : s));
    return g;
  };
  const poly = (c, pts, fill) => {
    c.beginPath();
    pts.forEach(([x, y], i) => (i ? c.lineTo(x, y) : c.moveTo(x, y)));
    c.closePath();
    c.fillStyle = fill;
    c.fill();
  };
  const rect = (c, x, y, w, h, fill, r = 0) => {
    c.fillStyle = fill;
    if (!r) return c.fillRect(x, y, w, h);
    c.beginPath();
    c.roundRect(x, y, w, h, r);
    c.fill();
  };
  const glow = (c, x, y, r, color) => {
    const g = c.createRadialGradient(x, y, 0, x, y, r);
    g.addColorStop(0, color);
    g.addColorStop(1, "rgba(0,0,0,0)");
    c.fillStyle = g;
    c.fillRect(x - r, y - r, r * 2, r * 2);
  };
  const line = (c, pts, color, w = 2) => {
    c.beginPath();
    pts.forEach(([x, y], i) => (i ? c.lineTo(x, y) : c.moveTo(x, y)));
    c.strokeStyle = color;
    c.lineWidth = w;
    c.stroke();
  };
  const bush = (c, x, y, s, rnd, base = [58, 78, 52]) => {
    for (let i = 0; i < 46; i++) {
      const a = rnd() * 6.283;
      const d = Math.sqrt(rnd()) * s;
      const k = 0.65 + rnd() * 0.6 - Math.sin(a) * 0.12;
      c.fillStyle = `rgba(${base.map((v) => Math.round(v * k)).join()},.85)`;
      c.beginPath();
      c.ellipse(x + Math.cos(a) * d, y + Math.sin(a) * d * 0.7, s * 0.2, s * 0.15, a, 0, 6.283);
      c.fill();
    }
  };
  const speck = (c, rnd, x, y, w, h, n, color, sz = 3) => {
    c.fillStyle = color;
    for (let i = 0; i < n; i++) c.fillRect(x + rnd() * w, y + rnd() * h, 1 + rnd() * sz, 1 + rnd() * sz * 0.6);
  };
  const boards = (c, x0, y0, x1, y1, n, dark, vertical) => {
    for (let i = 1; i < n; i++) {
      const k = i / n;
      if (vertical) line(c, [[x0 + (x1 - x0) * k, y0], [x0 + (x1 - x0) * k, y1]], dark, 2);
      else line(c, [[x0, y0 + (y1 - y0) * k], [x1, y0 + (y1 - y0) * k]], dark, 2);
    }
  };
  const tiles = (c, hx, hy, y0, color, n = 14) => {
    for (let i = -n; i <= n; i++) line(c, [[hx + i * 30, hy], [hx + i * 260, H]], color, 1.5);
    for (let i = 0; i < 9; i++) {
      const y = y0 + (H - y0) * Math.pow(i / 9, 1.8);
      line(c, [[0, y], [W, y]], color, 1.5);
    }
  };
  const sky = (c, h) => rect(c, 0, 0, W, h, lin(c, 0, 0, 0, h, "#8fa5b8", "#c9d3d8"));

  const draw = {
    front_door(c, r) {
      rect(c, 0, 0, W, H, lin(c, 0, 0, W, 0, "#b9b0a2", "#cfc7b9"));
      boards(c, 0, 0, W, 470, 13, "rgba(70,60,48,.16)");
      rect(c, 470, 70, 250, 420, "#57493d", 4);
      rect(c, 488, 88, 214, 402, lin(c, 488, 0, 702, 0, "#6d4632", "#82553c"));
      for (const [x, y] of [[508, 110], [606, 110], [508, 300], [606, 300]]) rect(c, x, y, 78, 160, "rgba(40,22,14,.28)", 3);
      rect(c, 682, 290, 10, 44, "#cbb37c", 4);
      rect(c, 780, 130, 210, 230, "#eef0ee", 3);
      rect(c, 792, 142, 186, 206, lin(c, 792, 142, 978, 348, "#49606f", "#8ba2ad"));
      line(c, [[885, 142], [885, 348]], "#eef0ee", 8);
      rect(c, 405, 170, 26, 60, "#33383d", 4);
      poly(c, [[0, 490], [W, 490], [W, H], [0, H]], lin(c, 0, 490, 0, H, "#8c877e", "#a9a49a"));
      poly(c, [[330, 490], [870, 490], [960, 560], [250, 560]], "#bab4a8");
      poly(c, [[250, 560], [960, 560], [970, 590], [240, 590]], "#7d776d");
      poly(c, [[240, 590], [970, 590], [1080, 690], [130, 690]], "#b3ada1");
      poly(c, [[130, 690], [1080, 690], [1090, H], [120, H]], "#767066");
      rect(c, 520, 496, 160, 34, "#4b4a48", 3);
      speck(c, r, 522, 498, 156, 30, 200, "rgba(150,145,135,.5)");
      rect(c, 1050, 440, 90, 100, lin(c, 1050, 0, 1140, 0, "#8d4f37", "#6b3a28"), 6);
      bush(c, 1095, 390, 92, r);
      bush(c, 60, 520, 130, r);
      speck(c, r, 0, 490, W, 230, 700, "rgba(60,55,48,.16)");
      poly(c, [[0, 0], [W, 0], [W, 40], [0, 64]], "#4c443b");
    },
    driveway(c, r) {
      sky(c, 250);
      bush(c, 130, 190, 190, r, [72, 86, 66]);
      bush(c, 420, 205, 130, r, [82, 94, 72]);
      bush(c, 1160, 170, 200, r, [66, 80, 60]);
      rect(c, 560, 120, 380, 160, "#c4bbad");
      poly(c, [[530, 124], [750, 40], [970, 124]], "#5b5450");
      rect(c, 610, 160, 90, 70, "#51626d");
      rect(c, 780, 160, 110, 120, "#8b8f90");
      boards(c, 780, 160, 890, 280, 6, "rgba(0,0,0,.2)");
      poly(c, [[0, 270], [W, 270], [W, H], [0, H]], lin(c, 0, 270, 0, H, "#7d8b62", "#66784d"));
      speck(c, r, 0, 280, W, 440, 1600, "rgba(40,55,25,.22)", 5);
      poly(c, [[720, 280], [900, 280], [1200, H], [180, H]], lin(c, 0, 280, 0, H, "#92928f", "#7a7a78"));
      speck(c, r, 400, 300, 600, 420, 900, "rgba(40,40,40,.2)", 3);
      line(c, [[720, 280], [180, H]], "#c5c2b9", 9);
      line(c, [[900, 280], [1200, H]], "#c5c2b9", 9);
      for (let i = 0; i < 7; i++) {
        const x = 40 + i * 92;
        rect(c, x, 300 - i * 4, 12, 130 - i * 10, "#d6d1c4");
      }
      line(c, [[30, 330], [620, 290]], "#d6d1c4", 10);
      line(c, [[30, 380], [620, 322]], "#d6d1c4", 10);
    },
    garage(c, r) {
      rect(c, 0, 0, W, H, lin(c, 0, 0, 0, H, "#9aa0a3", "#b6b8b6"));
      rect(c, 250, 90, 700, 420, "#6f7477");
      rect(c, 266, 104, 668, 406, lin(c, 0, 104, 0, 510, "#d4d7d6", "#b9bdbc"));
      boards(c, 266, 104, 934, 510, 7, "rgba(40,45,48,.35)");
      for (let i = 0; i < 4; i++) rect(c, 300 + i * 160, 122, 120, 34, "#5d707a", 3);
      poly(c, [[0, 510], [W, 510], [W, H], [0, H]], lin(c, 0, 510, 0, H, "#77797a", "#8f9190"));
      speck(c, r, 0, 510, W, 210, 800, "rgba(30,30,30,.2)");
      rect(c, 30, 130, 170, 390, "#5e534a");
      for (let i = 0; i < 4; i++) {
        rect(c, 38, 150 + i * 92, 154, 8, "#a58b6b");
        for (let k = 0; k < 4; k++) rect(c, 46 + k * 36, 150 + i * 92 - 28 - r() * 26, 28, 54, ["#8a4b3a", "#4e6a7d", "#b59b55", "#6a6f66"][(i + k) % 4], 3);
      }
      rect(c, 1010, 180, 60, 330, "#7c8286");
      line(c, [[1130, 200], [1130, 510]], "#8a5a3c", 12);
      line(c, [[1180, 190], [1180, 510]], "#8a5a3c", 12);
      rect(c, 1105, 480, 60, 60, "#5b6468", 6);
      glow(c, 610, 20, 460, "rgba(255,246,220,.35)");
      rect(c, 500, 14, 220, 14, "#fffbea", 5);
    },
    backyard(c, r) {
      sky(c, 300);
      bush(c, 240, 180, 210, r, [70, 84, 58]);
      bush(c, 960, 160, 240, r, [62, 78, 54]);
      rect(c, 0, 240, W, 130, lin(c, 0, 240, 0, 370, "#a58864", "#80674a"));
      boards(c, 0, 240, W, 370, 44, "rgba(45,30,18,.45)", true);
      rect(c, 0, 258, W, 10, "#8a6f4f");
      poly(c, [[0, 368], [W, 368], [W, H], [0, H]], lin(c, 0, 368, 0, H, "#7d925c", "#5f7743"));
      speck(c, r, 0, 370, W, 350, 2600, "rgba(35,52,20,.25)", 5);
      speck(c, r, 0, 420, W, 300, 260, "rgba(190,140,70,.6)", 6);
      poly(c, [[760, 470], [1120, 470], [1270, 640], [700, 640]], "#b3aa9b");
      rect(c, 860, 440, 190, 14, "#6d5540", 4);
      rect(c, 880, 454, 12, 92, "#574331");
      rect(c, 1018, 454, 12, 92, "#574331");
      line(c, [[180, 160], [180, 440]], "#51504c", 14);
      line(c, [[520, 180], [520, 440]], "#51504c", 14);
      line(c, [[180, 190], [520, 190]], "#51504c", 10);
      line(c, [[300, 190], [290, 400]], "#8f8a80", 3);
      line(c, [[390, 190], [400, 400]], "#8f8a80", 3);
      rect(c, 278, 398, 134, 12, "#8c4b38", 3);
      bush(c, 1210, 420, 90, r);
    },
    side_gate(c, r) {
      rect(c, 0, 0, W, H, "#aeb6ba");
      sky(c, 260);
      poly(c, [[0, 0], [470, 190], [470, 440], [0, H]], lin(c, 0, 0, 470, 0, "#9d8d7b", "#b7a998"));
      for (let i = 1; i < 12; i++) line(c, [[0, i * 64], [470, 190 + i * 21]], "rgba(70,55,42,.28)", 2);
      poly(c, [[W, 0], [820, 190], [820, 440], [W, H]], lin(c, 820, 0, W, 0, "#87898a", "#6d7072"));
      rect(c, 470, 190, 350, 250, "#8b9477");
      bush(c, 560, 250, 90, r);
      bush(c, 740, 240, 90, r);
      for (let i = 0; i <= 12; i++) rect(c, 520 + i * 21, 210, 6, 232, "#2f3437");
      rect(c, 512, 222, 268, 8, "#2f3437");
      rect(c, 512, 400, 268, 8, "#2f3437");
      poly(c, [[470, 440], [820, 440], [W, H], [0, H]], lin(c, 0, 440, 0, H, "#85827b", "#a09c93"));
      for (let i = 1; i < 7; i++) line(c, [[470 - i * 78, 440 + i * 46], [820 + i * 76, 440 + i * 46]], "rgba(50,48,42,.35)", 3);
      rect(c, 930, 400, 90, 150, "#3f5a4b", 6);
      rect(c, 924, 390, 102, 18, "#31463b", 5);
      glow(c, 400, 160, 130, "rgba(255,236,190,.3)");
    },
    living(c, r) {
      rect(c, 0, 0, W, 450, lin(c, 0, 0, W, 0, "#d3ccc0", "#c0b9ad"));
      rect(c, 120, 60, 330, 280, "#f1f0eb");
      rect(c, 134, 74, 302, 252, lin(c, 134, 74, 436, 326, "#c7d6df", "#e9eef0"));
      line(c, [[285, 74], [285, 326]], "#f1f0eb", 10);
      for (let i = 0; i < 6; i++) rect(c, 60 + i * 14, 40, 10, 370, i % 2 ? "#8c9aa0" : "#9eabb0");
      for (let i = 0; i < 6; i++) rect(c, 430 + i * 14, 40, 10, 370, i % 2 ? "#8c9aa0" : "#9eabb0");
      poly(c, [[0, 450], [W, 450], [W, H], [0, H]], lin(c, 0, 450, 0, H, "#a9835d", "#c09a72"));
      tiles(c, 640, 450, 450, "rgba(80,50,25,.22)");
      poly(c, [[360, 530], [930, 530], [1060, 690], [240, 690]], "#d8d3c8");
      poly(c, [[400, 545], [890, 545], [990, 670], [300, 670]], "#b9c0c2");
      rect(c, 560, 330, 480, 120, lin(c, 0, 330, 0, 450, "#66747b", "#57646b"), 22);
      rect(c, 530, 400, 540, 100, "#70808a", 20);
      rect(c, 580, 385, 220, 60, "#7d8d96", 12);
      rect(c, 808, 385, 220, 60, "#7d8d96", 12);
      rect(c, 590, 350, 70, 70, "#c58f4c", 12);
      rect(c, 1110, 250, 8, 240, "#4b4a47");
      poly(c, [[1070, 260], [1090, 180], [1140, 180], [1160, 260]], "#f0e2bf");
      glow(c, 1115, 230, 260, "rgba(255,226,160,.4)");
      rect(c, 640, 110, 190, 130, "#5c5248", 3);
      rect(c, 652, 122, 166, 106, lin(c, 652, 122, 818, 228, "#93a5a0", "#c9b48f"));
      rect(c, 560, 570, 210, 22, "#6b4c34", 6);
      rect(c, 580, 592, 14, 60, "#543a27");
      rect(c, 738, 592, 14, 60, "#543a27");
    },
    office(c, r) {
      rect(c, 0, 0, W, 170, "#dfe2e2");
      for (let i = 0; i < 3; i++) rect(c, 180 + i * 350, 40 + i * 4, 230, 34, "#ffffff", 3);
      rect(c, 0, 150, W, 190, "#c7cdcf");
      for (let i = 0; i < 6; i++) rect(c, 30 + i * 212, 165, 190, 130, lin(c, 0, 165, 0, 295, "#a9bdc9", "#d2dce0"));
      poly(c, [[0, 320], [W, 320], [W, H], [0, H]], lin(c, 0, 320, 0, H, "#727a80", "#8b9297"));
      speck(c, r, 0, 320, W, 400, 1200, "rgba(30,35,40,.16)");
      for (const [x, y, s] of [[90, 330, 0.8], [520, 330, 0.8], [940, 330, 0.8], [20, 480, 1.25], [660, 480, 1.25]]) {
        poly(c, [[x, y + 70 * s], [x + 280 * s, y + 70 * s], [x + 320 * s, y + 120 * s], [x - 30 * s, y + 120 * s]], "#d9cdbb");
        rect(c, x - 30 * s, y + 120 * s, 350 * s, 12 * s, "#a99a86");
        rect(c, x - 20 * s, y + 132 * s, 10 * s, 70 * s, "#565c61");
        rect(c, x + 300 * s, y + 132 * s, 10 * s, 70 * s, "#565c61");
        for (const k of [40, 170]) {
          rect(c, x + k * s, y, 92 * s, 58 * s, "#23292e", 4);
          rect(c, x + (k + 5) * s, y + 5 * s, 82 * s, 46 * s, lin(c, x, y, x + 90 * s, y + 50 * s, "#5d7f99", "#89a5b5"));
          rect(c, x + (k + 40) * s, y + 58 * s, 10 * s, 18 * s, "#2c3237");
        }
        rect(c, x + 90 * s, y + 140 * s, 90 * s, 70 * s, "#343b41", 16);
      }
      bush(c, 1200, 420, 80, r, [66, 98, 66]);
      rect(c, 1165, 470, 70, 70, "#dcdcd6", 8);
    },
    reception(c, r) {
      rect(c, 0, 0, W, 420, lin(c, 0, 0, W, 0, "#b8b2a7", "#d4cec3"));
      boards(c, 300, 0, 900, 420, 26, "rgba(90,62,36,.4)", true);
      c.globalAlpha = 0.5;
      rect(c, 300, 0, 600, 420, "#a0764d");
      c.globalAlpha = 1;
      rect(c, 0, 40, 240, 400, "#eef2f2");
      rect(c, 12, 52, 104, 388, lin(c, 0, 52, 110, 440, "#a7bcc6", "#dae4e7"));
      rect(c, 124, 52, 104, 388, lin(c, 120, 52, 230, 440, "#b1c5ce", "#e2eaec"));
      rect(c, 108, 230, 6, 70, "#4b5358");
      rect(c, 126, 230, 6, 70, "#4b5358");
      poly(c, [[0, 420], [W, 420], [W, H], [0, H]], lin(c, 0, 420, 0, H, "#b3b0aa", "#cfccc6"));
      tiles(c, 600, 420, 420, "rgba(90,86,78,.25)");
      poly(c, [[460, 360], [1060, 360], [1090, 390], [430, 390]], "#efece5");
      poly(c, [[440, 390], [1080, 390], [1060, 560], [460, 560]], lin(c, 0, 390, 0, 560, "#8d9aa1", "#6f7c83"));
      rect(c, 480, 420, 560, 5, "#f7e6bd");
      glow(c, 760, 425, 330, "rgba(255,235,190,.28)");
      rect(c, 820, 300, 110, 64, "#252b30", 5);
      rect(c, 560, 318, 40, 42, "#a7b7a0", 6);
      bush(c, 580, 290, 42, r, [78, 110, 72]);
      for (let i = 0; i < 4; i++) glow(c, 180 + i * 300, 10, 190, "rgba(255,248,226,.4)");
      rect(c, 1130, 440, 130, 60, "#5e6b72", 14);
      rect(c, 1130, 380, 130, 70, "#6c7a82", 14);
    },
    warehouse(c, r) {
      rect(c, 0, 0, W, H, lin(c, 0, 0, 0, 360, "#6d7479", "#8a9094"));
      for (let i = 0; i < 6; i++) line(c, [[640, 180], [i * 256, 0]], "rgba(40,46,50,.5)", 10);
      poly(c, [[470, 180], [810, 180], [810, 400], [470, 400]], "#9da3a3");
      rect(c, 560, 230, 160, 170, "#c3c8c6");
      boards(c, 560, 230, 720, 400, 8, "rgba(40,45,50,.35)");
      poly(c, [[470, 400], [810, 400], [W, H], [0, H]], lin(c, 0, 400, 0, H, "#85847f", "#a19f98"));
      line(c, [[540, 400], [250, H]], "#c9a63c", 9);
      line(c, [[745, 400], [1040, H]], "#c9a63c", 9);
      const colors = ["#b08a5b", "#a27c4e", "#c09a6a", "#8f6f48", "#6f8390"];
      for (const s of [-1, 1])
        for (let col = 0; col < 4; col++) {
          const k0 = Math.pow(col / 4, 1.5);
          const k1 = Math.pow((col + 1) / 4, 1.5);
          const X = (k) => 640 + s * (180 + 460 * k);
          const Y = (k, f) => (180 - 180 * k) + (220 + 400 * k) * f;
          for (let row = 0; row < 3; row++) {
            const f0 = row / 3 + 0.06;
            const f1 = (row + 1) / 3 - 0.03;
            poly(c, [[X(k0), Y(k0, f0)], [X(k1), Y(k1, f0)], [X(k1), Y(k1, f1)], [X(k0), Y(k0, f1)]], colors[Math.floor(r() * 5)]);
            line(c, [[X(k0), Y(k0, f1)], [X(k1), Y(k1, f1)]], "#c05a2b", 7);
          }
          line(c, [[X(k1), Y(k1, 0)], [X(k1), Y(k1, 1)]], "#31506b", 10);
        }
      glow(c, 640, 120, 420, "rgba(255,250,225,.3)");
    },
    corridor(c) {
      rect(c, 0, 0, W, H, "#cfd1ce");
      poly(c, [[0, 0], [W, 0], [780, 210], [500, 210]], "#e3e4e1");
      poly(c, [[0, 0], [500, 210], [500, 470], [0, H]], lin(c, 0, 0, 500, 0, "#b4b8b5", "#c8cbc8"));
      poly(c, [[W, 0], [780, 210], [780, 470], [W, H]], lin(c, 780, 0, W, 0, "#c8cbc8", "#adb1ae"));
      rect(c, 500, 210, 280, 260, "#bfc4c2");
      rect(c, 585, 260, 110, 210, "#7e6a54");
      poly(c, [[500, 470], [780, 470], [W, H], [0, H]], lin(c, 0, 470, 0, H, "#7f8d93", "#9aa7ac"));
      poly(c, [[150, 150], [300, 190], [300, 590], [150, 680]], "#8a745c");
      poly(c, [[1130, 150], [980, 190], [980, 590], [1130, 680]], "#8a745c");
      for (let i = 0; i < 3; i++) poly(c, [[560 - i * 60, 190 - i * 62], [720 + i * 60, 190 - i * 62], [735 + i * 66, 172 - i * 66], [545 - i * 66, 172 - i * 66]], "#fff");
    },
  };

  /* Walk lines in scene coordinates: x, y of the feet and a scale factor. */
  const walk = {
    front_door: [[1120, 705, 1.15], [760, 600, 0.95], [600, 525, 0.82]],
    driveway: [[860, 300, 0.22], [760, 470, 0.55], [560, 690, 1]],
    garage: [[1040, 660, 0.95], [620, 600, 0.85], [230, 640, 0.95]],
    backyard: [[120, 560, 0.6], [560, 600, 0.72], [980, 560, 0.62]],
    side_gate: [[650, 445, 0.42], [640, 560, 0.75], [600, 715, 1.15]],
    living: [[180, 560, 0.86], [480, 640, 1.05], [1080, 600, 0.92]],
    office: [[470, 470, 0.6], [500, 600, 0.86], [600, 715, 1.1]],
    reception: [[170, 470, 0.66], [420, 600, 0.95], [700, 640, 1.02]],
    warehouse: [[630, 410, 0.35], [620, 530, 0.68], [560, 700, 1.1]],
    corridor: [[640, 470, 0.5], [630, 570, 0.8], [600, 715, 1.2]],
  };
  const along = (id, k) => {
    const p = walk[id];
    const s = FV.clamp(k, 0, 1) * (p.length - 1);
    const i = Math.min(p.length - 2, Math.floor(s));
    return p[i].map((v, n) => v + (p[i + 1][n] - v) * (s - i));
  };
  const figure = (c, kind, look, x, y, s, t) => {
    const [, top, bottom] = FV.looks[look];
    c.save();
    c.translate(x, y);
    c.scale(s, s);
    c.fillStyle = "rgba(10,12,14,.28)";
    c.beginPath();
    c.ellipse(8, 2, kind === "car" ? 150 : 46, kind === "car" ? 24 : 11, 0, 0, 6.283);
    c.fill();
    if (kind === "person" || kind === "bicycle") {
      const sw = Math.sin(t * 5) * 16;
      c.lineCap = "round";
      line(c, [[-6, -104], [-10 + sw, -52], [-14 + sw * 1.4, -4]], bottom, 21);
      line(c, [[8, -104], [10 - sw, -52], [10 - sw * 1.4, -4]], bottom, 21);
      c.fillStyle = lin(c, -30, 0, 30, 0, top, top);
      c.beginPath();
      c.roundRect(-31, -206, 62, 112, [24, 24, 12, 12]);
      c.fill();
      line(c, [[-27, -188], [-34 - sw * 0.6, -142], [-28 - sw, -104]], top, 16);
      line(c, [[27, -188], [34 + sw * 0.6, -142], [28 + sw, -104]], top, 16);
      c.fillStyle = "rgba(0,0,0,.16)";
      c.fillRect(4, -200, 26, 104);
      c.fillStyle = "#b98f74";
      c.beginPath();
      c.ellipse(0, -228, 15, 19, 0, 0, 6.283);
      c.fill();
      c.fillStyle = "#26221f";
      c.beginPath();
      c.ellipse(0, -235, 17, 15, 0, 3.1, 6.35);
      c.fill();
      if (kind === "bicycle") {
        c.strokeStyle = "#2a2e33";
        c.lineWidth = 6;
        for (const q of [-58, 58]) {
          c.beginPath();
          c.arc(q, -30, 32, 0, 6.283);
          c.stroke();
        }
        line(c, [[-58, -30], [0, -84], [58, -30]], "#8a3a34", 7);
      }
    } else if (kind === "car") {
      const col = ["#b9bec2", "#e4e5e2", "#4b5157"][look % 3];
      poly(c, [[-92, -96], [-60, -142], [62, -142], [100, -96]], "#2c3439");
      c.fillStyle = lin(c, 0, -100, 0, -20, col, "#7d8387");
      c.beginPath();
      c.roundRect(-150, -100, 300, 74, 24);
      c.fill();
      for (const q of [-92, 92]) {
        c.fillStyle = "#1c1f22";
        c.beginPath();
        c.arc(q, -24, 27, 0, 6.283);
        c.fill();
        c.fillStyle = "#8b9195";
        c.beginPath();
        c.arc(q, -24, 13, 0, 6.283);
        c.fill();
      }
      rect(c, 132, -84, 14, 14, "#fff3cf", 4);
    } else if (kind === "dog" || kind === "cat") {
      const col = kind === "dog" ? "#80593a" : "#bf7f3c";
      const k = kind === "dog" ? 1 : 0.62;
      const sw = Math.sin(t * 8) * 7;
      c.scale(k, k);
      for (const q of [-38, -28, 30, 40]) line(c, [[q, -46], [q + (q % 4 ? sw : -sw), -2]], col, 11);
      c.fillStyle = col;
      c.beginPath();
      c.roundRect(-50, -78, 100, 40, 20);
      c.fill();
      c.beginPath();
      c.ellipse(60, -88, 22, 17, 0.2, 0, 6.283);
      c.fill();
      poly(c, [[46, -100], [50, -122], [62, -102]], col);
      line(c, [[-48, -70], [-72, -98 + sw]], col, 8);
    } else if (kind === "package") {
      rect(c, -44, -58, 88, 58, "#b68c5c", 3);
      poly(c, [[-44, -58], [-30, -74], [58, -74], [44, -58]], "#cda676");
      rect(c, -6, -58, 12, 58, "#9b7446");
    }
    c.restore();
  };
  const boxOf = (kind, x, y, s) =>
    ({ person: [-46, -256, 92, 262], bicycle: [-92, -256, 184, 262], car: [-156, -148, 312, 156], dog: [-78, -130, 164, 134], cat: [-48, -80, 104, 84], package: [-50, -80, 112, 84] })[kind].map((v, i) => v * s + (i === 0 ? x : i === 1 ? y : 0));

  /* Background cache: one bitmap per camera and light level. */
  const cache = new Map();
  const light = (cam, ts) => {
    const h = (ts - FV.dayStart(ts)) / 3600;
    const sun = FV.clamp(Math.min((h - 6.2) / 1.6, (17.9 - h) / 1.6), 0, 1);
    const lit = cam.place === "in" && h > 6.5 && h < 22.5;
    const v = Math.round((lit ? Math.max(0.8, sun) : sun) * 4) / 4;
    return { v, ir: v < 0.25 };
  };
  const background = (cam, ts) => {
    const { v, ir } = light(cam, ts);
    const key = `${cam.id}|${v}`;
    if (cache.has(key)) return cache.get(key);
    const el = document.createElement("canvas");
    el.width = W;
    el.height = H;
    const c = el.getContext("2d");
    (draw[cam.scene || cam.id] || draw.corridor)(c, FV.rng("bg" + cam.id));
    c.globalCompositeOperation = "multiply";
    rect(c, 0, 0, W, H, ir ? "#8a8a8a" : v < 1 ? `rgb(${[150, 140, 150].map((n) => Math.round(n + (238 - n) * v)).join()})` : "#eceae6");
    const g = c.createRadialGradient(W / 2, H * 0.52, H * 0.35, W / 2, H * 0.52, W * 0.68);
    g.addColorStop(0, "#fff");
    g.addColorStop(1, ir ? "#3a3a3a" : "#9a9a9a");
    c.fillStyle = g;
    c.fillRect(0, 0, W, H);
    c.globalCompositeOperation = "source-over";
    const r = FV.rng("grain" + cam.id);
    for (let i = 0; i < 5200; i++) {
      c.fillStyle = r() > 0.5 ? "rgba(255,255,255,.045)" : "rgba(0,0,0,.06)";
      c.fillRect(r() * W, r() * H, 2, 2);
    }
    if (ir) {
      c.globalCompositeOperation = "saturation";
      rect(c, 0, 0, W, H, "#808080");
      c.globalCompositeOperation = "source-over";
    }
    if (cache.size > 40) cache.delete(cache.keys().next().value);
    cache.set(key, el);
    return el;
  };

  /* Draw one frame. Options: ts, events, boxes, zones, view {x, y, z}, osd. */
  const Scene = (FV.Scene = {});
  Scene.draw = (cv, camId, o = {}) => {
    const cam = FV.camById(camId) || FV.cams[0];
    const dpr = Math.min(2, devicePixelRatio || 1);
    const cw = cv.clientWidth || cv.width;
    const ch = cv.clientHeight || cv.height;
    const w = Math.min(1600, Math.round(cw * dpr)) || 320;
    const h = Math.round((w * ch) / cw) || 180;
    if (cv.width !== w || cv.height !== h) {
      cv.width = w;
      cv.height = h;
    }
    const c = cv.getContext("2d");
    const ts = o.ts ?? FV.now();
    const view = o.view || { x: 0, y: 0, z: 1 };
    const s = Math.max(w / W, h / H) * view.z;
    const ox = (w - W * s) / 2 - view.x * (W * s - w) * 0.5;
    const oy = (h - H * s) / 2 - view.y * (H * s - h) * 0.5;
    c.setTransform(s, 0, 0, s, ox, oy);
    c.drawImage(background(cam, ts), 0, 0);
    const evs = o.events ?? FV.eventsIn(cam.id, ts - 1, ts + 1);
    const ir = light(cam, ts).ir;
    const boxes = [];
    for (const e of evs) {
      if (ts < e.start || ts > e.end) continue;
      const k = (ts - e.start) / Math.max(1, e.end - e.start);
      const [x, y, z] = along(cam.id, e.label === "package" ? 0.95 : 0.12 + k * 0.8);
      if (ir) c.filter = "grayscale(1)";
      figure(c, e.label, e.look, x, y, z, e.label === "package" ? 0 : ts);
      c.filter = "none";
      boxes.push([e, boxOf(e.label, x, y, z)]);
    }
    if (o.boxes)
      for (const [e, [x, y, bw, bh]] of boxes) {
        c.strokeStyle = e.sev === "alert" ? "#F5A524" : "#38BDF8";
        c.lineWidth = 4;
        c.strokeRect(x, y, bw, bh);
        const label = `${FV.labels[e.label][0]} ${Math.round(e.score * 100)}%`;
        c.font = '500 22px "Geist Mono", "PingFang SC", monospace';
        const tw = c.measureText(label).width + 16;
        rect(c, x - 2, y - 34, tw, 32, "#0B0D10D6", 4);
        c.fillStyle = "#fff";
        c.fillText(label, x + 6, y - 11);
      }
    c.setTransform(1, 0, 0, 1, 0, 0);
    if (o.osd !== false && cw > 300) {
      const fs = Math.max(11, Math.min(16, cw / 56)) * (w / cw);
      c.font = `500 ${fs}px "Geist Mono", "JetBrains Mono", ui-monospace, monospace`;
      c.textBaseline = "top";
      c.fillStyle = "rgba(0,0,0,.55)";
      const txt = `${FV.ymd(ts)} ${FV.hms(ts)}`;
      c.fillText(txt, fs + 1, fs + 1);
      c.fillStyle = "#f4f4f2";
      c.fillText(txt, fs, fs);
      c.textBaseline = "alphabetic";
    }
  };

  /* Portrait crop used by the face library. */
  Scene.face = (cv, look) => {
    const c = cv.getContext("2d");
    cv.width = cv.height = 160;
    rect(c, 0, 0, 160, 160, lin(c, 0, 0, 160, 160, "#a9a297", "#7f7a72"));
    c.scale(3.4, 3.4);
    figure(c, "person", look, 23, 256, 1, 0);
  };

  /* Declarative canvases: data-scene="camera" with data-ts, data-ev or data-live. */
  const drawEl = (cv) => {
    if (!cv.isConnected || !cv.clientWidth) return;
    if (cv.dataset.face) return Scene.face(cv, +cv.dataset.face);
    const ev = cv.dataset.ev && FV.findEvent(cv.dataset.ev);
    const ts = cv.dataset.live ? FV.now() : ev ? ev.start + (ev.end - ev.start) * 0.55 : +cv.dataset.ts || FV.now();
    Scene.draw(cv, cv.dataset.scene, {
      ts, osd: !cv.hasAttribute("data-plain"), view: cv.view, boxes: cv.hasAttribute("data-boxes"), events: ev ? [ev] : cv.dataset.live ? FV.liveEvents(cv.dataset.scene) : undefined,
    });
  };
  Scene.redraw = drawEl;
  const ro = new ResizeObserver((es) => es.forEach((e) => (e.target.seen || !e.target.hasAttribute("data-lazy")) && drawEl(e.target)));
  const io = new IntersectionObserver((es) => es.forEach((e) => {
    e.target.seen = e.isIntersecting;
    if (e.isIntersecting) drawEl(e.target);
  }));
  Scene.mount = (root) => {
    FV.$$("canvas[data-scene], canvas[data-face]", root).forEach((cv) => {
      if (cv.mounted) return;
      cv.mounted = true;
      cv.setAttribute("aria-hidden", "true");
      /* Long lists draw each thumbnail when it scrolls into view. */
      if (!cv.hasAttribute("data-lazy")) drawEl(cv);
      ro.observe(cv);
      io.observe(cv);
    });
  };
  let last = 0;
  const loop = (t) => {
    if (t - last > (FV.calm() ? 1000 : 125) && !document.hidden) {
      last = t;
      FV.$$("canvas[data-live]").forEach((cv) => cv.seen !== false && drawEl(cv));
    }
    requestAnimationFrame(loop);
  };
  requestAnimationFrame(loop);
})();
