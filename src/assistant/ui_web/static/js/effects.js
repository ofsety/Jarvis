/* How each style answers the hand. «Пиксель» jumps in whole pixels (icons.js, home.js);
   «Классика» carries a lamp under the cursor and sends rings of light. */
(function () {
  "use strict";
  const LIT = ".btn,.icon-btn,.side a,.asks button,.font,.select-face,.talk";
  let press = { x: innerWidth * .5, y: innerHeight * .4 };

  document.addEventListener("pointermove", (e) => {
    if (J.style() !== "classic") return;
    const el = e.target.closest && e.target.closest(LIT);
    if (!el) return;
    const b = el.getBoundingClientRect();
    el.style.setProperty("--mx", `${e.clientX - b.left}px`); el.style.setProperty("--my", `${e.clientY - b.top}px`);
  }, { passive: true });

  document.addEventListener("pointerdown", (e) => {
    press = { x: e.clientX, y: e.clientY };
    if (!J.moves() || !(e.target.closest && e.target.closest("button,.side a,canvas.hot"))) return;
    if (J.style() === "classic") ring(e.clientX, e.clientY);
  }, true);

  function ring(x, y) {
    const el = J.h("i.ringlet", { style: `left:${x}px;top:${y}px` });
    document.body.append(el);
    anime.animate(el, { scale: [.08, 1], opacity: [{ to: .9, duration: 90 }, { to: 0, duration: 760 }], duration: 850, ease: "outExpo", onComplete: () => el.remove() });
  }

  /** The new style spreads over the page from the place that was pressed. */
  J.spread = async (apply, plain) => {
    if (!J.moves() || !document.startViewTransition || document.hidden) { await apply(); return; }
    if (plain) {                        // an entrance follows: only clear the page for it
      const quick = document.startViewTransition(apply);
      quick.ready.then(() => document.documentElement.animate({ opacity: [0, 1] }, { duration: 300, easing: J.style() === "pixel" ? "steps(5)" : "ease-out", pseudoElement: "::view-transition-new(root)" })).catch(() => {});
      await quick.finished.catch(() => {});
      return;
    }
    const t = document.startViewTransition(apply), far = Math.hypot(Math.max(press.x, innerWidth - press.x), Math.max(press.y, innerHeight - press.y));
    await t.ready.catch(() => {});
    const kind = J.style(), at = `at ${press.x}px ${press.y}px`;
    try {
      if (kind === "pixel") {           // in steps, like a slow screen
        document.documentElement.animate({ clipPath: [`circle(0 ${at})`, `circle(${far}px ${at})`] }, { duration: 620, easing: "steps(14)", pseudoElement: "::view-transition-new(root)" });
      } else if (kind === "classic") { // a sphere of light grows
        document.documentElement.animate({ clipPath: [`circle(0 ${at})`, `circle(${far}px ${at})`], filter: ["brightness(1.9) blur(6px)", "brightness(1) blur(0)"] }, { duration: 1050, easing: "cubic-bezier(.3,0,.1,1)", pseudoElement: "::view-transition-new(root)" });
      } else {                          // any other style: out of the fog
        document.documentElement.animate({ opacity: [0, 1], filter: ["blur(26px) brightness(1.25)", "blur(0) brightness(1)"] }, { duration: 1500, easing: "cubic-bezier(.22,1,.36,1)", pseudoElement: "::view-transition-new(root)" });
      }
    } catch { /* the look is applied anyway */ }
    await t.finished.catch(() => {});
  };
})();
