/* Win+Alt: the figure of the current style appears over the desktop, listens, and goes away when the talk is over.
   «Пиксель» is drawn line by line, «Классика» lights up softly. While the user talks, the figure makes room for the
   text of the phrase; a click on the text corrects it by hand, a click on the figure stops Jarvis. */
(function () {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const box = $(".figure"), plate = $(".plate"), canvas = box.querySelector("canvas");
  const draft = $(".draft"), field = draft.querySelector("textarea"), more = draft.querySelector(".more"), hint = draft.querySelector("small");
  const send = draft.querySelector(".send"), cancel = draft.querySelector(".cancel");
  const GAP = 16;
  let BIG = 51, SMALL = 27;
  let figure = null, shown = false, move = null, seat = null, going = null;
  let editing = false, touched = false;   // touched: the user changed the text, a better recognition must not replace it
  J.spheres = () => (figure ? [figure] : []);
  const say = (text) => { const t = text.length > 110 ? text.slice(0, 108).trimEnd() + "…" : text; J.type(plate, t, 14); };
  const open = () => !draft.hidden;

  // --- where things stand -----------------------------------------------------
  function resize(scale) {
    BIG = 51 * scale; SMALL = 27 * scale;
    const side = Math.max(0, 72 - Math.max(0, scale - 1) * 90);   // the hoops of a big figure need the whole width
    box.style.left = box.style.right = side + "px"; box.style.top = (200 - 100 * scale) + "px";   // not to draw empty space
    place(true);
  }
  function place(now) {
    const h = innerHeight, r = open() ? SMALL : BIG;
    const to = { y: open() ? draft.offsetTop - GAP - r : h - 50 - r * 1.76, r };
    if (!seat || now || !J.moves()) { if (going) going.pause(); seat = { ...to }; settle(); }
    else if (!going || going.to.y !== to.y || going.to.r !== to.r) {
      if (going) going.pause();
      going = anime.animate(seat, { ...to, duration: J.style() === "pixel" ? 260 : 460, ease: J.style() === "pixel" ? "steps(7)" : "outExpo", onUpdate: settle });
      going.to = to;
    }
    spots(to);
  }
  const settle = () => { figure.opts.at = [box.clientWidth / 2, seat.y - box.offsetTop, seat.r]; };
  let told = "";
  function spots(to) {
    const b = draft.getBoundingClientRect(), busy = shown && J.state.scene !== "error";
    const text = shown && open() && (editing || ["listen", "think"].includes(J.state.scene)) ? [b.left, b.top, b.width, b.height] : null;
    const ball = busy ? [innerWidth / 2, to.y, to.r + 8] : null, key = JSON.stringify([text, ball]);
    if (key !== told) { told = key; J.call("overlay.spots", text, ball).catch(() => {}); }
    box.classList.toggle("hot", !!ball); box.title = ball ? tr("Нажмите, чтобы остановить") : "";
  }

  // --- the text of the phrase ---------------------------------------------------
  function grow() { field.style.height = "auto"; field.style.height = Math.min(168, field.scrollHeight) + "px"; if (!editing) field.scrollTop = field.scrollHeight; if (shown) place(); }
  function showText(text) {
    field.value = text;
    if (!open()) {
      draft.hidden = false; plate.style.visibility = "hidden";
      if (J.moves()) anime.animate(draft, J.style() === "pixel" ? { opacity: [0, 1], translateY: [14, 0], duration: 200, ease: "steps(4)" } : { opacity: [0, 1], translateY: [10, 0], duration: 420, ease: "outExpo" });
      else draft.style.opacity = 1;
    }
    draft.classList.toggle("fixed", !["listen", "think"].includes(J.state.scene) && !editing);
    grow();
  }
  function hideText() {
    if (!open()) return;
    endEdit(); draft.hidden = true; field.value = ""; plate.style.visibility = "";
    if (shown) place();
  }
  function endEdit() { editing = touched = false; draft.classList.remove("editing"); field.readOnly = true; more.textContent = ""; }

  async function startEdit() {
    if (editing || !open()) return;
    const at = field.selectionStart;
    editing = true; touched = false;              // at once: the next words must not move the text under the cursor
    if (!(await J.call("draft.edit").catch(() => false))) { endEdit(); return; }
    draft.classList.add("editing"); field.readOnly = false; listening(true);
    field.focus(); field.setSelectionRange(at, at); grow();
  }
  const listening = (on) => { hint.textContent = on ? tr("Слушаю, можно договорить") : tr("Микрофон выключен"); };
  const done = (ok) => {
    if (!editing) return;
    const text = field.value.trim();
    if (ok && text) { endEdit(); field.value = text; grow(); J.call("draft.send", text); } else { J.call("draft.cancel"); hideText(); }
  };
  /** Text comes in while the user types: the cursor stays where it is. */
  function put(text) {
    const a = field.selectionStart, b = field.selectionEnd, last = a === field.value.length;
    field.value = text; last ? field.setSelectionRange(text.length, text.length) : field.setSelectionRange(a, b); grow();
  }
  function news(d) {
    if (d.text !== undefined && !editing) { if (d.text) showText(d.text); else hideText(); }
    if (!editing) return;
    if (d.fix && !touched) put(d.fix);
    if (d.more !== undefined) { more.textContent = d.more; grow(); }
    if (d.add !== undefined) { more.textContent = ""; if (d.add) put(`${field.value.trimEnd()} ${d.add}`.trim()); else grow(); }
    if (d.mic !== undefined) listening(d.mic);
  }
  field.addEventListener("input", () => { touched = true; grow(); });
  field.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); done(true); }
    else if (e.key === "Escape") { e.preventDefault(); done(false); }
  });
  draft.addEventListener("click", (e) => { if (!e.target.closest("button")) startEdit(); });
  send.addEventListener("click", () => done(true)); cancel.addEventListener("click", () => done(false));
  box.addEventListener("click", (e) => { if (!seat || Math.hypot(e.clientX - innerWidth / 2, e.clientY - seat.y) > seat.r + 8) return; if (editing) done(false); J.call("stop"); });

  // --- coming and going ---------------------------------------------------------
  function appear(state) {
    if (move) move.pause();
    J.state = state; figure.set(state.scene === "wait" ? "listen" : state.scene); J.applyLight();
    plate._text = null; say(state.scene === "wait" ? tr("Слушаю") : state.text);
    if (!shown) {
      hideText(); place(true); figure.settle();
      const style = J.style(), calm = !J.moves() || state.quick;   // quick: the slider in the settings does not wait
      figure.reveal = 0; 
      const look = { pixel: { ms: 620, ease: "linear", y: 0 }, classic: { ms: 1150, ease: "outSine", y: 14 } }[style] || J.own().overlay || { ms: 1000, ease: "outCubic", y: 20 };
      box.style.opacity = plate.style.opacity = 1; box.style.transform = plate.style.transform = "";
      if (calm) figure.reveal = 1;
      else {
        move = anime.animate(figure, { reveal: [0, 1], duration: look.ms, ease: look.ease });
        anime.animate(box, { translateY: [look.y, 0], duration: look.ms, ease: "outExpo" });
        if (style === "pixel") anime.animate(plate, { opacity: [0, 1], translateY: [16, 0], duration: 240, delay: 160, ease: "steps(4)" });
        else anime.animate(plate, { opacity: [0, 1], filter: ["blur(8px)", "blur(0px)"], duration: 620, delay: 240, ease: "outSine" });
      }
    }
    shown = true; figure.start(); place();
  }

  function leave() {
    if (!shown) return;
    shown = false; if (move) move.pause();
    spots(seat);
    const ms = J.moves() ? (J.style() === "pixel" ? 380 : 720) : 1;
    move = anime.animate(figure, { reveal: 0, duration: ms, ease: "inSine", onComplete: () => { box.style.opacity = 0; figure.stop(); } });
    anime.animate([plate, draft], { opacity: 0, duration: ms * .6, ease: J.style() === "pixel" ? "steps(4)" : "inSine" });
  }

  function follow(st) {
    J.state = st;
    if (st.scene === "wait") { if (shown) spots(seat); return; }
    figure.set(st.scene); J.applyLight();
    // he speaks or asks something himself: the phrase has done its work
    if (!editing && open() && (st.scene === "speak" || st.voice === "confirming" || st.scene === "error")) hideText();
    if (open() || !(st.scene === "think" && plate._text !== tr("Слушаю") && plate._text !== tr("Слушаю дальше"))) say(st.text);
    draft.classList.toggle("fixed", !["listen", "think"].includes(st.scene) && !editing);
    if (shown) place();
  }

  async function start() {
    await J.connect();
    const [look, state, scale] = await Promise.all([J.call("look"), J.call("state"), J.call("overlay.scale")]);
    J.state = state; send.textContent = tr("Отправить"); cancel.textContent = tr("Отмена"); field.setAttribute("aria-label", tr("Ваша фраза"));
    figure = new JarvisSphere(canvas, { edge: true, row: 4, drift: .55, reveal: false });
    J.look = look; await J.loadFonts(look); J.applyLook(look); resize(scale);
    J.on("look", (l) => J.loadFonts(l).then(() => J.applyLook(l)));
    J.on("level", (v) => figure.setLevel(v));
    J.on("heard", (d) => { if (d.role !== "user" || !d.text || editing) return; if (open()) showText(d.text); else say(d.text); });
    J.on("draft", news);
    J.on("size", (d) => { resize(d.scale); if (d.say) { plate._text = null; clearInterval(plate._typing); plate.textContent = `${Math.round(d.scale * 100)}%`; } });
    J.on("lang", J.relang);
    J.on("state", follow);
    addEventListener("resize", () => place(true));   // a hidden page learns its size only when it is shown
    J.on("appear", appear); J.on("leave", leave);
    document.addEventListener("visibilitychange", () => { if (document.hidden) { figure.stop(); shown = false; hideText(); box.style.opacity = plate.style.opacity = 0; } });
    window.jarvisReady = true;
  }
  start().catch((e) => console.error("overlay: " + e.message));
})();
