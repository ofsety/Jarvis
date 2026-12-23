/* Navigation and shared state. Pages are built once and kept, so switching never resets anything. */
(function () {
  "use strict";
  const { h } = J;
  const NAV = [["home", tr("Главная"), "home"], ["chat", tr("Чат"), "chat"], ["voice", tr("Голос"), "mic"], ["models", tr("Модели"), "model"],
    ["tools", tr("Инструменты"), "tools"], ["memory", tr("Память"), "memory"], ["activity", tr("Активность"), "activity"]];
  const REST = [["look", tr("Оформление"), "look"], ["settings", tr("Настройки"), "settings"], ["logs", tr("Логи"), "logs"]];
  const stage = document.querySelector(".stage"), side = document.querySelector(".side");
  const built = {}, links = {};
  let current = null;

  let target = "", trip = 0;
  /** Open a page. The old one stays until the new one has its data, then they change places in one move. */
  J.go = async (name, quiet) => {
    if (!J.pages[name] || target === name) return;
    target = name; const mine = ++trip;
    for (const [k, a] of Object.entries(links)) { a.classList.toggle("on", k === name); k === name ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"); }
    const page = (built[name] = built[name] || { name, page: J.pages[name](), scroll: 0 });
    if (J.booted && page.page.ready) await Promise.race([page.page.ready(), new Promise((r) => setTimeout(r, 350))]);
    if (mine !== trip) return;                      // another page was asked for meanwhile
    if (current) { current.scroll = stage.scrollTop; if (current.page.leave) current.page.leave(); }
    stage.replaceChildren(page.page.el);
    current = page; stage.scrollTop = page.scroll;
    J.backdrop.sync(name);
    const moves = J.booted && J.moves() && !quiet;
    if (page.page.enter) page.page.enter();
    if (moves) come(page.page.el);
  };
  /** One short move. The page itself is never shifted or scaled, or it would settle with a second jerk. */
  function come(el) {
    const kind = J.style(), head = el.querySelector(".page-head h1");
    if (kind === "pixel") { if (head) head.animate({ clipPath: ["inset(-20% 100% -20% -5%)", "inset(-20% -5% -20% -5%)"] }, { duration: 240, easing: "steps(8)" }); }
    else if (kind === "classic") {
      el.animate({ opacity: [.3, 1] }, { duration: 280, easing: "ease-out" });
      if (head) head.animate({ filter: ["blur(8px)", "blur(0)"] }, { duration: 420, easing: "ease-out" });
    } else el.animate({ opacity: [.15, 1] }, { duration: 560, easing: "cubic-bezier(.22,1,.36,1)" });
  }
  /** Quick action: the question goes to the chat page. */
  J.ask = async (prompt) => { await J.go("chat"); await J.run("chat.send", prompt); };

  /** Take a look from Python. A new style or color spreads over the page, small things change in place. */
  let coming = "", arriving = Promise.resolve();
  J.changeLook = (look) => {
    const key = JSON.stringify(look);
    if (key === coming) return arriving;
    coming = key; J.entrance.close();
    const big = J.look.style !== look.style || J.look.paper !== look.paper;
    return (arriving = arriving.then(async () => {
      if (J.look.font !== look.font || J.look.style !== look.style) await J.loadFonts(look);
      const enters = J.look.style !== look.style && current && current.name === "home" && !document.hidden && J.entrance.opens(look);
      if (big) await J.spread(() => { if (enters) curtain(true); J.applyLook(look); }, enters); else J.applyLook(look);
      if (enters) enter();
    }).catch((e) => console.error("look: " + e.message)));
  };
  J.setLook = async (patch) => { const next = await J.run("look.set", patch); if (next) await J.changeLook(next); };
  J.onLook.push(() => { J.backdrop.sync(); if (current && current.page.restyle) current.page.restyle(); });
  J.spheres = () => [J.sphere, J.mini, J.preview, J.pttSphere].filter(Boolean);
  function menu() {
    const mini = h("canvas", { "aria-hidden": "true" });
    side.append(h("div.brand", mini, h("span", "Jarvis")));
    J.mini = new JarvisSphere(mini, { size: .29, row: 2.6, drift: 0, edge: true, reveal: false });
    const link = ([name, label, icon]) => (links[name] = h("a", { href: "#", role: "link", title: label, "data-ico": "", onclick: (e) => { e.preventDefault(); J.go(name); } }, J.icon(icon), h("span", label)));
    side.append(h("nav", NAV.map(link)), h("nav.rest", REST.map(link)));
  }

  async function start() {
    menu();
    await J.connect();
    const [look, state] = await Promise.all([J.call("look"), J.call("state")]);
    J.look = look; J.state = state;
    J.on("state", (st) => {
      const before = J.state.scene; J.state = st;
      J.spheres().forEach((s) => s !== J.preview && s.set(st.scene));
      J.applyLight();
      const dot = links.chat.querySelector(".live");
      if (st.busy && !dot) links.chat.append(h("i.live", { title: tr("Jarvis отвечает") })); else if (!st.busy && dot) dot.remove();
      if (before === "listen" && st.scene !== "listen") J.heard = "";
    });
    J.on("level", (v) => J.spheres().forEach((s) => s.setLevel(v)));
    J.on("heard", (d) => { if (d.role === "user") J.heard = d.text; });
    J.on("look", J.changeLook);
    J.on("route", (name) => J.go(name));
    J.on("closing", () => { if (J.backdrop.opens() || J.entrance.opens()) { J.entrance.close(); J.backdrop.bare(true); curtain(true); }
      requestAnimationFrame(() => requestAnimationFrame(() => J.call("window.away").catch(() => {}))); });
    J.on("opened", (d) => { if (d.greet) greet(); else { J.backdrop.bare(false); curtain(false); } });
    J.on("toast", (d) => J.toast(d.text));
    J.on("lang", J.relang);
    await J.loadFonts(look);
    J.applyLook(look);
    curtain(true);
    const again = location.hash === "#again";       // loaded again in another language: no opening
    if (again) history.replaceState(null, "", location.pathname);
    const opening = document.hidden || again ? Promise.resolve() : J.backdrop.open();
    window.jarvisReady = true;
    if (!document.hidden && !again && !J.backdrop.opens() && J.entrance.opens()) {
      J.booted = true; await J.go("home", true); enter();
    } else {
      await opening;
      curtain(false);
      await J.go("home");
    }
    J.emit("state", J.state);
    J.mini.start();
    setTimeout(() => look.fonts.forEach(([k]) => J.loadFonts({ font: k })), 7000);   // so that «Оформление» opens ready
    setTimeout(() => J.mini.warm(), 6000);          // and so that the other style comes in without a stop
    document.addEventListener("visibilitychange", () => {
      J.backdrop.sync();
      if (document.hidden) J.spheres().forEach((s) => s.stop());
      else { J.mini.start(); if (current.page.wake) current.page.wake(); else if (current.name === "home") J.sphere.start(); }
    });
  }

  /** The interface waits behind the opening. */
  function curtain(down) {
    if (!down && !stage.style.opacity) return;
    const up = J.style() === "pixel" ? "opacity .42s steps(6)" : "opacity 1.2s ease";
    for (const el of [side, stage]) { el.style.transition = down ? "none" : up; el.style.opacity = down ? .004 : ""; if (down) el.style.willChange = "opacity"; }      // not quite 0: then it is drawn beforehand and comes in without a stop
  }
  /** The entrance of a built-in style, over the main page that already waits behind the curtain. */
  const enter = () => J.entrance.play(current.page, () => { curtain(false); setTimeout(() => { if (!stage.style.opacity) side.style.willChange = stage.style.willChange = ""; }, 1600); });

  /** The window was opened again: a style with an opening plays it, then the main screen comes in. */
  async function greet() {
    if (current && !J.backdrop.opens() && J.entrance.opens()) { curtain(true); await J.go("home", true); stage.scrollTop = 0; enter(); return; }
    if (!J.backdrop.opens() || !current) { J.backdrop.bare(false); curtain(false); return; }
    const opening = J.backdrop.open();
    curtain(true);
    if (!(await opening)) { J.backdrop.bare(false); curtain(false); return; }
    await J.go("home", true); curtain(false); if (current.page.arrive) current.page.arrive();
  }
  start().catch((e) => { console.error("start: " + e.message); });
})();
