/* Win+Alt: the figure of the current style appears over the desktop, listens, and goes away when the talk is over.
   «Пиксель» is drawn line by line, «Классика» lights up softly. */
(function () {
  "use strict";
  const box = document.querySelector(".figure"), plate = document.querySelector(".plate"), canvas = box.querySelector("canvas");
  let figure = null, shown = false, move = null;
  J.spheres = () => (figure ? [figure] : []);
  const heard = (d) => { if (d.role === "user" && d.text) say(d.text); };
  const say = (text) => { const t = text.length > 110 ? text.slice(0, 108).trimEnd() + "…" : text; J.type(plate, t, 14); };

  function appear(state) {
    if (move) move.pause();
    J.state = state; figure.set(state.scene === "wait" ? "listen" : state.scene); J.applyLight();
    plate._text = null; say(state.scene === "wait" ? tr("Слушаю") : state.text);
    if (!shown) {
      figure.settle();
      const style = J.style(), calm = !J.moves();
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
    shown = true; figure.start();
  }

  function leave() {
    if (!shown) return;
    shown = false; if (move) move.pause();
    const ms = J.moves() ? (J.style() === "pixel" ? 380 : 720) : 1;
    move = anime.animate(figure, { reveal: 0, duration: ms, ease: "inSine", onComplete: () => { box.style.opacity = 0; figure.stop(); } });
    anime.animate(plate, { opacity: 0, duration: ms * .6, ease: J.style() === "pixel" ? "steps(4)" : "inSine" });
  }

  async function start() {
    await J.connect();
    const [look, state] = await Promise.all([J.call("look"), J.call("state")]);
    J.state = state;
    figure = new JarvisSphere(canvas, { x: .5, y: .5, size: .275, row: 4, drift: .55, edge: true, reveal: false });
    J.look = look; await J.loadFonts(look); J.applyLook(look);
    J.on("look", (l) => J.loadFonts(l).then(() => J.applyLook(l)));
    J.on("level", (v) => figure.setLevel(v));
    J.on("heard", heard);
    J.on("lang", J.relang);
    J.on("state", (st) => { J.state = st; if (st.scene === "wait") return; figure.set(st.scene); J.applyLight(); if (!(st.scene === "think" && plate._text !== tr("Слушаю") && plate._text !== tr("Слушаю дальше"))) say(st.text); });
    J.on("appear", appear); J.on("leave", leave);
    document.addEventListener("visibilitychange", () => { if (document.hidden) { figure.stop(); shown = false; box.style.opacity = plate.style.opacity = 0; } });
    window.jarvisReady = true;
  }
  start().catch((e) => console.error("overlay: " + e.message));
})();
