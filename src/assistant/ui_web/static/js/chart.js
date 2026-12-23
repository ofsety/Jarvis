/* Usage chart. «Пиксель»: thin sticks growing from the ground, their tops draw the curve. The other styles:
   one smooth line with gray under it. The accent appears only at the point under the cursor. */
(function () {
  "use strict";
  const NS = "http://www.w3.org/2000/svg";
  const s = (tag, attrs) => { const el = document.createElementNS(NS, tag); for (const k in attrs) el.setAttribute(k, attrs[k]); return el; };
  const PAD = { l: 34, r: 12, t: 12, b: 26 };

  /** Smooth line that never overshoots the data (monotone cubic). */
  function curve(pts) {
    const n = pts.length;
    if (!n) return "";
    if (n === 1) return `M${pts[0][0]},${pts[0][1]}h.01`;
    const d = [], m = [];
    for (let i = 0; i < n - 1; i++) d.push((pts[i + 1][1] - pts[i][1]) / (pts[i + 1][0] - pts[i][0]));
    m[0] = d[0]; m[n - 1] = d[n - 2];
    for (let i = 1; i < n - 1; i++) m[i] = d[i - 1] * d[i] > 0 ? (2 * d[i - 1] * d[i]) / (d[i - 1] + d[i]) : 0;
    let out = `M${pts[0][0]},${pts[0][1]}`;
    for (let i = 0; i < n - 1; i++) {
      const [x0, y0] = pts[i], [x1, y1] = pts[i + 1], w = (x1 - x0) / 3;
      out += `C${x0 + w},${y0 + m[i] * w} ${x1 - w},${y1 - m[i + 1] * w} ${x1},${y1}`;
    }
    return out;
  }

  /** Height of the same curve at any x. */
  function sampler(pts) {
    const n = pts.length;
    if (n < 2) return () => (n ? pts[0][1] : 0);
    const d = [], m = [];
    for (let i = 0; i < n - 1; i++) d.push((pts[i + 1][1] - pts[i][1]) / (pts[i + 1][0] - pts[i][0]));
    m[0] = d[0]; m[n - 1] = d[n - 2];
    for (let i = 1; i < n - 1; i++) m[i] = d[i - 1] * d[i] > 0 ? (2 * d[i - 1] * d[i]) / (d[i - 1] + d[i]) : 0;
    const step = pts[1][0] - pts[0][0];
    return (x) => {
      const i = Math.max(0, Math.min(n - 2, Math.floor((x - pts[0][0]) / step))), w = step, t = Math.max(0, Math.min(1, (x - pts[i][0]) / w)), t2 = t * t, t3 = t2 * t;
      return (2 * t3 - 3 * t2 + 1) * pts[i][1] + (t3 - 2 * t2 + t) * w * m[i] + (3 * t2 - 2 * t3) * pts[i + 1][1] + (t3 - t2) * w * m[i + 1];
    };
  }

  function scale(max) {
    if (max <= 4) return { top: Math.max(2, Math.ceil(max)), step: max <= 2 ? 1 : 2, ...(max === 3 ? { top: 4 } : {}) };
    const raw = max / 3, p = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 5, 10].map((k) => k * p).find((v) => v >= raw);
    return { top: Math.ceil(max / step) * step, step };
  }

  J.chart = () => {
    const svg = s("svg", { class: "chart-svg", role: "img", tabindex: "0" });
    const grid = s("g", { class: "grid" }), ticks = s("g", { class: "ticks" }), line = s("path", { class: "line" });
    const area = s("path", { class: "area" }), sticks = s("path", { class: "sticks" }), lit = s("path", { class: "sticks lit" });
    const shade = s("linearGradient", { id: "under", x1: 0, y1: 0, x2: 0, y2: 1 });
    [[0, .30], [.55, .13], [1, .03]].forEach(([o, a]) => shade.append(s("stop", { offset: o, "stop-color": "#8b8f99", "stop-opacity": a })));
    const defs = s("defs", {}); defs.append(shade);
    const cross = s("line", { class: "cross" }), dot = s("circle", { class: "dot", r: 5 }), end = s("circle", { class: "end", r: 3.5 });
    svg.append(defs, grid, area, sticks, lit, cross, line, end, ticks, dot);
    const tip = J.h("div.tip"), table = J.h("table.sr");
    const root = J.h("div.chart", svg, tip, table);
    let data = [], shape = [], w = 0, hh = 0, top = 2, index = -1, drawn = false, tween = null, grow = 1;

    const px = (i, n) => PAD.l + (n > 1 ? i / (n - 1) : .5) * (w - PAD.l - PAD.r);
    const py = (v) => PAD.t + (1 - v / top) * (hh - PAD.t - PAD.b);
    const place = () => {
      const pts = shape.map((v, i) => [px(i, shape.length), py(v)]);
      const path = curve(pts), ground = py(0);
      line.setAttribute("d", path);
      area.setAttribute("d", pts.length > 1 ? `${path}L${pts[pts.length - 1][0]},${ground}L${pts[0][0]},${ground}Z` : "");
      plant(pts, ground);
      const last = pts[pts.length - 1];
      if (last) { end.setAttribute("cx", last[0]); end.setAttribute("cy", last[1]); }
    };
    // sticks every 7 px, whole pixels only; they come up one after another
    const plant = (pts, ground) => {
      if (J.style() !== "pixel" || !pts.length) return;
      const at = sampler(pts), x0 = pts[0][0], x1 = pts[pts.length - 1][0], n = Math.max(1, Math.floor((x1 - x0) / 7)), gap = (x1 - x0) / n || 1;
      const near = index >= 0 && pts[index] ? pts[index][0] : null; let all = "", on = "";
      const y0 = Math.round(ground);
      for (let i = 0; i <= n; i++) {
        const x = x0 + i * gap, k = Math.max(0, Math.min(1, grow * 1.7 - (i / n) * .7)), up = Math.max(2, Math.round((ground - at(x)) * k * (2 - k)));
        const d = `M${Math.round(x)},${y0}V${y0 - up}`;
        if (near !== null && Math.abs(x - near) <= gap * .5 + .01) on += d; else all += d;
      }
      sticks.setAttribute("d", all); lit.setAttribute("d", on);
    };
    root.restyle = () => { place(); };
    const axes = (step) => {
      grid.replaceChildren(); ticks.replaceChildren();
      for (let v = 0; v <= top + .001; v += step) {
        const y = Math.round(py(v)) + .5;
        grid.append(s("line", { x1: PAD.l, x2: w - PAD.r, y1: y, y2: y, class: v === 0 ? "base" : "" }));
        const t = s("text", { x: PAD.l - 10, y: y + 4, "text-anchor": "end" }); t.textContent = J.num(v); ticks.append(t);
      }
      const n = data.length, room = Math.max(2, Math.floor((w - PAD.l) / 96)), every = Math.max(1, Math.ceil(n / room));
      for (let i = n - 1; i >= 0; i -= every) {
        const x = px(i, n), t = s("text", { x, y: hh - 6, "text-anchor": i === n - 1 ? "end" : x < 60 ? "start" : "middle" });
        t.textContent = data[i].label; ticks.append(t);
      }
    };
    let step = 1;
    const layout = () => {
      const box = root.getBoundingClientRect();
      if (!box.width) return;
      w = box.width; hh = box.height;
      svg.setAttribute("viewBox", `0 0 ${w} ${hh}`);
      axes(step); place(); hover(-1);
    };
    const hover = (i) => {
      index = i;
      const on = i >= 0 && i < data.length;
      root.classList.toggle("hovering", on);
      if (J.style() === "pixel" && shape.length) plant(shape.map((v, k) => [px(k, shape.length), py(v)]), py(0));
      if (!on) return;
      const x = px(i, data.length), y = py(data[i].value);
      cross.setAttribute("x1", x); cross.setAttribute("x2", x); cross.setAttribute("y1", PAD.t); cross.setAttribute("y2", hh - PAD.b);
      dot.setAttribute("cx", x); dot.setAttribute("cy", y);
      J.fill(tip, J.h("b", J.plural(data[i].value, tr("запрос"), tr("запроса"), tr("запросов"))), J.h("span", data[i].full));
      const tw = tip.offsetWidth, left = x + 14 + tw > w ? x - 14 - tw : x + 14;
      tip.style.transform = `translate(${left}px, ${Math.max(0, Math.min(hh - 70, y - 50))}px)`;
    };
    svg.addEventListener("pointermove", (e) => {
      if (!data.length) return;
      const x = e.clientX - svg.getBoundingClientRect().left;
      hover(Math.max(0, Math.min(data.length - 1, Math.round(((x - PAD.l) / (w - PAD.l - PAD.r)) * (data.length - 1)))));
    });
    svg.addEventListener("pointerleave", () => hover(-1));
    svg.addEventListener("blur", () => hover(-1));
    svg.addEventListener("keydown", (e) => {
      const d = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
      if (d) { e.preventDefault(); hover(Math.max(0, Math.min(data.length - 1, (index < 0 ? data.length : index) + d))); }
    });
    new ResizeObserver(layout).observe(root);

    /** Old line sampled at the new number of points, so one shape flows into the other. */
    const resample = (from, n) => Array.from({ length: n }, (_, i) => {
      if (!from.length) return 0;
      const t = n > 1 ? (i / (n - 1)) * (from.length - 1) : 0, a = Math.floor(t), b = Math.min(from.length - 1, a + 1);
      return from[a] + (from[b] - from[a]) * (t - a);
    });

    root.show = (points, label) => {
      const oldTop = top, target = points.map((p) => p.value);
      const sc = scale(Math.max(0, ...target));
      data = points; step = sc.step; top = sc.top;
      const start = resample(shape.map((v) => (v * top) / oldTop), target.length);
      svg.setAttribute("aria-label", label);
      J.fill(table, points.map((p) => J.h("tr", J.h("th", p.full), J.h("td", String(p.value)))));
      layout();
      if (tween) tween.pause();
      if (!drawn && J.moves()) {
        drawn = true; shape = target;
        if (J.style() === "pixel") {
          const p = { t: 0 }, go = () => { grow = p.t; place(); };
          go(); tween = J.animate(p, { t: 1, duration: 1100, ease: "linear", onUpdate: go, onComplete: go });
          return;
        }
        place();
        const slow = J.own().slow || 1500;
        anime.animate(area, { opacity: [0, 1], duration: slow * .8, delay: slow * .4, ease: "inOutSine" });
        const len = line.getTotalLength();
        line.style.strokeDasharray = len; end.style.opacity = 0;
        tween = J.animate(line, { strokeDashoffset: [len, 0], duration: slow, ease: "inOutQuart", onComplete: () => { line.style.strokeDasharray = ""; line.style.strokeDashoffset = ""; end.style.opacity = ""; } });
        return;
      }
      line.style.strokeDasharray = ""; line.style.strokeDashoffset = ""; end.style.opacity = "";
      drawn = true; grow = 1; area.style.opacity = "";
      const p = { t: 0 };
      const go = () => { shape = target.map((v, i) => start[i] + (v - start[i]) * p.t); place(); };
      if (!J.moves()) { p.t = 1; go(); return; }
      tween = J.animate(p, { t: 1, duration: J.style() === "pixel" ? 620 : 1000, ease: "outExpo", onUpdate: go, onComplete: go });
    };
    return root;
  };
})();
