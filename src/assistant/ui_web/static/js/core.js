/* Bridge to Python, small DOM helpers and the shared controls. */
(function () {
  "use strict";
  const J = (window.J = { pages: {}, state: { scene: "wait", text: "", busy: false }, look: null });

  J.lang = window.JARVIS_LANG.lang; J.locale = { ru: "ru-RU", es: "es-ES" }[J.lang] || J.lang;

  // --- bridge ---------------------------------------------------------------
  const waiting = new Map(), listeners = {};
  let port = null, nextId = 1;

  J.call = (method, ...args) => new Promise((resolve, reject) => {
    const id = nextId++;
    waiting.set(id, { resolve, reject });
    port.invoke(id, method, JSON.stringify(args));
  });
  /** Call and show a failure as a message; resolves to undefined then. */
  J.run = (method, ...args) => J.call(method, ...args).catch((e) => { J.toast(e.message, "bad"); });
  J.on = (kind, fn) => { (listeners[kind] = listeners[kind] || []).push(fn); };
  J.emit = (kind, data) => { (listeners[kind] || []).forEach((fn) => fn(data)); };

  /** The interface language was changed: the page is made again in the new one. */
  J.relang = (d) => { if (d.page !== J.lang) { location.hash = "again"; location.reload(); } };

  J.connect = () => new Promise((resolve) => {
    new QWebChannel(qt.webChannelTransport, (channel) => {
      port = channel.objects.jarvis;
      port.reply.connect((text) => {
        const m = JSON.parse(text), w = waiting.get(m.id);
        waiting.delete(m.id);
        if (w) m.ok ? w.resolve(m.value) : w.reject(new Error(m.error));
      });
      port.event.connect((text) => { const m = JSON.parse(text); J.emit(m.kind, m.data); });
      port.loaded();
      resolve();
    });
  });

  // --- DOM ------------------------------------------------------------------
  /** h("button.primary#id", {onclick, title}, "text", node, [nodes]) — text is always text, never HTML. */
  const h = (J.h = (spec, props, ...kids) => {
    const [head, ...classes] = spec.split(".");
    const el = document.createElement(head || "div");
    if (classes.length) el.className = classes.join(" ");
    if (props && (typeof props !== "object" || props instanceof Node || Array.isArray(props))) { kids.unshift(props); props = null; }
    for (const [k, v] of Object.entries(props || {})) {
      if (v == null || v === false) continue;
      if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else if (k in el && k !== "list" && typeof v !== "string") el[k] = v;
      else el.setAttribute(k, v === true ? "" : v);
    }
    J.put(el, kids);
    return el;
  });
  J.put = (el, ...kids) => {
    for (const kid of kids.flat(4)) if (kid != null && kid !== false) el.append(kid instanceof Node ? kid : String(kid));
    return el;
  };
  J.fill = (el, ...kids) => { el.replaceChildren(); return J.put(el, kids); };

  /** Was this box already filled from the same data? Then it is left alone: rebuilding it makes the page twitch. */
  J.same = (box, ...data) => { const key = JSON.stringify(data); if (box._key === key) return true; box._key = key; return false; };

  J.plural = (n, one, few, many) => {
    if (J.lang !== "ru") return `${J.num(n)} ${Math.abs(n) === 1 ? one : many}`;
    const a = Math.abs(n) % 100, b = a % 10;
    return `${J.num(n)} ${a > 10 && a < 20 ? many : b === 1 ? one : b > 1 && b < 5 ? few : many}`;
  };
  J.num = (n) => Number(n || 0).toLocaleString(J.locale);
  J.when = (iso, full) => {
    if (!iso) return "";
    const d = new Date(iso), now = new Date(), time = d.toLocaleTimeString(J.locale, { hour: "2-digit", minute: "2-digit" });
    const days = Math.round((new Date(now).setHours(0, 0, 0, 0) - new Date(d).setHours(0, 0, 0, 0)) / 864e5);
    if (days === 0) return time;
    if (days === 1) return full ? tr("вчера, {0}", time) : tr("вчера");
    const date = d.toLocaleDateString(J.locale, d.getFullYear() === now.getFullYear() ? { day: "numeric", month: "long" } : { day: "numeric", month: "long", year: "numeric" });
    return full ? `${date}, ${time}` : date;
  };
  J.cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);

  // --- motion ---------------------------------------------------------------
  const media = matchMedia("(prefers-reduced-motion: reduce)");
  J.moves = () => !media.matches && !(J.look && J.look.motion === false);
  J.animate = (target, params) => (J.moves() ? anime.animate(target, params) : settle(target, params));
  /** Without motion: jump to the end values. */
  function settle(target, params) {
    const quick = Object.assign({}, params, { duration: 0, delay: 0 });
    return anime.animate(target, quick);
  }
  J.style = () => (J.look && J.look.style) || "pixel";
  /** What the scripts of style packs add (docs/STYLE_PACKS.md). J.own() is the part of the current style. */
  J.packs = {};
  J.own = () => J.packs[J.style()] || {};
  /** What lies behind the interface. A pack may put a picture or a video there and an opening before it. */
  J.backdrop = { bare() {}, sync(name) { if (name) document.documentElement.dataset.page = name; }, opens: () => false, open: () => Promise.resolve(false) };
  // «Пиксель» snaps, «Классика» swings softly
  J.spring = (target, keys, opts) => Motion.animate(target, keys, !J.moves() ? { duration: 0 }
    : J.style() === "classic" ? { type: "spring", stiffness: 190, damping: 25 }
      : J.own().spring || Object.assign({ type: "spring", stiffness: 520, damping: 34 }, opts));

  /** New text in an element: typed letter by letter («Пиксель»), out of the blur («Классика»). */
  J.type = (el, text, speed = 22) => {
    if (el._text === text) return;
    clearInterval(el._typing);
    el._text = text;
    if (!J.moves() || !el.isConnected) { el.textContent = text; return; }
    const style = J.style();
    if (style === "classic") {
      el.textContent = text;
      anime.animate(el, { opacity: [0, 1], filter: ["blur(9px)", "blur(0px)"], duration: 620, ease: "outSine", onComplete: () => { el.style.filter = ""; } });
      return;
    }
    if (J.own().type) { J.own().type(el, text); return; }
    let i = 0;
    el.textContent = "";
    el._typing = setInterval(() => {
      el.textContent = text.slice(0, ++i);
      if (i >= text.length) clearInterval(el._typing);
    }, speed);
  };

  // --- messages ---------------------------------------------------------------
  J.toast = (text, kind) => {
    const box = document.querySelector(".toasts");
    const last = box.lastElementChild;
    if (last && last.dataset.text === text) return;
    const el = h("div.toast", { "data-text": text }, text);
    if (kind) el.classList.add(kind);
    box.append(el);
    while (box.children.length > 3) box.firstElementChild.remove();
    J.spring(el, { y: [24, 0], opacity: [0, 1] });
    setTimeout(() => {
      if (!J.moves()) return el.remove();
      Motion.animate(el, { opacity: 0, y: 8 }, { duration: .18 }).finished.then(() => el.remove());
    }, Math.max(3600, text.length * 70));
  };

  // --- controls ---------------------------------------------------------------
  J.button = (label, onclick, { icon, kind = "", title } = {}) => h("button.btn" + (kind ? "." + kind : ""),
    { type: "button", onclick, title, "data-ico": icon ? "" : null }, icon ? J.icon(icon) : null, h("span", label));
  J.iconButton = (icon, title, onclick, kind = "") => h("button.icon-btn" + (kind ? "." + kind : ""),
    { type: "button", onclick, title, "aria-label": title, "data-ico": "" }, J.icon(icon));

  /** One choice of several, with a black slab that slides to the chosen one. */
  J.segments = (options, value, onchange, label) => {
    const slab = h("i.slab");
    const root = h("div.segments", { role: "radiogroup", "aria-label": label }, slab);
    const place = (animate) => {
      const on = root.querySelector("[aria-checked=true]");
      if (!on || !on.offsetWidth) return;
      const to = { x: on.offsetLeft, width: on.offsetWidth };
      if (animate) J.spring(slab, to);
      else { slab.style.width = to.width + "px"; Motion.animate(slab, { x: to.x }, { duration: 0 }); }
    };
    const pick = (v, animate = true) => {
      root.value = v;
      root.querySelectorAll("button").forEach((b) => {
        const on = b.dataset.value === String(v);
        b.setAttribute("aria-checked", on); b.tabIndex = on ? 0 : -1;
      });
      place(animate);
    };
    options.forEach(([v, text]) => root.append(h("button", {
      type: "button", role: "radio", "data-value": String(v),
      onclick: () => { if (root.value !== v) { pick(v); onchange(v); } },
    }, text)));
    root.addEventListener("keydown", (e) => {
      const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
      if (!step) return;
      e.preventDefault();
      const i = options.findIndex(([v]) => v === root.value), next = options[(i + step + options.length) % options.length][0];
      pick(next); onchange(next);
      root.querySelector("[aria-checked=true]").focus();
    });
    root.set = (v) => pick(v);
    root.value = value;
    pick(value, false);
    new ResizeObserver(() => place(false)).observe(root);
    document.fonts.ready.then(() => place(false));
    return root;
  };

  /** Dropdown list. options: [[value, label, note?]] */
  J.select = (options, value, onchange, label) => {
    const text = h("span.select-value"), root = h("div.select");
    const face = h("button.select-face", { type: "button", "aria-haspopup": "listbox", "aria-expanded": "false", "aria-label": label }, text, J.icon("chevron"));
    let list = null, active = -1, typed = "", typedAt = 0;
    const show = () => {
      const found = options.find(([v]) => v === root.value);
      text.textContent = found ? found[1] : root.placeholder || tr("Не выбрано");
      if (label) face.setAttribute("aria-label", `${label}: ${text.textContent}`);
    };
    const mark = (i) => {
      active = i;
      [...list.children].forEach((el, n) => el.classList.toggle("active", n === i));
      if (list.children[i]) list.children[i].scrollIntoView({ block: "nearest" });
    };
    const close = () => {
      if (!list) return;
      list.remove(); list = null; face.setAttribute("aria-expanded", "false");
      document.removeEventListener("pointerdown", away, true);
    };
    const away = (e) => { if (!root.contains(e.target)) close(); };
    const choose = (i) => { const v = options[i][0]; close(); face.focus(); if (v !== root.value) { root.value = v; show(); onchange(v); } };
    const open = () => {
      if (!options.length) return;
      list = h("div.select-list", { role: "listbox" }, options.map(([v, l, note], i) => h("div.option",
        { role: "option", "aria-selected": String(v === root.value), onclick: () => choose(i), onpointermove: () => active !== i && mark(i) },
        h("span", l), note ? h("small", note) : null)));
      root.append(list);
      const room = innerHeight - face.getBoundingClientRect().bottom;
      if (room < Math.min(300, list.scrollHeight + 12) && face.getBoundingClientRect().top > room) list.classList.add("up");
      if (list.getBoundingClientRect().right > innerWidth - 24) list.classList.add("left");
      face.setAttribute("aria-expanded", "true");
      document.addEventListener("pointerdown", away, true);
      mark(Math.max(0, options.findIndex(([v]) => v === root.value)));
      J.spring(list, { opacity: [0, 1], y: [list.classList.contains("up") ? 6 : -6, 0] }, { stiffness: 700, damping: 42 });
    };
    face.addEventListener("click", () => (list ? close() : open()));
    root.addEventListener("focusout", (e) => { if (list && !root.contains(e.relatedTarget)) close(); });
    face.addEventListener("keydown", (e) => {
      if (!list) { if (["ArrowDown", "ArrowUp"].includes(e.key)) { e.preventDefault(); open(); } return; }
      if (e.key === "Escape") { e.stopPropagation(); close(); }
      else if (e.key === "ArrowDown") { e.preventDefault(); mark(Math.min(options.length - 1, active + 1)); }
      else if (e.key === "ArrowUp") { e.preventDefault(); mark(Math.max(0, active - 1)); }
      else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); choose(active); }
      else if (e.key.length === 1) {
        typed = Date.now() - typedAt < 700 ? typed + e.key : e.key; typedAt = Date.now();
        const i = options.findIndex(([, l]) => l.toLowerCase().startsWith(typed.toLowerCase()));
        if (i >= 0) mark(i);
      }
    });
    root.append(face);
    root.value = value;
    root.set = (v) => { root.value = v; show(); };
    root.options = (next, v) => { options = next; if (v !== undefined) root.value = v; show(); };
    show();
    return root;
  };

  J.toggle = (on, onchange, label) => {
    const el = h("button.toggle", { type: "button", role: "switch", "aria-label": label, "aria-checked": String(!!on) }, h("i"));
    el.set = (v) => el.setAttribute("aria-checked", String(!!v)); el.get = () => el.getAttribute("aria-checked") === "true";
    el.addEventListener("click", () => { const v = !el.get(); el.set(v); onchange(v); });
    return el;
  };

  J.range = (min, max, step, value, format, onchange, label) => {
    const out = h("output", format(value));
    const input = h("input", { type: "range", "aria-label": label });
    Object.assign(input, { min, max, step }); input.value = value;
    const paint = () => { input.style.setProperty("--done", `${((input.value - min) / (max - min)) * 100}%`); out.textContent = format(+input.value); };
    input.addEventListener("input", paint);
    input.addEventListener("change", () => onchange(+input.value));
    paint();
    const root = h("div.range", input, out);
    root.get = () => +input.value;
    return root;
  };

  J.row = (label, control, note) => h("div.row", h("div.row-label", h("span", label), note ? h("small", note) : null), control);
  J.head = (title, note, ...tools) => h("header.page-head", h("div", h("h1", title), note ? h("p", note) : null), h("div.tools", tools));
  J.section = (title, note, ...kids) => h("section.block", h("div.block-head", h("h2", title), note ? h("p", note) : null), h("div.block-body", kids));
  J.empty = (text, action) => h("div.empty", h("p", text), action);

  /** Small form in a dialog. fields: [{key,label,type:text|area|select|check|number,options,value}] → values or null. */
  J.form = (title, fields, okText = tr("Сохранить")) => new Promise((resolve) => {
    const read = {};
    const body = fields.map((f) => {
      let el;
      if (f.type === "select") { el = J.select(f.options, f.value, () => {}, f.label); read[f.key] = () => el.value; }
      else if (f.type === "check") { el = J.toggle(f.value, () => {}, f.label); read[f.key] = () => el.getAttribute("aria-checked") === "true"; }
      else {
        el = h(f.type === "area" ? "textarea" : "input", { placeholder: f.placeholder || "", "aria-label": f.label });
        if (f.type === "area") el.rows = 4;
        if (f.type === "number") el.type = "number";
        el.value = f.value == null ? "" : f.value; read[f.key] = () => el.value;
      }
      return J.row(f.label, el, f.note);
    });
    let result = null;
    const dlg = h("dialog.dialog", h("form", { method: "dialog", onsubmit: (e) => { e.preventDefault(); done(); } }, h("h2", title), body,
      h("div.dialog-actions", J.button(tr("Отмена"), () => dlg.close()), h("button.btn.primary", { type: "submit" }, h("span", okText)))));
    const done = () => { result = Object.fromEntries(Object.entries(read).map(([k, fn]) => [k, fn()])); dlg.close(); };
    show(dlg, () => resolve(result));
    const first = dlg.querySelector("input,textarea"); if (first) first.focus();
  });

  J.confirm = (title, text, okText) => new Promise((resolve) => {
    let ok = false;
    const dlg = h("dialog.dialog.small", h("h2", title), text ? h("p", text) : null, h("div.dialog-actions",
      J.button(tr("Оставить"), () => dlg.close()), J.button(okText, () => { ok = true; dlg.close(); }, { kind: "danger" })));
    show(dlg, () => resolve(ok));
  });

  function show(dlg, closed) {
    document.body.append(dlg);
    dlg.addEventListener("close", () => { dlg.remove(); closed(); });
    dlg.addEventListener("pointerdown", (e) => { if (e.target === dlg) dlg.close(); });
    dlg.showModal();
    J.spring(dlg, { y: [18, 0], opacity: [0, 1] });
  }

  /** Black or white text for a colored background. */
  J.onColor = (hex) => {
    const [r, g, b] = [1, 3, 5].map((i) => { const c = parseInt(hex.slice(i, i + 2), 16) / 255; return c <= .03928 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4; });
    const l = .2126 * r + .7152 * g + .0722 * b;
    return (l + .05) / .05 >= 1.05 / (l + .05) ? "#000000" : "#ffffff";
  };
})();
